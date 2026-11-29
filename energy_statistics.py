"""Copy the Perific meter's hourly energy into long-term statistics.

Total import/export come from the meter's kWh counters (hwi/hwo), per-phase
import from the hourly per-phase amounts (hwpi). The pure helpers
(hourly_counter, hourly_amounts, build_rows, build_amount_rows) do not
import Home Assistant, so they can be tested on their own.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from .perific import PhaseDataPoint

HOUR = timedelta(hours=1)
# A drop below this share of the previous reading is a counter reset (as HA's
# total_increasing sensors do); smaller dips are glitches and count as zero.
RESET_RATIO = 0.9


def hourly_counter(
    points: list[PhaseDataPoint],
    field: str,
    tz: ZoneInfo,
    window_start: datetime | None = None,
) -> list[tuple[datetime, float]]:
    """Return (hour start in UTC, counter) for points that carry `field`.

    Perific fills hours it has no data for with 0, so 0 counts as missing (the
    Perific web app skips zero readings the same way). Perific timestamps are local wall time without an offset. When clocks go
    back, the repeated hour comes twice with the same timestamp; the second
    one is the later (standard time) hour. When the fetch window starts at
    that later hour (`window_start`), a lone repeated row is the later one.
    """
    return [
        (start, value)
        for start, value in _hourly_values(points, tz, window_start, lambda d: getattr(d, field, None))
        if value > 0
    ]


def hourly_amounts(
    points: list[PhaseDataPoint],
    field: str,
    index: int,
    tz: ZoneInfo,
    window_start: datetime | None = None,
) -> list[tuple[datetime, float]]:
    """Return (hour start in UTC, kWh in that hour) from a per-phase list field.

    Unlike counters, 0 is a real value here (no draw on that phase).
    """

    def value_of(data):
        values = getattr(data, field, None)
        if not values or len(values) <= index:
            return None
        return values[index]

    return [
        (start, value)
        for start, value in _hourly_values(points, tz, window_start, value_of)
        if value >= 0
    ]


def _hourly_values(points, tz, window_start, value_of) -> list[tuple[datetime, float]]:
    """Map Perific rows to (hour start in UTC, value), skipping missing values."""
    result: list[tuple[datetime, float]] = []
    seen: set[datetime] = set()
    previous_naive: datetime | None = None
    if window_start is not None:
        local_start = window_start.astimezone(tz)
        if local_start.fold == 1:
            naive_start = local_start.replace(tzinfo=None, fold=0)
            # Only a lone row for the repeated hour is the later one; if the API
            # returned both, the normal first/second order applies.
            if sum(1 for p in points if p.ts and datetime.fromisoformat(p.ts) == naive_start) == 1:
                previous_naive = naive_start
    for point in points:
        naive = datetime.fromisoformat(point.ts)
        fold = 1 if naive == previous_naive else 0
        previous_naive = naive
        value = value_of(point.data)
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
    a drop below RESET_RATIO of the previous reading is a reset (the new
    reading counts in full); a smaller dip counts as zero and the previous
    reading stays the reference.
    Without history the first row is the baseline (sum 0). The running hour
    is never included.
    """
    rows: list[dict] = []
    previous = last_state
    total = last_sum or 0.0
    for start, value in counter:
        if start + HOUR > now:
            break
        if previous is None or value >= previous:
            if previous is not None:
                total += value - previous
            previous = value
        elif value < RESET_RATIO * previous:
            total += value
            previous = value
        rows.append({"start": start, "state": value, "sum": total})
    return rows


def build_amount_rows(
    amounts: list[tuple[datetime, float]],
    last_sum: float | None,
    now: datetime,
) -> list[dict]:
    """Statistic rows from per-hour amounts: the sum adds each hour's kWh.

    The running hour is never included.
    """
    rows: list[dict] = []
    total = last_sum or 0.0
    for start, amount in amounts:
        if start + HOUR > now:
            break
        total += amount
        rows.append({"start": start, "sum": total})
    return rows


# ---------------------------------------------------------------------------
# Import into Home Assistant's long-term statistics
# ---------------------------------------------------------------------------
import asyncio  # noqa: E402
from dataclasses import dataclass  # noqa: E402
import logging  # noqa: E402
from collections.abc import Awaitable, Callable  # noqa: E402

_LOGGER = logging.getLogger(__name__)

