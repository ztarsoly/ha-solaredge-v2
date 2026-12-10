"""Simulate a year of requests for a site against the monthly credit limit.

Usage: python -I scripts/simulate.py [year] [lat] [lon] [tz]
"""

from __future__ import annotations

import calendar
import sys
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "custom_components" / "solaredge_v2"))

from astral import LocationInfo  # noqa: E402
from astral.sun import sun  # noqa: E402
from scheduler import plan_day  # noqa: E402

MONTHLY_CREDITS = 2000
CREDITS_PER_CALL = 1  # verify against the real ledger / headers


def main() -> None:
    year = int(sys.argv[1]) if len(sys.argv) > 1 else 2027
    lat = float(sys.argv[2]) if len(sys.argv) > 2 else 47.53
    lon = float(sys.argv[3]) if len(sys.argv) > 3 else 21.63
    tzname = sys.argv[4] if len(sys.argv) > 4 else "Europe/Budapest"
    tz = ZoneInfo(tzname)
    loc = LocationInfo("site", "x", tzname, lat, lon)

    print(f"Limit {MONTHLY_CREDITS}/month, {CREDITS_PER_CALL} credit/call")
    print(f"{'month':>5} {'credits':>8} {'spare':>6} {'overview/day':>13}")
    for month in range(1, 13):
        dim = calendar.monthrange(year, month)[1]
        used = 0
        overview = 0
        for day in range(1, dim + 1):
            s = sun(loc.observer, date=date(year, month, day), tzinfo=tz)
            plan = plan_day(s["sunrise"], s["sunset"])
            used += plan.calls * CREDITS_PER_CALL
            overview += len(plan.overview_times)
        print(f"{month:>5} {used:>8} {MONTHLY_CREDITS - used:>6} {overview / dim:>13.1f}")


if __name__ == "__main__":
    main()
