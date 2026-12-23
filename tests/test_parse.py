"""Tests for reading the values out of the responses."""

import pytest

from custom_components.solaredge_v2 import parse
from custom_components.solaredge_v2.api import ApiError


def series(*values, unit: str = "W") -> dict:
    """A time series as the energy and power responses have it."""
    return {"unit": unit, "values": [{"timestamp": "t", "value": v} for v in values]}


def test_overview() -> None:
    """The total is required; the other fields only where the site has them."""
    overview = {
        "production": {"total": 2, "unit": "kWh", "toGrid": 1, "toStorage": None},
        "consumption": {"total": 5.0, "unit": "WH", "fromPv": None},
        "performance": {"specificYield": 1405.8},
    }
    assert parse.lifetime_wh(overview) == 2000
    assert parse.overview_values(overview) == {
        "to_grid": 1000,
        "consumption": 5,
        "specific_yield": 1405.8,
    }
    assert not parse.overview_values({})
    with pytest.raises(ApiError):
        parse.lifetime_wh({})


def test_energy_this_month_and_year() -> None:
    """The newest filled month, and the sum of the months."""
    body = series(150, 90, None, unit="KWH")
    for month, bucket in enumerate(body["values"], 1):
        bucket["timestamp"] = f"2026-{month:02}-01T00:00:00+01:00"
    assert parse.energy_values(body) == {
        "energy_month": 90000,
        "energy_year": 240000,
        "energy_period": "2026-02",
    }
    assert not parse.energy_values({"values": None})
    assert not parse.energy_values(None)


def test_daily_values() -> None:
    """Environment and site; unknown shapes give nothing."""
    assert parse.environmental_values({"co2Emissions": {"value": 3}, "evMiles": True}) == {
        "co2_saved": 3
    }
    assert not parse.environmental_values([])
    assert parse.site_values({"site": {"peakPower": 5.68, "activationStatus": "ACTIVE"}}) == {
        "peak_power": 5.68,
        "site_status": "Active",
    }
    assert not parse.site_values({})
    assert not parse.site_values(None)


def test_telemetry() -> None:
    """Series, single numbers and states of every device."""
    body = {
        "inverters": [
            {"serialNumber": "x", "power": series(1, 2, None, unit="KW"), "status": "MPPT"},
            {"temperature": {"value": 41}, "voltage": 230.123, "current": series()},
        ]
    }
    assert parse.telemetry_units(body) == [
        {"power_w": 2000, "state": "mppt", "serialNumber": "x"},
        {"temperature_c": 41, "voltage_v": 230.12},
    ]
    assert parse.telemetry_units([{"soc": 80}]) == [{"state_of_charge_percent": 80}]
    assert not parse.telemetry_units({"values": []})
    assert not parse.telemetry_units(None)
    assert not parse.telemetry_units({"inverters": {}})
    assert not parse.telemetry_units([{"serialNumber": "x"}])
    keyed = {"inverters": {"b": {"voltage": 2}, "a": {"voltage": 1}, "c": 5}}
    assert parse.telemetry_units(keyed) == [
        {"voltage_v": 1, "serialNumber": "a"},
        {"voltage_v": 2, "serialNumber": "b"},
    ]


def test_credit_values() -> None:
    """Up to the hard cap, else the remaining allocation; nothing per device."""
    assert parse.credit_values({"hardCap": 3000, "consumed": 100}) == {"credits_left": 2900}
    assert parse.credit_values({"hardCap": None, "remaining": 5}) == {"credits_left": 5}
    assert not parse.credit_values({"hardCap": None, "remaining": None, "consumed": 1})
    assert not parse.credit_values([])