DEFAULT_TIME_ZONE = "Europe/Stockholm"
# Pause between API calls when a run needs several (the first backfill), to go
# easy on the Perific servers. An hourly run makes one call and never pauses.
BACKFILL_PAUSE = 1.0
# Scan marks stay this far behind the newest complete hour (see _import_device).
SCAN_LOOKBACK = timedelta(hours=24)
# Fallback start when a device reports no creation time.
FALLBACK_HISTORY = timedelta(days=30)


@dataclass(frozen=True)
class Kind:
    """One statistic per device.

    field "hwi"/"hwo": a meter counter; with index: a per-phase amount (hwpi);
    field "em1": an amount worked out by em1_hour_kwh for first-gen devices.
    """

    key: str  # part of the statistic id
    label: str  # part of the statistic name
    field: str
    index: int | None = None  # set for per-phase list fields


KINDS = (
    Kind("import", "import", "hwi"),
    Kind("export", "export", "hwo"),
    Kind("import_l1", "import L1", "hwpi", 0),
    Kind("import_l2", "import L2", "hwpi", 1),
    Kind("import_l3", "import L3", "hwpi", 2),
)

# First-generation (EM1) devices have no meter counter. Their energy is worked
# out the way the Perific app does it: hourly average current x voltage (the
# measured voltage, else the voltage in the device settings, else 230 V), or,
# with an optical sensor on the meter's LED, its watt-second counter. L4
# (production) uses the multiply factor of the settings' "1P" node.
KINDS_EM1 = (
    Kind("import", "import", "em1"),
    Kind("export", "export", "em1"),
    Kind("import_l1", "import L1", "em1"),
    Kind("import_l2", "import L2", "em1"),
    Kind("import_l3", "import L3", "em1"),
)
NOMINAL_VOLTAGE = 230.0


def kinds_for(device) -> tuple[Kind, ...]:
    """The statistics a device gets, by model."""
    from .const import LEGACY_SUB_TYPES

    if getattr(device, "item_sub_type", None) in LEGACY_SUB_TYPES:
        return KINDS_EM1
    return KINDS


def em1_settings(user_settings) -> tuple[float, float]:
    """(voltage, L4 multiply factor) from a first-gen device's settings.

    As the Perific app reads them: phase.voltage (230 if unset), and the
    multiply factor of the "1P" node when the phase type includes "1P".
    """
    def number(value):
        ok = isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
        return value if ok else None

    phase = user_settings.get("phase") if isinstance(user_settings, dict) else None
    if not isinstance(phase, dict):
        return NOMINAL_VOLTAGE, 1
    voltage = number(phase.get("voltage")) or NOMINAL_VOLTAGE
    l4_factor = 1
    if "1P" in str(phase.get("type") or ""):
        nodes = phase.get("nodelist") if isinstance(phase.get("nodelist"), list) else []
        node = next((n for n in nodes if isinstance(n, dict) and n.get("type") == "1P"), None)
        l4_factor = number(node.get("multiplyfactor") if node else None) or 1
    return voltage, l4_factor


def _em1_phase_kwh(data, channel: int, voltage: float = NOMINAL_VOLTAGE) -> float | None:
    """kWh in one hour on a channel: average current (A) x voltage / 1000.

    The measured voltage wins when the device reports one.
    """
    currents = data.iavg
    if not currents or len(currents) <= channel or currents[channel] is None:
        return None
    voltages = data.uavg or []
    volt = next(
        (v for v in (voltages[channel] if len(voltages) > channel else None,
                     voltages[0] if voltages else None) if v and v > 0),
        voltage,
    )
    return currents[channel] * volt / 1000


def em1_hour_kwh(
    data, kind_key: str, voltage: float = NOMINAL_VOLTAGE, l4_factor: float = 1
) -> float | None:
    """Energy of one hourly EM1 row for a statistic, or None if unknown.

    L4 (channel 4) is production, so it becomes export (times its factor).
    """
    if kind_key == "import":
        # A zero/empty optical counter means no optical sensor reading.
        eye_max = (data.eyeemax or [None])[0]
        eye_min = (data.eyeemin or [None])[0]
        if eye_max and eye_min is not None:
            delta = eye_max - eye_min
            return delta / 1000 / 3600 if delta >= 0 else None
        phases = [p for p in (_em1_phase_kwh(data, c, voltage) for c in range(3)) if p is not None]
        return sum(phases) if phases else None
    if kind_key == "export":
        l4 = _em1_phase_kwh(data, 3, voltage)
        return None if l4 is None else l4 * l4_factor
    if kind_key.startswith("import_l"):
        return _em1_phase_kwh(data, int(kind_key[-1]) - 1, voltage)
    return None


LastRow = tuple[datetime, float, float] | None


