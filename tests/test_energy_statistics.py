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
    points = [_p("2026-11-01T01:00:00", 100.0, 3.0), _p("2026-11-01T02:00:00", 101.0)]
    assert [c for _, c in hourly_counter(points, "hwo", STHLM)] == [3.0]


def test_zero_reading_is_missing():
    # Perific fills empty slots with 0; the web app skips them too.
    points = [_p("2026-11-01T01:00:00", 10000.0, 0.0), _p("2026-11-01T02:00:00", 0.0),
              _p("2026-11-01T03:00:00", 10001.0)]
    assert [c for _, c in hourly_counter(points, "hwi", STHLM)] == [10000.0, 10001.0]
    assert hourly_counter(points, "hwo", STHLM) == []


def test_small_dip_is_not_a_reset():
    rows = build_rows([(_h(0), 10000.0), (_h(1), 9999.9), (_h(2), 10001.0)], None, None, LATER)
    assert [round(r["sum"], 6) for r in rows] == [0.0, 0.0, 1.0]


def test_large_drop_is_a_reset():
    rows = build_rows([(_h(0), 10000.0), (_h(1), 50.0), (_h(2), 60.0)], None, None, LATER)
    assert [round(r["sum"], 6) for r in rows] == [0.0, 50.0, 60.0]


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


# ---------------------------------------------------------------------------
# EnergyStatisticsImporter
# ---------------------------------------------------------------------------
import asyncio  # noqa: E402

from perific_integration.coordinator import Device  # noqa: E402
from perific_integration.energy_statistics import (  # noqa: E402
    EnergyStatisticsImporter,
    statistic_id,
)

DEVICE = Device(id=1, name="Lastbalancer", type="Phase", creation_time="2026-11-01T10:20:00",
                time_zone="Europe/Stockholm")


class FakeHub:
    """Serves hourly rows for 2026-11-01 from a dict of local-hour -> hwi."""

    def __init__(self, rows, fail_on_call=None, block=None):
        self.rows = rows  # list of (naive local ts string, hwi, hwo)
        self.calls = []
        self.fail_on_call = fail_on_call
        self.block = block

    async def get_phase_data(self, item_id, start, end, time_zone):
        self.calls.append((start, end))
        if self.block is not None:
            await self.block.wait()
        if self.fail_on_call is not None and len(self.calls) == self.fail_on_call:
            raise RuntimeError("perific down")
        s, e = datetime.fromisoformat(start), datetime.fromisoformat(end)
        out = []
        for row in self.rows:
            ts, hwi, hwo = row[:3]
            hwpi = row[3] if len(row) > 3 else None
            local = datetime.fromisoformat(ts).replace(tzinfo=STHLM)
            if s <= local < e:
                data = {"dv": 2, "hwi": hwi}
                if hwo is not None:
                    data["hwo"] = hwo
                if hwpi is not None:
                    data["hwpi"] = hwpi
                out.append(PhaseDataPoint(ts=ts, data=data))
        return out


class FakeStore:
    def __init__(self, data=None):
        self.data = data
        self.saved = []

    async def async_load(self):
        return self.data

    async def async_save(self, data):
        self.data = data
        self.saved.append(data)


def _importer(hub, last=None, chunk_days=7, store=None):
    added = []
    last = last or {}

    async def get_last(sid):
        return last.get(sid)

    def add(metadata, rows):
        added.append((metadata, rows))

    imp = EnergyStatisticsImporter(None, hub, [DEVICE], get_last=get_last, add=add,
                                   chunk=timedelta(days=chunk_days), store=store,
                                   clear=lambda ids: None)
    return imp, added


NOW = datetime(2026, 11, 1, 14, 30, tzinfo=UTC)  # 15:30 local


def test_statistic_id():
    assert statistic_id("import", 1743090273405) == "perific:energy_import_1743090273405"
    assert statistic_id("export", 1) == "perific:energy_export_1"


def test_first_run_backfills_from_creation():
    hub = FakeHub([("2026-11-01T10:00:00", 100.0, None), ("2026-11-01T11:00:00", 101.0, None),
                   ("2026-11-01T12:00:00", 103.5, None)])
    imp, added = _importer(hub)
    asyncio.run(imp.async_run(NOW))
    assert hub.calls[0][0].startswith("2026-11-01T10:00:00")
    assert len(added) == 1
    metadata, rows = added[0]
    assert metadata["statistic_id"] == "perific:energy_import_1"
    assert metadata["source"] == "perific"
    assert metadata["unit_of_measurement"] == "kWh"
    assert metadata["has_sum"] is True
    assert metadata["name"] == "Perific Lastbalancer energy import"
    assert "has_mean" not in metadata
    assert [r["sum"] for r in rows] == [0.0, 1.0, 3.5]


def test_resumes_after_last_row():
    last_start = datetime(2026, 11, 1, 10, tzinfo=UTC)  # 11:00 local
    hub = FakeHub([("2026-11-01T11:00:00", 100.0, None), ("2026-11-01T12:00:00", 100.5, None),
                   ("2026-11-01T13:00:00", 102.0, None)])
    others = {sid: "2026-11-01T11:00:00+00:00" for sid in (
        "perific:energy_export_1", "perific:energy_import_l1_1", "perific:energy_import_l2_1",
        "perific:energy_import_l3_1")}
    imp, added = _importer(hub, last={"perific:energy_import_1": (last_start, 100.0, 50.0)},
                           store=FakeStore({"scanned_to": others}))
    asyncio.run(imp.async_run(NOW))
    assert hub.calls[0][0].startswith("2026-11-01T12:00:00")
    rows = added[0][1]
    assert [r["sum"] for r in rows] == [50.5, 52.0]


