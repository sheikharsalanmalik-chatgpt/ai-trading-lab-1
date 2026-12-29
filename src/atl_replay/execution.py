"""Family-aware deterministic execution for Independent Replay v0.2."""
from __future__ import annotations

from statistics import mean
from typing import Sequence

from .engine import (
    Candle, atr, ema, net_return, rolling_high, rolling_low, validate_candles,
)


FAMILIES = {
    "Momentum + Volume Expansion",
    "Trend Reversal",
    "Pullback Continuation",
    "Market-Relative Strength",
    "Breakout Confirmation",
}


def simulate_family_trade(
    one_h: Sequence[Candle],
    four_h: Sequence[Candle],
    signal,
    *,
    family: str,
    horizon_bars: int,
    slippage_bps: int,
    fee_bps_per_side: int = 10,
    coin_btc_ratio_4h: Sequence[float | None] | None = None,
) -> dict:
    """Simulate one accepted signal with frozen v0.2 execution conventions.

    The 10 completed 1h candles immediately before the signal provide the
    rolling-low stop proxy. All price decisions use completed candles only.
    A missing or gapped input fails closed rather than being interpolated.
    """
    if family not in FAMILIES:
        raise ValueError("unknown strategy family")
    if horizon_bars not in (24, 336):
        raise ValueError("horizon_bars must be 24 or 336")
    if slippage_bps not in (5, 10, 20):
        raise ValueError("slippage_bps must be 5, 10 or 20")
    one_h, gaps_1h = validate_candles(one_h, 3_600_000)
    four_h, gaps_4h = validate_candles(four_h, 14_400_000)
    if gaps_1h or gaps_4h:
        raise ValueError("execution input contains gaps; segment contiguous history first")

    si = signal.signal_index_1h
    ei = signal.entry_index_1h
    sj = signal.signal_index_4h
    if not (0 <= si < len(one_h) and ei == si + 1 and ei < len(one_h)):
        return {"status": "REJECTED", "reason": "INVALID_OR_UNAVAILABLE_ENTRY_INDEX"}
    if not (0 <= sj < len(four_h)):
        return {"status": "REJECTED", "reason": "INVALID_SIGNAL_4H_INDEX"}
    if family == "Breakout Confirmation":
        if four_h[sj].close_time > one_h[si].close_time or signal.signal_time_ms != one_h[si].close_time + 1:
            return {"status": "REJECTED", "reason": "INVALID_BREAKOUT_RETEST_TIMESTAMP"}
    elif one_h[si].close_time != four_h[sj].close_time or signal.signal_time_ms != one_h[si].close_time + 1:
        return {"status": "REJECTED", "reason": "SIGNAL_CLOSE_NOT_SYNCHRONIZED"}
    if family == "Market-Relative Strength":
        if coin_btc_ratio_4h is None or len(coin_btc_ratio_4h) != len(four_h):
            return {"status": "REJECTED", "reason": "MISSING_RELATIVE_RATIO_DATA"}
        if any(x is None or x <= 0 for x in coin_btc_ratio_4h):
            return {"status": "REJECTED", "reason": "INVALID_RELATIVE_RATIO_DATA"}

    atr1 = atr(one_h, 14)
    ema20_1 = ema([c.close for c in one_h], 20)
    ema50_1 = ema([c.close for c in one_h], 50)
    ema20_4 = ema([c.close for c in four_h], 20)
    signal_atr = atr1[si]
    prior_low = rolling_low([c.low for c in one_h], si, 10)
    if signal_atr is None or prior_low is None:
        return {"status": "REJECTED", "reason": "INSUFFICIENT_STOP_WARMUP"}

    signal_close = one_h[si].close
    entry_raw = one_h[ei].open
    if entry_raw - signal_close > signal_atr:
        return {"status": "REJECTED", "reason": "ENTRY_GAP_EXCEEDS_1_ATR"}
    stop = prior_low - 0.25 * signal_atr
    slip = slippage_bps / 10_000.0
    fee = fee_bps_per_side / 10_000.0
    entry_fill = entry_raw * (1.0 + slip)
    if stop >= entry_fill:
        return {"status": "REJECTED", "reason": "INITIAL_STOP_NOT_BELOW_ENTRY"}

    target = entry_fill + 2.0 * (entry_fill - stop)
    h4_by_close = {c.close_time: k for k, c in enumerate(four_h)}
    breakout_level = signal.breakout_level
    if family == "Breakout Confirmation" and breakout_level is None:
        breakout_level = rolling_high([c.high for c in one_h], si, 20)
        if breakout_level is None:
            return {"status": "REJECTED", "reason": "INSUFFICIENT_BREAKOUT_LOOKBACK"}

    deadline_i = ei + horizon_bars
    last_i = min(len(one_h) - 1, deadline_i)
    for i in range(ei, last_i + 1):
        candle = one_h[i]
        if candle.open <= stop:
            exit_raw, reason = candle.open, "GAP_STOP"
        elif candle.open >= target:
            exit_raw, reason = target, "TARGET_GAP_CAPPED"
        elif candle.low <= stop:
            exit_raw, reason = stop, "STOP"
        elif candle.high >= target:
            exit_raw, reason = target, "TARGET"
        else:
            h4_i = h4_by_close.get(candle.close_time)
            failure = None
            if family == "Trend Reversal" and ema20_1[i] is not None and candle.close < ema20_1[i]:
                failure = "FAILURE_BELOW_1H_EMA20"
            elif family == "Pullback Continuation":
                if ema50_1[i] is not None and candle.close < ema50_1[i]:
                    failure = "FAILURE_BELOW_1H_EMA50"
                elif h4_i is not None and ema20_4[h4_i] is not None and four_h[h4_i].close < ema20_4[h4_i]:
                    failure = "FAILURE_BELOW_4H_EMA20"
            elif family == "Market-Relative Strength":
                if ema50_1[i] is not None and candle.close < ema50_1[i]:
                    failure = "FAILURE_BELOW_1H_EMA50"
                elif h4_i is not None and h4_i >= 19:
                    ratio = coin_btc_ratio_4h[h4_i]
                    window = coin_btc_ratio_4h[h4_i - 19:h4_i + 1]
                    if ratio is not None and all(x is not None for x in window) and ratio < mean(window):
                        failure = "FAILURE_BELOW_COIN_BTC_RATIO_SMA20"
            elif family == "Breakout Confirmation":
                if breakout_level is not None and candle.close < breakout_level:
                    failure = "FAILURE_BACK_INSIDE_BREAKOUT_RANGE"

            if failure is not None:
                exit_raw, reason = candle.close, failure
            elif i == deadline_i:
                exit_raw, reason = candle.close, "TIME_EXIT"
            else:
                continue

        result = net_return(entry_raw, exit_raw, slippage_bps, fee_bps_per_side, reason)
        result.update(
            status="CLOSED",
            family=family,
            horizon_bars=horizon_bars,
            signal_index=si,
            entry_index=ei,
            exit_index=i,
            raw_entry=entry_raw,
            raw_exit=exit_raw,
            stop=stop,
            target=target,
            initial_risk=entry_fill - stop,
            r_multiple=(result["net_return"] * entry_fill * (1.0 + fee)) / (entry_fill - stop),
        )
        return result

    return {
        "status": "MATURITY_PENDING",
        "family": family,
        "horizon_bars": horizon_bars,
        "signal_index": si,
        "entry_index": ei,
        "last_available_index": last_i,
        "stop": stop,
        "target": target,
        "reason": "REQUIRED_HORIZON_EXIT_CANDLE_NOT_AVAILABLE",
    }


def apply_entry_cooldown(signals: Sequence, cooldown_ms: int = 24 * 60 * 60 * 1000) -> list[dict]:
    """Return every raw signal with an explicit accepted/cooldown-rejected decision."""
    if cooldown_ms < 0:
        raise ValueError("cooldown_ms must be nonnegative")
    ordered = sorted(
        signals,
        key=lambda s: (s.entry_time_ms, s.symbol, s.family, s.signal_time_ms),
    )
    last_accepted: dict[tuple[str, str], int] = {}
    decisions = []
    for signal in ordered:
        key = (signal.symbol, signal.family)
        previous = last_accepted.get(key)
        if previous is not None and signal.entry_time_ms - previous < cooldown_ms:
            decisions.append({
                "signal": signal,
                "status": "COOLDOWN_REJECTED",
                "reason": "WITHIN_24H_OF_PREVIOUS_ACCEPTED_ENTRY",
            })
        else:
            last_accepted[key] = signal.entry_time_ms
            decisions.append({
                "signal": signal,
                "status": "ACCEPTED",
                "reason": None,
            })
    return decisions
