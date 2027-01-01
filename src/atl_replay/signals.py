"""Frozen Spot-long family signal rules v1.0 for replay contract v0.2.

Only completed synchronized 1h/4h candles are considered. This module emits
signals; it does not allocate positions or invent missing market-quality data.
"""
from __future__ import annotations
from dataclasses import dataclass
from typing import Sequence

from .engine import Candle, atr, ema, regime_4h, rsi, relative_volume, rolling_high, validate_candles


@dataclass(frozen=True)
class Signal:
    family: str
    symbol: str
    signal_time_ms: int
    signal_index_1h: int
    signal_index_4h: int
    entry_index_1h: int
    entry_time_ms: int
    breakout_level: float | None = None


def _synchronized(h1: Sequence[Candle], h4: Sequence[Candle]):
    by_close = {c.close_time: i for i, c in enumerate(h4)}
    return [(i, by_close[c.close_time]) for i, c in enumerate(h1) if c.close_time in by_close]


def _breakout_retest_candidates(break_i: int, common_by_1h: dict[int, int], one_h_length: int):
    """Return the next three completed 1h bars and their exact common 4h index, if any."""
    end = min(break_i + 4, one_h_length - 1)
    return [
        (i, common_by_1h.get(i))
        for i in range(break_i + 1, end)
    ]


def _rv_ok(rows, i, threshold):
    value = relative_volume(rows, i, recent=4, prior=16)
    return value is not None and value >= threshold


def _ratio_series(asset, benchmark):
    b = {c.close_time: c.close for c in benchmark}
    return [c.close / b[c.close_time] if c.close_time in b and b[c.close_time] > 0 else None for c in asset]


def _ratio_above_sma(values, i, n=50):
    if i < n - 1:
        return False
    window = values[i - n + 1:i + 1]
    return all(v is not None for v in window) and values[i] > sum(window) / n


def _relative_return(values, i, n=20):
    if i < n or values[i] is None or values[i-n] in (None, 0):
        return None
    return values[i] / values[i-n] - 1.0


def _bear_structure(candles, i):
    # Confirmed lower-low/lower-high sequence using the latest three completed 4h bars.
    if i < 2:
        return False
    a, b, c = candles[i-2:i+1]
    return c.low < b.low < a.low and c.high < b.high < a.high


def _below_ema50_recent(candles, ema50, i, lookback=10):
    start = max(0, i-lookback)
    return any(ema50[k] is not None and candles[k].close < ema50[k] for k in range(start, i))


def _pullback_touch(candle, fast, slow):
    lo, hi = sorted((fast, slow))
    return candle.low <= hi and candle.high >= lo


