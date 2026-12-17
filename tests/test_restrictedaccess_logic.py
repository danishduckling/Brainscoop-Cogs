import unittest
from datetime import datetime, timezone

from restrictedaccess.logic import add_calendar_months


class CalendarScheduleTests(unittest.TestCase):
    def test_advances_quarter_without_changing_time_or_timezone(self):
        start = datetime(2026, 1, 17, 12, 30, tzinfo=timezone.utc)

        self.assertEqual(
            add_calendar_months(start, 3),
            datetime(2026, 4, 17, 12, 30, tzinfo=timezone.utc),
        )

    def test_clamps_month_end_when_target_month_is_shorter(self):
        start = datetime(2026, 11, 30, 12, 30, tzinfo=timezone.utc)

        self.assertEqual(
            add_calendar_months(start, 3),
            datetime(2027, 2, 28, 12, 30, tzinfo=timezone.utc),
        )

    def test_clamps_to_leap_day_when_target_year_has_one(self):
        start = datetime(2023, 11, 30, tzinfo=timezone.utc)

        self.assertEqual(
            add_calendar_months(start, 3),
            datetime(2024, 2, 29, tzinfo=timezone.utc),
        )


if __name__ == "__main__":
    unittest.main()
