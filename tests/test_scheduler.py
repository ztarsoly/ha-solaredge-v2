"""Tests for the polling schedule."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from custom_components.solaredge_v2.scheduler import next_poll_after, plan_day, retry_delay

TZ = ZoneInfo("Europe/Budapest")
WINTER = (datetime(2026, 12, 9, 7, 17, tzinfo=TZ), datetime(2026, 12, 9, 15, 38, tzinfo=TZ))
SUMMER = (datetime(2027, 6, 21, 4, 55, tzinfo=TZ), datetime(2027, 6, 21, 20, 50, tzinfo=TZ))


def test_polls_hourly_from_after_sunrise_to_after_sunset():
    """The polls cover the daylight at :55."""
    step = timedelta(hours=1)
    for sunrise, sunset in (WINTER, SUMMER):
        times = plan_day(sunrise, sunset).overview_times
        assert all(t.minute == 55 for t in times)
        assert all(b - a == step for a, b in zip(times, times[1:]))
        assert timedelta(0) <= times[0] - sunrise < step
        assert timedelta(0) <= times[-1] - sunset < step


def test_sunrise_with_seconds_is_rounded_up():
    """A first poll never falls before sunrise."""
    sunrise = WINTER[0].replace(minute=55, second=30)
    first = plan_day(sunrise, WINTER[1]).overview_times[0]
    assert first == sunrise.replace(hour=8, second=0)


def test_calls_counts_every_request():
    """Three requests per poll and four per day."""
    p = plan_day(*WINTER)
    assert p.calls == 3 * len(p.overview_times) + 4


def test_next_poll_after():
    """The next poll is the first one later than now."""
    p = plan_day(*WINTER)
    assert next_poll_after(p, p.overview_times[0]) == p.overview_times[1]
    assert next_poll_after(p, p.overview_times[-2]) == p.overview_times[-1]
    assert next_poll_after(p, p.overview_times[-1]) is None


def test_retry_delay():
    """The wait doubles with every try."""
    assert [retry_delay(attempt).total_seconds() for attempt in range(4)] == [60, 120, 240, 480]
