"""Polling schedule for SolarEdge's Monitoring API v2.

Pure Python, no Home Assistant imports, so it can be unit-tested and simulated.

The schedule is the same all year:

* an overview, a today's energy and a telemetry request every hour at :55, from the first :55 after
  sunrise to the first :55 after sunset. Home Assistant books energy into the
  hour the reading arrives, so :55 keeps the hour nearly complete and leaves
  time for a slow response or a few retries,
* energy history, environmental benefits, site details and
  alerts once a day, with the last poll, so they include the whole day,
* inventory only once, at setup (not part of the daily plan).

The monthly API limit is 2000 credits. At 1 credit per request (an assumption to
verify) the longest month uses about 1700.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

STEP_MIN = 60
OFFSET_MIN = 55
CALLS_PER_POLL = 3  # overview, today's energy and one telemetry
CALLS_PER_DAY = 4  # coordinator.DAILY and the alerts


@dataclass(frozen=True)
class DayPlan:
    """The requests of one day."""

    overview_times: tuple[datetime, ...]

    @property
    def calls(self) -> int:
        """Number of requests this day."""
        return CALLS_PER_POLL * len(self.overview_times) + CALLS_PER_DAY


def _ceil_to_grid(t: datetime) -> datetime:
    """First poll slot at or after `t`."""
    offset = timedelta(minutes=OFFSET_MIN)
    s = t - offset
    floor = s.replace(minute=s.minute - s.minute % STEP_MIN, second=0, microsecond=0)
    return (floor if floor == s else floor + timedelta(minutes=STEP_MIN)) + offset


def plan_day(sunrise: datetime, sunset: datetime) -> DayPlan:
    """Build one day's request schedule from its sun times."""
    times: list[datetime] = []
    t = _ceil_to_grid(sunrise)
    last = _ceil_to_grid(sunset)
    while t <= last:
        times.append(t)
        t += timedelta(minutes=STEP_MIN)

    return DayPlan(overview_times=tuple(times))


def next_poll_after(plan: DayPlan, now: datetime) -> datetime | None:
    """Next overview request strictly after `now`, or None if today is done."""
    return next((t for t in plan.overview_times if t > now), None)


def retry_delay(attempt: int) -> timedelta:
    """The wait before a retry: 1, 2, 4... minutes."""
    return timedelta(minutes=2**attempt)
