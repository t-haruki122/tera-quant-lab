"""Regular trading sessions, used to keep quotes cached while a market is closed.

Holidays are not modelled: on a holiday the normal cache TTL applies.
"""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

# Yahoo's quotes lag, so a session ends 20 minutes after its real close.
TOKYO = (ZoneInfo("Asia/Tokyo"), time(9), time(15, 50))
NEW_YORK = (ZoneInfo("America/New_York"), time(9, 30), time(16, 20))
US_INDICES = {"^GSPC", "^DJI", "^IXIC", "^VIX", "^TNX"}


def closed_since(symbol: str, cached_at: datetime, now: datetime) -> bool:
    """Whether the symbol's market stayed closed from cached_at until now (both UTC)."""
    cached_at, now = (value.replace(tzinfo=UTC) if value.tzinfo is None else value for value in (cached_at, now))
    if now <= cached_at:
        return True
    if symbol.endswith("-USD"):
        return False
    if symbol.endswith(".T") or symbol == "^N225":
        zone, opens, closes = TOKYO
    elif symbol in US_INDICES or not any(mark in symbol for mark in ".=^"):
        zone, opens, closes = NEW_YORK
    else:
        # Other exchanges, currencies and futures: rely on the weekend only.
        day = cached_at.date()
        reopens = datetime.combine(day + timedelta(days=6 - day.weekday()), time(21), UTC)
        return day.weekday() >= 5 and now <= reopens
    day = cached_at.astimezone(zone).date()
    while day <= now.astimezone(zone).date():
        if day.weekday() < 5 and max(datetime.combine(day, opens, zone), cached_at) < min(
            datetime.combine(day, closes, zone), now,
        ):
            return False
        day += timedelta(days=1)
    return True
