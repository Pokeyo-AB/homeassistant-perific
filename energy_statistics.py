"""Copy the Perific meter's hourly energy into long-term statistics.

Total import/export come from the meter's kWh counters (hwi/hwo), per-phase
import from the hourly per-phase amounts (hwpi). The pure helpers
(hourly_counter, hourly_amounts, build_rows, build_amount_rows) do not
import Home Assistant, so they can be tested on their own.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, cast
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.storage import Store

    from .coordinator import Device
    from .hub import Hub
    from .perific import PhaseDataPoint
    from .perific.client import ItemPacketData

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

    def value_of(data: ItemPacketData) -> float | None:
        values = getattr(data, field, None)
        if not values or len(values) <= index:
            return None
        result: float | None = values[index]
        return result

    return [
        (start, value)
        for start, value in _hourly_values(points, tz, window_start, value_of)
        if value >= 0
    ]


def _hourly_values(
    points: list[PhaseDataPoint],
    tz: ZoneInfo,
    window_start: datetime | None,
    value_of: Callable[[ItemPacketData], float | None],
) -> list[tuple[datetime, float]]:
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
) -> list[dict[str, Any]]:
    """Turn counter readings into statistic rows with a running sum.

    Each reading is the counter at the end of its hour. The sum only grows:
    a drop below RESET_RATIO of the previous reading is a reset (the new
    reading counts in full); a smaller dip counts as zero and the previous
    reading stays the reference.
    Without history the first row is the baseline (sum 0). The running hour
    is never included.
    """
    rows: list[dict[str, Any]] = []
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
) -> list[dict[str, Any]]:
    """Statistic rows from per-hour amounts: the sum adds each hour's kWh.

    The running hour is never included.
    """
    rows: list[dict[str, Any]] = []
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
# An hour above this is a garbage value (about 3 x 63 A at 250 V); it is dropped.
MAX_HOUR_KWH = 50.0
# Bump when the EM1 calculation changes: EM1 statistics are then rebuilt.
EM1_METHOD_VERSION = 2


def kinds_for(device: Device) -> tuple[Kind, ...]:
    """The statistics a device gets, by model."""
    from .const import LEGACY_SUB_TYPES

    if getattr(device, "item_sub_type", None) in LEGACY_SUB_TYPES:
        return KINDS_EM1
    return KINDS


def em1_settings(user_settings: Any) -> tuple[float, float, bool]:
    """(voltage, L4 multiply factor, has production) from a first-gen device's settings.

    As the Perific app reads them: phase.voltage (230 if unset), and, when the
    phase type includes "1P" (a production channel on L4), that node's
    multiply factor. Without "1P" the 4th channel is not production.
    """
    def number(value: Any) -> float | None:
        ok = isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
        return cast("float", value) if ok else None

    phase = user_settings.get("phase") if isinstance(user_settings, dict) else None
    if not isinstance(phase, dict):
        return NOMINAL_VOLTAGE, 1, False
    voltage = number(phase.get("voltage")) or NOMINAL_VOLTAGE
    l4_factor: float = 1
    has_production = "1P" in str(phase.get("type") or "")
    if has_production:
        nodelist = phase.get("nodelist")
        nodes = nodelist if isinstance(nodelist, list) else []
        node = next((n for n in nodes if isinstance(n, dict) and n.get("type") == "1P"), None)
        l4_factor = number(node.get("multiplyfactor") if node else None) or 1
    return voltage, l4_factor, has_production


def _em1_phase_kwh(data: ItemPacketData, channel: int, voltage: float = NOMINAL_VOLTAGE) -> float | None:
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


def _calibrate(raw: float, calibration: tuple[float, float]) -> float:
    """User calibration of an estimated hour: max(0, scale x raw - offset)."""
    scale, offset = calibration
    return max(0.0, scale * raw - offset)


def em1_hour_kwh(
    data: ItemPacketData,
    kind_key: str,
    voltage: float = NOMINAL_VOLTAGE,
    l4_factor: float = 1,
    has_production: bool = False,
    calibration: tuple[float, float] | None = None,
) -> float | None:
    """Energy of one hourly EM1 row for a statistic, or None if unknown.

    L4 is production (export, times its factor) only when the settings say
    so. Estimated import is calibrated (the phases in proportion, so they
    still add up); the optical sensor's real energy is not. Hours above
    MAX_HOUR_KWH are garbage and give None.
    """

    def capped(value: float | None) -> float | None:
        return None if value is None or value > MAX_HOUR_KWH else value

    if kind_key == "export":
        if not has_production:
            return None
        l4 = capped(_em1_phase_kwh(data, 3, voltage))
        return None if l4 is None else l4 * l4_factor

    phases = [_em1_phase_kwh(data, c, voltage) for c in range(3)]
    present = [p for p in phases if p is not None]
    raw_total = sum(present) if present else None
    if raw_total is not None and raw_total > MAX_HOUR_KWH:
        # A garbage hour: drop it whole rather than one phase of it.
        phases, raw_total = [None, None, None], None
    if kind_key == "import":
        # A zero/empty optical counter means no optical sensor reading.
        eye_max = (data.eyeemax or [None])[0]
        eye_min = (data.eyeemin or [None])[0]
        if eye_max and eye_min is not None:
            delta = eye_max - eye_min
            return capped(delta / 1000 / 3600) if delta >= 0 else None
        if raw_total is None:
            return None
        return _calibrate(raw_total, calibration) if calibration else raw_total
    if kind_key.startswith("import_l"):
        phase = phases[int(kind_key[-1]) - 1]
        if phase is None or not calibration:
            return phase
        return phase * _calibrate(raw_total, calibration) / raw_total if raw_total else 0.0
    return None


LastRow = tuple[datetime, float | None, float | None] | None

# A calibration period: (local date it applies from, or None for the very
# beginning; scale; offset).
Period = tuple[str | None, float, float]


def calibration_periods(raw: Any) -> list[Period]:
    """A device's calibration periods from the options, oldest first.

    Before 1.8 a device had one calibration ({"scale", "offset"}); it is the
    period from the beginning. Bad entries are skipped.
    """
    if isinstance(raw, Mapping):
        raw = [{"from": None, **raw}]
    if not isinstance(raw, list):
        return []
    periods: dict[str | None, Period] = {}
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        start = item.get("from")
        try:
            if start is not None:
                start = date.fromisoformat(str(start)).isoformat()
            period = (start, float(item.get("scale", 1.0)), float(item.get("offset", 0.0)))
        except (TypeError, ValueError):
            continue
        periods[start] = period
    return sorted(periods.values(), key=lambda p: "" if p[0] is None else p[0])


def _as_calibration(scale: float, offset: float) -> tuple[float, float] | None:
    return None if (scale, offset) == (1.0, 0.0) else (scale, offset)


def _last_row(row: Mapping[str, Any]) -> LastRow:
    """(start, state, sum) of a recorder statistics row."""
    start: Any = row["start"]
    if isinstance(start, (int, float)):  # a timestamp in newer Home Assistant
        start = datetime.fromtimestamp(start, timezone.utc)
    return start, row.get("state"), row.get("sum")


def _period_start(start: str | None, tz: ZoneInfo) -> datetime | None:
    """UTC start of a period: local midnight of its date."""
    if start is None:
        return None
    local = datetime.combine(date.fromisoformat(start), datetime.min.time(), tzinfo=tz)
    return local.astimezone(timezone.utc)


def _mark_key(kind: Kind, item_id: int) -> str:
    """Scan-mark key. EM1 statistics have their own: 1.4.0 scanned EM1
    devices with the counter statistics, found nothing and stored marks
    under the plain ids, which must not stop the EM1 backfill."""
    sid = statistic_id(kind.key, item_id)
    return f"{sid}@em1" if kind.field == "em1" else sid


def statistic_id(kind: str, item_id: int) -> str:
    """External statistic id, e.g. perific:energy_import_1743090273405."""
    return f"perific:energy_{kind}_{item_id}"


def _metadata(kind: Kind, device: Device) -> dict[str, Any]:
    from homeassistant.components.recorder.models import (
        StatisticMeanType,
        StatisticMetaData,
    )

    metadata: dict[str, Any] = {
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
        hass: HomeAssistant,
        hub: Hub,
        devices: list[Device] | Callable[[], list[Device]],
        get_last: Callable[[str], Awaitable[LastRow]] | None = None,
        get_before: Callable[[str, datetime], Awaitable[LastRow]] | None = None,
        add: Callable[[dict[str, Any], list[dict[str, Any]]], None] | None = None,
        chunk: timedelta = timedelta(days=7),
        store: Store[dict[str, Any]] | None = None,
        calibration: dict[str, Any] | None = None,
        clear: Callable[[list[str]], None] | None = None,
    ) -> None:
        self._hass = hass
        self._hub = hub
        self._devices = devices
        self._get_last = get_last or self._recorder_get_last
        # The last stored row before a time: the base for a partial rebuild.
        self._get_before = get_before or self._recorder_get_before
        self._add = add or self._recorder_add
        self._chunk = chunk
        self._lock = asyncio.Lock()
        # statistic id -> first hour not yet scanned. Stored (Home Assistant
        # Store) so that a statistic a device never reports, or stopped
        # reporting, is not fetched from the start every hour or restart,
        # while a newly added statistic is backfilled once.
        self._store = store
        self._scanned_to: dict[str, datetime] | None = None
        # Statistics that have had rows imported; one of these with no stored
        # rows was deleted by the user and is rebuilt from the start.
        self._has_rows: set[str] = set()
        # device id (str) -> calibration periods (see calibration_periods), from the options.
        self._calibration = calibration or {}
        # device id (str) -> the calibration periods its stored history was
        # calculated with; a difference rebuilds from the earliest changed date.
        self._applied: dict[str, list[Period]] = {}
        # device id (str) -> (recalculation start, reached so far) of a
        # calibration recalculation that has not finished yet. Stored, so it
        # resumes where it stopped and a later change cannot hide it.
        self._recalc: dict[str, tuple[datetime, datetime]] = {}
        self._clear = clear or self._recorder_clear
        # device id (str) -> how its EM1 statistics were last calculated.
        self._em1_signature: dict[str, str] = {}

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
            self._em1_signature = dict(data.get("em1_signature") or {})
            self._recalc = {}
            for k, v in (data.get("em1_recalc") or {}).items():
                try:
                    self._recalc[k] = (datetime.fromisoformat(v[0]), datetime.fromisoformat(v[1]))
                except (TypeError, ValueError, IndexError):
                    _LOGGER.debug("Ignoring bad recalculation mark %r for %s", v, k)
            self._applied = {
                k: calibration_periods([{"from": p[0], "scale": p[1], "offset": p[2]} for p in v])
                for k, v in (data.get("em1_calibration") or {}).items()
                if isinstance(v, list)
            }
        return self._scanned_to

    async def _save_scanned(self) -> None:
        if self._store and self._scanned_to is not None:
            await self._store.async_save(
                {
                    "scanned_to": {sid: ts.isoformat() for sid, ts in self._scanned_to.items()},
                    "has_rows": sorted(self._has_rows),
                    "em1_signature": self._em1_signature,
                    "em1_calibration": {k: [list(p) for p in v] for k, v in self._applied.items()},
                    "em1_recalc": {
                        k: [a.isoformat(), b.isoformat()] for k, (a, b) in self._recalc.items()
                    },
                }
            )

    async def async_run(self, now: datetime | None = None) -> None:
        """Import every complete hour not yet in the statistics."""
        if self._lock.locked():
            _LOGGER.debug("Energy statistics import already running; skipping")
            return
        async with self._lock:
            now = now or datetime.now(timezone.utc)
            devices = self._devices() if callable(self._devices) else self._devices
            for device in devices:
                if device.type != "Phase":
                    continue
                try:
                    await self._import_device(device, now)
                except Exception:  # noqa: BLE001 - one device must not stop the others
                    _LOGGER.exception(
                        "Perific energy import failed for %s; continuing next hour", device.name
                    )

    async def _import_device(self, device: Device, now: datetime) -> None:
        tz = await self._time_zone(device)
        kinds = kinds_for(device)
        em1_args = self._em1_args(device) if kinds is KINDS_EM1 else None
        scanned = await self._load_scanned()
        first_hour = self._first_hour(device, tz, now)
        # kind key -> [last_start, last_state, last_sum]
        state: dict[str, list[Any]] = {}
        starts: list[datetime] = []
        # The running hour is never imported, so the next run fetches it again.
        complete_until = now.replace(minute=0, second=0, microsecond=0)
        # A changed EM1 calculation rebuilds the history, but the old rows are
        # only cleared once Perific has answered (see the fetch loop).
        pending_rebuild = (
            self._rebuild_if_changed(device, kinds, em1_args, scanned)
            if em1_args is not None
            else None
        )
        rebuilt = pending_rebuild is not None
        key = str(device.id)
        rebuild_from: datetime | None = None
        if em1_args is not None and not rebuilt:
            change = self._calibration_change(device, self._periods(device), tz, first_hour)
            recalc = self._recalc.get(key)
            if change is not None:
                # Restart from the earliest hour not yet recalculated with the
                # current calibration (an unfinished earlier one included).
                begin = min(change, recalc[0]) if recalc else change
                self._recalc[key] = (begin, begin)
                self._applied[key] = self._periods(device)
                await self._save_scanned()
            if key in self._recalc:
                rebuild_from = self._recalc[key][1]
        for kind in kinds:
            sid = statistic_id(kind.key, device.id)
            if rebuild_from is not None:
                # New calibration from a date: continue from the stored row
                # before it and overwrite the hours after; older rows stay.
                before = await self._get_before(sid, rebuild_from)
                state[kind.key] = list(before) if before else [None, None, None]
                starts.append(rebuild_from)
                continue
            last = None if rebuilt else await self._get_last(sid)
            state[kind.key] = list(last) if last else [None, None, None]
            has_stored_rows = bool(last and last[0] is not None)
            start = last[0] + HOUR if last is not None and has_stored_rows else first_hour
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
                if pending_rebuild is not None:
                    self._finish_rebuild(device, *pending_rebuild)
                    pending_rebuild = None
                for kind in kinds:
                    if self._add_kind(device, kind, state, points, tz, chunk_start, now):
                        self._has_rows.add(statistic_id(kind.key, device.id))
                chunk_start = chunk_end
                if key in self._recalc:
                    self._recalc[key] = (self._recalc[key][0], min(chunk_end, complete_until))
                    await self._save_scanned()
            if pending_rebuild is not None:  # nothing to fetch: just clear
                self._finish_rebuild(device, *pending_rebuild)
            recalc = self._recalc.pop(key, None)
            if recalc is not None:
                _LOGGER.info(
                    "Recalculated the energy history of %s from %s (new calibration)",
                    device.name, recalc[0].astimezone(tz).date(),
                )
        finally:
            # Keep the mark a day behind, so data Perific delivers late for the
            # newest hours is still picked up by the next runs.
            reached = min(chunk_start, complete_until - SCAN_LOOKBACK)
            for kind in kinds:
                scanned[_mark_key(kind, device.id)] = reached
            await self._save_scanned()

    def _add_kind(
        self,
        device: Device,
        kind: Kind,
        state: dict[str, list[Any]],
        points: list[PhaseDataPoint],
        tz: ZoneInfo,
        chunk_start: datetime,
        now: datetime,
    ) -> bool:
        """Add this chunk's rows for one statistic; True if any were added."""
        last_start, last_state, last_sum = state[kind.key]
        is_counter = kind.index is None and kind.field != "em1"
        if kind.field == "em1":
            values = self._em1_values(device, kind, points, tz, chunk_start)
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

    def _em1_values(
        self,
        device: Device,
        kind: Kind,
        points: list[PhaseDataPoint],
        tz: ZoneInfo,
        chunk_start: datetime,
    ) -> list[tuple[datetime, float]]:
        """Hourly EM1 values, each hour with the calibration in effect then."""
        args = self._em1_args(device)
        periods = self._periods(device)
        if not periods or periods[0][0] is not None:
            # Before the first calibration the estimate is used as it is.
            periods = [(None, 1.0, 0.0), *periods]
        bounds = [_period_start(p[0], tz) for p in periods]
        values: list[tuple[datetime, float]] = []
        for i, (_, scale, offset) in enumerate(periods):
            begin, end = bounds[i], bounds[i + 1] if i + 1 < len(bounds) else None
            calibration = _as_calibration(scale, offset)

            def value_of(
                d: ItemPacketData, calibration: tuple[float, float] | None = calibration
            ) -> float | None:
                return em1_hour_kwh(d, kind.key, calibration=calibration, **args)

            values.extend(
                (start, v)
                for start, v in _hourly_values(points, tz, chunk_start, value_of)
                if v >= 0
                and (begin is None or start >= begin)
                and (end is None or start < end)
            )
        return sorted(values)

    def _em1_args(self, device: Device) -> dict[str, Any]:
        """Device settings for em1_hour_kwh (calibration comes per period)."""
        voltage, l4_factor, has_production = em1_settings(getattr(device, "user_settings", None))
        return {"voltage": voltage, "l4_factor": l4_factor, "has_production": has_production}

    def _periods(self, device: Device) -> list[Period]:
        return calibration_periods(self._calibration.get(str(device.id)))

    def _calibration_change(
        self, device: Device, periods: list[Period], tz: ZoneInfo, first_hour: datetime
    ) -> datetime | None:
        """Where a changed calibration needs the history recalculated, or None."""
        applied = self._applied.get(str(device.id))
        if applied is None or applied == periods:
            if applied is None:
                self._applied[str(device.id)] = periods
            return None
        changed = set(applied) ^ set(periods)
        starts = [_period_start(p[0], tz) or first_hour for p in changed]
        return max(min(starts), first_hour)

    def _rebuild_if_changed(
        self,
        device: Device,
        kinds: tuple[Kind, ...],
        em1_args: dict[str, Any],
        scanned: dict[str, datetime],
    ) -> tuple[list[str], str] | None:
        """Plan a rebuild of a device's EM1 statistics if their calculation changed.

        A new method version (e.g. upgrading from 1.5, which could import
        phantom export) or a new calibration means the stored history no
        longer matches; it is imported again from the start. Returns
        (statistic ids, signature) to clear once Perific answers, or None.
        """
        signature = f"v{EM1_METHOD_VERSION}:{sorted(em1_args.items())}"
        stored = self._em1_signature.get(str(device.id))
        if stored == signature:
            return None
        # Before 1.8 the signature held the (single) calibration as well.
        periods = self._periods(device)
        legacy = periods[0] if len(periods) == 1 and periods[0][0] is None else (None, 1.0, 0.0)
        legacy_args = {**em1_args, "calibration": _as_calibration(legacy[1], legacy[2])}
        if stored == f"v{EM1_METHOD_VERSION}:{sorted(legacy_args.items())}":
            self._em1_signature[str(device.id)] = signature
            self._applied[str(device.id)] = periods
            return None
        sids = [statistic_id(kind.key, device.id) for kind in kinds]
        for kind, sid in zip(kinds, sids):
            scanned.pop(_mark_key(kind, device.id), None)
            self._has_rows.discard(sid)
        return sids, signature

    def _finish_rebuild(self, device: Device, sids: list[str], signature: str) -> None:
        """Clear the old rows (the recorder runs this before the new ones)."""
        self._clear(sids)
        self._em1_signature[str(device.id)] = signature
        self._applied[str(device.id)] = self._periods(device)
        self._recalc.pop(str(device.id), None)  # everything is imported again
        _LOGGER.info("Rebuilding the energy history of %s (calculation changed)", device.name)

    def _recorder_clear(self, statistic_ids: list[str]) -> None:
        from homeassistant.components.recorder import get_instance  # type: ignore[attr-defined]  # exported at runtime

        get_instance(self._hass).async_clear_statistics(statistic_ids)

    @staticmethod
    async def _time_zone(device: Device) -> ZoneInfo:
        # dt_util loads zone data off the event loop; ZoneInfo() would block it.
        from homeassistant.util import dt as dt_util

        name = device.time_zone or DEFAULT_TIME_ZONE
        tz = await dt_util.async_get_time_zone(name)
        if tz is None:
            _LOGGER.warning(
                "Unknown time zone %r for %s; using %s", name, device.name, DEFAULT_TIME_ZONE
            )
            tz = await dt_util.async_get_time_zone(DEFAULT_TIME_ZONE)
        return cast("ZoneInfo", tz)

    @staticmethod
    def _first_hour(device: Device, tz: ZoneInfo, now: datetime) -> datetime:
        if device.creation_time:
            local = datetime.fromisoformat(device.creation_time)
            if local.tzinfo is None:
                local = local.replace(tzinfo=tz)
            return local.replace(minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        return (now - FALLBACK_HISTORY).replace(minute=0, second=0, microsecond=0)

    async def _recorder_get_last(self, sid: str) -> LastRow:
        from homeassistant.components.recorder import get_instance  # type: ignore[attr-defined]  # exported at runtime
        from homeassistant.components.recorder.statistics import get_last_statistics

        result = await get_instance(self._hass).async_add_executor_job(
            get_last_statistics, self._hass, 1, sid, True, {"state", "sum"}
        )
        rows = result.get(sid)
        if not rows:
            return None
        return _last_row(rows[0])

    async def _recorder_get_before(self, sid: str, when: datetime) -> LastRow:
        """The last stored hour before `when`, looking further back if needed."""
        from homeassistant.components.recorder import get_instance  # type: ignore[attr-defined]  # exported at runtime
        from homeassistant.components.recorder.statistics import statistics_during_period

        for back in (timedelta(days=2), timedelta(days=40), timedelta(days=3650)):
            result = await get_instance(self._hass).async_add_executor_job(
                statistics_during_period,
                self._hass, when - back, when, {sid}, "hour", None, {"state", "sum"},
            )
            rows = result.get(sid)
            if rows:
                return _last_row(rows[-1])
        return None

    def _recorder_add(self, metadata: dict[str, Any], rows: list[dict[str, Any]]) -> None:
        from homeassistant.components.recorder.statistics import (
            async_add_external_statistics,
        )

        async_add_external_statistics(
            self._hass,
            cast("StatisticMetaData", metadata),
            cast("list[StatisticData]", rows),
        )
