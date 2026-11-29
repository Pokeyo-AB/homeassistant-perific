# Energy Statistics Backfill Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Import the Perific meter's hourly kWh counter (`hwi`/`hwo`) into external long-term statistics, backfilled from the device's first data and topped up hourly.

**Architecture:** A pure module turns hourly Perific rows into statistic rows (deltas → running sum). An async importer per device reads the last imported row, fetches the missing hours in 7-day chunks through the hub, and calls `async_add_external_statistics`. `__init__.py` runs it once after setup and then every hour.

**Tech Stack:** Home Assistant custom integration (Python 3.13), pydantic v2, aiohttp, recorder statistics API.

**Spec:** `docs/superpowers/specs/2026-11-29-energy-statistics-backfill-design.md`

## Global Constraints

- Statistic ids: `perific:energy_import_<item_id>` and `perific:energy_export_<item_id>`.
- Metadata: `source: "perific"`, `unit_of_measurement: "kWh"`, `unit_class: "energy"`, `has_sum: True`, `mean_type: StatisticMeanType.NONE`, names `Perific <device name> energy import` / `Perific <device name> energy export`. Do not pass `has_mean` (removed in HA 2026.4).
- API: `PUT /getphasedata` with `{"ItemId", "StartTime", "EndTime", "Resolution": "Hour", "GroupBy": "Day", "TimeZone"}`; times as ISO strings with offset; chunks of 7 days.
- Each hourly row's `hwi` is the counter at the **end** of that hour; row `start` is the hour's start.
- `sum` never decreases. A decrease in `hwi` is a counter reset: add the new `hwi`.
- Never import the running hour: only rows whose `start + 1h <= now`.
- Devices whose rows carry no `hwi` (packet v2) get no statistic; `hwo` likewise for export.
- Manifest version `1.2.0`; add `"recorder"` to `dependencies`.
- No new pip dependencies.

## Review Focus

- DST end (last Sunday of October): Perific returns the 02:00 local hour twice with the same naive `ts` → must become two distinct UTC hours (fold=0 then fold=1), no duplicate rows. Test in Task 2.
- Gaps (hours missing, or `hwi` null): the next present hour's delta spans the gap; sum never decreases. Test in Task 2.
- Counter reset / meter swap (`hwi` drops): sum continues upward. Test in Task 2.
- Token expiry during a long first backfill: hub re-authenticates and the chunk is retried once; on failure the run stops, rows already imported stay, and the next hourly run continues from the last row. Test in Task 1 (re-auth) and Task 3 (stop-and-continue).
- Two overlapping runs (startup run still backfilling when the hourly timer fires): the second run is skipped. Test in Task 3.

---

### Task 1: Fetch hourly phase data

**Files:**
- Modify: `perific/client.py` (add model + method), `perific/__init__.py` (export), `hub.py` (wrapper)
- Test: `tests/test_client.py`

**Interfaces:**
- Produces:
  - `class PhaseDataPoint(BaseModel): ts: str; data: ItemPacketData` (aliases `ts`, `data`)
  - `ItemPacketData` gains `hwpi: Optional[List[float]]`, `hwpo: Optional[List[float]]`
  - `Client.getPhaseData(token: str, item_id: int, start: str, end: str, time_zone: str, resolution: str = "Hour") -> list[PhaseDataPoint]` — flattens `[{"dt":..., "data":[points]}]` groups in order; raises `AuthenticationError` on 401.
  - `Hub.get_phase_data(item_id: int, start: str, end: str, time_zone: str) -> list[PhaseDataPoint]` — on `AuthenticationError` re-authenticates once and retries; other errors propagate (the importer decides).