def test_export_added_when_reported():
    hub = FakeHub([("2026-11-01T10:00:00", 100.0, 5.0), ("2026-11-01T11:00:00", 101.0, 5.25)])
    imp, added = _importer(hub)
    asyncio.run(imp.async_run(NOW))
    ids = [m["statistic_id"] for m, _ in added]
    assert ids == ["perific:energy_import_1", "perific:energy_export_1"]
    assert [r["sum"] for r in added[1][1]] == [0.0, 0.25]


def test_fetch_error_stops_and_keeps_imported():
    rows = [("2026-10-20T10:00:00", 100.0, None), ("2026-10-28T10:00:00", 110.0, None)]
    hub = FakeHub(rows, fail_on_call=2)
    imp, added = _importer(hub)
    imp_device = Device(id=1, name="Lastbalancer", type="Phase",
                        creation_time="2026-10-20T09:00:00", time_zone="Europe/Stockholm")
    imp._devices = [imp_device]
    asyncio.run(imp.async_run(NOW))  # must not raise
    assert len(hub.calls) == 2
    assert len(added) == 1 and added[0][1][0]["state"] == 100.0


def test_overlapping_run_skipped():
    async def scenario():
        block = asyncio.Event()
        hub = FakeHub([("2026-11-01T10:00:00", 100.0, None)], block=block)
        imp, _ = _importer(hub)
        first = asyncio.create_task(imp.async_run(NOW))
        for _ in range(500):  # wait until the first run is inside the hub call
            if hub.calls:
                break
            await asyncio.sleep(0.01)
        await imp.async_run(NOW)  # second run while the first waits
        calls_during = len(hub.calls)
        block.set()
        await first
        return calls_during

    assert asyncio.run(scenario()) == 1


def test_v2_device_creates_nothing():
    class V2Hub(FakeHub):
        async def get_phase_data(self, item_id, start, end, time_zone):
            self.calls.append((start, end))
            return [PhaseDataPoint(ts="2026-11-01T10:00:00", data={"iavg": [1, 2, 3, 0]})]

    imp, added = _importer(V2Hub([]))
    asyncio.run(imp.async_run(NOW))
    assert added == []


def test_device_without_counters_is_not_refetched():
    class V2Hub(FakeHub):
        async def get_phase_data(self, item_id, start, end, time_zone):
            self.calls.append((start, end))
            return [PhaseDataPoint(ts="2026-11-01T10:00:00", data={"iavg": [1, 2, 3, 0]})]

    hub = V2Hub([])
    imp, _ = _importer(hub)
    imp._devices = [Device(id=1, name="Old", type="Phase", creation_time="2026-09-01T00:00:00",
                           time_zone="Europe/Stockholm")]
    asyncio.run(imp.async_run(NOW))
    first_run_calls = len(hub.calls)
    asyncio.run(imp.async_run(NOW + timedelta(hours=1)))
    assert first_run_calls > 5
    assert len(hub.calls) - first_run_calls == 1


def test_kind_that_stopped_does_not_force_refetch():
    import_last = (datetime(2026, 11, 1, 12, tzinfo=UTC), 103.0, 3.0)
    export_last = (datetime(2026, 10, 1, 12, tzinfo=UTC), 5.0, 0.0)
    hub = FakeHub([("2026-11-01T14:00:00", 104.0, None)])
    scanned = {sid: "2026-11-01T13:00:00+00:00" for sid in (
        "perific:energy_import_1", "perific:energy_export_1", "perific:energy_import_l1_1",
        "perific:energy_import_l2_1", "perific:energy_import_l3_1")}
    imp, _ = _importer(hub, last={"perific:energy_import_1": import_last,
                                  "perific:energy_export_1": export_last},
                       store=FakeStore({"scanned_to": scanned}))
    asyncio.run(imp.async_run(NOW))
    assert len(hub.calls) == 1
    assert hub.calls[0][0].startswith("2026-11-01T14:00:00")


def test_metadata_matches_running_recorder():
    from homeassistant.components.recorder.models import StatisticMetaData

    from perific_integration.energy_statistics import KINDS, _metadata

    allowed = set(StatisticMetaData.__annotations__)
    assert set(_metadata(KINDS[0], DEVICE)) <= allowed


def test_error_on_one_device_does_not_stop_the_next():
    class BrokenFirstHub(FakeHub):
        async def get_phase_data(self, item_id, start, end, time_zone):
            if item_id == 99:
                self.calls.append(("broken", item_id))
                raise ValueError("unexpected payload")
            return await super().get_phase_data(item_id, start, end, time_zone)

    hub = BrokenFirstHub([("2026-11-01T10:00:00", 100.0, None), ("2026-11-01T11:00:00", 101.0, None)])
    imp, added = _importer(hub)
    broken = Device(id=99, name="Broken", type="Phase", creation_time="not a date",
                    time_zone="Europe/Stockholm")
    imp._devices = [broken, DEVICE]
    asyncio.run(imp.async_run(NOW))  # must not raise
    assert [m["statistic_id"] for m, _ in added] == ["perific:energy_import_1"]


def test_unknown_time_zone_falls_back():
    hub = FakeHub([("2026-11-01T10:00:00", 100.0, None), ("2026-11-01T11:00:00", 101.0, None)])
    imp, added = _importer(hub)
    imp._devices = [Device(id=1, name="Lastbalancer", type="Phase",
                           creation_time="2026-11-01T10:00:00", time_zone="W. Europe Standard Time")]
    asyncio.run(imp.async_run(NOW))
    assert [r["sum"] for r in added[0][1]] == [0.0, 1.0]


