"""Diagnostics for the Perific integration (Settings → Devices → Download diagnostics)."""
from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

# Credentials and identifiers that tie the data to a person or an account.
TO_REDACT = {
    CONF_PASSWORD,
    CONF_USERNAME,
    "unique_id",
    "title",
    "mac",
    "iid",
    "item_id",
    "id",
    # Free text and app settings can hold names, addresses or e-mail addresses.
    "name",
    "system_name",
    "user_settings",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry, with credentials redacted."""
    coordinator = getattr(entry, "runtime_data", None)
    devices = [
        device.model_dump() if hasattr(device, "model_dump") else dict(vars(device))
        for device in getattr(coordinator, "devices", [])
    ]
    latest = [
        item.model_dump() if hasattr(item, "model_dump") else item
        for item in (getattr(coordinator, "data", None) or [])
    ]
    return async_redact_data(
        {
            "entry": {
                "title": entry.title,
                "unique_id": entry.unique_id,
                "data": dict(entry.data),
            },
            "last_update_success": getattr(coordinator, "last_update_success", None),
            "devices": devices,
            "latest_packets": latest,
        },
        TO_REDACT,
    )