- [ ] **Step 1: Write failing tests** `test_get_phase_data_flattens_groups` (two `dt` groups with 2 and 1 points → 3 `PhaseDataPoint`s in order, first `.data.hwi == 123082.014`, `.ts == "2026-10-15T00:00:00"`) and `test_get_phase_data_unauthorized` (401 → `AuthenticationError`), mocking `aiohttp.ClientSession.put` like the existing tests.
- [ ] **Step 2: Run** `venv/bin/python -m pytest tests/test_client.py -q` if pytest is present, else run the test file's functions via `venv/bin/python -c "import asyncio, tests.test_client as t; asyncio.run(t.test_get_phase_data_flattens_groups())"`. Expected: fails (no `getPhaseData`).
- [ ] **Step 3: Implement** the model fields, `Client.getPhaseData`, export it, and `Hub.get_phase_data`.
- [ ] **Step 4: Run tests.** Expected: pass, existing tests still pass.
- [ ] **Step 5: Commit** `feat(client): fetch hourly phase data`.

### Task 2: Build statistic rows (pure)

**Files:**
- Create: `energy_statistics.py`
- Test: `tests/test_energy_statistics.py` (plain functions plus an `if __name__ == "__main__":` runner, so it runs without pytest)

**Interfaces:**
- Consumes: `PhaseDataPoint` (Task 1).
- Produces:
  - `hourly_counter(points: list[PhaseDataPoint], field: str, tz: ZoneInfo) -> list[tuple[datetime, float]]` — `(start_utc, counter)` per point with a non-null `field` (`"hwi"`/`"hwo"`), in input order; naive local `ts` → aware UTC; a repeated naive `ts` directly after itself gets `fold=1`.
  - `build_rows(counter: list[tuple[datetime, float]], last_state: float | None, last_sum: float | None, now: datetime) -> list[dict]` — dicts `{"start": datetime, "state": float, "sum": float}`; drops rows with `start + 1h > now`; with no `last_state` the first row gets `sum = 0.0` (baseline).

- [ ] **Step 1: Write failing tests:**
  - `test_deltas_accumulate`: counters 100.0, 101.5, 103.0 from no history → sums `[0.0, 1.5, 3.0]`, states equal counters.
  - `test_continues_from_last`: `last_state=100.0, last_sum=50.0`, counters 101.0, 102.5 → sums `[51.0, 52.5]`.
  - `test_gap_spans`: hours 00:00 (100.0) and 03:00 (106.0) only → second sum `6.0`.
  - `test_reset_never_decreases`: 100.0, 101.0, then 0.4 → sums `[0.0, 1.0, 1.4]`.
  - `test_null_hwi_skipped`: middle point with `hwi=None` is absent from `hourly_counter`.
  - `test_running_hour_excluded`: `now = 10:30 UTC`, rows at 09:00 and 10:00 UTC → only 09:00 kept.
  - `test_dst_repeated_hour`: naive ts `2025-10-26T01:00`, `02:00`, `02:00`, `03:00` Europe/Stockholm → four distinct UTC starts `2025-10-25T23:00Z, 2025-10-26T00:00Z, 2025-10-26T01:00Z, 2025-10-26T02:00Z`.
  - `test_spring_forward`: `2026-03-29T01:00`, `03:00` → UTC `00:00Z`, `01:00Z` (consecutive).
- [ ] **Step 2: Run** `venv/bin/python tests/test_energy_statistics.py`. Expected: ImportError/failures.
- [ ] **Step 3: Implement** both functions in `energy_statistics.py` (no Home Assistant imports in this part).
- [ ] **Step 4: Run tests.** Expected: all pass.
- [ ] **Step 5: Commit** `feat: build hourly energy statistic rows`.

### Task 3: Import into the recorder

**Files:**
- Modify: `energy_statistics.py` (async importer), `coordinator.py` (`Device` gains `creation_time: str | None`, `time_zone: str | None`, filled from `Item`)
- Test: `tests/test_energy_statistics.py`