def test_dst_repeated_hour_at_window_start():
    # Hourly run fetching from 01:00 UTC on the DST-end night: the window starts at
    # the second 02:00 (standard time), so a lone 02:00 row is that later hour.
    points = [_p("2025-10-26T02:00:00", 3.0), _p("2025-10-26T03:00:00", 4.0)]
    window_start = datetime(2025, 10, 26, 1, tzinfo=UTC)
    starts = [s for s, _ in hourly_counter(points, "hwi", STHLM, window_start)]
    assert starts == [datetime(2025, 10, 26, 1, tzinfo=UTC), datetime(2025, 10, 26, 2, tzinfo=UTC)]


def test_hourly_run_across_dst_end_keeps_every_hour():
    night = [("2025-10-26T01:00:00", 1.0, None), ("2025-10-26T02:00:00", 2.0, None),
             ("2025-10-26T02:00:00", 3.0, None), ("2025-10-26T03:00:00", 4.0, None)]

    class DstHub(FakeHub):
        async def get_phase_data(self, item_id, start, end, time_zone):
            self.calls.append((start, end))
            s, e = datetime.fromisoformat(start), datetime.fromisoformat(end)
            out, previous = [], None
            for ts, hwi, _ in night:
                naive = datetime.fromisoformat(ts)
                fold = 1 if naive == previous else 0
                previous = naive
                when = naive.replace(tzinfo=STHLM, fold=fold)
                if s <= when < e:
                    out.append(PhaseDataPoint(ts=ts, data={"dv": 2, "hwi": hwi}))
            return out

    hub = DstHub([])
    last = {"perific:energy_import_1": (datetime(2025, 10, 26, 0, tzinfo=UTC), 2.0, 1.0)}
    imp, added = _importer(hub, last=last)
    asyncio.run(imp.async_run(datetime(2025, 10, 26, 3, 5, tzinfo=UTC)))
    starts = [r["start"] for r in added[0][1]]
    assert starts == [datetime(2025, 10, 26, 1, tzinfo=UTC), datetime(2025, 10, 26, 2, tzinfo=UTC)]


def test_dst_both_repeated_rows_at_window_start():
    # If Perific trims by wall time it returns both 02:00 rows for a window starting
    # at the second 02:00; they must still map to the first and second occurrence.
    points = [_p("2025-10-26T02:00:00", 2.0), _p("2025-10-26T02:00:00", 3.0),
              _p("2025-10-26T03:00:00", 4.0)]
    window_start = datetime(2025, 10, 26, 1, tzinfo=UTC)
    result = hourly_counter(points, "hwi", STHLM, window_start)
    assert result == [(datetime(2025, 10, 26, 0, tzinfo=UTC), 2.0),
                      (datetime(2025, 10, 26, 1, tzinfo=UTC), 3.0),
                      (datetime(2025, 10, 26, 2, tzinfo=UTC), 4.0)]



# --- per-phase energy (hwpi) ---

from perific_integration.energy_statistics import build_amount_rows, hourly_amounts  # noqa: E402


def _pp(ts, hwpi):
    return PhaseDataPoint(ts=ts, data={"dv": 2, "hwpi": hwpi} if hwpi is not None else {"dv": 2})


def test_hourly_amounts_picks_phase_and_keeps_zero():
    points = [_pp("2026-11-01T01:00:00", [0.1, 0.0, 0.8]), _pp("2026-11-01T02:00:00", None),
              _pp("2026-11-01T03:00:00", [0.2, 0.3])]
    assert [v for _, v in hourly_amounts(points, "hwpi", 1, STHLM)] == [0.0, 0.3]
    assert [v for _, v in hourly_amounts(points, "hwpi", 2, STHLM)] == [0.8]


def test_build_amount_rows_accumulates():
    rows = build_amount_rows([(_h(0), 0.5), (_h(1), 0.25), (_h(2), 0.0)], 10.0, LATER)
    assert [r["sum"] for r in rows] == [10.5, 10.75, 10.75]
    rows = build_amount_rows([(_h(9), 1.0), (_h(10), 1.0)], None,
                             datetime(2026, 11, 1, 10, 30, tzinfo=UTC))
    assert [r["sum"] for r in rows] == [1.0]


def test_phase_statistics_imported():
    hub = FakeHub([("2026-11-01T10:00:00", 100.0, None, [0.1, 0.2, 0.7]),
                   ("2026-11-01T11:00:00", 101.0, None, [0.2, 0.3, 0.5])])
    imp, added = _importer(hub)
    asyncio.run(imp.async_run(NOW))
    by_id = {m["statistic_id"]: (m, rows) for m, rows in added}
    meta, rows = by_id["perific:energy_import_l3_1"]
    assert meta["name"] == "Perific Lastbalancer energy import L3"
    assert meta["unit_of_measurement"] == "kWh" and meta["has_sum"] is True
    assert [round(r["sum"], 6) for r in rows] == [0.7, 1.2]
    assert [round(r["sum"], 6) for r in by_id["perific:energy_import_l1_1"][1]] == [0.1, 0.3]


def test_new_statistic_backfills_once_when_others_have_history():
    # After an upgrade the total has history but the phase statistics do not:
    # they are filled from the device's first data, without duplicating the total.
    hub = FakeHub([("2026-11-01T10:00:00", 100.0, None, [0.1, 0.2, 0.7]),
                   ("2026-11-01T11:00:00", 101.0, None, [0.2, 0.3, 0.5])])
    total_last = (datetime(2026, 11, 1, 10, tzinfo=UTC), 101.0, 1.0)  # 11:00 local, stored
    store = FakeStore()
    imp, added = _importer(hub, last={"perific:energy_import_1": total_last}, store=store)
    asyncio.run(imp.async_run(NOW))
    ids = [m["statistic_id"] for m, _ in added]
    assert "perific:energy_import_1" not in ids  # nothing new for the total
    assert {"perific:energy_import_l1_1", "perific:energy_import_l2_1",
            "perific:energy_import_l3_1"} <= set(ids)
    assert store.saved, "scan marks must be stored"


