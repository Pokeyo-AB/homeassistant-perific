"""The Perific integration."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.storage import Store
from .hub import CannotConnect, Hub, InvalidAuth
from .coordinator import Device, PerificCoordinator
from .const import API_URL, DOMAIN
from .energy_statistics import EnergyStatisticsImporter

# Pre-import the sensor platform to avoid blocking import_module
from . import binary_sensor, sensor

_LOGGER = logging.getLogger(__name__)
_PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR]

type HubConfigEntry = ConfigEntry[PerificCoordinator]  # noqa: F821


# TODO Update entry annotation
async def async_setup_entry(hass: HomeAssistant, entry: HubConfigEntry) -> bool:
    """Set up Perific from a config entry."""

    if entry.unique_id is None:
        # Entries from before 1.6 have no unique id; the account identifies them.
        # Skip it if another entry already has that id (duplicate old entries).
        unique_id = entry.data["username"].strip().lower()
        if hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, unique_id) is None:
            hass.config_entries.async_update_entry(entry, unique_id=unique_id)

    try:
        hub = Hub(API_URL, async_get_clientsession(hass))
        try:
            await hub.async_login(entry.data["username"], entry.data["password"])
        except InvalidAuth as err:
            # Home Assistant starts the re-authentication flow.
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except CannotConnect as err:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err

        entry.runtime_data = PerificCoordinator(hass, hub, entry)
        await entry.runtime_data.async_config_entry_first_refresh()

        await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)

        coordinator = entry.runtime_data
        # A callable, so devices added to the account later are imported too.
        start_energy_statistics(hass, entry, hub, lambda: coordinator.devices)
        # New calibration: reload, so the energy history is rebuilt with it.
        # Only option changes count; e.g. re-authentication reloads by itself.
        loaded_options = dict(entry.options)

        async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
            if dict(entry.options) != loaded_options:
                await hass.config_entries.async_reload(entry.entry_id)

        entry.async_on_unload(entry.add_update_listener(_async_options_updated))

        return True
    except (ConfigEntryAuthFailed, ConfigEntryNotReady):
        # Wrong password: re-authentication; cloud unreachable: retry later.
        raise
    except Exception as e:
        _LOGGER.exception("Unexpected error during setup: %s", e)
        return False


def start_energy_statistics(
    hass: HomeAssistant,
    entry: ConfigEntry,
    hub: Hub,
    devices: list[Device] | Callable[[], list[Device]],
) -> EnergyStatisticsImporter:
    """Import energy history now, then at :10 past every hour.

    Each run is a background task of the config entry, so unloading or
    reloading the integration cancels a run in progress.
    """
    options = entry.options if isinstance(entry.options, Mapping) else {}
    calibration = options.get("calibration")
    importer = EnergyStatisticsImporter(
        hass,
        hub,
        devices,
        store=Store(hass, 1, f"perific.energy_statistics.{entry.entry_id}"),
        calibration=dict(calibration) if isinstance(calibration, Mapping) else {},
    )

    @callback
    def _run(_now: Any = None) -> None:
        entry.async_create_background_task(
            hass, importer.async_run(), "perific_energy_statistics"
        )

    _run()
    # Ten minutes past the hour gives Perific time to close the previous hour.
    entry.async_on_unload(async_track_time_change(hass, _run, minute=10, second=0))
    return importer


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry, device_entry: DeviceEntry
) -> bool:
    """Allow deleting a device only once it is no longer on the Perific account."""
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None:
        return False  # not loaded: we cannot tell whether it is still on the account
    current = {str(d.id) for d in coordinator.devices}
    ids = {str(i[1]) for i in device_entry.identifiers if i[0] == DOMAIN}
    return not ids & current


# TODO Update entry annotation
async def async_unload_entry(hass: HomeAssistant, entry: HubConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, _PLATFORMS)