**Interfaces:**
- Consumes: `Hub.get_phase_data` (Task 1), `hourly_counter`, `build_rows` (Task 2).
- Produces:
  - `statistic_id(kind: str, item_id: int) -> str` → `f"perific:energy_{kind}_{item_id}"`, `kind` in `"import"|"export"`.
  - `class EnergyStatisticsImporter:` `__init__(self, hass, hub: Hub, devices: list[Device])`; `async def async_run(self, now: datetime | None = None) -> None` — skips if a run is in progress (an `asyncio.Lock` checked with `locked()`); for each `Device` with `type == "Phase"`: read last row of both ids via `get_instance(hass).async_add_executor_job(get_last_statistics, hass, 1, sid, True, {"state", "sum"})`; start = last start + 1h, else `creation_time` (local, device tz) floored to the hour; fetch 7-day chunks until `now`; per chunk build rows for `hwi` and `hwo` and call `async_add_external_statistics` per kind when rows exist, carrying `last_state`/`last_sum` forward between chunks; on any fetch error log a warning and stop this device's run.
- Testable seam: `async_run` takes the recorder calls through two injectable callables (`self._get_last`, `self._add`) defaulting to the real ones.

- [ ] **Step 1: Write failing tests** with a fake hub and fake `_get_last`/`_add`:
  - `test_first_run_backfills_from_creation`: no last row, creation `2026-11-01T10:20:00`, fake hub returns 3 hours → `_add` called once for `import` with 3 rows, sums `[0, d1, d1+d2]`, metadata `statistic_id == "perific:energy_import_1"`, `source == "perific"`, `unit_of_measurement == "kWh"`; export not added when `hwo` absent.
  - `test_resumes_after_last_row`: last row start `T`, state 100, sum 50 → first requested `StartTime` is `T+1h`, first sum `50 + (hwi-100)`.
  - `test_fetch_error_stops_and_keeps_imported`: chunk 2 raises → chunk 1 rows were added, no exception escapes.
  - `test_overlapping_run_skipped`: start a run that blocks in the fake hub, start a second → second returns immediately without calling the hub.
  - `test_v2_device_creates_nothing`: rows without `hwi`/`hwo` → `_add` never called.
- [ ] **Step 2: Run** `venv/bin/python tests/test_energy_statistics.py`. Expected: failures.
- [ ] **Step 3: Implement** `statistic_id`, `EnergyStatisticsImporter`, and the `Device` fields.
- [ ] **Step 4: Run tests.** Expected: pass.
- [ ] **Step 5: Commit** `feat: import Perific energy into long-term statistics`.

### Task 4: Wire up, release metadata, docs

**Files:**
- Modify: `__init__.py`, `manifest.json`, `README.md`

**Interfaces:**
- Consumes: `EnergyStatisticsImporter` (Task 3).

- [ ] **Step 1:** In `async_setup_entry`, after platforms are forwarded: create the importer, start `importer.async_run()` with `entry.async_create_background_task(hass, ..., "perific_energy_statistics")`, and register `async_track_time_interval(hass, importer.async_run, timedelta(hours=1))` with `entry.async_on_unload(...)`.
- [ ] **Step 2:** `manifest.json`: `"version": "1.2.0"`, `"dependencies": ["recorder"]`.
- [ ] **Step 3:** README: a short "Energy dashboard" section — use `Perific <device> energy import` as the grid consumption source; first start backfills history and can take a few minutes.
- [ ] **Step 4: Verify** the package imports with HA: `venv/bin/python -I -c` loading the package as in the earlier check (spec_from_file_location on `__init__.py`), and `python3 -I -c "import json; json.load(open('manifest.json'))"`. Run both test files. Expected: no errors.
- [ ] **Step 5: Commit** `feat: run the energy import hourly; v1.2.0`.

### Task 5: Release and roll out (operator task, not code)

- [ ] Push `main`, publish GitHub release `v1.2.0`.
- [ ] Marketplace: `update_information` then download `v1.2.0`; restart Home Assistant.
- [ ] Wait for the first run; check `perific:energy_import_1743090273405` exists and October 2026 sums to 1,073 kWh (±1).
- [ ] Energy dashboard: set the grid source to `perific:energy_import_1743090273405`.