def test_scan_marks_survive_a_restart():
    old = Device(id=1, name="Lastbalancer", type="Phase", creation_time="2026-09-01T00:00:00",
                 time_zone="Europe/Stockholm")
    store = FakeStore()
    hub = FakeHub([])  # device reports no counters at all
    imp, _ = _importer(hub, store=store)
    imp._devices = [old]
    asyncio.run(imp.async_run(NOW))
    first = len(hub.calls)
    imp2, _ = _importer(hub, store=store)  # a new importer = Home Assistant restarted
    imp2._devices = [old]
    asyncio.run(imp2.async_run(NOW + timedelta(hours=1)))
    assert first > 5 and len(hub.calls) - first == 1


# --- review fixes: late phase data, marks vs. stored rows ---

def test_phase_hour_arriving_late_is_not_lost():
    # 14:00 UTC closes without hwpi at the 15:10 run; it arrives by 16:10.
    rows_first = [("2026-11-01T14:00:00", 100.0, None, [0.1, 0.1, 0.1]),
                  ("2026-11-01T15:00:00", 101.0, None)]  # 14:00 UTC hour, no hwpi yet
    rows_later = [("2026-11-01T14:00:00", 100.0, None, [0.1, 0.1, 0.1]),
                  ("2026-11-01T15:00:00", 101.0, None, [0.3, 0.3, 0.3]),
                  ("2026-11-01T16:00:00", 103.0, None, [0.4, 0.4, 0.4])]
    hub = FakeHub(rows_first)
    store = FakeStore()
    stored = {}

    async def get_last(sid):
        return stored.get(sid)

    def add(metadata, rows):
        last = rows[-1]
        stored[metadata["statistic_id"]] = (last["start"], last.get("state"), last["sum"])

    device = Device(id=1, name="Lastbalancer", type="Phase", creation_time="2026-11-01T14:00:00",
                    time_zone="Europe/Stockholm")
    imp = EnergyStatisticsImporter(None, hub, [device], get_last=get_last, add=add, store=store)
    asyncio.run(imp.async_run(datetime(2026, 11, 1, 15, 10, tzinfo=UTC)))
    hub.rows = rows_later
    imp2 = EnergyStatisticsImporter(None, hub, [device], get_last=get_last, add=add, store=store)
    asyncio.run(imp2.async_run(datetime(2026, 11, 1, 16, 10, tzinfo=UTC)))
    assert round(stored["perific:energy_import_l1_1"][2], 6) == 0.8  # 0.1 + 0.3 + 0.4


def test_deleted_statistic_is_rebuilt_despite_scan_mark():
    hub = FakeHub([("2026-11-01T10:00:00", 100.0, None, [0.1, 0.2, 0.7]),
                   ("2026-11-01T11:00:00", 101.0, None, [0.2, 0.3, 0.5])])
    marks = {sid: "2026-11-01T13:00:00+00:00" for sid in (
        "perific:energy_import_1", "perific:energy_export_1", "perific:energy_import_l1_1",
        "perific:energy_import_l2_1", "perific:energy_import_l3_1")}
    total_last = (datetime(2026, 11, 1, 10, tzinfo=UTC), 101.0, 1.0)
    # import_l1 has a mark but no rows (user deleted it): it must be rebuilt.
    imp, added = _importer(hub, last={"perific:energy_import_1": total_last},
                           store=FakeStore({"scanned_to": marks, "has_rows": [
                               "perific:energy_import_l1_1"]}))
    asyncio.run(imp.async_run(NOW))
    assert "perific:energy_import_l1_1" in [m["statistic_id"] for m, _ in added]


def test_future_scan_mark_is_ignored():
    hub = FakeHub([("2026-11-01T10:00:00", 100.0, None, [0.1, 0.2, 0.7]),
                   ("2026-11-01T11:00:00", 101.0, None, [0.2, 0.3, 0.5])])
    future = {sid: "2027-01-01T00:00:00+00:00" for sid in (
        "perific:energy_import_1", "perific:energy_export_1", "perific:energy_import_l1_1",
        "perific:energy_import_l2_1", "perific:energy_import_l3_1")}
    imp, added = _importer(hub, store=FakeStore({"scanned_to": future}))
    asyncio.run(imp.async_run(NOW))
    assert "perific:energy_import_1" in [m["statistic_id"] for m, _ in added]


# --- first-generation (EM1) devices: energy from current or optical sensor ---

from perific_integration.energy_statistics import em1_hour_kwh  # noqa: E402
from perific_integration.perific.client import ItemPacketData  # noqa: E402


def _data(**fields):
    return ItemPacketData(**fields)


def test_em1_phase_energy_is_current_times_voltage():
    d = _data(iavg=[1.0, 2.0, 3.0, 0.5], uavg=[230, 230, 230, 0])
    assert round(em1_hour_kwh(d, "import_l1"), 6) == 0.23
    assert round(em1_hour_kwh(d, "import_l3"), 6) == 0.69
    assert em1_hour_kwh(d, "export") is None  # no production channel in the settings
    assert round(em1_hour_kwh(d, "export", has_production=True), 6) == 0.115  # voltage of L1
    assert round(em1_hour_kwh(d, "import"), 6) == 1.38


def test_em1_without_voltage_uses_230():
    d = _data(iavg=[2.0, 0.0, 0.0])
    assert round(em1_hour_kwh(d, "import_l1"), 6) == 0.46
    assert em1_hour_kwh(d, "export") is None  # no L4 channel


