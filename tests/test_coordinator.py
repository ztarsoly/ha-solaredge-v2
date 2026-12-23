"""Tests for the poller."""

from collections.abc import Generator
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from homeassistant.util import dt as dt_util

from custom_components.solaredge_v2.api import (
    ApiError,
    AuthError,
    CreditLimitError,
    RefusedError,
)
from custom_components.solaredge_v2.coordinator import REQUEST_SENSORS, SolarEdgePoller

from .conftest import INTEGRATION

TZ = ZoneInfo("Europe/Budapest")
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=TZ)
POLLER = f"{INTEGRATION}.coordinator"


def sun(hass, event: str, day) -> datetime:
    """Sunrise at 07:16 and sunset at 15:42 every day."""
    hour, minute = (7, 16) if event == "sunrise" else (15, 42)
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)


def registry(mocks: MagicMock) -> MagicMock:
    """An entity registry where the keys in `mocks.disabled` are disabled."""
    mocks.disabled = set()
    fake = MagicMock()
    fake.async_get_entity_id.side_effect = lambda domain, platform, unique_id: (
        unique_id.removeprefix("123456_")
    )
    fake.async_get.side_effect = lambda key: MagicMock(disabled=key in mocks.disabled)
    return fake


@pytest.fixture
def env() -> Generator[MagicMock]:
    """Fix the time and the sun, and record the planned polls."""
    mocks = MagicMock()
    mocks.store.async_load = AsyncMock(return_value=None)
    default_tz = dt_util.DEFAULT_TIME_ZONE
    dt_util.set_default_time_zone(TZ)
    with (
        patch(f"{POLLER}.Store", return_value=mocks.store),
        patch(f"{POLLER}.get_astral_event_date", side_effect=sun) as mocks.sun,
        patch(f"{POLLER}.async_track_point_in_time") as mocks.track,
        patch(f"{POLLER}.async_track_time_change") as mocks.midnight,
        patch(f"{POLLER}.er.async_get", return_value=registry(mocks)),
        patch(f"{POLLER}.dt_util.now", return_value=NOW) as mocks.now,
    ):
        yield mocks
    dt_util.set_default_time_zone(default_tz)


def total_of(value: float) -> dict:
    """An overview with a production total."""
    return {"production": {"total": value, "unit": "WH"}}


@pytest.fixture
def client() -> MagicMock:
    """A client that returns 5000 Wh, one alert and nothing extra."""
    mock = MagicMock()
    mock.overview = AsyncMock(return_value=total_of(5000))
    mock.get = AsyncMock(return_value={})
    mock.alerts = AsyncMock(return_value=1)
    mock.credits = AsyncMock(return_value={"hardCap": 2000, "consumed": 500})
    return mock


def planned(env: MagicMock) -> datetime:
    """When the next poll was planned."""
    return env.track.call_args.args[2]


async def test_first_start_polls_and_saves(hass, entry, env, client) -> None:
    """Without saved values one poll is made and the next slot planned."""
    poller = SolarEdgePoller(hass, entry, client)
    listener = MagicMock()
    remove = poller.async_add_listener(listener)
    await poller.async_start()
    assert poller.data["lifetime_wh"] == 5000 and poller.data["alerts"] == 1
    assert planned(env) == NOW.replace(minute=55)
    env.store.async_delay_save.assert_called_once()
    assert env.store.async_delay_save.call_args.args[0]() is poller.data
    listener.assert_called_once()
    remove()
    env.midnight.call_args.args[1](NOW)
    poller.async_stop()
    env.track.return_value.assert_called_once()
    env.midnight.return_value.assert_called_once()
    poller.async_stop()


def answered(**data) -> dict:
    """Saved data of a version in which every request was answered."""
    keys = sorted({key for keys in REQUEST_SENSORS.values() for key in keys})
    return {"complete": True, "asked": keys, **data}


async def test_restart_costs_no_request(hass, entry, env, client) -> None:
    """Saved values are used until the next slot, and missing ones not asked again."""
    env.store.async_load.return_value = answered(lifetime_wh=1)
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_load()
    await poller.async_start()
    client.overview.assert_not_called()
    client.credits.assert_not_called()
    assert not paths(client)
    assert planned(env) == NOW.replace(minute=55)


