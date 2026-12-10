"""Diagnostics of a SolarEdge entry."""

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import SolarEdgeConfigEntry

TO_REDACT = {
    "client_id",
    "client_secret",
    "token",
    "site_id",
    "serialNumber",
    "connectedTo",
    "unique_id",
    "title",
    "siteId",
    "name",
    "location",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SolarEdgeConfigEntry
) -> dict[str, Any]:
    """Return the entry without secrets, the last values and responses."""
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "data": async_redact_data(entry.runtime_data.data, TO_REDACT),
        "responses": async_redact_data(entry.runtime_data.raw, TO_REDACT),
    }