def test_em1_optical_sensor_gives_real_energy():
    # eyee is a watt-second counter; the app uses (max - min) / 1000 / 3600.
    d = _data(iavg=[9.0, 9.0, 9.0], eyeemin=[1_000_000.0], eyeemax=[4_600_000.0])
    assert round(em1_hour_kwh(d, "import"), 6) == 1.0


def test_em1_missing_current_is_unknown():
    assert em1_hour_kwh(_data(), "import_l1") is None
    assert em1_hour_kwh(_data(), "import") is None


def test_em1_device_statistics_imported():
    hub = FakeHub([])

    async def em1_rows(item_id, start, end, time_zone):
        hub.calls.append((start, end))
        s, e = datetime.fromisoformat(start), datetime.fromisoformat(end)
        out = []
        for ts, iavg in (("2026-11-01T10:00:00", [1.0, 2.0, 3.0, 0.5]),
                         ("2026-11-01T11:00:00", [2.0, 2.0, 2.0, 0.0])):
            if s <= datetime.fromisoformat(ts).replace(tzinfo=STHLM) < e:
                out.append(PhaseDataPoint(ts=ts, data={"iavg": iavg, "uavg": [230, 230, 230, 0]}))
        return out

    hub.get_phase_data = em1_rows
    imp, added = _importer(hub)
    imp._devices = [Device(id=1, name="Effektvakt", type="Phase", item_sub_type="CurrentSensor",
                           creation_time="2026-11-01T10:00:00", time_zone="Europe/Stockholm")]
    asyncio.run(imp.async_run(NOW))
    by_id = {m["statistic_id"]: rows for m, rows in added}
    assert [round(r["sum"], 6) for r in by_id["perific:energy_import_l1_1"]] == [0.23, 0.69]
    assert [round(r["sum"], 6) for r in by_id["perific:energy_import_1"]] == [1.38, 2.76]
    # No production channel in the (empty) settings: L4 is not export.
    assert "perific:energy_export_1" not in by_id


def test_em1_settings_voltage_and_l4_factor():
    from perific_integration.energy_statistics import em1_settings

    settings = {"phase": {"type": "3P+1P", "voltage": 240, "nodelist": [
        {"type": "3P", "multiplyfactor": 1}, {"type": "1P", "multiplyfactor": 3}]}}
    assert em1_settings(settings) == (240, 3, True)
    assert em1_settings({}) == (230.0, 1, False)
    assert em1_settings(None) == (230.0, 1, False)
    assert em1_settings({"phase": {"type": "3P", "nodelist": [{"type": "1P", "multiplyfactor": 3}]}}) == (230.0, 1, False)

    d = _data(iavg=[1.0, 0.0, 0.0, 1.0])  # no measured voltage
    assert round(em1_hour_kwh(d, "import_l1", voltage=240), 6) == 0.24
    assert round(em1_hour_kwh(d, "export", voltage=240, l4_factor=3, has_production=True), 6) == 0.72


def test_device_keeps_user_settings():
    from perific_integration.coordinator import device_from_item
    from perific_integration.perific.client import Item

    item = Item(ItemId=1, Name="Effektvakt", SystemName=None, ItemCategory="LocalPhysical",
                ItemType="Phase", ItemSubType="CurrentSensor", MacAddress="aa:bb", TimeZone="Europe/Stockholm",
                CreationTime="2025-01-01T00:00:00", UserSettings={"phase": {"voltage": 240}})
    assert device_from_item(item).user_settings == {"phase": {"voltage": 240}}


# --- EM1 review fixes ---

def _em1_hub():
    hub = FakeHub([])

    async def em1_rows(item_id, start, end, time_zone):
        hub.calls.append((start, end))
        s, e = datetime.fromisoformat(start), datetime.fromisoformat(end)
        out = []
        for day in range(1, 20):
            ts = f"2026-11-{day:02d}T10:00:00"
            if s <= datetime.fromisoformat(ts).replace(tzinfo=STHLM) < e:
                out.append(PhaseDataPoint(ts=ts, data={"iavg": [1.0, 1.0, 1.0, 0.0]}))
        return out

    hub.get_phase_data = em1_rows
    return hub


def test_em1_upgrade_ignores_old_scan_marks():
    # 1.4.0 scanned EM1 devices with the meter-counter statistics, found nothing
    # and stored marks a day behind. The EM1 statistics must still backfill.
    now = datetime(2026, 11, 20, 15, 30, tzinfo=UTC)
    old_marks = {sid: "2026-11-19T15:00:00+00:00" for sid in (
        "perific:energy_import_1", "perific:energy_export_1", "perific:energy_import_l1_1",
        "perific:energy_import_l2_1", "perific:energy_import_l3_1")}
    imp, added = _importer(_em1_hub(), store=FakeStore({"scanned_to": old_marks}))
    imp._devices = [Device(id=1, name="Effektvakt", type="Phase", item_sub_type="CurrentSensor",
                           creation_time="2026-11-01T00:00:00", time_zone="Europe/Stockholm")]
    asyncio.run(imp.async_run(now))
    first = min(r["start"] for m, r_list in added if m["statistic_id"] == "perific:energy_import_l1_1"
                for r in r_list)
    assert first == datetime(2026, 11, 1, 9, tzinfo=UTC)


def test_em1_zero_optical_fields_do_not_hide_current_estimate():
    d = _data(iavg=[5.0, 5.0, 5.0], eyeemin=[0.0], eyeemax=[0.0])
    assert round(em1_hour_kwh(d, "import"), 6) == 3.45


def test_em1_import_sums_available_phases():
    assert round(em1_hour_kwh(_data(iavg=[2.0]), "import"), 6) == 0.46


