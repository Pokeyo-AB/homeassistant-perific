from __future__ import annotations

from datetime import timedelta
import time
import json
import logging
from typing import Any
from pydantic import BaseModel

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

_LOGGER = logging.getLogger(__name__)

from .const import DOMAIN
from .hub import Hub, InvalidAuth
from .perific.client import AuthenticationError
from .perific import Item, LatestItemPackets, LatestPackets


# How long a failing Perific cloud may go before entities become unavailable.
STALE_AFTER = timedelta(minutes=3)
# How often the account's device list is checked for added or removed devices.
DEVICE_REFRESH = timedelta(hours=1)


class Device(BaseModel):
    id: int
    name: str
    type: str
    mac: str|None = None
    # Local wall time without offset, e.g. "2025-03-27T15:44:33"
    creation_time: str|None = None
    time_zone: str|None = None
    item_sub_type: str|None = None
    item_category: str|None = None
    system_name: str|None = None
    user_settings: dict[str, Any]|None = None


def _settings_dict(value: Any) -> dict[str, Any] | None:
    """UserSettings arrive as a dict or as a JSON string."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def device_from_item(item: Item) -> Device:
    """Device model from an account-overview item."""
    return Device(
        id=item.id,
        name=item.name,
        type=item.item_type,
        mac=item.mac_address,
        creation_time=item.creation_time,
        time_zone=item.time_zone,
        item_sub_type=item.item_sub_type,
        item_category=item.item_category,
        system_name=item.system_name,
        user_settings=_settings_dict(getattr(item, "user_settings", None)),
    )

class PerificCoordinator(DataUpdateCoordinator[list[LatestItemPackets]]):
    """Class to manage fetching Perific data."""

    def __init__(self, hass: HomeAssistant, hub: Hub) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name="Perific Coordinator",
            update_interval=timedelta(seconds=10),
            setup_method=self.setup,
            update_method=self.update,
        )
        self.hub = hub
        self.devices: list[Device] = []
        self._last_success: float | None = None  # time.monotonic()
        self._devices_checked: float | None = None  # time.monotonic()

    async def setup(self) -> None:
        """Device list; a failure makes Home Assistant retry the setup."""
        try:
            data = await self.hub.fetch_devices()
        except AuthenticationError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Fetching Perific devices failed: %s", err)
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="devices_unavailable"
            ) from err
        self.devices = [device_from_item(item) for item in data]
        self._devices_checked = time.monotonic()
        if not self.devices:
            _LOGGER.warning("No Perific devices found on the account yet; checking again hourly")
        else:
            self._remove_stale_devices()

    async def _refresh_devices(self) -> None:
        """Pick up devices added to or removed from the Perific account.

        New devices get entities through the platforms' coordinator listeners
        (the list changes before they are called); removed ones are removed
        from the device registry. A failed or empty answer changes nothing.
        """
        self._devices_checked = time.monotonic()
        try:
            items = await self.hub.fetch_devices()
        except InvalidAuth:
            raise
        except Exception as err:  # noqa: BLE001 - try again at the next check
            _LOGGER.debug("Checking the Perific device list failed: %s", err)
            return
        devices = [device_from_item(item) for item in items]
        if not devices or devices == self.devices:
            return
        self.devices = devices
        self._remove_stale_devices()

    def _remove_stale_devices(self) -> None:
        """Remove devices of this entry that are no longer on the account."""
        entry = getattr(self, "config_entry", None)
        if entry is None or not self.devices:
            return
        current = {str(d.id) for d in self.devices}
        registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
            ids = {str(i[1]) for i in device.identifiers if i[0] == DOMAIN}
            if ids and not ids & current:
                _LOGGER.info("Removing %s: no longer on the Perific account", device.name)
                registry.async_update_device(device.id, remove_config_entry_id=entry.entry_id)

    async def update(self) -> list[LatestItemPackets]:
        """Latest packets; a short cloud hiccup keeps the previous data.

        Only when polls have failed for STALE_AFTER do entities become
        unavailable (UpdateFailed), so one timeout does not flap every sensor.
        """
        try:
            if (
                self._devices_checked is None
                or time.monotonic() - self._devices_checked >= DEVICE_REFRESH.total_seconds()
            ):
                await self._refresh_devices()
            data = await self.hub.get_sensor_data()
        except InvalidAuth as err:
            # The password was changed: Home Assistant asks for the new one.
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except Exception as e:  # noqa: BLE001
            _LOGGER.debug("Perific poll failed: %s", e)
            data = None
        if data is not None:
            self._last_success = time.monotonic()
            return data
        if (
            self.data
            and self._last_success is not None
            and time.monotonic() - self._last_success < STALE_AFTER.total_seconds()
        ):
            return self.data
        raise UpdateFailed(translation_domain=DOMAIN, translation_key="cloud_unavailable")
   
    def get_device(self, device_id: int) -> Device | None:
        """Get a device by its ID."""
        for device in self.devices:
            if device.id == device_id:
                return device
        return None
    

    def get_device_data(self, device_id: int) -> LatestPackets | None:
        """Get the data for a specific device."""
        if not self.data:
            _LOGGER.warning("No data available in coordinator")
            return None
        for item in self.data:
            if item.item_id == device_id:
                return item.latest_packets
        return None