async def test_a_start_reads_what_has_no_value(hass, entry, env, client) -> None:
    """Such as a new sensor: only its request, and only once."""
    saved = answered(lifetime_wh=1)
    saved["asked"].remove("credits_left")
    env.store.async_load.return_value = saved
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_load()
    await poller.async_start()
    assert poller.value("credits_left") == 1500
    client.overview.assert_not_called()
    assert not paths(client)
    assert planned(env) == NOW.replace(minute=55)
    await poller.async_start()
    client.credits.assert_awaited_once()


async def test_a_start_reads_the_power_of_a_new_day(hass, entry, env, client) -> None:
    """An earlier day's power is no value once the sun is up."""
    env.store.async_load.return_value = answered(
        power_w=5, power_updated="2026-12-08T15:55:00+01:00"
    )
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_load()
    await poller.async_start()
    assert paths(client) == ["/inverters/telemetry"]


async def test_a_failed_first_read_is_retried(hass, entry, env, client) -> None:
    """It stays unanswered, so a later start asks again."""
    env.store.async_load.return_value = {"complete": True}
    client.alerts.side_effect = ApiError("down")
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_load()
    await poller.async_start()
    assert env.track.call_args.args[1].__name__ == "async_retry"
    assert "alerts" not in poller.data["asked"]
    assert "lifetime_energy" in poller.data["asked"]


async def test_a_start_respects_disabled_polling(hass, entry, env, client) -> None:
    """No request with the system option off."""
    entry.pref_disable_polling = True
    env.store.async_load.return_value = {"complete": True}
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_load()
    await poller.async_start()
    client.overview.assert_not_called()


async def test_a_start_with_a_refused_sign_in(hass, entry, env, client) -> None:
    """The user is asked to sign in, and nothing more is planned."""
    env.store.async_load.return_value = {"complete": True}
    client.overview.side_effect = AuthError()
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_load()
    await poller.async_start()
    entry.async_start_reauth.assert_called_once_with(hass)


async def test_lifetime_never_decreases_and_alerts_once_a_day(hass, entry, env, client) -> None:
    """A lower total is ignored; alerts are read once a day."""
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    client.overview.return_value = total_of(4000)
    await poller.async_poll()
    assert poller.data["lifetime_wh"] == 5000
    assert client.alerts.await_count == 1
    env.now.return_value = NOW + timedelta(days=1)
    await poller.async_poll()
    assert client.alerts.await_count == 2


async def test_failure_keeps_values_and_warns_once(hass, entry, env, client, caplog) -> None:
    """Values stay, marked stale."""
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    client.overview.side_effect = ApiError("down")
    await poller.async_poll()
    await poller.async_poll()
    assert poller.data["lifetime_wh"] == 5000 and poller.data["stale"]
    assert caplog.text.count("keeping the last values") == 1


async def retry(env, poller) -> int:
    """Run the planned retry at its time; return the minutes it was away."""
    when, run = env.track.call_args.args[2], env.track.call_args.args[1]
    assert run.__name__ == "async_retry"
    minutes = int((when - env.now.return_value).total_seconds() / 60)
    env.now.return_value = when
    await run(when)
    return minutes


async def test_a_failed_request_is_retried_until_the_next_poll(hass, entry, env, client) -> None:
    """After 1, 2, 4... minutes, only what failed; the next poll takes over."""
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()  # setup at noon, the next poll is at 12:55
    client.overview.side_effect = ApiError("down")
    await poller.async_poll()
    paths(client)
    assert [await retry(env, poller) for _ in range(4)] == [1, 2, 4, 8]
    assert not paths(client)  # the others succeeded
    planned_before = env.track.call_count
    # This one is at 12:31; another 32 minutes would pass the 12:55 poll.
    assert await retry(env, poller) == 16
    assert env.track.call_count == planned_before
    client.overview.side_effect = None
    await poller.async_poll()
    assert env.track.call_args.args[1].__name__ == "async_poll"
    assert poller.data["stale"] is False


