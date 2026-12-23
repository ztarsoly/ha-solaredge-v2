"""Runs the polling schedule and keeps the last known values."""

import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_point_in_time, async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.helpers.sun import get_astral_event_date
from homeassistant.util import dt as dt_util

from . import parse
from .api import ApiError, AuthError, RefusedError, SolarEdgeClient
from .const import CONF_INSTALLATION_DATE, CONF_SITE_ID, DECIMALS, DOMAIN
from .scheduler import DayPlan, next_poll_after, plan_day, retry_delay

_LOGGER = logging.getLogger(__name__)
STORAGE_VERSION = 1
# SolarEdge's formula: trees planted = kWh produced x a factor. The API sends no
# tree count. This factor gives the figure SolarEdge shows for a Hungarian site.
TREES_PER_KWH = 0.0117
# Read once a day, with the last poll: name, path, reader.
DAILY = (
    ("energy", "/energy", parse.energy_values),
    ("environment", "/environmental-benefits", parse.environmental_values),
    ("site", "", parse.site_values),
)
# One of these is read per poll, in turn: device type, sensor, path.
TELEMETRY = (
    ("INVERTER", "inverters", "/inverters/telemetry"),
    ("BATTERY", "batteries", "/storage/telemetry"),
    ("METER", "meters", "/meters/telemetry"),
)
REQUEST_PATHS = {name: path for _, name, path in TELEMETRY}
# These need an energy meter or a battery, which most sites don't have, so they are
# disabled until the user enables them.
NEEDS_HARDWARE = (
    "to_self_consumption",
    "to_grid",
    "to_storage",
    "consumption",
    "consumption_from_pv",
    "consumption_from_storage",
    "consumption_from_grid",
)
# The sensors each request feeds; with all of them disabled it is not made.
REQUEST_SENSORS = {
    "overview": (
        "lifetime_energy",
        "trees_planted",
        *NEEDS_HARDWARE,
        "specific_yield",
    ),
    "today": ("today_energy",),
    "credits": ("credits_left",),
    "alerts": ("alerts",),
    "inverters": ("inverters", "current_power"),
    "batteries": ("batteries",),
    "meters": ("meters",),
    "energy": ("energy_month", "energy_year"),
    "environment": ("co2_saved", "ev_distance"),
    "site": ("peak_power", "site_status", "specific_yield"),  # needs the peak power
}


def _recent(now: datetime) -> dict[str, str]:
    """The last three hours in quarter hours."""
    return {
        "from": (now - timedelta(hours=3)).isoformat(timespec="seconds"),
        "to": now.isoformat(timespec="seconds"),
        "resolution": "QUARTER_HOUR",
    }


