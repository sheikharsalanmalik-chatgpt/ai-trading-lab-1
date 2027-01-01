from atl_replay.ledger import ReplayEvent
from scripts.run_stage5_oos import summarize


def event(symbol, net_return, signal_time_ms=1_798_000_000_000):
    return ReplayEvent(
        replay_version="0.2",
        family="Momentum + Volume Expansion",
        horizon_hours=24,
        symbol=symbol,
        signal_time_ms=signal_time_ms,
        entry_time_ms=signal_time_ms,
        exit_time_ms=signal_time_ms + 3_600_000,
        status="CLOSED",
        rejection_reason=None,
        raw_entry=100.0,
        raw_exit=101.0,
        stop=98.0,
        target=104.0,
        exit_reason="TARGET",
        gross_return=0.01,
        net_return=net_return,
        fee_bps_per_side=10,
        slippage_bps_per_side=10,
        btc_regime="Bull",
        asset_volatility_regime="Normal",
        btc_benchmark_return=0.005,
        eth_benchmark_return=0.004,
        dataset_hash="fixture-hash",
        r_multiple=net_return / 0.02,
    )


def test_summary_handles_empty_variant_without_inventing_metrics():
    result = summarize([])
    assert result["events_total"] == 0
    assert result["closed"] == 0
    assert result["profit_factor"] is None
    assert result["cross_symbol_signal_clusters"]["maximum_symbols_on_one_utc_day"] == 0


def test_summary_reports_symbol_regime_and_event_cluster_attribution():
    result = summarize([
        event("AAAUSDT", 0.10),
        event("BBBUSDT", -0.05),
    ])
    assert result["closed"] == 2
    assert result["profit_factor"] == 2.0
    assert result["symbols_with_closed_events"] == 2
    assert result["per_symbol_arithmetic_net_return_contribution"]["AAAUSDT"] == 0.10
    assert result["regime_breakdown"]["btc_regime"]["Bull"]["closed_events"] == 2
    assert result["cross_symbol_signal_clusters"]["days_with_multiple_symbols"] == 1


def test_history_end_covers_full_336_hour_maturity_after_oos_end():
    from datetime import timedelta
    from scripts.run_stage5_oos import HISTORY_END, OOS_END

    assert HISTORY_END == OOS_END + timedelta(hours=336)
    assert HISTORY_END.isoformat() == "2026-12-31T12:00:00+00:00"


def test_final_archive_preflight_checks_all_symbols_and_intervals():
    from scripts.run_stage5_oos import check_final_daily_archives

    calls = []
    def available(url):
        calls.append(url)
        return b"a" * 64

    assert check_final_daily_archives(archive_fetcher=available, request_spacing_seconds=0) == []
    assert len(calls) == 54
    assert all("2026-12-31.zip.CHECKSUM" in url for url in calls)


def test_final_archive_preflight_reports_missing_sidecars():
    from scripts.run_stage5_oos import check_final_daily_archives

    calls = 0
    def missing_one(url):
        nonlocal calls
        calls += 1
        return None if calls == 1 else b"b" * 64

    unavailable = check_final_daily_archives(archive_fetcher=missing_one, request_spacing_seconds=0)
    assert calls == 54
    assert len(unavailable) == 1
    assert unavailable[0]["reason"] == "checksum_not_published"



def test_unexpected_ingestion_exception_writes_failure_report(tmp_path, monkeypatch):
    import json
    import sys
    import scripts.run_stage5_oos as runner

    monkeypatch.setattr(runner, "check_final_daily_archives", lambda: [])
    def fail_ingestion(*args, **kwargs):
        raise RuntimeError("synthetic archive transport failure")
    monkeypatch.setattr(runner, "ingest_vision_cohort", fail_ingestion)
    monkeypatch.setattr(
        sys, "argv",
        ["run_stage5_oos.py", "--output-dir", str(tmp_path)],
    )

    assert runner.main() == 3
    report = json.loads((tmp_path / "stage5_ingestion_report.json").read_text())
    assert report["status"] == "FAILED_INGESTION_EXCEPTION"
    assert report["error_type"] == "RuntimeError"
    assert "synthetic archive transport failure" in report["error_message"]
    assert report["datasets_expected"] == 54


def test_oos_replay_is_incomplete_when_any_event_is_maturity_pending():
    from types import SimpleNamespace
    from scripts.run_stage5_oos import replay_completion_status

    replay = SimpleNamespace(
        complete=True,
        runs=(SimpleNamespace(events=(
            SimpleNamespace(status="CLOSED"),
            SimpleNamespace(status="MATURITY_PENDING"),
        )),),
    )
    assert replay_completion_status(replay) == (False, 1)


def test_oos_replay_completes_when_all_events_are_matured():
    from types import SimpleNamespace
    from scripts.run_stage5_oos import replay_completion_status

    replay = SimpleNamespace(
        complete=True,
        runs=(SimpleNamespace(events=(
            SimpleNamespace(status="CLOSED"),
            SimpleNamespace(status="REJECTED"),
        )),),
    )
    assert replay_completion_status(replay) == (True, 0)