async def test_a_retry_that_succeeds_ends_the_chain(hass, entry, env, client) -> None:
    """The missing values arrive and nothing more is planned."""
    client.alerts.side_effect = [ApiError("down"), 3]
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    assert "alerts" not in poller.data and poller.data["stale"]
    env.track.reset_mock()
    env.track.return_value.reset_mock()
    await poller.async_retry(NOW)
    assert poller.data["alerts"] == 3 and poller.data["stale"] is False
    env.track.assert_not_called()


async def test_unloading_cancels_the_retry(hass, entry, env, client) -> None:
    """Both timers."""
    client.overview.side_effect = ApiError("down")
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    poller.async_stop()
    assert env.track.return_value.call_count == 2


async def test_refused_sign_in_during_a_retry(hass, entry, env, client) -> None:
    """The planned poll is cancelled too."""
    client.overview.side_effect = ApiError("down")
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    client.overview.side_effect = AuthError()
    env.track.reset_mock()
    await poller.async_retry(NOW)
    entry.async_start_reauth.assert_called_once_with(hass)
    env.track.assert_not_called()


async def test_refused_sign_in_stops_and_asks_again(hass, entry, env, client) -> None:
    """No further polls until the user signs in."""
    client.overview.side_effect = AuthError()
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    entry.async_start_reauth.assert_called_once_with(hass)
    env.track.assert_not_called()


async def test_stop_during_a_poll(hass, entry, env, client) -> None:
    """A poll that ends after unloading plans nothing."""
    poller = SolarEdgePoller(hass, entry, client)
    env.store.async_delay_save.side_effect = lambda data: poller.async_stop()
    await poller.async_poll()
    env.track.assert_not_called()


async def read(poller, env, client, when: datetime, total: float) -> None:
    """One reading at a given time."""
    env.now.return_value = when
    client.overview.return_value = total_of(total)
    await poller.async_poll()


def inverters(*watts: float) -> dict:
    """An inverter telemetry response, one power series per inverter."""
    return {
        "inverters": {
            f"s{number}": {"power": {"unit": "W", "values": [{"value": value}]}}
            for number, value in enumerate(watts)
        }
    }


def telemetry(client: MagicMock) -> dict:
    """Answer the inverter reading with what is put in "now"."""
    answers = {"now": inverters(300, 200)}
    client.get.side_effect = lambda site, path, params: (
        answers["now"] if path == "/inverters/telemetry" else {}
    )
    return answers


async def test_power_is_the_inverters_together(hass, entry, env, client) -> None:
    """Added up; an unreadable answer keeps the last one."""
    answers = telemetry(client)
    poller = SolarEdgePoller(hass, entry, client)
    assert poller.power_w is None
    await poller.async_poll()
    assert poller.power_w == 500
    answers["now"] = {}
    await poller.async_poll()
    assert poller.power_w == 500
    answers["now"] = inverters(None)  # nothing measured
    await poller.async_poll()
    assert poller.power_w == 500


async def test_the_last_power_stays_until_midnight(hass, entry, env, client) -> None:
    """Also after the last poll; then 0, and unknown if the morning poll fails."""
    answers = telemetry(client)
    poller = SolarEdgePoller(hass, entry, client)
    env.now.return_value = NOW.replace(hour=15, minute=55)
    answers["now"] = inverters(40)
    await poller.async_poll()
    env.now.return_value = NOW.replace(hour=23)
    assert poller.power_w == 40
    env.now.return_value = NOW.replace(day=10, hour=3)
    assert poller.power_w == 0
    env.now.return_value = NOW.replace(day=10, hour=8)
    assert poller.power_w is None


async def test_current_power_alone_reads_the_inverters(hass, entry, env, client) -> None:
    """The reading is made also with the Inverters sensor disabled."""
    env.disabled |= {"inverters", "batteries", "meters"}
    telemetry(client)
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    assert poller.power_w == 500
    env.disabled.add("current_power")
    paths(client)
    await poller.async_poll()
    assert not [path for path in paths(client) if path.endswith("telemetry")]


