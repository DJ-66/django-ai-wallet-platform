"""Calculate event occurrences without duplicating event records."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Occurrence:
    start_at: datetime
    end_at: datetime | None

    def is_active(self, now):
        return (
            self.end_at is not None
            and self.start_at <= now < self.end_at
        )


def next_occurrence(
    *,
    start_at,
    end_at,
    now,
    frequency="once",
    weekdays=(),
    until=None,
    timezone_name="America/Asuncion",
    skipped_dates=(),
):
    """Return the current or next occurrence, or None."""

    if frequency == "once":
        if (end_at or start_at) > now:
            return Occurrence(start_at, end_at)
        return None

    if frequency not in {"daily", "weekly", "monthly"}:
        raise ValueError("Unsupported event frequency")

    if end_at is None:
        raise ValueError("Recurring events require an end time")

    if any(
        value.utcoffset() is None
        for value in (start_at, end_at, now)
    ):
        raise ValueError("Timezone-aware datetimes required")

    zone = ZoneInfo(timezone_name)

    first = start_at.astimezone(zone)
    last = end_at.astimezone(zone)

    duration = (
        last.replace(tzinfo=None)
        - first.replace(tzinfo=None)
    )

    if not timedelta(0) < duration <= timedelta(days=1):
        raise ValueError("Recurring event duration must be 0–24 hours")

    selected = set(weekdays)

    if frequency == "weekly" and (
        not selected
        or not selected.issubset(range(7))
        or first.weekday() not in selected
    ):
        raise ValueError("Invalid weekly event days")

    if until is not None and until < first.date():
        raise ValueError("Series end precedes first occurrence")

    skipped = set(skipped_dates)

    day = max(
        first.date(),
        now.astimezone(zone).date() - timedelta(days=1),
    )

    while until is None or day <= until:
        matches = (
            frequency == "daily"
            or (
                frequency == "weekly"
                and day.weekday() in selected
            )
            or (
                frequency == "monthly"
                and day.day == first.day
            )
        )

        if matches and day not in skipped:
            wall_start = datetime.combine(day, first.time())
            wall_end = wall_start + duration

            begin = wall_start.replace(tzinfo=zone)
            finish = wall_end.replace(tzinfo=zone)

            # Do not silently shift nonexistent DST times.
            begin_valid = (
                begin.astimezone(timezone.utc)
                .astimezone(zone)
                .replace(tzinfo=None) == wall_start
            )

            finish_valid = (
                finish.astimezone(timezone.utc)
                .astimezone(zone)
                .replace(tzinfo=None) == wall_end
            )

            begin = begin.astimezone(timezone.utc)
            finish = finish.astimezone(timezone.utc)

            if (
                begin_valid
                and finish_valid
                and begin >= start_at
                and finish > begin
                and finish > now
            ):
                return Occurrence(begin, finish)

        day += timedelta(days=1)

    return None
