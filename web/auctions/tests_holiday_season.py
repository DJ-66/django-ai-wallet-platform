import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from auctions.holiday_season import holiday_2026_active


class HolidaySeasonTests(unittest.TestCase):
    def test_window_boundaries_in_paraguay(self):
        zone = ZoneInfo("America/Asuncion")
        start = datetime(2026, 12, 18, tzinfo=zone)
        end = datetime(2027, 1, 2, tzinfo=zone)
        self.assertFalse(holiday_2026_active(start - timedelta(seconds=1)))
        self.assertTrue(holiday_2026_active(start))
        self.assertTrue(holiday_2026_active(end - timedelta(seconds=1)))
        self.assertFalse(holiday_2026_active(end))

    def test_naive_datetime_is_rejected(self):
        with self.assertRaises(ValueError):
            holiday_2026_active(datetime(2026, 12, 25))


if __name__ == "__main__":
    unittest.main()