def test_odd_payload_shapes_do_not_break_parsing():
    from perific_integration.perific.client import Item

    item = Item(ItemId=1, Name="X", SystemName=None, ItemCategory="c", ItemType="Phase",
                ItemSubType="CurrentSensor", MacAddress="m", TimeZone="Europe/Stockholm",
                CreationTime="2025-01-01T00:00:00", UserSettings=[])
    assert item is not None
    d = _data(iavg=[1.0, 1.0, 1.0], eyeemin=[None], eyeemax=[None])
    assert round(em1_hour_kwh(d, "import"), 6) == 0.69


def test_em1_settings_tolerate_bad_shapes():
    from perific_integration.energy_statistics import em1_settings

    assert em1_settings({"phase": "3P"}) == (230.0, 1, False)
    assert em1_settings({"phase": {"type": "3P+1P", "voltage": True, "nodelist": ["x", None]}}) == (230.0, 1, True)
    assert em1_settings('{"phase": {"voltage": 240}}') == (230.0, 1, False)  # not parsed here




# --- EM1 export guard, sanity cap and calibration ---

from perific_integration.energy_statistics import MAX_HOUR_KWH  # noqa: E402


def test_em1_hours_above_the_cap_are_dropped():
    # zucram's history had hours of exactly 246.9 kWh export on L4.
    d = _data(iavg=[1.0, 1.0, 1.0, 1073.5], uavg=[230, 230, 230, 0])
    assert em1_hour_kwh(d, "export", has_production=True) is None
    huge = _data(iavg=[400.0, 400.0, 400.0])
    assert em1_hour_kwh(huge, "import") is None
    assert MAX_HOUR_KWH == 50.0


def test_em1_calibration_scales_import_and_phases_in_proportion():
    d = _data(iavg=[1.0, 2.0, 3.0], uavg=[230, 230, 230])  # raw 0.23 + 0.46 + 0.69 = 1.38
    cal = (1.077, 0.677)
    total = em1_hour_kwh(d, "import", calibration=cal)
    assert round(total, 6) == round(1.077 * 1.38 - 0.677, 6)
    phases = [em1_hour_kwh(d, f"import_l{i}", calibration=cal) for i in (1, 2, 3)]
    assert round(sum(phases), 6) == round(total, 6)
    assert round(phases[2] / phases[0], 6) == 3.0


def test_em1_calibration_never_negative_and_skips_optical():
    idle = _data(iavg=[0.2, 0.2, 0.2])  # raw 0.138 kWh, below the offset
    assert em1_hour_kwh(idle, "import", calibration=(1.077, 0.677)) == 0.0
    assert em1_hour_kwh(idle, "import_l1", calibration=(1.077, 0.677)) == 0.0
    optical = _data(iavg=[9.0, 9.0, 9.0], eyeemin=[1_000_000.0], eyeemax=[4_600_000.0])
    assert round(em1_hour_kwh(optical, "import", calibration=(2.0, 1.0)), 6) == 1.0


def _em1_device(**kw):
    return Device(id=1, name="Effektvakt", type="Phase", item_sub_type="CurrentSensor",
                  creation_time="2026-11-01T10:00:00", time_zone="Europe/Stockholm", **kw)


def _em1_importer(store, calibration=None):
    hub = _em1_hub()
    cleared = []
    imp, added = _importer(hub, store=store)
    imp._devices = [_em1_device()]
    imp._calibration = calibration or {}
    imp._clear = lambda ids: cleared.append(sorted(ids))
    return imp, added, cleared


def test_em1_statistics_rebuilt_when_method_or_calibration_changes():
    store = FakeStore()
    now = datetime(2026, 11, 20, 15, 30, tzinfo=UTC)
    imp, added, cleared = _em1_importer(store)
    asyncio.run(imp.async_run(now))
    # First run after upgrading from 1.5: old (possibly phantom) EM1 rows are cleared.
    assert cleared == [sorted(["perific:energy_import_1", "perific:energy_export_1",
                               "perific:energy_import_l1_1", "perific:energy_import_l2_1",
                               "perific:energy_import_l3_1"])]
    # Same settings again: nothing is cleared.
    imp2, _, cleared2 = _em1_importer(store)
    asyncio.run(imp2.async_run(now))
    assert cleared2 == []
    # New calibration (from the beginning): imported again from the start,
    # overwriting the rows; nothing is cleared.
    imp3, added3, cleared3 = _em1_importer(store, calibration={"1": {"scale": 1.077, "offset": 0.677}})

    async def nothing_before(sid, when):
        return None

    imp3._get_before = nothing_before
    asyncio.run(imp3.async_run(now))
    assert cleared3 == []
    first = min(r["start"] for m, rows in added3 if m["statistic_id"] == "perific:energy_import_1"
                for r in rows)
    assert first == datetime(2026, 11, 1, 9, tzinfo=UTC)


# --- rebuild only after a successful fetch; whole-hour cap ---

def test_rebuild_does_not_clear_when_perific_is_down():
    store = FakeStore()
    now = datetime(2026, 11, 20, 15, 30, tzinfo=UTC)
    imp, _, cleared = _em1_importer(store)

    async def down(*args):
        raise RuntimeError("perific down")

    imp._hub.get_phase_data = down
    asyncio.run(imp.async_run(now))
    assert cleared == []  # history kept while nothing could be fetched
    imp2, _, cleared2 = _em1_importer(store)
    asyncio.run(imp2.async_run(now))
    assert len(cleared2) == 1  # retried, and cleared once fetching works


def test_em1_garbage_hour_is_dropped_as_a_whole():
    # 3 x 45 kWh: each phase under 50 kWh, the hour far above it.
    d = _data(iavg=[195.0, 195.0, 195.0], uavg=[230, 230, 230])
    assert em1_hour_kwh(d, "import") is None
    assert em1_hour_kwh(d, "import_l1") is None


