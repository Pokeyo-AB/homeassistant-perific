"""Copy the Perific meter's hourly kWh counters into long-term statistics.

The pure helpers here (hourly_counter, build_rows) do not import Home
Assistant, so they can be tested on their own.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from .perific import PhaseDataPoint

HOUR = timedelta(hours=1)


def hourly_counter(
    points: list[PhaseDataPoint], field: str, tz: ZoneInfo
) -> list[tuple[datetime, float]]:
    """Return (hour start in UTC, counter) for points that carry `field`.

    Perific timestamps are local wall time without an offset. When clocks go
    back, the repeated hour comes twice with the same timestamp; the second
    one is the later (standard time) hour.
    """
    result: list[tuple[datetime, float]] = []
    seen: set[datetime] = set()
    previous_naive: datetime | None = None
    for point in points:
        naive = datetime.fromisoformat(point.ts)
        fold = 1 if naive == previous_naive else 0
        previous_naive = naive
        value = getattr(point.data, field, None)
        if value is None:
            continue
        start = naive.replace(tzinfo=tz, fold=fold).astimezone(timezone.utc)
        if start in seen:
            continue
        seen.add(start)
        result.append((start, float(value)))
    return result


def build_rows(
    counter: list[tuple[datetime, float]],
    last_state: float | None,
    last_sum: float | None,
    now: datetime,
) -> list[dict]:
    """Turn counter readings into statistic rows with a running sum.

    Each reading is the counter at the end of its hour. The sum only grows:
    a drop in the counter is a reset, and the new reading counts in full.
    Without history the first row is the baseline (sum 0). The running hour
    is never included.
    """
    rows: list[dict] = []
    previous = last_state
    total = last_sum or 0.0
    for start, value in counter:
        if start + HOUR > now:
            break
        if previous is not None:
            total += value - previous if value >= previous else value
        rows.append({"start": start, "state": value, "sum": total})
        previous = value
    return rows
