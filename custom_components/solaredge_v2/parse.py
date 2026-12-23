"""Pick the sensor values out of the responses.

Only the overview, energy, devices and empty alerts responses are backed by
captured samples; the others are guesses, so anything unexpected is skipped.
"""

from typing import Any

from .api import ApiError
from .const import DECIMALS

# Factors to Wh, W and the base unit of the other quantities.
UNITS = {
    "WH": 1, "KWH": 1_000, "MWH": 1_000_000, "GWH": 1_000_000_000,
    "W": 1, "KW": 1_000, "MW": 1_000_000,
}
OVERVIEW_FIELDS = {
    "production": {
        "toSelfConsumption": "to_self_consumption",
        "toGrid": "to_grid",
        "toStorage": "to_storage",
    },
    "consumption": {
        "total": "consumption",
        "fromPv": "consumption_from_pv",
        "fromStorage": "consumption_from_storage",
        "fromGrid": "consumption_from_grid",
    },
}
# Field names a telemetry response might use, and what each reading is shown as.
METRICS = {
    "power": "power_w",
    "energy": "energy_wh",
    "voltage": "voltage_v",
    "current": "current_a",
    "frequency": "frequency_hz",
    "temperature": "temperature_c",
    "stateofcharge": "state_of_charge_percent",
    "chargelevel": "state_of_charge_percent",
    "soc": "state_of_charge_percent",
    "state": "state",
    "status": "state",
}


def number(value: Any) -> float | None:
    """A number, also when wrapped as {"value": number}."""
    if isinstance(value, dict):
        value = value.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _factor(unit: Any) -> float:
    return UNITS.get(str(unit).upper(), 1)


def _present(values: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


def lifetime_wh(overview: Any) -> float:
    """The production total of the overview; it is required."""
    try:
        production = overview["production"]
        return float(production["total"]) * UNITS[production["unit"].upper()]
    except (KeyError, TypeError, ValueError, AttributeError) as err:
        raise ApiError("unexpected overview response") from err


def overview_values(overview: dict[str, Any]) -> dict[str, Any]:
    """What the overview holds besides the production total."""
    values: dict[str, Any] = {}
    for part, fields in OVERVIEW_FIELDS.items():
        section = overview.get(part) or {}
        for field, key in fields.items():
            if (value := number(section.get(field))) is not None:
                values[key] = value * _factor(section.get("unit"))
    performance = overview.get("performance") or {}
    return values | _present({"specific_yield": number(performance.get("specificYield"))})


def _buckets(body: Any) -> list[tuple[str, float]]:
    """The filled buckets of a time series with their times, oldest first."""
    buckets = body.get("values") if isinstance(body, dict) else None
    if not isinstance(buckets, list):
        return []
    filled = (
        (str(b.get("timestamp", "")), number(b.get("value")))
        for b in buckets
        if isinstance(b, dict)
    )
    return [(time, value) for time, value in filled if value is not None]


def _series(body: Any) -> list[float]:
    """The filled values of a time series, oldest first."""
    return [value for _, value in _buckets(body)]


def energy_values(body: Any) -> dict[str, Any]:
    """This month's and this year's production from monthly buckets.

    `energy_period` is the month (YYYY-MM) of the newest filled bucket.
    """
    months = _buckets(body)
    if not months:
        return {}
    factor = _factor(body.get("unit"))
    return {
        "energy_month": months[-1][1] * factor,
        "energy_year": sum(value for _, value in months) * factor,
        "energy_period": months[-1][0][:7],
    }


def credit_values(body: Any) -> dict[str, Any]:
    """The credits left before SolarEdge refuses the requests."""
    if not isinstance(body, dict):
        return {}
    cap, used = number(body.get("hardCap")), number(body.get("consumed"))
    if cap is not None and used is not None:
        return {"credits_left": int(max(cap - used, 0))}
    left = number(body.get("remaining"))
    return {} if left is None else {"credits_left": int(left)}


def environmental_values(body: Any) -> dict[str, Any]:
    """Saved emissions and the electric car distance."""
    if not isinstance(body, dict):
        return {}
    return _present(
        {
            "co2_saved": number(body.get("co2Emissions")),
            "ev_distance": number(body.get("evMiles")),
        }
    )


def site_values(body: Any) -> dict[str, Any]:
    """Peak power and status of the site."""
    if not isinstance(body, dict):
        return {}
    site = body.get("site", body)
    status = site.get("activationStatus")
    return _present(
        {
            "peak_power": number(site.get("peakPower")),
            "site_status": str(status).replace("_", " ").capitalize() if status else None,
        }
    )


def _reading(metric: str, raw: Any) -> Any:
    """The latest value of one field, in the base unit; None when there is none."""
    if series := _series(raw):
        return round(series[-1] * _factor(raw.get("unit")), DECIMALS)
    if metric == "state" and isinstance(raw, str):
        return raw.lower()
    if (single := number(raw)) is not None:
        factor = _factor(raw.get("unit") if isinstance(raw, dict) else None)
        return round(single * factor, DECIMALS)
    return None


def telemetry_units(body: Any) -> list[dict[str, Any]]:
    """The latest readings of every inverter, meter or battery, one dict each.

    A unit also has its `serialNumber` when the response names it.
    """
    if isinstance(body, dict):
        wrappers = ("inverters", "meters", "batteries", "storage", "data", "items")
        body = next((body[k] for k in wrappers if isinstance(body.get(k), (list, dict))), None)
    if isinstance(body, dict):  # seen empty; presumably keyed by serial number
        body = [
            {"serialNumber": key} | body[key]
            for key in sorted(body)
            if isinstance(body[key], dict)
        ]
    if not isinstance(body, list):
        return []
    units: list[dict[str, Any]] = []
    for device in (d for d in body if isinstance(d, dict)):
        unit: dict[str, Any] = {}
        for field, raw in device.items():
            metric = METRICS.get(field.lower())
            if metric and (value := _reading(metric, raw)) is not None:
                unit[metric] = value
        if serial := device.get("serialNumber"):
            unit["serialNumber"] = serial
        units.append(unit)
    # Names alone are not a reading.
    return units if any(set(unit) - {"serialNumber"} for unit in units) else []
