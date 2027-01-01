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

    def test_monthly_archive_with_unpublished_checksum_falls_back_to_verified_daily(self):
        payload = zip_payload()
        checksum = hashlib.sha256(payload).hexdigest().encode()
        monthly = "https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2025-01.zip"
        daily = "https://data.binance.vision/data/spot/daily/klines/BTCUSDT/1h/BTCUSDT-1h-2025-01-01.zip"
        mapping = {
            monthly: payload,
            # Monthly checksum is unpublished, so the monthly archive is not trusted.
            daily: payload,
            daily + ".CHECKSUM": checksum,
        }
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
        self.assertIn(monthly + ".CHECKSUM", requested)
        self.assertIn(daily, requested)
        self.assertEqual(manifest.source_artifact_hashes[0][0], "BTCUSDT-1h-2025-01-01.zip")
        self.assertEqual(manifest.source_artifact_hashes[0][1], checksum.decode())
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


    def test_identical_duplicate_rows_are_deduplicated_and_recorded_in_manifest(self):
        row = ",".join([
            str(OPEN_US), "100", "101", "99", "100", "10",
            str(CLOSE_US), "1000", "10", "0", "0", "0",
        ])
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("BTCUSDT-1h-2025-01.csv", row + "\\n" + row + "\\n")
        payload = stream.getvalue()
        checksum = hashlib.sha256(payload).hexdigest().encode()
        monthly = "https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2025-01.zip"
        mapping = {monthly: payload, monthly + ".CHECKSUM": checksum}

        candles, manifest, missing = fetch_vision_history(
            "BTCUSDT", "1h", OPEN_MS, OPEN_MS + DAY_MS,
            "2026-12-30T00:00:00Z",
            archive_fetcher=lambda url: mapping.get(url),
        )
        self.assertEqual(len(candles), 1)
        self.assertEqual(manifest.row_count, 1)
        self.assertEqual(manifest.duplicate_rows_removed, 1)
        self.assertEqual(len(manifest.duplicate_open_time_details), 1)
        detail = manifest.duplicate_open_time_details[0]
        self.assertEqual(detail["open_time_ms"], OPEN_MS)
        self.assertTrue(detail["identical_values"])
        self.assertEqual(detail["sources"], ["BTCUSDT-1h-2025-01.zip"] * 2)
        self.assertEqual(missing, ())

    def test_conflicting_duplicate_rows_fail_closed(self):
        first = ",".join([
            str(OPEN_US), "100", "101", "99", "100", "10",
            str(CLOSE_US), "1000", "10", "0", "0", "0",
        ])
        conflict = ",".join([
            str(OPEN_US), "100", "102", "99", "101", "11",
            str(CLOSE_US), "1100", "11", "0", "0", "0",
        ])
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("BTCUSDT-1h-2025-01.csv", first + "\\n" + conflict + "\\n")
        payload = stream.getvalue()
        checksum = hashlib.sha256(payload).hexdigest().encode()
        monthly = "https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2025-01.zip"
        mapping = {monthly: payload, monthly + ".CHECKSUM": checksum}

        from atl_replay.vision import BinanceRetrievalError
        with self.assertRaisesRegex(BinanceRetrievalError, "conflicting duplicate candle open_time"):
            fetch_vision_history(
                "BTCUSDT", "1h", OPEN_MS, OPEN_MS + DAY_MS,
                "2026-12-30T00:00:00Z",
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



    def test_history_sidecar_preflight_uses_monthly_when_valid(self):
        from datetime import datetime, timezone
        from atl_replay.vision import check_history_archive_sidecars

        start = int(datetime(2026, 12, 30, tzinfo=timezone.utc).timestamp() * 1000)
        end = int(datetime(2027, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
        monthly = "https://data.binance.vision/data/spot/monthly/klines/TESTUSDT/1h/TESTUSDT-1h-2026-12.zip"
        requested = []
        report = check_history_archive_sidecars(
            start, end, "2027-01-02T00:00:00Z",
            symbols=("TESTUSDT",), intervals=("1h",),
            archive_fetcher=lambda url: requested.append(url) or (b"a" * 64 if url == monthly + ".CHECKSUM" else None),
            request_spacing_seconds=0,
        )
        self.assertEqual(report["status"], "READY_FOR_ARCHIVE_INGESTION_PREFLIGHT_ONLY")
        self.assertEqual(report["monthly_sidecars_checked"], 1)
        self.assertEqual(report["daily_sidecars_checked"], 0)
        self.assertEqual(requested, [monthly + ".CHECKSUM"])
        self.assertFalse(report["candle_archives_downloaded"])

    def test_history_sidecar_preflight_falls_back_to_daily_when_monthly_missing(self):
        from datetime import datetime, timezone
        from atl_replay.vision import check_history_archive_sidecars

        start = int(datetime(2026, 12, 30, tzinfo=timezone.utc).timestamp() * 1000)
        end = int(datetime(2027, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
        requested = []
        def fetch(url):
            requested.append(url)
            return None if "/monthly/" in url else b"b" * 64

        report = check_history_archive_sidecars(
            start, end, "2027-01-02T00:00:00Z",
            symbols=("TESTUSDT",), intervals=("1h",),
            archive_fetcher=fetch,
            request_spacing_seconds=0,
        )
        self.assertEqual(report["monthly_sidecars_checked"], 1)
        self.assertEqual(report["daily_sidecars_checked"], 2)
        self.assertEqual(report["sidecars_expected"], 2)
        self.assertEqual(report["sidecars_available_and_valid"], 2)
        self.assertEqual(report["sidecars_missing_or_invalid"], 0)
        self.assertEqual(report["status"], "READY_FOR_ARCHIVE_INGESTION_PREFLIGHT_ONLY")
        self.assertEqual(report["monthly_fallbacks"][0]["reason"], "monthly_checksum_not_published_fallback_to_daily")
        self.assertTrue(all("/daily/" in url for url in requested[1:]))

    def test_history_sidecar_preflight_rejects_invalid_digest(self):
        from datetime import datetime, timezone
        from atl_replay.vision import check_history_archive_sidecars

        start = int(datetime(2026, 12, 30, tzinfo=timezone.utc).timestamp() * 1000)
        end = int(datetime(2027, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
        report = check_history_archive_sidecars(
            start, end, "2027-01-02T00:00:00Z",
            symbols=("TESTUSDT",), intervals=("1h",),
            archive_fetcher=lambda url: b"not-a-sha256",
            request_spacing_seconds=0,
        )
        self.assertEqual(report["sidecars_missing_or_invalid"], 1)
        self.assertEqual(report["missing_or_invalid"][0]["reason"], "invalid_checksum_sidecar")


if __name__ == "__main__":
    unittest.main()
