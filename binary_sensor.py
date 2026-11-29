"""Meter online: whether Perific has recent data from the device."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import PerificCoordinator
from .entity import PerificEntity, newest_packet

if TYPE_CHECKING:
    from . import HubConfigEntry

# All entities read the shared coordinator, so updates need no throttling.
PARALLEL_UPDATES = 0

# The meter sends a real-time packet every ~10 s and a minute packet every
# minute; three minutes without either means it is offline.
MAX_AGE = timedelta(minutes=3)
# A timestamp further ahead than this is not trusted as "recent".
MAX_FUTURE = timedelta(minutes=5)


def is_recent(ts_ms: int | None, now: datetime, max_age: timedelta = MAX_AGE) -> bool:
    """True if a packet timestamp (ms since epoch) is within max_age of now."""
    if ts_ms is None:
        return False
    age_ms = now.timestamp() * 1000 - ts_ms
    return -MAX_FUTURE.total_seconds() * 1000 <= age_ms <= max_age.total_seconds() * 1000


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: HubConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: PerificCoordinator = config_entry.runtime_data
    known: set[int] = set()

    @callback
    def _add_new_devices() -> None:
        """Entities for devices not seen yet (also ones added to the account later)."""
        known.intersection_update(d.id for d in coordinator.devices)
        new = [d for d in coordinator.devices if d.type == "Phase" and d.id not in known]
        known.update(d.id for d in new)
        if new:
            async_add_entities(PerificOnlineSensor(coordinator, d.id) for d in new)

    _add_new_devices()
    config_entry.async_on_unload(coordinator.async_add_listener(_add_new_devices))


class PerificOnlineSensor(PerificEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "online"

    def __init__(self, coordinator: PerificCoordinator, device_id: int) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{self.device.id}_online"

    def newest_packet_ts(self) -> int | None:
        packet = newest_packet(self.coordinator.get_device_data(self.device.id))
        return packet.ts if packet else None

    @property
    def is_on(self) -> bool:
        return is_recent(self.newest_packet_ts(), dt_util.utcnow())
