"""Tests for turning Perific hourly rows into statistic rows."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from perific_integration.energy_statistics import build_rows, hourly_counter
from perific_integration.perific.client import PhaseDataPoint

STHLM = ZoneInfo("Europe/Stockholm")
UTC = timezone.utc
LATER = datetime(2030, 1, 1, tzinfo=UTC)


def _p(ts, hwi=None, hwo=None):
    data = {"dv": 2}
    if hwi is not None:
        data["hwi"] = hwi
    if hwo is not None:
        data["hwo"] = hwo
    return PhaseDataPoint(ts=ts, data=data)


def _h(hour):
    return datetime(2026, 11, 1, hour, tzinfo=UTC)


def test_deltas_accumulate():
    rows = build_rows([(_h(0), 100.0), (_h(1), 101.5), (_h(2), 103.0)], None, None, LATER)
    assert [r["sum"] for r in rows] == [0.0, 1.5, 3.0]
    assert [r["state"] for r in rows] == [100.0, 101.5, 103.0]
    assert [r["start"] for r in rows] == [_h(0), _h(1), _h(2)]


def test_continues_from_last():
    rows = build_rows([(_h(0), 101.0), (_h(1), 102.5)], 100.0, 50.0, LATER)
    assert [r["sum"] for r in rows] == [51.0, 52.5]


def test_gap_spans():
    rows = build_rows([(_h(0), 100.0), (_h(3), 106.0)], None, None, LATER)
    assert [r["sum"] for r in rows] == [0.0, 6.0]


def test_reset_never_decreases():
    rows = build_rows([(_h(0), 100.0), (_h(1), 101.0), (_h(2), 0.4)], None, None, LATER)
    assert [round(r["sum"], 6) for r in rows] == [0.0, 1.0, 1.4]


def test_null_hwi_skipped():
    points = [_p("2026-11-01T01:00:00", 100.0), _p("2026-11-01T02:00:00"),
              _p("2026-11-01T03:00:00", 102.0)]
    counter = hourly_counter(points, "hwi", STHLM)
    assert [c for _, c in counter] == [100.0, 102.0]


def test_export_field():
    points = [_p("2026-11-01T01:00:00", 100.0, 0.0), _p("2026-11-01T02:00:00", 101.0)]
    assert [c for _, c in hourly_counter(points, "hwo", STHLM)] == [0.0]


def test_running_hour_excluded():
    now = datetime(2026, 11, 1, 10, 30, tzinfo=UTC)
    rows = build_rows([(_h(9), 100.0), (_h(10), 101.0)], None, None, now)
    assert [r["start"] for r in rows] == [_h(9)]


def test_dst_repeated_hour():
    points = [_p("2025-10-26T01:00:00", 1.0), _p("2025-10-26T02:00:00", 2.0),
              _p("2025-10-26T02:00:00", 3.0), _p("2025-10-26T03:00:00", 4.0)]
    starts = [s for s, _ in hourly_counter(points, "hwi", STHLM)]
    assert starts == [datetime(2025, 10, 25, 23, tzinfo=UTC), datetime(2025, 10, 26, 0, tzinfo=UTC),
                      datetime(2025, 10, 26, 1, tzinfo=UTC), datetime(2025, 10, 26, 2, tzinfo=UTC)]


def test_spring_forward():
    points = [_p("2026-03-29T01:00:00", 1.0), _p("2026-03-29T03:00:00", 2.0)]
    starts = [s for s, _ in hourly_counter(points, "hwi", STHLM)]
    assert starts == [datetime(2026, 3, 29, 0, tzinfo=UTC), datetime(2026, 3, 29, 1, tzinfo=UTC)]
    assert starts[1] - starts[0] == timedelta(hours=1)
