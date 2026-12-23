"""Sensors of a SolarEdge site."""

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import (
    EntityCategory,
    UnitOfEnergy,
    UnitOfLength,
    UnitOfMass,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SolarEdgeConfigEntry
from .const import CONF_DEVICES, CONF_SITE_ID, DISPLAY_PRECISION, DOMAIN
from .coordinator import NEEDS_HARDWARE, TELEMETRY, SolarEdgePoller

ENERGY = (SensorDeviceClass.ENERGY, SensorStateClass.TOTAL_INCREASING, UnitOfEnergy.WATT_HOUR)
TOTAL = SensorStateClass.TOTAL_INCREASING
# The values the site reports, hourly or daily: device class, state class, unit.
# SolarEdge names no unit for the CO2 saving and the car distance (asked in METRIC).
VALUES: dict[str, tuple] = {
    "to_self_consumption": ENERGY,
    "to_grid": ENERGY,
    "to_storage": ENERGY,
    "consumption": ENERGY,
    "consumption_from_pv": ENERGY,
    "consumption_from_storage": ENERGY,
    "consumption_from_grid": ENERGY,
    "specific_yield": (None, TOTAL, "kWh/kWp"),
    "energy_month": ENERGY,
    "energy_year": ENERGY,
    "co2_saved": (SensorDeviceClass.WEIGHT, TOTAL, UnitOfMass.KILOGRAMS),
    "ev_distance": (SensorDeviceClass.DISTANCE, TOTAL, UnitOfLength.KILOMETERS),
    "trees_planted": (None, TOTAL, None),
    "peak_power": (None, None, "kWp"),
    "site_status": (None, None, None),
    "credits_left": (None, SensorStateClass.MEASUREMENT, None),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SolarEdgeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors of one site; each is unavailable until its value arrives."""
    poller = entry.runtime_data
    async_add_entities(
        [
            LifetimeEnergySensor(poller),
            TodayEnergySensor(poller),
            PowerSensor(poller),
            AlertsSensor(poller),
            *(ValueSensor(poller, key) for key in VALUES),
            *(EquipmentSensor(poller, device_type, key) for device_type, key, _ in TELEMETRY),
        ]
    )


class SolarEdgeSensor(SensorEntity):
    """A value kept by the poller."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    key: str

    def __init__(self, poller: SolarEdgePoller) -> None:
        self._poller = poller
        site_id = poller.entry.data[CONF_SITE_ID]
        self._attr_translation_key = self.key
        self._attr_unique_id = f"{site_id}_{self.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, site_id)},
            name=poller.entry.title,
            manufacturer="SolarEdge",
            # Equipment details are on the equipment sensors. None clears what an
            # earlier version put on the device.
            model=None,
            serial_number=None,
        )

    async def async_added_to_hass(self) -> None:
        """Follow the poller."""
        self.async_on_remove(self._poller.async_add_listener(self.async_write_ha_state))

    @property
    def available(self) -> bool:
        """A failed poll keeps the last value, so only no value is unavailable."""
        return self.native_value is not None


class LifetimeEnergySensor(SolarEdgeSensor):
    """Energy produced since the installation, for the Energy dashboard."""

    key = "lifetime_energy"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.WATT_HOUR
    _attr_suggested_display_precision = DISPLAY_PRECISION
    _attr_suggested_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    @property
    def native_value(self) -> float | None:
        """The highest total seen."""
        return self._poller.data.get("lifetime_wh")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """When the value was read, and whether the last poll failed."""
        return {
            "updated": self._poller.data.get("updated"),
            "stale": self._poller.data.get("stale"),
        }


class TodayEnergySensor(SolarEdgeSensor):
    """Energy produced since midnight, calculated from the lifetime total."""

    key = "today_energy"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.WATT_HOUR
    _attr_suggested_display_precision = DISPLAY_PRECISION
    _attr_suggested_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    @property
    def native_value(self) -> float | None:
        """Today's share of the total."""
        return self._poller.today_wh


class PowerSensor(SolarEdgeSensor):
    """The inverters' power in their latest quarter hour."""

    key = "current_power"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_suggested_display_precision = DISPLAY_PRECISION

    @property
    def native_value(self) -> float | None:
        """Today's latest power; 0 from midnight to the first poll."""
        return self._poller.power_w


class AlertsSensor(SolarEdgeSensor):
    """Number of open alerts, read once a day."""

    key = "alerts"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> int | None:
        """The number of open alerts."""
        return self._poller.data.get("alerts")


class ValueSensor(SolarEdgeSensor):  # pylint: disable=too-many-instance-attributes
    """One of the values the site reports, hourly or daily."""

    def __init__(self, poller: SolarEdgePoller, key: str) -> None:
        self.key = key
        super().__init__(poller)
        device_class, state_class, unit = VALUES[key]
        self._attr_entity_registry_enabled_default = key not in NEEDS_HARDWARE
        self._attr_device_class = device_class
        self._attr_state_class = state_class
        self._attr_native_unit_of_measurement = unit
        if unit is not None:  # counts and texts have none
            self._attr_suggested_display_precision = 2 if key == "peak_power" else DISPLAY_PRECISION
        if unit == UnitOfEnergy.WATT_HOUR:
            self._attr_suggested_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        if key in ("peak_power", "site_status", "credits_left"):
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> float | str | None:
        """The latest value."""
        return self._poller.value(self.key)


class EquipmentSensor(SolarEdgeSensor):
    """How many inverters, batteries or meters there are, with each one's details."""

    def __init__(self, poller: SolarEdgePoller, device_type: str, key: str) -> None:
        self.key = key
        self._device_type = device_type
        super().__init__(poller)
        # Most sites have no battery or meter.
        self._attr_entity_registry_enabled_default = device_type == "INVERTER"

    def _units(self) -> list[dict[str, Any]]:
        """Each listed device with its latest readings.

        Readings are matched by serial number, otherwise by their order.
        """
        listed = [
            {field: value for field, value in device.items() if field != "type"}
            for device in self._poller.entry.data[CONF_DEVICES]
            if device.get("type") == self._device_type
        ]
        read = self._poller.data.get("units", {}).get(self.key, [])
        by_serial = {unit["serialNumber"]: unit for unit in read if "serialNumber" in unit}
        matches = [by_serial.get(device.get("serialNumber")) for device in listed]
        rest = [unit for unit in read if unit not in matches]
        units = [
            (match or (rest.pop(0) if rest else {})) | device
            for device, match in zip(listed, matches)
        ]
        return units + rest

    @property
    def native_value(self) -> int:
        """The number of devices."""
        return len(self._units())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The details of every device."""
        return {self.key: self._units()}
