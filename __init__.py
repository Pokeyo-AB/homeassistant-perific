"""The Perific Meter integration."""

from __future__ import annotations

from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.event import async_track_time_interval
from .hub import Hub
from .coordinator import PerificCoordinator
from .const import API_URL
from .energy_statistics import EnergyStatisticsImporter

# Pre-import the sensor platform to avoid blocking import_module
from . import sensor

_LOGGER = logging.getLogger(__name__)
_PLATFORMS: list[Platform] = [Platform.SENSOR]

type HubConfigEntry = ConfigEntry[PerificCoordinator]  # noqa: F821


# TODO Update entry annotation
async def async_setup_entry(hass: HomeAssistant, entry: HubConfigEntry) -> bool:
    """Set up Perific Meter from a config entry."""

    try:
        hub = Hub(API_URL)
        logged_in = await hub.authenticate(entry.data["username"], entry.data["password"])
        if not logged_in:
            _LOGGER.error("Authentication failed for user: %s", entry.data["username"])
            return False
    
        entry.runtime_data = PerificCoordinator(hass, hub)
        await entry.runtime_data.async_config_entry_first_refresh()

        await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)

        start_energy_statistics(hass, entry, hub, entry.runtime_data.devices)

        return True
    except Exception as e:
        _LOGGER.exception("Unexpected error during setup: %s", e)
        return False


def start_energy_statistics(hass, entry, hub, devices) -> EnergyStatisticsImporter:
    """Import energy history now (in the background) and then every hour."""
    importer = EnergyStatisticsImporter(hass, hub, devices)
    entry.async_create_background_task(
        hass, importer.async_run(), "perific_energy_statistics"
    )
    entry.async_on_unload(
        async_track_time_interval(hass, importer.async_run, timedelta(hours=1))
    )
    return importer


# TODO Update entry annotation
async def async_unload_entry(hass: HomeAssistant, entry: HubConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, _PLATFORMS)
