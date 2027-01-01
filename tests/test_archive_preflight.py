from datetime import date
import json
import sys

import pytest

from atl_replay.ingestion import FROZEN_COHORT
from atl_replay.vision import check_daily_archive_sidecars


def test_checksum_only_preflight_checks_all_54_sidecars_with_rate_spacing():
    calls = []
    delays = []

    def fetch(url):
        calls.append(url)
        return b"a" * 64

    missing = check_daily_archive_sidecars(
        date(2026, 12, 31),
        archive_fetcher=fetch,
        request_spacing_seconds=0.2,
        sleep=delays.append,
    )
    assert missing == []
    assert len(calls) == len(FROZEN_COHORT) * 2 == 54
    assert len(delays) == 53
    assert set(delays) == {0.2}
    assert all("2026-12-31.zip.CHECKSUM" in url for url in calls)
    assert all(url.endswith(".CHECKSUM") for url in calls)


def test_checksum_only_preflight_reports_missing_and_invalid_sidecars():
    calls = []

    def fetch(url):
        calls.append(url)
        if len(calls) == 1:
            return None
        if len(calls) == 2:
            return b"not-a-sha256"
        return b"b" * 64

    missing = check_daily_archive_sidecars(
        date(2026, 12, 31),
        symbols=("BTCUSDT",),
        intervals=("1h", "4h"),
        archive_fetcher=fetch,
        request_spacing_seconds=0,
    )
    assert len(missing) == 2
    assert [item["reason"] for item in missing] == [
        "checksum_not_published", "invalid_checksum_sidecar"
    ]


def test_checksum_only_preflight_rejects_invalid_inputs():
    with pytest.raises(ValueError, match="calendar date"):
        check_daily_archive_sidecars("2026-12-31")
    with pytest.raises(ValueError, match="supported"):
        check_daily_archive_sidecars(date(2026, 12, 31), intervals=("1m",))
    with pytest.raises(ValueError, match="nonnegative"):
        check_daily_archive_sidecars(date(2026, 12, 31), request_spacing_seconds=-1)


def test_preflight_cli_writes_metadata_only_report(tmp_path, monkeypatch):
    import scripts.preflight_stage5_archives as cli

    monkeypatch.setattr(cli, "check_daily_archive_sidecars", lambda *args, **kwargs: [])
    output = tmp_path / "preflight.json"
    monkeypatch.setattr(
        sys, "argv",
        ["preflight_stage5_archives.py", "--output", str(output)],
    )
    assert cli.main() == 0
    report = json.loads(output.read_text())
    assert report["status"] == "READY_FOR_INGESTION_PREFLIGHT_ONLY"
    assert report["sidecars_expected"] == 54
    assert report["sidecars_available_and_valid"] == 54
    assert report["candle_archives_downloaded"] is False
    assert report["market_data_ingested"] is False
    assert report["replay_executed"] is False
