import unittest
from atl_replay.engine import Candle
from atl_replay.signals import _make_signal, generate_signals


def flat_series(n, interval_ms, price=100.0, volume=1000.0):
    rows=[]
    for i in range(n):
        op=i*interval_ms
        rows.append(Candle(op, price, price*1.002, price*.998, price, volume, volume*price, op+interval_ms-1))
    return rows


class SignalEngineTests(unittest.TestCase):
    def test_common_signal_timestamp_uses_completed_close_boundary(self):
        h1 = flat_series(5, 3_600_000)
        h4 = flat_series(1, 14_400_000)
        signal = _make_signal("Test", "TESTUSDT", h1, h4, 3, 0)
        self.assertEqual(signal.signal_time_ms, h1[3].close_time + 1)
        self.assertEqual(signal.signal_time_ms, h4[0].close_time + 1)
        self.assertEqual(signal.entry_time_ms, h1[4].open_time)


    def test_breakout_retest_candidates_preserve_noncommon_closes_and_exact_4h_match(self):
        from atl_replay.signals import _breakout_retest_candidates

        # Breakout at common index 3; next three 1h candles are 4, 5, 6.
        # The next common 4h close at index 7 is outside the allowed window.
        self.assertEqual(
            _breakout_retest_candidates(3, {3: 0, 7: 1, 11: 2}, 20),
            [(4, None), (5, None), (6, None)],
        )
        # If an exact common close exists inside the window, retain its matching
        # 4h index; never substitute the latest already-completed 4h candle.
        self.assertEqual(
            _breakout_retest_candidates(3, {3: 0, 5: 1, 7: 2}, 20),
            [(4, None), (5, 1), (6, None)],
        )

    def test_flat_market_emits_no_signals(self):
        h1=flat_series(500, 3_600_000)
        h4=flat_series(160, 14_400_000)
        btc=flat_series(160, 14_400_000)
        eth=flat_series(160, 14_400_000)
        self.assertEqual(generate_signals("TESTUSDT",h1,h4,btc,eth),[])

    def test_rejects_gapped_one_hour_history(self):
        h1=flat_series(100, 3_600_000)
        h1[50:]=[Candle(c.open_time+3_600_000,c.open,c.high,c.low,c.close,c.volume,c.quote_volume,c.close_time+3_600_000) for c in h1[50:]]
        h4=flat_series(100, 14_400_000)
        with self.assertRaisesRegex(ValueError,"1h input contains gaps"):
            generate_signals("TESTUSDT",h1,h4,h4,h4)

    def test_insufficient_history_fails_closed(self):
        h1=flat_series(40, 3_600_000)
        h4=flat_series(40, 14_400_000)
        self.assertEqual(generate_signals("TESTUSDT",h1,h4,h4,h4),[])


if __name__ == "__main__":
    unittest.main()
