"""Deterministic calendar planner and execution wrapper for walk-forward replay.

The planner never fits or tunes parameters. The executor applies the already
frozen strategy rules only to each chronological test window.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Sequence

from .replay import CohortReplayResult, run_cohort_replay


UTC = timezone.utc


@dataclass(frozen=True)
class WalkForwardWindow:
    index: int
    development_start_utc: str
    development_end_utc_exclusive: str
    validation_start_utc: str
    validation_end_utc_exclusive: str
    test_start_utc: str
    test_end_utc_exclusive: str


@dataclass(frozen=True)
class WalkForwardWindowReplay:
    window: WalkForwardWindow
    replay: CohortReplayResult

    @property
    def maturity_pending_events(self) -> int:
        return sum(
            event.status == "MATURITY_PENDING"
            for run in self.replay.runs
            for event in run.events
        )

    @property
    def complete(self) -> bool:
        return self.replay.complete and self.maturity_pending_events == 0


@dataclass(frozen=True)
class WalkForwardCohortResult:
    windows: tuple[WalkForwardWindowReplay, ...]

    @property
    def complete(self) -> bool:
        return bool(self.windows) and all(window.complete for window in self.windows)

    @property
    def total_events(self) -> int:
        return sum(window.replay.total_events for window in self.windows)

    @property
    def error_count(self) -> int:
        return sum(
            len(window.replay.errors) + window.replay.benchmark_issue_count
            for window in self.windows
        )


def _add_months(value: datetime, months: int) -> datetime:
    absolute = value.year * 12 + (value.month - 1) + months
    year, month0 = divmod(absolute, 12)
    return value.replace(year=year, month=month0 + 1)


def build_walk_forward_windows(
    start_utc: datetime,
    end_utc: datetime,
    *,
    development_months: int = 6,
    validation_months: int = 1,
    test_months: int = 1,
    step_months: int = 1,
) -> tuple[WalkForwardWindow, ...]:
    """Build half-open monthly windows within [start_utc, end_utc).

    Inputs must be UTC-aware month-start midnights. A window is emitted only
    when its full development, validation and test spans fit inside the range.
    """
    if not isinstance(start_utc, datetime) or not isinstance(end_utc, datetime):
        raise ValueError("walk-forward bounds must be datetime instances")
    if start_utc.tzinfo is None or end_utc.tzinfo is None:
        raise ValueError("walk-forward bounds must be timezone-aware UTC datetimes")
    if start_utc.utcoffset() is None or end_utc.utcoffset() is None:
        raise ValueError("walk-forward bounds must have a defined UTC offset")
    if start_utc.utcoffset().total_seconds() != 0 or end_utc.utcoffset().total_seconds() != 0:
        raise ValueError("walk-forward bounds must use UTC")
    for value in (start_utc, end_utc):
        if value.day != 1 or any((value.hour, value.minute, value.second, value.microsecond)):
            raise ValueError("walk-forward bounds must be midnight on the first day of a month")
    if end_utc <= start_utc:
        raise ValueError("walk-forward end must be after start")

    lengths = (development_months, validation_months, test_months, step_months)
    if any(type(value) is not int or value < 1 for value in lengths):
        raise ValueError("window lengths and step must be positive whole months")

    windows = []
    index = 0
    offset = 0
    while True:
        dev_start = _add_months(start_utc, offset)
        val_start = _add_months(dev_start, development_months)
        test_start = _add_months(val_start, validation_months)
        test_end = _add_months(test_start, test_months)
        if test_end > end_utc:
            break
        windows.append(WalkForwardWindow(
            index=index,
            development_start_utc=dev_start.isoformat(),
            development_end_utc_exclusive=val_start.isoformat(),
            validation_start_utc=val_start.isoformat(),
            validation_end_utc_exclusive=test_start.isoformat(),
            test_start_utc=test_start.isoformat(),
            test_end_utc_exclusive=test_end.isoformat(),
        ))
        index += 1
        offset += step_months
    return tuple(windows)


def _parse_utc_boundary(value: str, field_name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must include a UTC offset")
    if parsed.utcoffset().total_seconds() != 0:
        raise ValueError(f"{field_name} must use UTC")
    return parsed.astimezone(UTC)


def _validate_windows(windows: Sequence[WalkForwardWindow]) -> tuple[WalkForwardWindow, ...]:
    rows = tuple(windows)
    if not rows:
        raise ValueError("at least one walk-forward window is required")
    previous_test_end = None
    for expected_index, window in enumerate(rows):
        if not isinstance(window, WalkForwardWindow):
            raise ValueError("windows must contain WalkForwardWindow values")
        if window.index != expected_index:
            raise ValueError("walk-forward window indexes must be sequential from zero")
        dev_start = _parse_utc_boundary(window.development_start_utc, "development_start_utc")
        dev_end = _parse_utc_boundary(window.development_end_utc_exclusive, "development_end_utc_exclusive")
        val_start = _parse_utc_boundary(window.validation_start_utc, "validation_start_utc")
        val_end = _parse_utc_boundary(window.validation_end_utc_exclusive, "validation_end_utc_exclusive")
        test_start = _parse_utc_boundary(window.test_start_utc, "test_start_utc")
        test_end = _parse_utc_boundary(window.test_end_utc_exclusive, "test_end_utc_exclusive")
        if not (dev_start < dev_end == val_start < val_end == test_start < test_end):
            raise ValueError("development, validation and test periods must be positive and contiguous")
        if previous_test_end is not None and test_start < previous_test_end:
            raise ValueError("walk-forward test windows must be chronological and non-overlapping")
        previous_test_end = test_end
    return rows


def run_walk_forward_cohort(
    cohort_data,
    windows: Sequence[WalkForwardWindow],
    *,
    symbols: Sequence[str] | None = None,
    horizons: Sequence[int] = (24, 336),
    slippage_scenarios: Sequence[int] = (5, 10, 20),
    fee_bps_per_side: int = 10,
) -> WalkForwardCohortResult:
    """Replay frozen rules independently in each rolling test window.

    Development and validation ranges are retained as chronology metadata only.
    No parameter search, fitting, rule changes, or selection occurs here.
    """
    validated = _validate_windows(windows)
    results = []
    for window in validated:
        start_ms = int(_parse_utc_boundary(window.test_start_utc, "test_start_utc").timestamp() * 1000)
        end_ms = int(_parse_utc_boundary(window.test_end_utc_exclusive, "test_end_utc_exclusive").timestamp() * 1000)
        replay = run_cohort_replay(
            cohort_data,
            oos_start_ms=start_ms,
            oos_end_ms=end_ms,
            horizons=horizons,
            slippage_scenarios=slippage_scenarios,
            fee_bps_per_side=fee_bps_per_side,
            symbols=symbols,
        )
        results.append(WalkForwardWindowReplay(window=window, replay=replay))
    return WalkForwardCohortResult(windows=tuple(results))
