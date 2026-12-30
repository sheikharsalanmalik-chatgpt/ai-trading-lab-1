"""Symbol-level replay orchestration and event-ledger construction."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Sequence

from .engine import Candle, atr, ema, regime_4h, relative_volume, rsi, validate_candles
from .execution import apply_entry_cooldown, simulate_family_trade
from .ledger import ReplayEvent, ledger_sha256
from .signals import Signal, generate_signals
from .ingestion import FROZEN_COHORT
from .quality import QualityGateResult, MarketQualityPolicy, evaluate_signal_quality


@dataclass(frozen=True)
class SymbolReplayResult:
    symbol: str
    horizon_hours: int
    slippage_bps_per_side: int
    raw_signal_count: int
    cooldown_rejected_count: int
    events: tuple[ReplayEvent, ...]
    benchmark_issues: tuple[dict, ...]
    ledger_sha256: str


def _contiguous(rows: Sequence[Candle], interval_ms: int, label: str) -> list[Candle]:
    candles, gaps = validate_candles(rows, interval_ms)
    if gaps:
        raise ValueError(f"{label} history contains gaps; split and replay contiguous segments separately")
    if not candles:
        raise ValueError(f"{label} history is empty")
    return candles


def _benchmark_return(
    candles: Sequence[Candle],
    entry_time_ms: int,
    exit_close_time_ms: int,
) -> float | None:
    entry = next((c for c in candles if c.open_time == entry_time_ms), None)
    exit_candle = next((c for c in candles if c.close_time == exit_close_time_ms), None)
    if entry is None or exit_candle is None or entry.open <= 0:
        return None
    return exit_candle.close / entry.open - 1.0



def _ratio_series(asset: Sequence[Candle], benchmark: Sequence[Candle]) -> list[float | None]:
    by_close = {c.close_time: c.close for c in benchmark}
    return [
        c.close / by_close[c.close_time]
        if c.close_time in by_close and by_close[c.close_time] > 0
        else None
        for c in asset
    ]


def _ratio_stats(values: Sequence[float | None], index: int) -> dict:
    result = {"return_20": None, "above_sma50": None, "sma50": None}
    if index < 0 or index >= len(values) or values[index] is None:
        return result
    if index >= 20 and values[index - 20] not in (None, 0):
        window20 = values[index - 20:index + 1]
        if all(x is not None for x in window20):
            result["return_20"] = values[index] / values[index - 20] - 1.0
    if index >= 49:
        window50 = values[index - 49:index + 1]
        if all(x is not None for x in window50):
            result["sma50"] = sum(window50) / 50
            result["above_sma50"] = values[index] > result["sma50"]
    return result

def build_symbol_event_ledger(
    *,
    symbol: str,
    signals: Sequence[Signal],
    one_h: Sequence[Candle],
    four_h: Sequence[Candle],
    btc_one_h: Sequence[Candle],
    btc_four_h: Sequence[Candle],
    eth_one_h: Sequence[Candle],
    eth_four_h: Sequence[Candle],
    coin_btc_ratio_4h: Sequence[float | None] | None,
    oos_start_ms: int,
    oos_end_ms: int,
    horizon_hours: int,
    slippage_bps_per_side: int,
    dataset_hash: str,
    fee_bps_per_side: int = 10,
    quality_results_by_signal: dict[tuple[str, int], QualityGateResult] | None = None,
) -> SymbolReplayResult:
    """Convert all in-window raw signals into retained trade/rejection events."""
    if horizon_hours not in (24, 336):
        raise ValueError("horizon_hours must be 24 or 336")
    if slippage_bps_per_side not in (5, 10, 20):
        raise ValueError("slippage_bps_per_side must be 5, 10 or 20")
    if fee_bps_per_side != 10:
        raise ValueError("v0.2 requires 10 bps taker fee per side")
    if not dataset_hash:
        raise ValueError("dataset_hash is required")
    if oos_end_ms <= oos_start_ms:
        raise ValueError("OOS window must have positive duration")

    one_h = _contiguous(one_h, 3_600_000, "asset 1h")
    four_h = _contiguous(four_h, 14_400_000, "asset 4h")
    btc_one_h = _contiguous(btc_one_h, 3_600_000, "BTC 1h")
    btc_four_h = _contiguous(btc_four_h, 14_400_000, "BTC 4h")
    eth_one_h = _contiguous(eth_one_h, 3_600_000, "ETH 1h")
    eth_four_h = _contiguous(eth_four_h, 14_400_000, "ETH 4h")

    in_window = [
        s for s in signals
        if s.symbol == symbol and oos_start_ms <= s.signal_time_ms < oos_end_ms
    ]
    if quality_results_by_signal is None:
        decisions = apply_entry_cooldown(in_window)
    else:
        quality_passed = [
            signal for signal in in_window
            if quality_results_by_signal.get((signal.symbol, signal.signal_time_ms)) is not None
            and quality_results_by_signal[(signal.symbol, signal.signal_time_ms)].eligible
        ]
        decisions = apply_entry_cooldown(quality_passed)
        decisions.extend({
            "signal": signal,
            "status": "QUALITY_REJECTED",
            "reason": "MARKET_QUALITY_" + quality_results_by_signal.get(
                (signal.symbol, signal.signal_time_ms),
                QualityGateResult(signal.symbol, "NOT_EVALUABLE", ("evidence_missing_for_signal_time",), None, ()),
            ).status,
        } for signal in in_window if signal not in quality_passed)
        decisions.sort(key=lambda row: (
            row["signal"].entry_time_ms, row["signal"].symbol,
            row["signal"].family, row["signal"].signal_time_ms,
        ))
    btc_ema50 = ema([c.close for c in btc_four_h], 50)
    btc_atr14 = atr(btc_four_h, 14)
    asset_ema50 = ema([c.close for c in four_h], 50)
    asset_atr14 = atr(four_h, 14)
    ema20_1h = ema([c.close for c in one_h], 20)
    ema50_1h = ema([c.close for c in one_h], 50)
    ema20_4h = ema([c.close for c in four_h], 20)
    ema50_4h = ema([c.close for c in four_h], 50)
    atr14_1h = atr(one_h, 14)
    rsi14_1h = rsi([c.close for c in one_h], 14)
    btc_ratio = list(coin_btc_ratio_4h) if coin_btc_ratio_4h is not None else _ratio_series(four_h, btc_four_h)
    eth_ratio = _ratio_series(four_h, eth_four_h)
    btc_close_to_index = {c.close_time: i for i, c in enumerate(btc_four_h)}
    asset_close_to_index = {c.close_time: i for i, c in enumerate(four_h)}
    events: list[ReplayEvent] = []
    benchmark_issues = []

    for decision in decisions:
        signal = decision["signal"]
        entry_index = signal.entry_index_1h
        candidate_entry = (
            one_h[entry_index].open
            if 0 <= entry_index < len(one_h)
            else None
        )
        signal_close_time = one_h[signal.signal_index_1h].close_time
        asset_idx = max(
            (i for close_time, i in asset_close_to_index.items() if close_time <= signal_close_time),
            default=None,
        )
        btc_idx = max(
            (i for close_time, i in btc_close_to_index.items() if close_time <= signal_close_time),
            default=None,
        )
        btc_regime = (
            regime_4h(btc_four_h, btc_idx, btc_ema50, btc_atr14)[0]
            if btc_idx is not None else None
        )
        asset_volatility = (
            regime_4h(four_h, asset_idx, asset_ema50, asset_atr14)[1]
            if asset_idx is not None else None
        )

        ratio_btc_stats = _ratio_stats(btc_ratio, asset_idx) if asset_idx is not None else {}
        ratio_eth_stats = _ratio_stats(eth_ratio, asset_idx) if asset_idx is not None else {}
        signal_1h = one_h[signal.signal_index_1h]
        signal_4h = four_h[asset_idx] if asset_idx is not None else None
        signal_context = {
            "signal_time_basis": "completed_retest_utc_close_boundary" if signal.family == "Breakout Confirmation" else "synchronized_completed_utc_close_boundary",
            "signal_time_ms": signal.signal_time_ms,
            "signal_index_1h": signal.signal_index_1h,
            "signal_index_4h": asset_idx,
            "entry_index_1h": signal.entry_index_1h,
            "signal_1h_open_time_ms": signal_1h.open_time,
            "signal_1h_close_time_ms": signal_1h.close_time,
            "signal_1h_ohlc": {"open": signal_1h.open, "high": signal_1h.high, "low": signal_1h.low, "close": signal_1h.close},
            "signal_4h_open_time_ms": signal_4h.open_time if signal_4h else None,
            "signal_4h_close_time_ms": signal_4h.close_time if signal_4h else None,
            "signal_4h_ohlc": {"open": signal_4h.open, "high": signal_4h.high, "low": signal_4h.low, "close": signal_4h.close} if signal_4h else None,
            "ema20_1h": ema20_1h[signal.signal_index_1h],
            "ema50_1h": ema50_1h[signal.signal_index_1h],
            "ema20_4h": ema20_4h[asset_idx] if asset_idx is not None else None,
            "ema50_4h": ema50_4h[asset_idx] if asset_idx is not None else None,
            "atr14_1h": atr14_1h[signal.signal_index_1h],
            "rsi14_1h": rsi14_1h[signal.signal_index_1h],
            "relative_volume_1h_4v16": relative_volume(one_h, signal.signal_index_1h),
            "relative_volume_4h_4v16": relative_volume(four_h, asset_idx) if asset_idx is not None else None,
            "coin_btc_return_20": ratio_btc_stats.get("return_20"),
            "coin_btc_above_sma50": ratio_btc_stats.get("above_sma50"),
            "coin_btc_sma50": ratio_btc_stats.get("sma50"),
            "coin_eth_return_20": ratio_eth_stats.get("return_20"),
            "coin_eth_above_sma50": ratio_eth_stats.get("above_sma50"),
            "coin_eth_sma50": ratio_eth_stats.get("sma50"),
            "breakout_level": signal.breakout_level,
            "btc_regime": btc_regime,
            "asset_volatility_regime": asset_volatility,
        }
        quality_result = (
            quality_results_by_signal.get(
                (signal.symbol, signal.signal_time_ms),
                QualityGateResult(signal.symbol, "NOT_EVALUABLE", ("evidence_missing_for_signal_time",), None, ()),
            )
            if quality_results_by_signal is not None else None
        )
        if quality_result is not None:
            signal_context["market_quality_gate"] = {
                "status": quality_result.status,
                "reasons": list(quality_result.reasons),
                "evidence_as_of_ms": quality_result.evidence_as_of_ms,
                "source_ids": list(quality_result.source_ids),
            }

        if decision["status"] == "COOLDOWN_REJECTED":
            result = {"status": "REJECTED", "reason": decision["reason"]}
        elif decision["status"] == "QUALITY_REJECTED":
            result = {"status": "REJECTED", "reason": decision["reason"]}
        else:
            result = simulate_family_trade(
                one_h,
                four_h,
                signal,
                family=signal.family,
                horizon_bars=horizon_hours,
                slippage_bps=slippage_bps_per_side,
                fee_bps_per_side=fee_bps_per_side,
                coin_btc_ratio_4h=coin_btc_ratio_4h,
            )

        status = result["status"]
        exit_index = result.get("exit_index")
        exit_time_ms = one_h[exit_index].close_time if status == "CLOSED" else None
        btc_benchmark = eth_benchmark = None
        if status == "CLOSED":
            btc_benchmark = _benchmark_return(
                btc_one_h, signal.entry_time_ms, exit_time_ms
            )
            eth_benchmark = _benchmark_return(
                eth_one_h, signal.entry_time_ms, exit_time_ms
            )
            if btc_benchmark is None or eth_benchmark is None:
                benchmark_issues.append({
                    "symbol": symbol,
                    "family": signal.family,
                    "signal_time_ms": signal.signal_time_ms,
                    "entry_time_ms": signal.entry_time_ms,
                    "exit_time_ms": exit_time_ms,
                    "btc_missing": btc_benchmark is None,
                    "eth_missing": eth_benchmark is None,
                })

        events.append(ReplayEvent(
            replay_version="0.2",
            family=signal.family,
            horizon_hours=horizon_hours,
            symbol=symbol,
            signal_time_ms=signal.signal_time_ms,
            entry_time_ms=signal.entry_time_ms,
            exit_time_ms=exit_time_ms,
            status=status,
            rejection_reason=result.get("reason") if status == "REJECTED" else None,
            raw_entry=result.get("raw_entry", candidate_entry),
            raw_exit=result.get("raw_exit"),
            stop=result.get("stop"),
            target=result.get("target"),
            exit_reason=result.get("exit_reason"),
            gross_return=result.get("gross_return"),
            net_return=result.get("net_return"),
            fee_bps_per_side=fee_bps_per_side,
            slippage_bps_per_side=slippage_bps_per_side,
            btc_regime=btc_regime,
            asset_volatility_regime=asset_volatility,
            btc_benchmark_return=btc_benchmark,
            eth_benchmark_return=eth_benchmark,
            dataset_hash=dataset_hash,
            r_multiple=result.get("r_multiple"),
            signal_context=signal_context,
        ))

    events.sort(key=lambda e: (e.signal_time_ms, e.family, e.symbol))
    return SymbolReplayResult(
        symbol=symbol,
        horizon_hours=horizon_hours,
        slippage_bps_per_side=slippage_bps_per_side,
        raw_signal_count=len(in_window),
        cooldown_rejected_count=sum(e.status == "REJECTED" and e.rejection_reason == "WITHIN_24H_OF_PREVIOUS_ACCEPTED_ENTRY" for e in events),
        events=tuple(events),
        benchmark_issues=tuple(benchmark_issues),
        ledger_sha256=ledger_sha256(events),
    )


def run_symbol_replay(
    *,
    symbol: str,
    one_h: Sequence[Candle],
    four_h: Sequence[Candle],
    btc_one_h: Sequence[Candle],
    btc_four_h: Sequence[Candle],
    eth_one_h: Sequence[Candle],
    eth_four_h: Sequence[Candle],
    coin_btc_ratio_4h: Sequence[float | None] | None,
    oos_start_ms: int,
    oos_end_ms: int,
    horizon_hours: int,
    slippage_bps_per_side: int,
    dataset_hash: str,
    fee_bps_per_side: int = 10,
) -> SymbolReplayResult:
    """Generate frozen family signals, then build a symbol-level event ledger."""
    signals = generate_signals(
        symbol, one_h, four_h, btc_four_h, eth_four_h
    )
    return build_symbol_event_ledger(
        symbol=symbol,
        signals=signals,
        one_h=one_h,
        four_h=four_h,
        btc_one_h=btc_one_h,
        btc_four_h=btc_four_h,
        eth_one_h=eth_one_h,
        eth_four_h=eth_four_h,
        coin_btc_ratio_4h=coin_btc_ratio_4h,
        oos_start_ms=oos_start_ms,
        oos_end_ms=oos_end_ms,
        horizon_hours=horizon_hours,
        slippage_bps_per_side=slippage_bps_per_side,
        dataset_hash=dataset_hash,
        fee_bps_per_side=fee_bps_per_side,
    )



@dataclass(frozen=True)
class CohortReplayResult:
    symbols: tuple[str, ...]
    runs: tuple[SymbolReplayResult, ...]
    errors: tuple[dict, ...]
    total_events: int
    benchmark_issue_count: int
    ledger_sha256: str

    @property
    def complete(self) -> bool:
        return not self.errors and self.benchmark_issue_count == 0


def _require_complete_manifest(datasets: dict, key: tuple[str, str]) -> None:
    if key not in datasets:
        raise ValueError(f"missing dataset {key[0]} {key[1]}")
    _, manifest = datasets[key]
    if "Binance Vision" not in manifest.source or not manifest.source_artifact_hashes:
        raise ValueError(f"{key[0]} {key[1]} historical replay requires checksum-verified Binance Vision archive provenance")
    if manifest.gap_count or manifest.leading_missing_candles or manifest.trailing_missing_candles:
        raise ValueError(
            f"{key[0]} {key[1]} requested-range coverage is incomplete "
            f"(internal_gaps={manifest.gap_count}, leading={manifest.leading_missing_candles}, "
            f"trailing={manifest.trailing_missing_candles})"
        )


def _manifest_hash(datasets: dict, keys: Sequence[tuple[str, str]]) -> str:
    items = []
    for key in sorted(keys):
        if key not in datasets:
            raise ValueError(f"missing dataset manifest for {key[0]} {key[1]}")
        _, manifest = datasets[key]
        items.append((key[0], key[1], manifest.manifest_sha256))
    encoded = json.dumps(items, separators=(",", ":"), ensure_ascii=True).encode()
    return hashlib.sha256(encoded).hexdigest()


def _coin_btc_ratio(asset_four_h: Sequence[Candle], btc_four_h: Sequence[Candle]) -> list[float | None]:
    btc_by_close = {c.close_time: c.close for c in btc_four_h}
    return [
        c.close / btc_by_close[c.close_time]
        if c.close_time in btc_by_close and btc_by_close[c.close_time] > 0
        else None
        for c in asset_four_h
    ]


def run_cohort_replay(
    cohort_data,
    *,
    oos_start_ms: int,
    oos_end_ms: int,
    horizons: Sequence[int] = (24, 336),
    slippage_scenarios: Sequence[int] = (5, 10, 20),
    fee_bps_per_side: int = 10,
    symbols: Sequence[str] | None = None,
    quality_evidence_by_signal: dict[tuple[str, int], object] | None = None,
    quality_policy: MarketQualityPolicy | None = None,
) -> CohortReplayResult:
    """Run every symbol independently across both horizons and three costs.

    The function accepts the in-memory result from ingest_cohort. No raw
    candles are written to storage. Any missing/gapped dataset is surfaced as
    a symbol-level error and never silently skipped.
    """
    datasets = cohort_data.datasets if hasattr(cohort_data, "datasets") else cohort_data
    symbol_list = tuple(symbols or getattr(cohort_data, "symbols", FROZEN_COHORT))
    if not symbol_list or len(set(symbol_list)) != len(symbol_list):
        raise ValueError("symbols must be a nonempty unique sequence")
    if tuple(horizons) == () or any(h not in (24, 336) for h in horizons):
        raise ValueError("horizons must contain 24 and/or 336")
    if tuple(slippage_scenarios) == () or any(s not in (5, 10, 20) for s in slippage_scenarios):
        raise ValueError("slippage_scenarios must contain 5, 10 and/or 20")
    if fee_bps_per_side != 10:
        raise ValueError("v0.2 requires 10 bps taker fee per side")
    if (quality_evidence_by_signal is None) != (quality_policy is None):
        raise ValueError("quality evidence and quality policy must be supplied together")

    required_benchmarks = ("BTCUSDT", "ETHUSDT")
    for benchmark in required_benchmarks:
        for interval in ("1h", "4h"):
            _require_complete_manifest(datasets, (benchmark, interval))
    btc_one_h = datasets[("BTCUSDT", "1h")][0]
    btc_four_h = datasets[("BTCUSDT", "4h")][0]
    eth_one_h = datasets[("ETHUSDT", "1h")][0]
    eth_four_h = datasets[("ETHUSDT", "4h")][0]

    runs: list[SymbolReplayResult] = []
    errors = []
    for symbol in symbol_list:
        try:
            _require_complete_manifest(datasets, (symbol, "1h"))
            _require_complete_manifest(datasets, (symbol, "4h"))
            one_h, _ = datasets[(symbol, "1h")]
            four_h, _ = datasets[(symbol, "4h")]
            ratio = _coin_btc_ratio(four_h, btc_four_h)
            if any(value is None for value in ratio):
                raise ValueError("BTC 4h benchmark candles are not aligned to every asset 4h candle")
            # generate_signals validates contiguous inputs and exact close alignment.
            signals = generate_signals(symbol, one_h, four_h, btc_four_h, eth_four_h)
            quality_results = None
            if quality_evidence_by_signal is not None:
                _, quality_results = evaluate_signal_quality(
                    [signal for signal in signals if oos_start_ms <= signal.signal_time_ms < oos_end_ms],
                    quality_evidence_by_signal,
                    quality_policy,
                )
            hash_keys = [
                (symbol, "1h"), (symbol, "4h"),
                ("BTCUSDT", "1h"), ("BTCUSDT", "4h"),
                ("ETHUSDT", "1h"), ("ETHUSDT", "4h"),
            ]
            data_hash = _manifest_hash(datasets, hash_keys)
            for horizon in horizons:
                for slippage in slippage_scenarios:
                    runs.append(build_symbol_event_ledger(
                        symbol=symbol,
                        signals=signals,
                        one_h=one_h,
                        four_h=four_h,
                        btc_one_h=btc_one_h,
                        btc_four_h=btc_four_h,
                        eth_one_h=eth_one_h,
                        eth_four_h=eth_four_h,
                        coin_btc_ratio_4h=ratio,
                        oos_start_ms=oos_start_ms,
                        oos_end_ms=oos_end_ms,
                        horizon_hours=horizon,
                        slippage_bps_per_side=slippage,
                        dataset_hash=data_hash,
                        fee_bps_per_side=fee_bps_per_side,
                        quality_results_by_signal=quality_results,
                    ))
        except Exception as exc:
            errors.append({
                "symbol": symbol,
                "error_type": type(exc).__name__,
                "message": str(exc),
            })

    all_events = [
        event
        for run in sorted(runs, key=lambda r: (r.symbol, r.horizon_hours, r.slippage_bps_per_side))
        for event in run.events
    ]
    combined_hash = ledger_sha256(all_events)
    return CohortReplayResult(
        symbols=symbol_list,
        runs=tuple(runs),
        errors=tuple(errors),
        total_events=len(all_events),
        benchmark_issue_count=sum(len(run.benchmark_issues) for run in runs),
        ledger_sha256=combined_hash,
    )