async def test_today_is_read_every_poll(hass, entry, env, client) -> None:
    """From SolarEdge, never lower within a day, and 0 after midnight."""
    answers = {"/overview": total_of(300)}
    client.get.side_effect = lambda site, path, params: answers.get(path, {})
    poller = SolarEdgePoller(hass, entry, client)
    assert poller.today_wh is None
    await poller.async_poll()
    assert poller.today_wh == 300
    params = next(c.args[2] for c in client.get.call_args_list if c.args[1] == "/overview")
    assert params == {"from": "2026-12-09T00:00:00+01:00", "to": "2026-12-09T12:00:00+01:00"}
    answers["/overview"] = total_of(450)
    await poller.async_poll()
    assert poller.today_wh == 450
    # A lower figure, an unreadable one and one that ignores the range change nothing.
    for answer in (total_of(400), {}, total_of(5000)):
        answers["/overview"] = answer
        await poller.async_poll()
        assert poller.today_wh == 450
    env.now.return_value = NOW + timedelta(days=1)
    assert poller.today_wh == 0
    answers["/overview"] = total_of(20)
    await poller.async_poll()
    assert poller.today_wh == 20


def test_next_slot_after_the_last_poll_is_tomorrow(hass, entry, env, client) -> None:
    """After sunset the next slot is tomorrow's first."""
    poller = SolarEdgePoller(hass, entry, client)
    assert poller.next_slot(NOW.replace(hour=23)) == datetime(2026, 12, 10, 7, 55, tzinfo=TZ)


def test_no_sun(hass, entry, env, client) -> None:
    """Without sunrise there is no slot; look again a day later."""
    env.sun.side_effect = None
    env.sun.return_value = None
    assert SolarEdgePoller(hass, entry, client).next_slot(NOW) == NOW + timedelta(days=1)


def paths(client: MagicMock) -> list[str]:
    """The extra requests made since the last call of this."""
    made = [call.args[1] for call in client.get.call_args_list]
    client.get.reset_mock()
    return made


async def test_daily_requests_once_and_telemetry_in_turn(hass, entry, env, client) -> None:
    """Everything at first, then one telemetry per poll; the rest once a day."""
    entry.data["devices"] = [{"type": "INVERTER"}, {"type": "BATTERY"}]
    client.get.return_value = [{"soc": 50}]
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    assert paths(client) == [
        "/overview",
        "/inverters/telemetry",
        "/storage/telemetry",
        "/meters/telemetry",
        "/energy",
        "/environmental-benefits",
        "",
    ]
    await poller.async_poll()
    assert paths(client) == ["/overview", "/inverters/telemetry"]
    await poller.async_poll()
    assert paths(client) == ["/overview", "/storage/telemetry"]
    assert set(poller.data["units"]) == {"inverters", "batteries", "meters"}


async def test_a_failed_extra_request_is_asked_again(hass, entry, env, client) -> None:
    """A daily one is not marked as read."""
    entry.data["devices"] = []
    client.get.side_effect = ApiError("down")
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    paths(client)
    assert poller.data["stale"] and not poller.data["daily"].keys() - {"alerts"}
    await poller.async_retry(NOW)
    assert sorted(paths(client)) == sorted(
        [
            "/overview",
            "/inverters/telemetry",
            "/storage/telemetry",
            "/meters/telemetry",
            "/energy",
            "/environmental-benefits",
            "",
        ]
    )
    entry.async_start_reauth.assert_not_called()


async def test_a_refused_request_waits_for_its_next_turn(hass, entry, env, client) -> None:
    """No retry; hourly ones at the next poll, daily ones the next evening."""
    client.get.side_effect = AuthError()  # such as a missing scope
    client.alerts.side_effect = RefusedError("HTTP 404")
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    entry.async_start_reauth.assert_not_called()
    assert env.track.call_args.args[1].__name__ == "async_poll"
    assert poller.data["stale"] is False
    paths(client)
    await poller.async_poll()
    assert paths(client) == ["/overview", "/inverters/telemetry"]
    client.alerts.assert_awaited_once()
    # The day's last poll asks for the daily ones again.
    env.now.return_value = NOW.replace(hour=15, minute=55)
    await poller.async_poll()
    assert {"/energy", "/environmental-benefits", ""} <= set(paths(client))
    assert client.alerts.await_count == 2


async def test_credits_left(hass, entry, env, client) -> None:
    """Read with each poll; a failure is retried and does not mark the values old."""
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    assert poller.value("credits_left") == 1500
    client.credits.side_effect = ApiError("down")
    await poller.async_poll()
    assert poller.value("credits_left") == 1500 and poller.data["stale"] is False
    assert env.track.call_args.args[1].__name__ == "async_retry"


