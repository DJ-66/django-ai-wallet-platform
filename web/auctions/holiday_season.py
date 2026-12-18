from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def holiday_2026_active(now=None):
    """Show the 2026 holiday decoration through January 1 in Paraguay."""
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("An aware datetime is required")
    try:
        local_day = now.astimezone(ZoneInfo("America/Asuncion")).date()
    except ZoneInfoNotFoundError:
        return False
    return date(2026, 12, 18) <= local_day < date(2027, 1, 2)
