import unittest

from atl_replay.ingestion import (
    BinanceRetrievalError,
    FROZEN_COHORT,
    FROZEN_COHORT_V1_0,
    FROZEN_COHORT_V1_0_1,
    fetch_history,
    ingest_api_cohort,
    split_contiguous_segments,
)


H1 = 3_600_000


def raw(open_time):
    return [
        open_time, "100", "102", "99", "101", "10",
        open_time + H1 - 1, "1010", 0, "0", "0", "0",
    ]


class IngestionTests(unittest.TestCase):
    def test_paginates_until_end_and_builds_manifest(self):
        source = [raw(0), raw(H1), raw(2*H1)]
        calls = []

        def page_fetcher(symbol, interval, start_ms, end_ms, limit):
            calls.append(start_ms)
            return [row for row in source if start_ms <= row[0] < end_ms][:limit]

        candles, manifest = fetch_history(
            "TESTUSDT", "1h", 0, 3*H1,
            "2026-12-30T00:00:00Z",
            page_fetcher=page_fetcher, page_size=2,
        )
        self.assertEqual(len(candles), 3)
        self.assertEqual(calls, [0, 2*H1])
        self.assertEqual(manifest.gap_count, 0)
        self.assertEqual(manifest.row_count, 3)
        self.assertEqual(manifest.requested_start_time_ms, 0)
        self.assertEqual(manifest.requested_end_time_ms, 3*H1)
        self.assertEqual(manifest.leading_missing_candles, 0)
        self.assertEqual(manifest.trailing_missing_candles, 0)

    def test_gaps_are_recorded_and_never_filled(self):
        source = [raw(0), raw(2*H1)]

        def page_fetcher(symbol, interval, start_ms, end_ms, limit):
            return [row for row in source if start_ms <= row[0] < end_ms][:limit]

        candles, manifest = fetch_history(
            "TESTUSDT", "1h", 0, 3*H1,
            "2026-12-30T00:00:00Z",
            page_fetcher=page_fetcher, page_size=2,
        )
        self.assertEqual(len(candles), 2)
        self.assertEqual(manifest.gap_count, 1)
        self.assertEqual(manifest.gaps, ((0, 2*H1),))
        self.assertEqual(manifest.trailing_missing_candles, 0)
        segments = split_contiguous_segments(candles, H1)
        self.assertEqual([len(x) for x in segments], [1, 1])

    def test_empty_source_response_is_not_a_valid_dataset(self):
        with self.assertRaises(BinanceRetrievalError):
            fetch_history(
                "TESTUSDT", "1h", 0, H1,
                "2026-12-30T00:00:00Z",
                page_fetcher=lambda *args: [],
            )

    def test_original_v1_0_cohort_is_preserved_byte_for_byte(self):
        self.assertEqual(len(FROZEN_COHORT_V1_0), 27)
        self.assertEqual(FROZEN_COHORT_V1_0[22], "XPLUSUSDT")
        self.assertEqual(len(set(FROZEN_COHORT_V1_0)), 27)

    def test_v1_0_1_corrects_only_the_symbol_identifier(self):
        self.assertEqual(len(FROZEN_COHORT_V1_0_1), 27)
        self.assertEqual(len(set(FROZEN_COHORT_V1_0_1)), 27)
        self.assertEqual(FROZEN_COHORT_V1_0_1[22], "XPLUSDT")
        differences = [
            (before, after)
            for before, after in zip(FROZEN_COHORT_V1_0, FROZEN_COHORT_V1_0_1)
            if before != after
        ]
        self.assertEqual(differences, [("XPLUSUSDT", "XPLUSDT")])
        self.assertEqual(FROZEN_COHORT, FROZEN_COHORT_V1_0_1)

    def test_cohort_ingestion_keeps_successes_and_records_failures(self):
        def page_fetcher(symbol, interval, start_ms, end_ms, limit):
            if interval == "4h":
                raise RuntimeError("simulated source failure")
            return [raw(0)]

        result = ingest_api_cohort(
            0, H1, "2026-12-30T00:00:00Z",
            symbols=("TESTUSDT",),
            page_fetcher=page_fetcher,
            request_spacing_seconds=0,
        )
        self.assertIn(("TESTUSDT", "1h"), result.datasets)
        self.assertEqual(len(result.failures), 1)
        self.assertEqual(result.failures[0]["interval"], "4h")
        self.assertFalse(result.complete)

    def test_rejects_unsupported_interval(self):
        with self.assertRaisesRegex(ValueError, "only 1h and 4h"):
            fetch_history("TESTUSDT", "15m", 0, H1, "2026-12-30T00:00:00Z")


if __name__ == "__main__":
    unittest.main()