# --- calibration periods (#18) ---

from perific_integration.energy_statistics import calibration_periods  # noqa: E402

IMPORT_ID = "perific:energy_import_1"


def test_calibration_periods_accept_the_old_single_calibration():
    assert calibration_periods({"scale": 1.1, "offset": 0.5}) == [(None, 1.1, 0.5)]
    assert calibration_periods([
        {"from": "2026-11-10", "scale": 2.0, "offset": 0.0},
        {"from": None, "scale": 1.1, "offset": 0.5},
    ]) == [(None, 1.1, 0.5), ("2026-11-10", 2.0, 0.0)]
    assert calibration_periods(None) == []
    assert calibration_periods([{"from": "garbage", "scale": 1}, "x"]) == []


def _period_importer(store, periods, before=None, fail_on_call=None):
    """EM1 importer with calibration periods and a fake recorder that keeps
    every row (like the real one): get_last is the newest stored row and
    get_before the newest row before a time. `before` overrides the latter;
    `fail_on_call` makes that Perific call (1-based) fail."""
    imp, added, cleared = _em1_importer(store, calibration={"1": periods} if periods else None)
    asked = []
    db = store.__dict__.setdefault("db", {})  # sid -> {start: (state, sum)}

    def add(metadata, rows):
        added.append((metadata, rows))
        table = db.setdefault(metadata["statistic_id"], {})
        for r in rows:
            table[r["start"]] = (r.get("state"), r["sum"])

    def clear(ids):
        cleared.append(sorted(ids))
        for sid in ids:
            db.pop(sid, None)

    async def get_last(sid):
        table = db.get(sid) or {}
        if not table:
            return None
        start = max(table)
        return (start, *table[start])

    async def get_before(sid, when):
        asked.append((sid, when))
        if before is not None:
            return before
        earlier = [t for t in (db.get(sid) or {}) if t < when]
        if not earlier:
            return None
        start = max(earlier)
        return (start, *db[sid][start])

    imp._add, imp._clear, imp._get_last, imp._get_before = add, clear, get_last, get_before
    if fail_on_call is not None:
        fetch, calls = imp._hub.get_phase_data, []

        async def flaky(*args):
            calls.append(args)
            if len(calls) == fail_on_call:
                raise RuntimeError("perific down")
            return await fetch(*args)

        imp._hub.get_phase_data = flaky
    return imp, added, cleared, asked


def _stored_sums(store, sid=IMPORT_ID):
    table = store.db.get(sid) or {}
    return [table[t][1] for t in sorted(table)]


def _steps(sums):
    return [round(b - a, 6) for a, b in zip([0.0] + sums, sums)]


def _import_rows(added):
    return sorted((r["start"], r["sum"]) for m, rows in added
                  if m["statistic_id"] == IMPORT_ID for r in rows)


CAL_NOW = datetime(2026, 11, 20, 15, 30, tzinfo=UTC)
RAW = 0.69  # 3 x 1 A x 230 V for an hour


def _settled_store(periods=None):
    store = FakeStore()
    imp, *_ = _period_importer(store, periods)
    asyncio.run(imp.async_run(CAL_NOW))
    return store


def test_calibration_from_a_date_rebuilds_only_from_that_date():
    store = _settled_store()
    base = (datetime(2026, 11, 9, 9, tzinfo=UTC), None, 6.21)  # 9 hours x 0.69
    imp, added, cleared, asked = _period_importer(
        store, [{"from": "2026-11-10", "scale": 2.0, "offset": 0.0}], before=base)
    asyncio.run(imp.async_run(CAL_NOW))
    assert cleared == []  # nothing deleted
    rows = _import_rows(added)
    # Local midnight 2026-11-10 in Stockholm is 23:00 UTC the day before.
    assert asked[0] == (IMPORT_ID, datetime(2026, 11, 9, 23, tzinfo=UTC))
    assert rows[0][0] == datetime(2026, 11, 10, 9, tzinfo=UTC)
    assert abs(rows[0][1] - (6.21 + 2 * RAW)) < 1e-9  # continues from the stored sum
    assert len(rows) == 10  # 10th..19th
    # Applied: the next run does nothing more.
    imp2, added2, cleared2, asked2 = _period_importer(
        store, [{"from": "2026-11-10", "scale": 2.0, "offset": 0.0}], before=base)
    asyncio.run(imp2.async_run(CAL_NOW))
    assert asked2 == [] and _import_rows(added2) == []


def test_each_hour_uses_the_period_in_effect():
    store = FakeStore()
    imp, added, _, _ = _period_importer(store, [
        {"from": None, "scale": 1.0, "offset": 0.0},
        {"from": "2026-11-10", "scale": 2.0, "offset": 0.0},
    ])
    asyncio.run(imp.async_run(CAL_NOW))
    rows = _import_rows(added)
    sums = [s for _, s in rows]
    steps = [round(b - a, 6) for a, b in zip([0.0] + sums, sums)]
    assert steps[:9] == [RAW] * 9  # 1st..9th: no calibration
    assert steps[9:] == [round(2 * RAW, 6)] * 10  # from the 10th: scale 2


def test_calibration_from_the_beginning_rebuilds_all_without_clearing():
    store = _settled_store()
    imp, added, cleared, asked = _period_importer(
        store, [{"from": None, "scale": 2.0, "offset": 0.0}], before=None)
    asyncio.run(imp.async_run(CAL_NOW))
    assert cleared == []
    rows = _import_rows(added)
    assert rows[0][0] == datetime(2026, 11, 1, 9, tzinfo=UTC)
    assert abs(rows[-1][1] - 19 * 2 * RAW) < 1e-9