class SolarEdgePoller:  # pylint: disable=too-many-instance-attributes
    """Polls the cloud at the planned times.

    `data` holds `lifetime_wh`, `updated`, `today_wh` (the production on
    `today_date`), `power_w` (read at `power_updated`), `alerts`, `values` (the other sensors),
    `units` (the equipment readings) and the last request's `stale` flag. It is
    saved, so a restart costs no request.

    The first poll after setup asks for everything, once (`complete`). A start
    later asks only for what has no saved value and was never answered (`asked`
    lists the sensors whose request was).
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: SolarEdgeClient) -> None:
        self.hass = hass
        self.entry = entry
        self.client = client
        self.data: dict[str, Any] = {}
        # The last responses, for the diagnostics.
        self.raw: dict[str, Any] = {}
        self._store: Store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self._listeners: list[Callable[[], None]] = []
        self._unsub: CALLBACK_TYPE | None = None
        self._unsub_midnight: CALLBACK_TYPE | None = None
        self._unsub_retry: CALLBACK_TYPE | None = None
        # The requests that failed, how often they were retried, and the ones
        # the last poll was refused.
        self._pending: list[str] = []
        self._refused: set[str] = set()
        self._attempt = 0
        self._stopped = False
        # Whether the last overview came without a specific yield.
        self._own_yield = False

    async def async_load(self) -> None:
        """Load the saved values, before the sensors are created."""
        self.data = await self._store.async_load() or {}

    async def async_start(self) -> None:
        """Plan the next poll, and read now what there is no value of."""
        # Today's energy starts again at midnight, without a request.
        self._unsub_midnight = async_track_time_change(
            self.hass, self._refresh, hour=0, minute=0, second=0
        )
        if not self.data.get("complete"):
            await self.async_poll()
            return
        self._schedule()
        if self.entry.pref_disable_polling or not (names := self._missing()):
            return
        signed_in = await self._run(names, dt_util.now())
        self._finish(signed_in)
        if signed_in and not self._stopped:
            self._schedule_retry()

    @callback
    def async_stop(self) -> None:
        """Cancel the planned poll and the midnight update."""
        self._stopped = True
        self._cancel_poll()
        self._cancel_retry()
        if self._unsub_midnight:
            self._unsub_midnight()
            self._unsub_midnight = None

    def _cancel_poll(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    def _cancel_retry(self) -> None:
        if self._unsub_retry:
            self._unsub_retry()
            self._unsub_retry = None

    @callback
    def _refresh(self, _now: datetime) -> None:
        """Values that change by the clock: no request."""
        self._notify()

    @callback
    def async_add_listener(self, update: Callable[[], None]) -> CALLBACK_TYPE:
        """Call `update` after every poll."""
        self._listeners.append(update)
        return lambda: self._listeners.remove(update)

    def _plan(self, day: date) -> DayPlan | None:
        sunrise = get_astral_event_date(self.hass, "sunrise", day)
        sunset = get_astral_event_date(self.hass, "sunset", day)
        if sunrise is None or sunset is None:  # polar day or night
            return None
        return plan_day(dt_util.as_local(sunrise), dt_util.as_local(sunset))

    def next_slot(self, now: datetime) -> datetime:
        """The next planned poll after `now`."""
        for days in (0, 1):
            plan = self._plan(now.date() + timedelta(days=days))
            if plan and (slot := next_poll_after(plan, now)):
                return slot
        return now + timedelta(days=1)

    def _schedule(self) -> None:
        """Plan the next poll."""
        self._cancel_poll()
        # The system option "enable polling for changes"; changing it reloads.
        if self.entry.pref_disable_polling:
            return
        when = self.next_slot(dt_util.now())
        self._unsub = async_track_point_in_time(self.hass, self.async_poll, when)

    def _schedule_retry(self) -> None:
        """Try the failed requests again, as long as that is before the next poll."""
        self._cancel_retry()
        if not self._pending or self.entry.pref_disable_polling:
            return
        now = dt_util.now()
        when = now + retry_delay(self._attempt)
        if when < self.next_slot(now):
            self._unsub_retry = async_track_point_in_time(self.hass, self.async_retry, when)

    def _enabled(self, key: str) -> bool:
        """Whether the sensor is enabled, or not registered yet."""
        registry = er.async_get(self.hass)
        site_id = self.entry.data[CONF_SITE_ID]
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{site_id}_{key}")
        return entity_id is None or not registry.async_get(entity_id).disabled

    def _wanted(self, request: str) -> bool:
        """Whether any sensor fed by the request is enabled."""
        return any(self._enabled(key) for key in REQUEST_SENSORS[request])

    def _has_value(self, key: str) -> bool:
        """Whether the sensor has something saved to show."""
        if key == "current_power":
            return self.power_w is not None
        if key in REQUEST_PATHS:
            return key in self.data.get("units", {})
        saved = {"lifetime_energy": "lifetime_wh", "today_energy": "today_wh", "alerts": "alerts"}
        if key in saved:
            return saved[key] in self.data
        return self.value(key) is not None

    def _missing(self) -> list[str]:
        """The requests that would give an enabled sensor its first value."""
        asked = set(self.data.get("asked", ()))
        # A power from an earlier day is no value either.
        if "power_updated" in self.data:
            asked.discard("current_power")
        names = [
            name
            for name, keys in REQUEST_SENSORS.items()
            if any(
                key not in asked and self._enabled(key) and not self._has_value(key)
                for key in keys
            )
        ]
        return sorted(names, key=lambda name: name == "credits")  # credits last

    async def _poll_overview(self, site_id: str, now: datetime) -> None:
        """The production total and what comes with it."""
        overview = await self.client.overview(
            site_id,
            self.entry.data[CONF_INSTALLATION_DATE],
            now.isoformat(timespec="seconds"),
        )
        self.raw["overview"] = overview
        self._record(parse.lifetime_wh(overview), now)
        values = parse.overview_values(overview)
        self._merge(values)
        self._own_yield = "specific_yield" not in values
        trees = int(self.data["lifetime_wh"] / 1000 * TREES_PER_KWH)
        self._merge({"trees_planted": trees})

    async def async_poll(self, _now: datetime | None = None) -> None:
        """Make the requests that are due, then plan the next poll."""
        self._unsub = None
        self._cancel_retry()
        self._pending, self._attempt, self._refused = [], 0, set()
        now = dt_util.now()
        complete = bool(self.data.get("complete"))
        if not complete:
            self.data.pop("daily", None)
        signed_in = await self._run(self._hourly(now, everything=not complete), now)
        if signed_in:
            self.data["complete"] = True
            signed_in = await self._run(self._daily(now), now)
        if signed_in and self._wanted("credits"):  # last, to count this poll too
            signed_in = await self._run(["credits"], now)
        self._finish(signed_in)
        if signed_in and not self._stopped:
            self._schedule()
            self._schedule_retry()

    async def async_retry(self, _now: datetime) -> None:
        """Make the failed requests again."""
        self._unsub_retry = None
        self._attempt += 1
        names, self._pending = self._pending, []
        signed_in = await self._run(names, dt_util.now())
        self._finish(signed_in)
        if signed_in and not self._stopped:
            self._schedule_retry()

    def _hourly(self, now: datetime, everything: bool) -> list[str]:
        """The requests of a poll: one kind of equipment in turn, at setup all."""
        names = [name for name in ("overview", "today") if self._wanted(name)]
        equipment = [name for _, name, _ in TELEMETRY if self._wanted(name)]
        if equipment and not everything:
            # Each day starts with the inverters, which Current power comes from.
            today = now.date().isoformat()
            turn = self.data.get("turn", 0) if self.data.get("turn_date") == today else 0
            equipment = [equipment[turn % len(equipment)]]
            self.data.update(turn=turn + 1, turn_date=today)
        return names + equipment

    def _due_day(self, now: datetime) -> str:
        """The latest day the daily values should cover.

        They are read with the day's last poll, when today is complete. Each is
        marked with the day it covers, so one missed that evening is made up
        later without cancelling that day's own.
        """
        last = self.next_slot(now).date() != now.date()
        return (now.date() if last else now.date() - timedelta(days=1)).isoformat()

    def _daily(self, now: datetime) -> list[str]:
        """The daily requests that are due."""
        due = self._due_day(now)
        done = self.data.setdefault("daily", {})
        names = [name for name, _, _ in DAILY] + ["alerts"]
        return [name for name in names if done.get(name, "") < due and self._wanted(name)]

    async def _run(self, names: list[str], now: datetime) -> bool:
        """Make the requests, noting those to retry; False if the sign-in is refused.

        A refused request is not retried: it is asked again when it is next due.
        """
        for name in names:
            try:
                await self._request(name, now)
                self.data["asked"] = sorted({*self.data.get("asked", ()), *REQUEST_SENSORS[name]})
            except ApiError as err:
                # A refused extra request may only be a missing scope.
                if isinstance(err, AuthError) and name in ("overview", "alerts"):
                    _LOGGER.warning("SolarEdge refused the sign-in; please sign in again")
                    self.entry.async_start_reauth(self.hass)
                    return False
                _LOGGER.debug("SolarEdge %s request failed: %s", name, err)
                if not isinstance(err, RefusedError):
                    self._pending.append(name)
                    continue
                self._refused.add(name)
                if name == "alerts" or any(name == item for item, _, _ in DAILY):
                    # Not before the next day's last poll.
                    self.data.setdefault("daily", {})[name] = self._due_day(now)
        return True

    async def _request(self, name: str, now: datetime) -> None:
        """Make one request and take in its answer."""
        site_id = self.entry.data[CONF_SITE_ID]
        if name == "overview":
            await self._poll_overview(site_id, now)
        elif name == "today":
            await self._poll_today(site_id, now)
        elif name == "credits":
            self.raw[name] = await self.client.credits()
            self._merge(parse.credit_values(self.raw[name]))
        elif name == "alerts":
            self.data["alerts"] = await self.client.alerts(site_id)
            self.data.setdefault("daily", {})["alerts"] = self._due_day(now)
        elif name in REQUEST_PATHS:
            await self._poll_telemetry(site_id, name, now)
        else:
            await self._poll_daily(site_id, name, now)

    async def _get(
        self, name: str, site_id: str, path: str, params: dict[str, str] | None
    ) -> Any:
        """Any request but the overview and the alerts."""
        self.raw[name] = await self.client.get(site_id, path, params)
        return self.raw[name]

    @callback
    def _finish(self, signed_in: bool) -> None:
        """Show and save what the requests brought."""
        if not signed_in:
            self._cancel_poll()
            self._pending = []
            self.data["stale"] = True
        else:
            # Keep the last values, and say once that they are old. A refused
            # extra request, such as a missing scope, is no reason for that.
            failed = [name for name in self._pending if name != "credits"]
            failed += sorted(self._refused & {"overview"})
            if failed and not self.data.get("stale"):
                _LOGGER.warning(
                    "SolarEdge update failed, keeping the last values: %s", ", ".join(failed)
                )
            self.data["stale"] = bool(failed)
        self._fill_specific_yield()
        self._notify()
        # Written in the background: a slow disk must not hold up the next poll.
        self._store.async_delay_save(lambda: self.data)

    def _fill_specific_yield(self) -> None:
        """Without SolarEdge's figure: kWh since the installation per kWp."""
        peak = self.data.get("values", {}).get("peak_power")
        if self._own_yield and peak:
            self._merge({"specific_yield": self.data["lifetime_wh"] / 1000 / peak})

    def _merge(self, values: dict[str, Any]) -> None:
        self.data.setdefault("values", {}).update(
            {
                key: round(value, DECIMALS) if isinstance(value, float) else value
                for key, value in values.items()
            }
        )

    async def _poll_today(self, site_id: str, now: datetime) -> None:
        """Today's production so far."""
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        params = {
            "from": midnight.isoformat(timespec="seconds"),
            "to": now.isoformat(timespec="seconds"),
        }
        body = await self._get("today", site_id, "/overview", params)
        try:
            today = parse.lifetime_wh(body)
        except ApiError:
            return
        # A figure as large as the lifetime total means the range was ignored.
        if not 0 <= today < self.data.get("lifetime_wh", float("inf")):
            return
        day = now.date().isoformat()
        if self.data.get("today_date") == day:  # it never goes down within a day
            today = max(today, self.data["today_wh"])
        self.data.update(today_wh=round(today, DECIMALS), today_date=day)

    async def _poll_telemetry(self, site_id: str, name: str, now: datetime) -> None:
        """The latest readings of one kind of equipment."""
        body = await self._get(name, site_id, REQUEST_PATHS[name], _recent(now))
        if units := parse.telemetry_units(body):
            self.data.setdefault("units", {})[name] = units
            if name == "inverters":
                self._record_power(units, now)

    def _record_power(self, units: list[dict[str, Any]], now: datetime) -> None:
        """The power of all inverters together, from their latest quarter hour."""
        powers = [unit["power_w"] for unit in units if "power_w" in unit]
        if powers:
            self.data.update(
                power_w=round(sum(powers), DECIMALS),
                power_updated=now.isoformat(timespec="seconds"),
            )

    async def _poll_daily(self, site_id: str, name: str, now: datetime) -> None:
        """One of the DAILY requests."""
        year = {
            "from": now.replace(month=1, day=1, hour=0, minute=0, second=0).isoformat(
                timespec="seconds"
            ),
            "to": now.isoformat(timespec="seconds"),
            "resolution": "MONTH",
        }
        path, read = next((path, read) for item, path, read in DAILY if item == name)
        params = {"energy": year, "environment": {"unit": "METRIC"}}.get(name)
        self._merge(read(await self._get(name, site_id, path, params)))
        self.data.setdefault("daily", {})[name] = self._due_day(now)

    def _record(self, value: float, now: datetime) -> None:
        """Store a reading of the production total."""
        last = self.data.get("lifetime_wh")
        # Lifetime energy never goes down.
        total = round(value if last is None else max(value, last), DECIMALS)
        self.data.update(
            lifetime_wh=total, updated=now.isoformat(timespec="seconds"), stale=False
        )

    @property
    def power_w(self) -> float | None:
        """Today's latest reading of the inverters' power."""
        if "power_updated" not in self.data:
            return None
        now = dt_util.now()
        updated = dt_util.parse_datetime(self.data["power_updated"])
        if updated is None or updated.date() != now.date():
            # Before the day's first poll it is night; later it is unknown.
            plan = self._plan(now.date())
            return 0 if plan and now < plan.overview_times[0] else None
        return self.data["power_w"]

    @property
    def today_wh(self) -> float | None:
        """Energy produced today; 0 until the first reading of the day."""
        if "today_wh" not in self.data:
            return None
        if self.data["today_date"] != dt_util.now().date().isoformat():
            return 0
        return self.data["today_wh"]

    def value(self, key: str) -> Any:
        """A reported value; a month's or year's total is 0 once that has ended."""
        values = self.data.get("values", {})
        value = values.get(key)
        length = {"energy_month": 7, "energy_year": 4}.get(key)  # of YYYY-MM
        period = values.get("energy_period")
        if value is None or not length or not period:
            return value
        return value if period[:length] == dt_util.now().isoformat()[:length] else 0

    def _notify(self) -> None:
        for update in list(self._listeners):
            update()
