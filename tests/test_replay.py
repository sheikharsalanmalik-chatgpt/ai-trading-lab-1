import unittest
from types import SimpleNamespace

from atl_replay.engine import Candle
from atl_replay.ledger import canonical_event_json
from atl_replay.manifest import build_manifest
from atl_replay.replay import build_symbol_event_ledger, run_cohort_replay
from atl_replay.quality import QualityGateResult


H1 = 3_600_000
H4 = 14_400_000


def history():
    one_h = [
        Candle(i*H1, 100, 101, 99, 100, 100, 10_000, (i+1)*H1-1)
        for i in range(250)
    ]
    four_h = [
        Candle(i*H4, 100, 101, 99, 100, 400, 40_000, (i+1)*H4-1)
        for i in range(65)
    ]
    return one_h, four_h


def make_signal(one_h, four_h, i, j, signal_time_ms=None):
    return SimpleNamespace(
        family="Momentum + Volume Expansion",
        symbol="TESTUSDT",
        signal_index_1h=i,
        signal_index_4h=j,
        signal_time_ms=one_h[i].close_time + 1 if signal_time_ms is None else signal_time_ms,
        entry_index_1h=i+1,
        entry_time_ms=one_h[i+1].open_time,
        breakout_level=None,
    )


def manifest(symbol, interval, rows, interval_ms, end_ms, *, complete=True):
    artifact = (("test-" + interval + ".zip", ("a" if interval == "1h" else "b") * 64),)
    manifest_rows = rows if complete else rows[1:]
    return build_manifest(
        symbol=symbol,
        interval=interval,
        source="Binance Vision test archive",
        retrieved_at_utc="2026-12-30T00:00:00Z",
        rows=manifest_rows,
        interval_ms=interval_ms,
        requested_start_time_ms=0,
        requested_end_time_ms=end_ms,
        source_artifact_hashes=artifact,
    )


