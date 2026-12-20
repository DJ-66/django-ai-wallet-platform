from datetime import date, datetime
from unittest import TestCase
from zoneinfo import ZoneInfo

from auctions.event_recurrence import next_occurrence


ZONE = ZoneInfo("America/Asuncion")


def dt(value):
    return datetime.fromisoformat(value).replace(tzinfo=ZONE)


class EventRecurrenceTests(TestCase):

    def occurrence(self, now, **changes):
        options = {
            "start_at": dt("2026-12-21T17:00"),
            "end_at": dt("2026-12-21T19:00"),
            "frequency": "weekly",
            "weekdays": (0,),
        }
        options.update(changes)

        return next_occurrence(
            now=dt(now), **options
        )

    def test_monday_upcoming(self):
        event = self.occurrence("2026-12-20T12:00")

        self.assertEqual(
            event.start_at,
            dt("2026-12-21T17:00")
        )

        self.assertFalse(
            event.is_active(dt("2026-12-20T12:00"))
        )

    def test_monday_event_active(self):
        event = self.occurrence("2026-12-21T18:00")

        self.assertTrue(
            event.is_active(dt("2026-12-21T18:00"))
        )

    def test_monday_event_ends_at_7pm(self):
        event = self.occurrence("2026-12-21T19:00")

        self.assertEqual(
            event.start_at,
            dt("2026-12-28T17:00")
        )

        self.assertFalse(
            event.is_active(dt("2026-12-21T19:00"))
        )

    def test_tuesday_not_active(self):
        event = self.occurrence("2026-12-22T18:00")

        self.assertEqual(
            event.start_at,
            dt("2026-12-28T17:00")
        )

        self.assertFalse(
            event.is_active(dt("2026-12-22T18:00"))
        )

    def test_multiple_weekdays(self):
        event = self.occurrence(
            "2026-12-22T12:00",
            weekdays=(0, 2, 4),
        )

        self.assertEqual(
            event.start_at,
            dt("2026-12-23T17:00")
        )

    def test_daily(self):
        event = self.occurrence(
            "2026-12-21T20:00",
            frequency="daily",
        )

        self.assertEqual(
            event.start_at,
            dt("2026-12-22T17:00")
        )

    def test_monthly(self):
        event = self.occurrence(
            "2026-12-22T12:00",
            frequency="monthly",
        )

        self.assertEqual(
            event.start_at,
            dt("2027-01-21T17:00")
        )

    def test_monthly_missing_day_is_skipped(self):
        event = self.occurrence(
            "2027-02-01T12:00",
            frequency="monthly",
            start_at=dt("2027-01-31T17:00"),
            end_at=dt("2027-01-31T19:00"),
        )

        self.assertEqual(
            event.start_at,
            dt("2027-03-31T17:00")
        )

    def test_cancel_one_occurrence(self):
        event = self.occurrence(
            "2026-12-20T12:00",
            skipped_dates=(date(2026, 12, 21),),
        )

        self.assertEqual(
            event.start_at,
            dt("2026-12-28T17:00")
        )

    def test_series_expired(self):
        event = self.occurrence(
            "2026-12-22T12:00",
            until=date(2026, 12, 21),
        )

        self.assertIsNone(event)

    def test_overnight_event(self):
        event = self.occurrence(
            "2026-12-22T00:30",
            start_at=dt("2026-12-21T23:00"),
            end_at=dt("2026-12-22T02:00"),
        )

        self.assertTrue(
            event.is_active(dt("2026-12-22T00:30"))
        )

    def test_existing_one_time_event(self):
        self.assertIsNone(
            self.occurrence(
                "2026-12-22T12:00",
                frequency="once",
            )
        )