async def test_used_up_credits_are_not_retried(hass, entry, env, client) -> None:
    """Only the next poll asks again."""
    client.overview.side_effect = CreditLimitError()
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    assert env.track.call_args.args[1].__name__ == "async_poll"


async def test_a_refused_overview_is_stale_but_not_retried(hass, entry, env, client) -> None:
    """The main value is missing, so say so."""
    client.overview.side_effect = RefusedError("HTTP 404")
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    assert poller.data["stale"]
    assert env.track.call_args.args[1].__name__ == "async_poll"


async def test_telemetry_order(hass, entry, env, client) -> None:
    """Inverter, battery, meter, then the inverter again."""
    entry.data["devices"] = [{"type": "METER"}, {"type": "BATTERY"}, {"type": "INVERTER"}]
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    paths(client)  # setup asks for all of them
    for _ in range(4):
        await poller.async_poll()
    assert [path for path in paths(client) if path.endswith("telemetry")] == [
        "/inverters/telemetry",
        "/storage/telemetry",
        "/meters/telemetry",
        "/inverters/telemetry",
    ]


async def test_each_day_starts_with_the_inverters(hass, entry, env, client) -> None:
    """A new day restarts the turns; a retry asks for the same equipment."""
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()  # setup
    await poller.async_poll()
    paths(client)

    async def read(run) -> list[str]:
        await run()
        return [path for path in paths(client) if path.endswith("telemetry")]

    assert await read(poller.async_poll) == ["/storage/telemetry"]
    env.now.return_value = NOW + timedelta(days=1)
    client.get.side_effect = ApiError("down")
    assert await read(poller.async_poll) == ["/inverters/telemetry"]
    client.get.side_effect = None
    assert await read(lambda: poller.async_retry(NOW)) == ["/inverters/telemetry"]
    assert await read(poller.async_poll) == ["/storage/telemetry"]


async def test_setup_fills_today_and_power(hass, entry, env, client) -> None:
    """Today's production and the power are there from the start."""
    answers = {
        "/overview": total_of(300),
        "/inverters/telemetry": inverters(1500),
    }
    client.get.side_effect = lambda site, path, params: answers.get(path, {})
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_start()
    assert poller.today_wh == 300 and poller.power_w == 1500


async def test_an_upgrade_fetches_everything_once(hass, entry, env, client) -> None:
    """Saved values from an older version are completed."""
    env.store.async_load.return_value = {"lifetime_wh": 1, "daily": {"site": "2026-12-09"}}
    env.disabled |= {"inverters", "batteries", "meters", "current_power"}
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_load()
    await poller.async_start()
    assert "" in paths(client) and poller.data["complete"]
    await poller.async_poll()
    assert paths(client) == ["/overview"]


async def test_disabled_sensors_cost_no_request(hass, entry, env, client) -> None:
    """A request is left out when everything it feeds is disabled."""
    env.disabled |= {"batteries", "meters", "co2_saved", "ev_distance", "current_power"}
    env.disabled |= {"peak_power", "alerts", "energy_month"}
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    assert paths(client) == [
        "/overview",
        "/inverters/telemetry",
        "/energy",
        "",
    ]
    client.alerts.assert_not_called()
    await poller.async_poll()
    assert paths(client) == ["/overview", "/inverters/telemetry"]
    # Enabled again: asked for at the next poll, also a daily one.
    env.disabled -= {"co2_saved", "meters"}
    await poller.async_poll()
    assert paths(client) == ["/overview", "/meters/telemetry", "/environmental-benefits"]


async def test_nothing_enabled_asks_nothing(hass, entry, env, client) -> None:
    """Not even the overview."""
    env.disabled |= {key for keys in REQUEST_SENSORS.values() for key in keys}
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    client.overview.assert_not_called()
    client.alerts.assert_not_called()
    assert not paths(client) and poller.data["stale"] is False


async def test_a_sensor_not_registered_yet_is_wanted(hass, entry, env, client) -> None:
    """Without a registry entry the request is made."""
    with patch(f"{POLLER}.er.async_get") as get:
        get.return_value.async_get_entity_id.return_value = None
        await SolarEdgePoller(hass, entry, client).async_poll()
    client.alerts.assert_awaited_once()