def generate_signals(
    symbol: str,
    one_h: Sequence[Candle],
    four_h: Sequence[Candle],
    btc_four_h: Sequence[Candle],
    eth_four_h: Sequence[Candle],
) -> list[Signal]:
    """Return family signals using only exact v1.0 entry conditions.

    BTC/ETH ratio and Spot-quality gates are mandatory inputs. Spread/depth,
    token identity and supply/unlock checks are not inferable from candles and
    therefore remain external qualification gates, not silently assumed true.
    """
    if not symbol:
        raise ValueError("symbol is required")
    one_h, gaps_1h = validate_candles(one_h, 3_600_000)
    four_h, gaps_4h = validate_candles(four_h, 14_400_000)
    btc_four_h, gaps_btc = validate_candles(btc_four_h, 14_400_000)
    eth_four_h, gaps_eth = validate_candles(eth_four_h, 14_400_000)
    for interval, gaps in (("1h", gaps_1h), ("4h", gaps_4h), ("BTC 4h", gaps_btc), ("ETH 4h", gaps_eth)):
        if gaps:
            raise ValueError(f"{interval} input contains gaps; split into contiguous segments before signal generation")
    if len(one_h) < 60 or len(four_h) < 60:
        return []

    e20_1 = ema([c.close for c in one_h], 20)
    e50_1 = ema([c.close for c in one_h], 50)
    e20_4 = ema([c.close for c in four_h], 20)
    e50_4 = ema([c.close for c in four_h], 50)
    rsi_1 = rsi([c.close for c in one_h], 14)
    btc_ratio = _ratio_series(four_h, btc_four_h)
    eth_ratio = _ratio_series(four_h, eth_four_h)
    btc_ema50 = ema([c.close for c in btc_four_h], 50)
    btc_atr14 = atr(btc_four_h, 14)
    btc_by_close = {c.close_time: k for k, c in enumerate(btc_four_h)}
    common = _synchronized(one_h, four_h)
    out: list[Signal] = []

    setups = []
    for i, j in common:
        if i + 1 >= len(one_h) or j < 50 or e20_1[i] is None or e50_1[i] is None:
            continue
        if e20_4[j] is None or e50_4[j] is None:
            continue
        if not (_rv_ok(one_h, i, 1.5) and _rv_ok(four_h, j, 1.3)):
            continue

        c1, c4 = one_h[i], four_h[j]
        prior_1h_high = rolling_high([x.high for x in one_h], i, 20)
        prior_4h_high = rolling_high([x.high for x in four_h], j, 20)
        if prior_1h_high is None or prior_4h_high is None:
            continue

        if (
            c4.close > e20_4[j] > e50_4[j]
            and c1.close > e20_1[i] and c1.close > e50_1[i]
            and c1.close > prior_1h_high
            and c4.close_time in btc_by_close
            and regime_4h(
                btc_four_h,
                btc_by_close[c4.close_time],
                btc_ema50,
                btc_atr14,
            )[0] not in (None, "Bear")
        ):
            out.append(_make_signal("Momentum + Volume Expansion", symbol, one_h, four_h, i, j))

        crossed_50 = (
            i > 0 and rsi_1[i-1] is not None and rsi_1[i] is not None
            and rsi_1[i-1] <= 50 < rsi_1[i]
        )
        if (
            _below_ema50_recent(four_h, e50_4, j, 10)
            and c1.close > e20_1[i] and c1.close > e50_1[i]
            and c4.close > e20_4[j] and crossed_50
        ):
            out.append(_make_signal("Trend Reversal", symbol, one_h, four_h, i, j))

        touched = False
        for k in range(max(0, i-6), i):
            if e20_1[k] is None or e50_1[k] is None or not _pullback_touch(one_h[k], e20_1[k], e50_1[k]):
                continue
            prior_sync = [(hi, hj) for hi, hj in common if hi <= k]
            if not prior_sync:
                continue
            _, pk = prior_sync[-1]
            # The frozen v1.0 rule requires no completed 4h close below EMA20
            # throughout the pullback-to-reclaim interval, not just at one bar.
            interval = range(pk, j + 1)
            if all(
                e20_4[m] is not None and four_h[m].close >= e20_4[m]
                for m in interval
            ):
                touched = True
                break
        prev_three_high = rolling_high([x.high for x in one_h], i, 3)
        if (
            c4.close > e20_4[j] > e50_4[j]
            and touched and c1.close > e20_1[i]
            and prev_three_high is not None and c1.close > prev_three_high
        ):
            out.append(_make_signal("Pullback Continuation", symbol, one_h, four_h, i, j))

        btc_ret = _relative_return(btc_ratio, j, 20)
        eth_ret = _relative_return(eth_ratio, j, 20)
        if (
            c4.close > e20_4[j] and c4.close > e50_4[j]
            and btc_ret is not None and btc_ret > 0
            and eth_ret is not None and eth_ret > 0
            and _ratio_above_sma(btc_ratio, j, 50)
            and _ratio_above_sma(eth_ratio, j, 50)
        ):
            out.append(_make_signal("Market-Relative Strength", symbol, one_h, four_h, i, j))

        if c1.close > prior_1h_high and c4.close > prior_4h_high:
            setups.append((i, j, prior_1h_high))

    common_by_1h = dict(common)
    for break_i, break_j, level in setups:
        for retest_i, retest_j in _breakout_retest_candidates(break_i, common_by_1h, len(one_h)):
            candle = one_h[retest_i]
            if candle.close <= level:
                break
            if candle.low <= level and candle.close > level:
                entry_i = retest_i + 1
                if entry_i < len(one_h) and retest_j is not None:
                    # Both the retest 1h candle and its corresponding 4h candle
                    # must be completed at this exact synchronized UTC close.
                    out.append(Signal(
                        "Breakout Confirmation", symbol, candle.close_time + 1,
                        retest_i, retest_j, entry_i, one_h[entry_i].open_time, level
                    ))
                # A successful retest is consumed even if it did not occur at
                # a synchronized close; do not silently move the signal later.
                break

    unique = {}
    for s in out:
        unique[(s.family, s.symbol, s.signal_time_ms)] = s
    return sorted(unique.values(), key=lambda s: (s.signal_time_ms, s.family))


def _make_signal(family, symbol, one_h, four_h, i, j):
    entry_i = i + 1
    # Signal is timestamped at the synchronized completed-candle close boundary,
    # not at the 4h candle's opening timestamp.
    signal_close_ms = one_h[i].close_time + 1
    return Signal(family, symbol, signal_close_ms, i, j, entry_i, one_h[entry_i].open_time)