class ReplayOrchestrationTests(unittest.TestCase):
    def test_builds_closed_and_cooldown_rejected_ledger_events(self):
        one_h, four_h = history()
        signals = [
            make_signal(one_h, four_h, 199, 49),
            make_signal(one_h, four_h, 203, 50),
        ]
        result = build_symbol_event_ledger(
            symbol="TESTUSDT",
            signals=signals,
            one_h=one_h,
            four_h=four_h,
            btc_one_h=one_h,
            btc_four_h=four_h,
            eth_one_h=one_h,
            eth_four_h=four_h,
            coin_btc_ratio_4h=None,
            oos_start_ms=0,
            oos_end_ms=300*H1,
            horizon_hours=24,
            slippage_bps_per_side=10,
            dataset_hash="test-dataset-hash",
        )
        self.assertEqual(result.raw_signal_count, 2)
        self.assertEqual(result.cooldown_rejected_count, 1)
        self.assertEqual([e.status for e in result.events], ["CLOSED", "REJECTED"])
        self.assertIsNotNone(result.events[0].r_multiple)
        self.assertEqual(result.events[0].btc_benchmark_return, 0.0)
        self.assertEqual(result.events[0].eth_benchmark_return, 0.0)
        self.assertEqual(result.events[0].signal_context["signal_index_1h"], 199)
        self.assertEqual(result.events[0].signal_context["signal_index_4h"], 49)
        self.assertEqual(result.events[0].signal_context["relative_volume_1h_4v16"], 1.0)
        self.assertEqual(result.events[1].rejection_reason, "WITHIN_24H_OF_PREVIOUS_ACCEPTED_ENTRY")
        for event in result.events:
            canonical_event_json(event)
        self.assertTrue(result.ledger_sha256)

    def test_quality_gate_blocks_missing_evidence_before_cooldown_and_trade(self):
        one_h, four_h = history()
        signals = [
            make_signal(one_h, four_h, 199, 49),
            make_signal(one_h, four_h, 203, 50),
        ]
        quality = {
            ("TESTUSDT", signals[0].signal_time_ms): QualityGateResult(
                "TESTUSDT", "PASS", (), signals[0].signal_time_ms, ("snapshot:1",)
            ),
            ("TESTUSDT", signals[1].signal_time_ms): QualityGateResult(
                "TESTUSDT", "NOT_EVALUABLE", ("spread_missing",), None, ()
            ),
        }
        result = build_symbol_event_ledger(
            symbol="TESTUSDT",
            signals=signals,
            one_h=one_h,
            four_h=four_h,
            btc_one_h=one_h,
            btc_four_h=four_h,
            eth_one_h=one_h,
            eth_four_h=four_h,
            coin_btc_ratio_4h=None,
            oos_start_ms=0,
            oos_end_ms=300*H1,
            horizon_hours=24,
            slippage_bps_per_side=10,
            dataset_hash="test-dataset-hash",
            quality_results_by_signal=quality,
        )
        self.assertEqual([event.status for event in result.events], ["CLOSED", "REJECTED"])
        self.assertEqual(result.events[1].rejection_reason, "MARKET_QUALITY_NOT_EVALUABLE")
        self.assertEqual(
            result.events[1].signal_context["market_quality_gate"]["reasons"],
            ["spread_missing"],
        )
        self.assertEqual(result.cooldown_rejected_count, 0)

    def test_oos_end_is_exclusive_at_completed_signal_close(self):
        one_h, four_h = history()
        signals = [
            make_signal(one_h, four_h, 199, 49, signal_time_ms=249*H1),
            make_signal(one_h, four_h, 203, 50, signal_time_ms=250*H1),
        ]
        result = build_symbol_event_ledger(
            symbol="TESTUSDT",
            signals=signals,
            one_h=one_h,
            four_h=four_h,
            btc_one_h=one_h,
            btc_four_h=four_h,
            eth_one_h=one_h,
            eth_four_h=four_h,
            coin_btc_ratio_4h=None,
            oos_start_ms=0,
            oos_end_ms=250*H1,
            horizon_hours=24,
            slippage_bps_per_side=10,
            dataset_hash="test-dataset-hash",
        )
        self.assertEqual(result.raw_signal_count, 1)
        self.assertEqual(len(result.events), 1)
        self.assertEqual(result.events[0].signal_time_ms, 249*H1)

    def test_cohort_runner_executes_configured_horizon_and_cost_grid(self):
        one_h, four_h = history()
        datasets = {}
        for symbol in ("BTCUSDT", "ETHUSDT", "TESTUSDT"):
            datasets[(symbol, "1h")] = (
                one_h,
                manifest(symbol, "1h", one_h, H1, 250*H1),
            )
            datasets[(symbol, "4h")] = (
                four_h,
                manifest(symbol, "4h", four_h, H4, 65*H4),
            )
        result = run_cohort_replay(
            datasets,
            symbols=("TESTUSDT",),
            oos_start_ms=0,
            oos_end_ms=250*H1,
            horizons=(24,),
            slippage_scenarios=(10,),
        )
        self.assertTrue(result.complete)
        self.assertEqual(len(result.runs), 1)
        self.assertEqual(result.total_events, 0)

    def test_cohort_runner_blocks_incomplete_requested_range(self):
        one_h, four_h = history()
        datasets = {}
        for symbol in ("BTCUSDT", "ETHUSDT", "TESTUSDT"):
            incomplete = symbol == "TESTUSDT"
            one_rows = one_h[1:] if incomplete else one_h
            datasets[(symbol, "1h")] = (
                one_rows,
                manifest(symbol, "1h", one_h, H1, 250*H1, complete=not incomplete),
            )
            datasets[(symbol, "4h")] = (
                four_h,
                manifest(symbol, "4h", four_h, H4, 65*H4),
            )
        result = run_cohort_replay(
            datasets,
            symbols=("TESTUSDT",),
            oos_start_ms=0,
            oos_end_ms=250*H1,
            horizons=(24,),
            slippage_scenarios=(10,),
        )
        self.assertFalse(result.complete)
        self.assertIn("requested-range coverage is incomplete", result.errors[0]["message"])

    def test_rejects_gapped_benchmark_history(self):
        one_h, four_h = history()
        gapped = one_h[:100] + one_h[101:]
        signal = make_signal(one_h, four_h, 199, 49)
        with self.assertRaisesRegex(ValueError, "BTC 1h history contains gaps"):
            build_symbol_event_ledger(
                symbol="TESTUSDT",
                signals=[signal],
                one_h=one_h,
                four_h=four_h,
                btc_one_h=gapped,
                btc_four_h=four_h,
                eth_one_h=one_h,
                eth_four_h=four_h,
                coin_btc_ratio_4h=None,
                oos_start_ms=0,
                oos_end_ms=300*H1,
                horizon_hours=24,
                slippage_bps_per_side=10,
                dataset_hash="test-dataset-hash",
            )


if __name__ == "__main__":
    unittest.main()