def _mark_key(kind: Kind, item_id: int) -> str:
    """Scan-mark key. EM1 statistics have their own: 1.4.0 scanned EM1
    devices with the counter statistics, found nothing and stored marks
    under the plain ids, which must not stop the EM1 backfill."""
    sid = statistic_id(kind.key, item_id)
    return f"{sid}@em1" if kind.field == "em1" else sid


def statistic_id(kind: str, item_id: int) -> str:
    """External statistic id, e.g. perific:energy_import_1743090273405."""
    return f"perific:energy_{kind}_{item_id}"


def _metadata(kind: Kind, device) -> dict:
    from homeassistant.components.recorder.models import (
        StatisticMeanType,
        StatisticMetaData,
    )

    metadata = {
        "statistic_id": statistic_id(kind.key, device.id),
        "source": "perific",
        "name": f"Perific {device.name} energy {kind.label}",
        "unit_of_measurement": "kWh",
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
    }
    # unit_class is newer than HA 2025.4, whose recorder rejects unknown keys.
    if "unit_class" in StatisticMetaData.__annotations__:
        metadata["unit_class"] = "energy"
    return metadata


class EnergyStatisticsImporter:
    """Backfill and top up hourly energy statistics for Perific devices."""

    def __init__(
        self,
        hass,
        hub,
        devices: list,
        get_last: Callable[[str], Awaitable[LastRow]] | None = None,
        add: Callable[[dict, list[dict]], None] | None = None,
        chunk: timedelta = timedelta(days=7),
        store=None,
    ) -> None:
        self._hass = hass
        self._hub = hub
        self._devices = devices
        self._get_last = get_last or self._recorder_get_last
        self._add = add or self._recorder_add
        self._chunk = chunk
        self._lock = asyncio.Lock()
        self._sleep = asyncio.sleep
        # statistic id -> first hour not yet scanned. Stored (Home Assistant
        # Store) so that a statistic a device never reports, or stopped
        # reporting, is not fetched from the start every hour or restart,
        # while a newly added statistic is backfilled once.
        self._store = store
        self._scanned_to: dict[str, datetime] | None = None
        # Statistics that have had rows imported; one of these with no stored
        # rows was deleted by the user and is rebuilt from the start.
        self._has_rows: set[str] = set()

    async def _load_scanned(self) -> dict[str, datetime]:
        if self._scanned_to is None:
            data = (await self._store.async_load() if self._store else None) or {}
            self._scanned_to = {}
            for sid, ts in (data.get("scanned_to") or {}).items():
                try:
                    self._scanned_to[sid] = datetime.fromisoformat(ts)
                except (TypeError, ValueError):
                    _LOGGER.debug("Ignoring bad scan mark %r for %s", ts, sid)
            self._has_rows = set(data.get("has_rows") or [])
        return self._scanned_to

    async def _save_scanned(self) -> None:
        if self._store and self._scanned_to is not None:
            await self._store.async_save(
                {
                    "scanned_to": {sid: ts.isoformat() for sid, ts in self._scanned_to.items()},
                    "has_rows": sorted(self._has_rows),
                }
            )

    async def async_run(self, now: datetime | None = None) -> None:
        """Import every complete hour not yet in the statistics."""
        if self._lock.locked():
            _LOGGER.debug("Energy statistics import already running; skipping")
            return
        async with self._lock:
            now = now or datetime.now(timezone.utc)
            for device in self._devices:
                if device.type != "Phase":
                    continue
                try:
                    await self._import_device(device, now)
                except Exception:  # noqa: BLE001 - one device must not stop the others
                    _LOGGER.exception(
                        "Perific energy import failed for %s; continuing next hour", device.name
                    )

    async def _import_device(self, device, now: datetime) -> None:
        tz = await self._time_zone(device)
        kinds = kinds_for(device)
        scanned = await self._load_scanned()
        first_hour = self._first_hour(device, tz, now)
        # kind key -> [last_start, last_state, last_sum]
        state: dict[str, list] = {}
        starts: list[datetime] = []
        # The running hour is never imported, so the next run fetches it again.
        complete_until = now.replace(minute=0, second=0, microsecond=0)
        for kind in kinds:
            sid = statistic_id(kind.key, device.id)
            last = await self._get_last(sid)
            state[kind.key] = list(last) if last else [None, None, None]
            has_stored_rows = bool(last and last[0] is not None)
            start = last[0] + HOUR if has_stored_rows else first_hour
            mark = scanned.get(_mark_key(kind, device.id))
            # The scan mark (kept a day behind) skips history that was already
            # scanned, so a statistic the device never reports or stopped
            # reporting is not refetched every hour. It is ignored when it is in
            # the future (wrong clock) and for a statistic that had rows but
            # has none now (deleted by the user), which is rebuilt.
            deleted = not has_stored_rows and sid in self._has_rows
            if mark is not None and mark <= complete_until and not deleted:
                start = max(start, mark)
            starts.append(start)
        fetch_from = min(starts)

        chunk_start = fetch_from
        try:
            while chunk_start + HOUR <= now:
                if chunk_start > fetch_from:
                    await self._sleep(BACKFILL_PAUSE)
                chunk_end = min(chunk_start + self._chunk, now)
                try:
                    points = await self._hub.get_phase_data(
                        device.id,
                        chunk_start.astimezone(tz).isoformat(),
                        chunk_end.astimezone(tz).isoformat(),
                        str(tz),
                    )
                except Exception as err:  # noqa: BLE001 - resume on the next run
                    _LOGGER.warning(
                        "Perific energy import for %s stopped at %s: %s; continuing next hour",
                        device.name, chunk_start, err,
                    )
                    return
                for kind in kinds:
                    if self._add_kind(device, kind, state, points, tz, chunk_start, now):
                        self._has_rows.add(statistic_id(kind.key, device.id))
                chunk_start = chunk_end
        finally:
            # Keep the mark a day behind, so data Perific delivers late for the
            # newest hours is still picked up by the next runs.
            reached = min(chunk_start, complete_until - SCAN_LOOKBACK)
            for kind in kinds:
                scanned[_mark_key(kind, device.id)] = reached
            await self._save_scanned()

    def _add_kind(self, device, kind: Kind, state, points, tz, chunk_start, now) -> bool:
        """Add this chunk's rows for one statistic; True if any were added."""
        last_start, last_state, last_sum = state[kind.key]
        is_counter = kind.index is None and kind.field != "em1"
        if kind.field == "em1":
            voltage, l4_factor = em1_settings(getattr(device, "user_settings", None))
            values = [
                (start, v)
                for start, v in _hourly_values(
                    points, tz, chunk_start,
                    lambda d: em1_hour_kwh(d, kind.key, voltage, l4_factor),
                )
                if v >= 0
            ]
        elif kind.index is None:
            values = hourly_counter(points, kind.field, tz, chunk_start)
        else:
            values = hourly_amounts(points, kind.field, kind.index, tz, chunk_start)
        values = [(start, v) for start, v in values if last_start is None or start > last_start]
        if is_counter:
            rows = build_rows(values, last_state, last_sum, now)
        else:
            rows = build_amount_rows(values, last_sum, now)
        if not rows:
            return False
        self._add(_metadata(kind, device), rows)
        last = rows[-1]
        state[kind.key] = [last["start"], last.get("state"), last["sum"]]
        return True

    @staticmethod
    async def _time_zone(device) -> ZoneInfo:
        # dt_util loads zone data off the event loop; ZoneInfo() would block it.
        from homeassistant.util import dt as dt_util

        name = device.time_zone or DEFAULT_TIME_ZONE
        tz = await dt_util.async_get_time_zone(name)
        if tz is None:
            _LOGGER.warning(
                "Unknown time zone %r for %s; using %s", name, device.name, DEFAULT_TIME_ZONE
            )
            tz = await dt_util.async_get_time_zone(DEFAULT_TIME_ZONE)
        return tz

    @staticmethod
    def _first_hour(device, tz: ZoneInfo, now: datetime) -> datetime:
        if device.creation_time:
            local = datetime.fromisoformat(device.creation_time)
            if local.tzinfo is None:
                local = local.replace(tzinfo=tz)
            return local.replace(minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        return (now - FALLBACK_HISTORY).replace(minute=0, second=0, microsecond=0)

    async def _recorder_get_last(self, sid: str) -> LastRow:
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import get_last_statistics

        result = await get_instance(self._hass).async_add_executor_job(
            get_last_statistics, self._hass, 1, sid, True, {"state", "sum"}
        )
        rows = result.get(sid)
        if not rows:
            return None
        row = rows[0]
        start = row["start"]
        if isinstance(start, (int, float)):
            start = datetime.fromtimestamp(start, timezone.utc)
        return start, row.get("state"), row.get("sum")

    def _recorder_add(self, metadata: dict, rows: list[dict]) -> None:
        from homeassistant.components.recorder.statistics import (
            async_add_external_statistics,
        )

        async_add_external_statistics(self._hass, metadata, rows)
