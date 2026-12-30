import hashlib
import io
import unittest
import zipfile

from atl_replay.vision import _aligned_end_ms, fetch_vision_archive, fetch_vision_history


OPEN_US = 1_735_689_600_000_000
CLOSE_US = 1_735_693_199_999_999
OPEN_MS = OPEN_US // 1000
DAY_MS = 86_400_000


def zip_payload():
    row = ",".join([
        str(OPEN_US), "100", "101", "99", "100", "10",
        str(CLOSE_US), "1000", "10", "0", "0", "0",
    ])
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("BTCUSDT-1h-2025-01-01.csv", row + "\n")
    return stream.getvalue()


class VisionArchiveTests(unittest.TestCase):
    def test_cohort_end_is_aligned_per_interval_to_last_completed_candle(self):
        end_ms = 9 * 3_600_000
        self.assertEqual(_aligned_end_ms(end_ms, 3_600_000), 9 * 3_600_000)
        self.assertEqual(_aligned_end_ms(end_ms, 4 * 3_600_000), 8 * 3_600_000)

    def test_archive_checksum_and_microsecond_timestamp_normalization(self):
        payload = zip_payload()
        checksum = hashlib.sha256(payload).hexdigest().encode()
        mapping = {
            "https://example.test/archive.zip": payload,
            "https://example.test/archive.zip.CHECKSUM": checksum,
        }
        rows, digest = fetch_vision_archive(
            "https://example.test/archive.zip",
            archive_fetcher=lambda url: mapping.get(url),
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].open_time, OPEN_MS)
        self.assertEqual(rows[0].close_time, CLOSE_US // 1000)
        self.assertEqual(digest, checksum.decode())

    def test_daily_archive_history_records_source_hash_and_coverage(self):
        payload = zip_payload()
        checksum = hashlib.sha256(payload).hexdigest().encode()
        base = "https://data.binance.vision/data/spot/daily/klines/BTCUSDT/1h/BTCUSDT-1h-2025-01-01.zip"
        mapping = {base: payload, base + ".CHECKSUM": checksum}
        candles, manifest, missing = fetch_vision_history(
            "BTCUSDT", "1h", OPEN_MS, OPEN_MS + DAY_MS,
            "2026-12-30T00:00:00Z",
            archive_fetcher=lambda url: mapping.get(url),
        )
        self.assertEqual(len(candles), 1)
        self.assertEqual(manifest.source, "Binance Vision Spot monthly/daily kline archives")
        self.assertEqual(manifest.source_artifact_hashes[0][1], checksum.decode())
        self.assertEqual(manifest.leading_missing_candles, 0)
        self.assertEqual(manifest.trailing_missing_candles, 23)
        self.assertEqual(missing, ())

    def test_archive_checksum_mismatch_fails_closed(self):
        payload = zip_payload()
        mapping = {
            "https://example.test/archive.zip": payload,
            "https://example.test/archive.zip.CHECKSUM": b"0" * 64,
        }
        with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
            fetch_vision_archive(
                "https://example.test/archive.zip",
                archive_fetcher=lambda url: mapping.get(url),
            )

    def test_retrieval_timestamp_must_include_timezone(self):
        with self.assertRaisesRegex(ValueError, "explicit UTC offset"):
            fetch_vision_history(
                "BTCUSDT", "1h", OPEN_MS, OPEN_MS + DAY_MS,
                "2026-12-30T00:00:00",
                archive_fetcher=lambda url: self.fail("archive fetch must not start"),
            )

    def test_retrieval_timestamp_must_be_valid_iso8601(self):
        with self.assertRaisesRegex(ValueError, "ISO-8601"):
            fetch_vision_history(
                "BTCUSDT", "1h", OPEN_MS, OPEN_MS + DAY_MS,
                "not-a-timestamp",
                archive_fetcher=lambda url: self.fail("archive fetch must not start"),
            )

    def test_completed_monthly_archive_is_preferred_for_partial_month_cutoff(self):
        payload = zip_payload()
        checksum = hashlib.sha256(payload).hexdigest().encode()
        monthly = "https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2025-01.zip"
        daily = "https://data.binance.vision/data/spot/daily/klines/BTCUSDT/1h/BTCUSDT-1h-2025-01-01.zip"
        mapping = {monthly: payload, monthly + ".CHECKSUM": checksum}
        requested = []

        def fetch(url):
            requested.append(url)
            return mapping.get(url)

        candles, manifest, missing = fetch_vision_history(
            "BTCUSDT", "1h", OPEN_MS, OPEN_MS + DAY_MS,
            "2026-12-30T00:00:00Z",
            archive_fetcher=fetch,
        )
        self.assertEqual(len(candles), 1)
        self.assertTrue(any("/monthly/" in url for url in requested))
        self.assertFalse(any(url.startswith(daily) for url in requested))
        self.assertEqual(manifest.source_artifact_hashes[0][0], "BTCUSDT-1h-2025-01.zip")
        self.assertEqual(missing, ())


if __name__ == "__main__":
    unittest.main()
