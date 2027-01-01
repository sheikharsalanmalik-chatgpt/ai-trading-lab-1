import unittest

from atl_replay.engine import Candle
from scripts.diagnose_stage5_duplicate_archives import find_duplicate_candles


class DuplicateArchiveDiagnosticTests(unittest.TestCase):
    def test_identical_duplicate_open_time_reports_both_archive_sources(self):
        first = Candle(0, 10, 12, 9, 11, 100, 1100, 3_599_999)
        duplicate = Candle(0, 10, 12, 9, 11, 100, 1100, 3_599_999)
        report = find_duplicate_candles([
            ("AVAXUSDT-4h-2026-01.zip", first),
            ("AVAXUSDT-4h-2026-02.zip", duplicate),
        ])
        self.assertEqual(len(report), 1)
        self.assertEqual(report[0]["sources"], [
            "AVAXUSDT-4h-2026-01.zip",
            "AVAXUSDT-4h-2026-02.zip",
        ])
        self.assertTrue(report[0]["identical_values"])

    def test_conflicting_duplicate_open_time_is_explicit(self):
        first = Candle(0, 10, 12, 9, 11, 100, 1100, 3_599_999)
        conflict = Candle(0, 10, 13, 9, 12, 120, 1300, 3_599_999)
        report = find_duplicate_candles([
            ("archive-a.zip", first),
            ("archive-b.zip", conflict),
        ])
        self.assertEqual(len(report), 1)
        self.assertFalse(report[0]["identical_values"])
        self.assertNotEqual(report[0]["values"][0], report[0]["values"][1])

    def test_unique_candles_produce_no_duplicate_report(self):
        rows = [
            ("archive-a.zip", Candle(0, 10, 12, 9, 11, 100, 1100, 3_599_999)),
            ("archive-a.zip", Candle(3_600_000, 11, 13, 10, 12, 100, 1200, 7_199_999)),
        ]
        self.assertEqual(find_duplicate_candles(rows), [])


if __name__ == "__main__":
    unittest.main()