def test_removing_a_period_rebuilds_from_its_date():
    periods = [{"from": "2026-11-10", "scale": 2.0, "offset": 0.0}]
    store = _settled_store(periods)
    base = (datetime(2026, 11, 9, 9, tzinfo=UTC), None, 6.21)
    imp, added, _, asked = _period_importer(store, None, before=base)
    asyncio.run(imp.async_run(CAL_NOW))
    assert asked[0][1] == datetime(2026, 11, 9, 23, tzinfo=UTC)
    rows = _import_rows(added)
    assert abs(rows[-1][1] - (6.21 + 10 * RAW)) < 1e-9


def test_partial_rebuild_is_retried_when_perific_fails():
    store = _settled_store()
    periods = [{"from": "2026-11-10", "scale": 2.0, "offset": 0.0}]
    base = (datetime(2026, 11, 9, 9, tzinfo=UTC), None, 6.21)
    imp, _, _, _ = _period_importer(store, periods, before=base)

    async def down(*args):
        raise RuntimeError("perific down")

    imp._hub.get_phase_data = down
    asyncio.run(imp.async_run(CAL_NOW))
    imp2, added2, _, asked2 = _period_importer(store, periods, before=base)
    asyncio.run(imp2.async_run(CAL_NOW))
    assert asked2 and len(_import_rows(added2)) == 10


def test_upgrade_from_a_single_calibration_rebuilds_nothing():
    """1.6/1.7 stored a signature with the calibration in it; upgrading keeps
    the history as it is."""
    from perific_integration.energy_statistics import EM1_METHOD_VERSION

    old_args = {"voltage": 230.0, "l4_factor": 1, "has_production": False,
                "calibration": (1.077, 0.677)}
    store = FakeStore({"scanned_to": {}, "has_rows": [],
                       "em1_signature": {"1": f"v{EM1_METHOD_VERSION}:{sorted(old_args.items())}"}})
    last = {IMPORT_ID: (datetime(2026, 11, 19, 9, tzinfo=UTC), None, 10.0)}
    imp, added, cleared, asked = _period_importer(store, {"scale": 1.077, "offset": 0.677})

    async def get_last(sid):
        return last.get(sid, (datetime(2026, 11, 19, 9, tzinfo=UTC), None, 1.0))

    imp._get_last = get_last
    asyncio.run(imp.async_run(CAL_NOW))
    assert cleared == [] and asked == [] and _import_rows(added) == []



# --- review findings on calibration periods ---

def test_hours_before_the_first_dated_calibration_keep_the_raw_estimate():
    """A first calibration from a date (the default: today) must not drop the
    hours before it, e.g. when a full rebuild imports everything again."""
    store = FakeStore()
    imp, *_ = _period_importer(store, [{"from": "2026-11-10", "scale": 2.0, "offset": 0.0}])
    asyncio.run(imp.async_run(CAL_NOW))
    steps = _steps(_stored_sums(store))
    assert steps == [RAW] * 9 + [round(2 * RAW, 6)] * 10


def test_removing_the_first_period_keeps_the_sum_continuous():
    periods = [{"from": None, "scale": 0.5, "offset": 0.0},
               {"from": "2026-11-10", "scale": 2.0, "offset": 0.0}]
    store = _settled_store(periods)
    imp, *_ = _period_importer(store, periods[1:])
    asyncio.run(imp.async_run(CAL_NOW))
    assert _steps(_stored_sums(store)) == [RAW] * 9 + [round(2 * RAW, 6)] * 10


def _clean(periods):
    store = FakeStore()
    imp, *_ = _period_importer(store, periods)
    asyncio.run(imp.async_run(CAL_NOW))
    return _stored_sums(store)


def test_interrupted_rebuild_then_reverted_leaves_no_mixed_history():
    """Rebuild from the 2nd is cut short (Perific fails on the 2nd chunk), then
    the user removes the calibration again: everything must be consistent."""
    store = _settled_store()
    dated = [{"from": "2026-11-02", "scale": 2.0, "offset": 0.0}]
    imp, *_ = _period_importer(store, dated, fail_on_call=2)
    asyncio.run(imp.async_run(CAL_NOW))
    assert _stored_sums(store) != _clean(None)  # half rewritten
    imp2, *_ = _period_importer(store, None)
    asyncio.run(imp2.async_run(CAL_NOW))
    assert _stored_sums(store) == _clean(None)


def test_interrupted_rebuild_then_moved_later_leaves_no_mixed_history():
    store = _settled_store()
    imp, *_ = _period_importer(store, [{"from": "2026-11-02", "scale": 2.0, "offset": 0.0}],
                               fail_on_call=2)
    asyncio.run(imp.async_run(CAL_NOW))
    later = [{"from": "2026-11-15", "scale": 2.0, "offset": 0.0}]
    imp2, *_ = _period_importer(store, later)
    asyncio.run(imp2.async_run(CAL_NOW))
    assert _stored_sums(store) == _clean(later)


def test_interrupted_rebuild_resumes_where_it_stopped():
    store = _settled_store()
    dated = [{"from": "2026-11-02", "scale": 2.0, "offset": 0.0}]
    imp, *_ = _period_importer(store, dated, fail_on_call=2)
    asyncio.run(imp.async_run(CAL_NOW))
    imp2, _, _, _ = _period_importer(store, dated)
    asyncio.run(imp2.async_run(CAL_NOW))
    # The first chunk (the 2nd..8th) was done; the retry starts after it.
    first_fetch = imp2._hub.calls[0][0]
    assert first_fetch.startswith("2026-11-09")
    assert _stored_sums(store) == _clean(dated)
