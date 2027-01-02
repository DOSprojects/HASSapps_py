"""Time utility tests.

Verify the local midnight and day steps of Unix timestamps around a daylight saving change, and the small clock and quarter-hour helpers.
"""

import unittest
from datetime import UTC, datetime, time, timedelta

from core.utils_time import LocalTime, monotonic_age_sec, now_timestamp_int, quarthour_age_sec, time_to_hhmm

CLOCK = datetime(2026, 12, 30, 17, 30, tzinfo=UTC)


class MidnightTests(unittest.TestCase):
  """Verify local midnights and calendar day steps of Unix timestamps."""

  def setUp(self) -> None:
    """Create a Brussels context with a fixed clock."""
    self.local = LocalTime.from_name("Europe/Brussels", lambda: CLOCK)

  def _stamp(self, *args: int) -> int:
    return int(datetime(*args, tzinfo=self.local.zone).timestamp())

  def test_midnight_is_the_start_of_the_local_day(self) -> None:
    """Verify the midnight of 00:30 local time is that day's start, not the UTC day's."""
    self.assertEqual(self.local.timestamp_midnight(self._stamp(2026, 12, 30, 0, 30)), self._stamp(2026, 12, 30))

  def test_midnight_without_timestamp_uses_the_clock(self) -> None:
    """Verify an omitted timestamp means now."""
    self.assertEqual(self.local.timestamp_midnight(), self._stamp(2026, 12, 30))

  def test_add_days_follows_the_local_day_length_across_daylight_saving(self) -> None:
    """Verify the day with the clock change is 23 hours long and midnight stays midnight."""
    first = self._stamp(2026, 3, 28)
    second = self.local.timestamp_add_days(first, 1)
    third = self.local.timestamp_add_days(first, 2)
    self.assertEqual(second - first, 86400)
    self.assertEqual(third - second, 82800)
    self.assertEqual(self.local.timestamp_midnight(third), third)


class HelperTests(unittest.TestCase):
  """Verify the small clock offset, HHMM, calendar day and quarter-hour helpers."""

  def setUp(self) -> None:
    """Create a Brussels context with a fixed clock."""
    self.local = LocalTime.from_name("Europe/Brussels", lambda: CLOCK)

  def test_offset_datetime_shifts_the_clock_in_local_time(self) -> None:
    """Verify fractional seconds are applied and the result is in the local zone."""
    shifted = self.local.offset_datetime(90.5)
    self.assertEqual(shifted.timestamp(), CLOCK.timestamp() + 90.5)
    self.assertEqual((shifted.hour, shifted.minute), (18, 31))

  def test_time_to_hhmm(self) -> None:
    """Verify the HHMM integer of a time."""
    self.assertEqual(time_to_hhmm(time(7, 5)), 705)
    self.assertEqual(time_to_hhmm(time(23, 59)), 2359)

  def test_now_timestamp_is_a_float_and_the_int_variant_is_whole_seconds(self) -> None:
    """Verify the injectable clock gives a float timestamp and the int variant a whole number."""
    local = LocalTime.from_name("Europe/Brussels", lambda: CLOCK + timedelta(milliseconds=600))
    self.assertIsInstance(local.now_timestamp(), float)
    self.assertEqual(local.now_timestamp(), CLOCK.timestamp() + 0.6)
    self.assertIsInstance(local.now_timestamp_int(), int)
    self.assertEqual(local.now_timestamp_int(), int(CLOCK.timestamp()))
    self.assertIsInstance(now_timestamp_int(), int)

  def test_monotonic_age_sec_marks_a_timestamp_that_was_never_set(self) -> None:
    """Verify whole seconds for a set timestamp and -1 for 0."""
    self.assertEqual(monotonic_age_sec(100.0, 142.6), 43)
    self.assertEqual(monotonic_age_sec(0, 142.6), -1)

  def test_quarthour_age_sec_counts_from_the_quarter_boundary(self) -> None:
    """Verify the seconds since the previous quarter hour, also exactly on the boundary."""
    self.assertEqual(quarthour_age_sec(datetime(2026, 12, 30, 10, 7, 30, tzinfo=self.local.zone)), 450)
    self.assertEqual(quarthour_age_sec(datetime(2026, 12, 30, 10, 15, tzinfo=self.local.zone)), 0)


if __name__ == "__main__":
  unittest.main()