import unittest
from types import SimpleNamespace

from atl_replay.engine import Candle
from atl_replay.execution import apply_entry_cooldown, simulate_family_trade


H1 = 3_600_000
H4 = 14_400_000


def make_history(n1=250, n4=65):
    one_h = [
        Candle(i*H1, 100, 101, 99, 100, 100, 10_000, (i+1)*H1-1)
        for i in range(n1)
    ]
    four_h = [
        Candle(i*H4, 100, 101, 99, 100, 400, 40_000, (i+1)*H4-1)
        for i in range(n4)
    ]
    return one_h, four_h


def signal():
    return SimpleNamespace(
        signal_index_1h=199,
        entry_index_1h=200,
        signal_index_4h=49,
        signal_time_ms=200*H1,
        breakout_level=100.0,
    )


class ExecutionTests(unittest.TestCase):
    def run_trade(self, one_h, four_h, family="Momentum + Volume Expansion", horizon=24):
        return simulate_family_trade(
            one_h, four_h, signal(), family=family, horizon_bars=horizon,
            slippage_bps=10, fee_bps_per_side=10,
        )

    def test_breakout_retest_after_noncommon_1h_close_is_rejected(self):
        one_h, four_h = make_history()
        retest_signal = SimpleNamespace(
            signal_index_1h=200,
            entry_index_1h=201,
            signal_index_4h=49,
            signal_time_ms=one_h[200].close_time + 1,
            breakout_level=99.0,
        )
        result = simulate_family_trade(
            one_h, four_h, retest_signal,
            family="Breakout Confirmation", horizon_bars=24,
            slippage_bps=10, fee_bps_per_side=10,
        )
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(result["reason"], "INVALID_BREAKOUT_RETEST_TIMESTAMP")

    def test_breakout_retest_at_exact_common_close_is_accepted(self):
        one_h, four_h = make_history()
        retest_signal = SimpleNamespace(
            signal_index_1h=199,
            entry_index_1h=200,
            signal_index_4h=49,
            signal_time_ms=one_h[199].close_time + 1,
            breakout_level=99.0,
        )
        result = simulate_family_trade(
            one_h, four_h, retest_signal,
            family="Breakout Confirmation", horizon_bars=24,
            slippage_bps=10, fee_bps_per_side=10,
        )
        self.assertEqual(result["status"], "CLOSED")

    def test_entry_gap_over_one_atr_is_rejected(self):
        one_h, four_h = make_history()
        c = one_h[200]
        one_h[200] = Candle(c.open_time, 103, 104, 102, 103, c.volume, c.quote_volume, c.close_time)
        result = self.run_trade(one_h, four_h)
        self.assertEqual(result["reason"], "ENTRY_GAP_EXCEEDS_1_ATR")

    def test_gap_exactly_one_atr_is_accepted(self):
        one_h, four_h = make_history()
        c = one_h[200]
        one_h[200] = Candle(c.open_time, 102, 103, 101, 102, c.volume, c.quote_volume, c.close_time)
        result = self.run_trade(one_h, four_h)
        self.assertEqual(result["status"], "CLOSED")

    def test_stop_wins_when_stop_and_target_touch_same_candle(self):
        one_h, four_h = make_history()
        c = one_h[200]
        one_h[200] = Candle(c.open_time, 100, 120, 80, 100, c.volume, c.quote_volume, c.close_time)
        result = self.run_trade(one_h, four_h)
        self.assertEqual(result["exit_reason"], "STOP")

    def test_trend_reversal_failure_exit_uses_completed_close(self):
        one_h, four_h = make_history()
        c = one_h[200]
        one_h[200] = Candle(c.open_time, 100, 100, 99.4, 99.5, c.volume, c.quote_volume, c.close_time)
        result = self.run_trade(one_h, four_h, family="Trend Reversal")
        self.assertEqual(result["exit_reason"], "FAILURE_BELOW_1H_EMA20")

    def test_time_exit_occurs_at_deadline_bar(self):
        one_h, four_h = make_history()
        result = self.run_trade(one_h, four_h)
        self.assertEqual(result["exit_reason"], "TIME_EXIT")
        self.assertEqual(result["exit_index"], 224)

    def test_missing_horizon_data_remains_pending(self):
        one_h, four_h = make_history(n1=210)
        result = self.run_trade(one_h, four_h, horizon=336)
        self.assertEqual(result["status"], "MATURITY_PENDING")


    def test_cooldown_rejects_repeated_same_family_within_24h(self):
        a = SimpleNamespace(symbol="AAAUSDT", family="Momentum", entry_time_ms=0, signal_time_ms=0)
        b = SimpleNamespace(symbol="AAAUSDT", family="Momentum", entry_time_ms=86_399_999, signal_time_ms=1)
        c = SimpleNamespace(symbol="AAAUSDT", family="Momentum", entry_time_ms=86_400_000, signal_time_ms=2)
        decisions = apply_entry_cooldown([a, b, c])
        self.assertEqual([x["status"] for x in decisions], ["ACCEPTED", "COOLDOWN_REJECTED", "ACCEPTED"])

    def test_cooldown_is_independent_by_family_and_symbol(self):
        signals = [
            SimpleNamespace(symbol="AAAUSDT", family="Momentum", entry_time_ms=0, signal_time_ms=0),
            SimpleNamespace(symbol="AAAUSDT", family="Trend", entry_time_ms=1, signal_time_ms=1),
            SimpleNamespace(symbol="BBBUSDT", family="Momentum", entry_time_ms=2, signal_time_ms=2),
        ]
        self.assertTrue(all(x["status"] == "ACCEPTED" for x in apply_entry_cooldown(signals)))


if __name__ == "__main__":
    unittest.main()
