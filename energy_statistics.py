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
        value = getattr(point.data, field, None)
        if value is None or value <= 0:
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


# ---------------------------------------------------------------------------
# Import into Home Assistant's long-term statistics
# ---------------------------------------------------------------------------
import asyncio  # noqa: E402
import logging  # noqa: E402
from collections.abc import Awaitable, Callable  # noqa: E402

_LOGGER = logging.getLogger(__name__)

DEFAULT_TIME_ZONE = "Europe/Stockholm"
# Fallback start when a device reports no creation time.
FALLBACK_HISTORY = timedelta(days=30)
KINDS = (("import", "hwi"), ("export", "hwo"))

LastRow = tuple[datetime, float, float] | None


def statistic_id(kind: str, item_id: int) -> str:
    """External statistic id, e.g. perific:energy_import_1743090273405."""
    return f"perific:energy_{kind}_{item_id}"


def _metadata(kind: str, device) -> dict:
    from homeassistant.components.recorder.models import (
        StatisticMeanType,
        StatisticMetaData,
    )

    metadata = {
        "statistic_id": statistic_id(kind, device.id),
        "source": "perific",
        "name": f"Perific {device.name} energy {kind}",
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
    ) -> None:
        self._hass = hass
        self._hub = hub
        self._devices = devices
        self._get_last = get_last or self._recorder_get_last
        self._add = add or self._recorder_add
        self._chunk = chunk
        self._lock = asyncio.Lock()
        # device id -> first hour not yet fetched (kept in memory), so a device
        # or kind without counters is not fetched from the start every hour.
        self._fetched_to: dict[int, datetime] = {}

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
        state: dict[str, list] = {}  # kind -> [last_start, last_state, last_sum]
        for kind, _ in KINDS:
            last = await self._get_last(statistic_id(kind, device.id))
            state[kind] = list(last) if last else [None, None, None]

        # Continue after the newest stored hour, or after what this importer
        # already fetched. A kind the device never reports, or stopped
        # reporting, must not make every run fetch old history again.
        known = [s[0] for s in state.values() if s[0] is not None]
        fetch_from = max(known) + HOUR if known else self._first_hour(device, tz, now)
        if device.id in self._fetched_to:
            fetch_from = max(fetch_from, self._fetched_to[device.id])
        # The running hour is never imported, so the next run fetches it again.
        complete_until = now.replace(minute=0, second=0, microsecond=0)

        chunk_start = fetch_from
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
                self._fetched_to[device.id] = min(chunk_start, complete_until)
                return

            for kind, field in KINDS:
                last_start, last_state, last_sum = state[kind]
                counter = [
                    (start, value)
                    for start, value in hourly_counter(points, field, tz, chunk_start)
                    if last_start is None or start > last_start
                ]
                rows = build_rows(counter, last_state, last_sum, now)
                if rows:
                    self._add(_metadata(kind, device), rows)
                    state[kind] = [rows[-1]["start"], rows[-1]["state"], rows[-1]["sum"]]
            chunk_start = chunk_end
        self._fetched_to[device.id] = min(chunk_start, complete_until)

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