async def test_polling_disabled_by_the_system_option(hass, entry, env, client) -> None:
    """The first read is still made, but nothing is planned."""
    entry.pref_disable_polling = True
    client.overview.side_effect = ApiError("down")
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_start()
    client.overview.assert_awaited_once()
    env.track.assert_not_called()


async def test_a_failure_during_setup_repeats_only_what_is_missing(
    hass, entry, env, client
) -> None:
    """The site details failed: they alone are asked for again."""
    refused = [True]

    def get(site, path, params):
        if path == "" and refused:
            refused.pop()
            raise ApiError("down")
        return {}

    client.get.side_effect = get
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    paths(client)
    await poller.async_retry(NOW)
    assert paths(client) == [""]


async def test_daily_requests_come_with_the_last_poll(hass, entry, env, client) -> None:
    """Once in the evening; a missed evening is made up without losing the next."""
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()  # setup, at noon
    paths(client)

    async def daily_at(day: int, hour: int) -> bool:
        env.now.return_value = NOW.replace(day=day, hour=hour, minute=55)
        await poller.async_poll()
        return "/energy" in paths(client)

    assert not await daily_at(9, 14)
    assert await daily_at(9, 15)  # the last poll of the day
    assert not await daily_at(9, 16)
    assert not await daily_at(10, 7)
    # The 10th's last poll is missed: the next morning makes up for it.
    assert await daily_at(11, 7)
    assert not await daily_at(11, 8)
    assert await daily_at(11, 15)
    assert client.alerts.await_count == 4


async def test_month_and_year_start_from_zero(hass, entry, env, client) -> None:
    """A finished period's total is not shown as the new one's."""
    poller = SolarEdgePoller(hass, entry, client)
    assert poller.value("energy_month") is None
    poller.data["values"] = {"energy_month": 5, "energy_year": 50, "peak_power": 6}
    # Saved by an older version, without the period.
    assert poller.value("energy_month") == 5
    poller.data["values"]["energy_period"] = "2026-12"
    assert (poller.value("energy_month"), poller.value("energy_year")) == (5, 50)
    env.now.return_value = NOW.replace(year=2027, month=1, day=1)
    assert (poller.value("energy_month"), poller.value("energy_year")) == (0, 0)
    assert poller.value("peak_power") == 6
    poller.data["values"]["energy_period"] = "2027-01"
    env.now.return_value = NOW.replace(year=2027, month=2, day=1)
    assert (poller.value("energy_month"), poller.value("energy_year")) == (0, 50)


async def test_trees_follow_solaredges_formula(hass, entry, env, client) -> None:
    """kWh x 0.0117, cut to a whole number."""
    client.overview.return_value = total_of(60064412)
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    assert poller.data["values"]["trees_planted"] == 702


async def test_values_keep_two_decimals(hass, entry, env, client) -> None:
    """Stored and calculated values are rounded to two decimals."""
    client.get.side_effect = lambda site, path, params: (
        {"co2Emissions": 3.14159} if path == "/environmental-benefits" else {}
    )
    poller = SolarEdgePoller(hass, entry, client)
    await read(poller, env, client, NOW, 1000.1234)
    await read(poller, env, client, NOW + timedelta(minutes=45), 1100.4567)
    assert poller.data["lifetime_wh"] == 1100.46
    assert poller.data["values"]["co2_saved"] == 3.14


async def test_specific_yield_without_solaredges_figure(hass, entry, env, client) -> None:
    """Lifetime kWh per kWp, once the peak power is known."""
    site: dict = {}
    client.get.side_effect = lambda _site, path, params: site if path == "" else {}
    client.overview.return_value = total_of(60064480)
    poller = SolarEdgePoller(hass, entry, client)
    await poller.async_poll()
    assert "specific_yield" not in poller.data["values"]
    poller.data["daily"] = {}
    site["peakPower"] = 6.24
    await poller.async_poll()
    assert poller.data["values"]["specific_yield"] == 9625.72
    # SolarEdge's own figure wins.
    client.overview.return_value = total_of(60064480) | {"performance": {"specificYield": 6.69}}
    await poller.async_poll()
    assert poller.data["values"]["specific_yield"] == 6.69
