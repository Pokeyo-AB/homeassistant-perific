"""The Perific Meter integration."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.storage import Store
from .hub import Hub
from .coordinator import PerificCoordinator
from .const import API_URL
from .energy_statistics import EnergyStatisticsImporter

# Pre-import the sensor platform to avoid blocking import_module
from . import binary_sensor, sensor

_LOGGER = logging.getLogger(__name__)
_PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR]

type HubConfigEntry = ConfigEntry[PerificCoordinator]  # noqa: F821


# TODO Update entry annotation
async def async_setup_entry(hass: HomeAssistant, entry: HubConfigEntry) -> bool:
    """Set up Perific Meter from a config entry."""

    try:
        hub = Hub(API_URL, async_get_clientsession(hass))
        logged_in = await hub.authenticate(entry.data["username"], entry.data["password"])
        if not logged_in:
            _LOGGER.error("Authentication failed for user: %s", entry.data["username"])
            return False
    
        entry.runtime_data = PerificCoordinator(hass, hub)
        await entry.runtime_data.async_config_entry_first_refresh()

        await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)

        start_energy_statistics(hass, entry, hub, entry.runtime_data.devices)

        return True
    except ConfigEntryNotReady:
        # Perific cloud unreachable at startup: let Home Assistant retry.
        raise
    except Exception as e:
        _LOGGER.exception("Unexpected error during setup: %s", e)
        return False


def start_energy_statistics(hass, entry, hub, devices) -> EnergyStatisticsImporter:
    """Import energy history now, then at :10 past every hour.

    Each run is a background task of the config entry, so unloading or
    reloading the integration cancels a run in progress.
    """
    importer = EnergyStatisticsImporter(
        hass, hub, devices, store=Store(hass, 1, f"perific.energy_statistics.{entry.entry_id}")
    )

    @callback
    def _run(_now=None) -> None:
        entry.async_create_background_task(
            hass, importer.async_run(), "perific_energy_statistics"
        )

    _run()
    # Ten minutes past the hour gives Perific time to close the previous hour.
    entry.async_on_unload(async_track_time_change(hass, _run, minute=10, second=0))
    return importer


# TODO Update entry annotation
async def async_unload_entry(hass: HomeAssistant, entry: HubConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, _PLATFORMS)
