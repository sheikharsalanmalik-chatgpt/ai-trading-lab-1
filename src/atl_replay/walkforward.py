"""Deterministic calendar-boundary planner for frozen walk-forward validation.

This module only constructs chronological train/validation/test windows. It does
not tune parameters, fit models, or inspect returns.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone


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


def build_stage5_walk_forward_windows(
    start_utc: datetime,
    end_utc: datetime,
) -> tuple[WalkForwardWindow, ...]:
    """Build the frozen Stage 5 17th-to-17th rolling 6/1/1 sequence.

    The approved history anchor is midnight UTC on the 17th of a month.
    Each fold uses six months development, one month validation, one month
    test, and advances one month. The original month-start planner is unchanged.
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
        if value.day != 17 or any((value.hour, value.minute, value.second, value.microsecond)):
            raise ValueError("Stage 5 walk-forward bounds must be midnight UTC on the 17th")
    if end_utc <= start_utc:
        raise ValueError("walk-forward end must be after start")

    windows = []
    index = 0
    offset = 0
    while True:
        dev_start = _add_months(start_utc, offset)
        val_start = _add_months(dev_start, 6)
        test_start = _add_months(val_start, 1)
        test_end = _add_months(test_start, 1)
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
        offset += 1
    return tuple(windows)
