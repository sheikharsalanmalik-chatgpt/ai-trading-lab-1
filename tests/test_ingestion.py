import unittest

from atl_replay.ingestion import BinanceRetrievalError, fetch_history, split_contiguous_segments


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

    def test_rejects_unsupported_interval(self):
        with self.assertRaisesRegex(ValueError, "only 1h and 4h"):
            fetch_history("TESTUSDT", "15m", 0, H1, "2026-12-30T00:00:00Z")


if __name__ == "__main__":
    unittest.main()
