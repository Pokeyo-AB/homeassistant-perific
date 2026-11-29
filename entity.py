from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import PerificCoordinator, Device
from .const import DOMAIN

import logging

_LOGGER = logging.getLogger(__name__)


def newest_packet(packets):
    """The most recent of a device's latest packets (any resolution), or None."""
    if packets is None:
        return None
    candidates = [
        p
        for p in (
            packets.phase_real_time,
            packets.phase_minute,
            packets.phase_hour,
            packets.phase_day,
        )
        if p is not None
    ]
    return max(candidates, key=lambda p: p.ts, default=None)


class PerificEntity(CoordinatorEntity[PerificCoordinator]):
    # Entity names come from translations; Home Assistant prefixes the device name.
    _attr_has_entity_name = True
    device: Device

    def __init__(self, coordinator: PerificCoordinator, device_id: int) -> None:
        super().__init__(coordinator)
        device = coordinator.get_device(device_id)
        if not device:
            _LOGGER.error("Device with ID %s not found in coordinator", device_id)
            raise ValueError(f"Device with ID {device_id} not found")
        self.device = device
        packet = newest_packet(coordinator.get_device_data(device_id))
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, self.device.mac)} if self.device.mac else set(),
            identifiers={(DOMAIN, self.device.id)},
            manufacturer="Perific Technologies AB",
            model=self.device.item_sub_type or "Perific",
            name=self.device.name,
            serial_number=str(self.device.id),
            sw_version=packet.fw if packet else None,
        )
