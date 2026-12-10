"""Tests for setup, sensors and diagnostics."""

from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.solaredge_v2 import PLATFORMS, async_setup_entry, async_unload_entry
from custom_components.solaredge_v2.coordinator import NEEDS_HARDWARE
from custom_components.solaredge_v2.diagnostics import async_get_config_entry_diagnostics
from custom_components.solaredge_v2.sensor import (
    async_setup_entry as async_setup_sensors,
)

from .conftest import ENTRY_DATA, INTEGRATION


async def test_setup_and_unload(hass, entry) -> None:
    """The poller is started, and a new token is stored in the entry."""
    with (
        patch(f"{INTEGRATION}.async_get_clientsession"),
        patch(f"{INTEGRATION}.SolarEdgePoller") as poller,
        patch(f"{INTEGRATION}.SolarEdgeClient") as client,
    ):
        poller.return_value.async_start = AsyncMock()
        poller.return_value.async_load = AsyncMock()
        assert await async_setup_entry(hass, entry)
    start = entry.async_create_background_task.call_args.args[1]
    await start
    poller.return_value.async_start.assert_awaited_once()
    client.call_args.args[3]({"access_token": "new"})
    hass.config_entries.async_update_entry.assert_called_once_with(
        entry, data={**ENTRY_DATA, "token": {"access_token": "new"}}
    )
    assert await async_unload_entry(hass, entry)
    hass.config_entries.async_unload_platforms.assert_awaited_once_with(entry, PLATFORMS)


async def test_sensors(hass, entry) -> None:
    """The sensors show what the poller holds."""
    entry.runtime_data.entry = entry
    entry.runtime_data.data = {}
    fake_values(entry.runtime_data)
    add = MagicMock()
    await async_setup_sensors(hass, entry, add)
    entry.runtime_data.today_wh = None
    entry.runtime_data.power_w = None
    energy, today, power, alerts = add.call_args.args[0][:4]
    assert not any(sensor.available for sensor in (energy, today, power, alerts))
    entry.runtime_data.data = {"lifetime_wh": 7, "alerts": 0, "stale": True, "updated": "t"}
    assert energy.available and energy.native_value == 7
    assert alerts.available and alerts.native_value == 0
    entry.runtime_data.today_wh = 3
    entry.runtime_data.power_w = 12
    assert today.native_value == 3 and power.native_value == 12
    assert energy.extra_state_attributes == {"updated": "t", "stale": True}
    assert energy.unique_id == "123456_lifetime_energy"
    shown = [s.suggested_display_precision for s in (energy, today, power, alerts)]
    assert shown == [1, 1, 1, None]
    assert energy.device_info["model"] is None and energy.device_info["serial_number"] is None
    energy.async_on_remove = MagicMock()
    await energy.async_added_to_hass()
    entry.runtime_data.async_add_listener.assert_called_with(energy.async_write_ha_state)


def fake_values(poller: MagicMock) -> None:
    """Read the reported values as the poller does."""
    poller.value.side_effect = lambda key: poller.data.get("values", {}).get(key)


def values_added(add: MagicMock) -> dict:
    """The sensors that were added, by key."""
    return {sensor.unique_id.removeprefix("123456_"): sensor for sensor in add.call_args.args[0]}


async def test_every_sensor_exists_after_setup(hass, entry) -> None:
    """All of them are added at once; without values they are unavailable."""
    poller = entry.runtime_data
    poller.entry = entry
    poller.data = {}
    poller.today_wh = None
    poller.power_w = None
    fake_values(entry.runtime_data)
    add = MagicMock()
    await async_setup_sensors(hass, entry, add)
    add.assert_called_once()
    sensors = values_added(add)
    assert len(sensors) == 22
    equipment = [sensors[key] for key in ("inverters", "batteries", "meters")]
    assert not any(s.available for s in sensors.values() if s not in equipment)
    assert [s.native_value for s in equipment] == [1, 0, 0]
    disabled = {key for key, s in sensors.items() if not s.entity_registry_enabled_default}
    assert disabled == {"batteries", "meters", *NEEDS_HARDWARE}
    assert len(disabled) == 9
    assert sensors["peak_power"].suggested_display_precision == 2
    assert sensors["peak_power"].entity_category == "diagnostic"


async def test_equipment_details_and_readings(hass, entry) -> None:
    """Readings join their device by serial number, otherwise by order."""
    poller = entry.runtime_data
    poller.entry = entry
    entry.data["devices"] = [
        {"type": "INVERTER", "serialNumber": "a", "partNumber": "SE10K"},
        {"type": "INVERTER", "serialNumber": "b"},
    ]
    poller.data = {
        "units": {
            "inverters": [
                {"serialNumber": "b", "power_w": 2},
                {"serialNumber": "other", "power_w": 1},
            ],
            "meters": [{"power_w": 3}],
        }
    }
    fake_values(entry.runtime_data)
    add = MagicMock()
    await async_setup_sensors(hass, entry, add)
    sensors = values_added(add)
    assert sensors["inverters"].native_value == 2
    assert sensors["inverters"].extra_state_attributes == {
        "inverters": [
            {"serialNumber": "a", "partNumber": "SE10K", "power_w": 1},
            {"serialNumber": "b", "power_w": 2},
        ]
    }
    assert sensors["meters"].extra_state_attributes == {"meters": [{"power_w": 3}]}
    assert sensors["meters"].native_value == 1
    assert sensors["batteries"].extra_state_attributes == {"batteries": []}
    sensors["peak_power"].async_on_remove = MagicMock()
    assert sensors["peak_power"].native_value is None


async def test_environment_units(hass, entry) -> None:
    """kg, km and a plain count, all kept in the long-term statistics."""
    entry.runtime_data.entry = entry
    entry.runtime_data.data = {"values": {"co2_saved": 1, "ev_distance": 2, "trees_planted": 3}}
    fake_values(entry.runtime_data)
    add = MagicMock()
    await async_setup_sensors(hass, entry, add)
    added = values_added(add)
    sensors = [added[key] for key in ("co2_saved", "ev_distance", "trees_planted")]
    assert [s.native_unit_of_measurement for s in sensors] == ["kg", "km", None]
    assert all(s.state_class == "total_increasing" for s in sensors)
    assert [s.suggested_display_precision for s in sensors] == [1, 1, None]


async def test_diagnostics_hide_secrets(hass, entry) -> None:
    """Credentials and numbers that identify the site are removed."""
    entry.as_dict.return_value = {"title": "Home", "data": ENTRY_DATA}
    entry.runtime_data.data = {"lifetime_wh": 1, "units": {"inverters": [{"serialNumber": "9Z"}]}}
    entry.runtime_data.raw = {"site": {"name": "My roof"}}
    result = await async_get_config_entry_diagnostics(hass, entry)
    text = str(result)
    for secret in ("hush-hush", "a1", "123456", "7F-1"):
        assert secret not in text
    assert result["data"]["lifetime_wh"] == 1 and "9Z" not in text
    assert "My roof" not in text
