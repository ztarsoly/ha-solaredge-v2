"""The SolarEdge V2 integration."""

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import SolarEdgeClient
from .const import CONF_CLIENT_ID, CONF_CLIENT_SECRET, CONF_TOKEN
from .coordinator import SolarEdgePoller

PLATFORMS = [Platform.SENSOR]

type SolarEdgeConfigEntry = ConfigEntry[SolarEdgePoller]


async def async_setup_entry(hass: HomeAssistant, entry: SolarEdgeConfigEntry) -> bool:
    """Set up one site."""

    @callback
    def save_token(token: dict[str, Any]) -> None:
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_TOKEN: token})

    client = SolarEdgeClient(
        async_get_clientsession(hass),
        (entry.data[CONF_CLIENT_ID], entry.data[CONF_CLIENT_SECRET]),
        entry.data[CONF_TOKEN],
        save_token,
    )
    poller = SolarEdgePoller(hass, entry, client)
    entry.runtime_data = poller
    await poller.async_load()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(poller.async_stop)
    # In the background: the first run can take over a minute.
    entry.async_create_background_task(hass, poller.async_start(), "solaredge_v2_start")
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SolarEdgeConfigEntry) -> bool:
    """Unload a site."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
