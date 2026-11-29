from __future__ import annotations

from typing import cast

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import PerificCoordinator, Device
from .perific import ItemPacket, LatestPackets
from .const import DOMAIN, LEGACY_SUB_TYPES

import logging

_LOGGER = logging.getLogger(__name__)


# Internal model codes (ItemSubType / ItemType) to the names Perific sells
# them under. The Perific web app treats CurrentSensor / OpticalSensor / None /
# EM1* as its first-generation "EM1" device, which is no longer sold.
_PUBLIC_MODELS = {
    "EM2One": "Perific One",
    "EM2Max": "Perific Max",
    "Flow": "Perific Flow",
    "Hub": "Perific Hub",
}
_LEGACY_MODELS = LEGACY_SUB_TYPES


def public_model(item_type: str | None, sub_type: str | None) -> str:
    """Public product name for a device; unknown codes are shown as they are."""
    code = sub_type or item_type
    if code in _PUBLIC_MODELS:
        return _PUBLIC_MODELS[code]
    if code in _LEGACY_MODELS:
        return "Perific (older model)"
    if not code or code == "Phase":
        return "Perific"
    return code


def newest_packet(packets: LatestPackets | None) -> ItemPacket | None:
    """The newer of the real-time and minute packets, or None.

    Packet `ts` is UTC epoch ms at the start of the packet's period, so hour
    and day packets are always older; they are left out on purpose.
    """
    if packets is None:
        return None
    candidates = [
        p for p in (packets.phase_real_time, packets.phase_minute) if p is not None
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
        info = DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, self.device.mac)} if self.device.mac else set(),
            # The id stays an int (as already registered); DeviceInfo is typed for str.
            identifiers=cast("set[tuple[str, str]]", {(DOMAIN, self.device.id)}),
            manufacturer="Perific Technologies AB",
            model=public_model(self.device.type, self.device.item_sub_type),
            name=self.device.name,
            serial_number=str(self.device.id),
        )
        if self.device.item_sub_type:
            info["model_id"] = self.device.item_sub_type
        # Without a packet, leave the stored firmware alone instead of clearing it.
        if packet is not None:
            info["sw_version"] = packet.fw
        self._attr_device_info = info
