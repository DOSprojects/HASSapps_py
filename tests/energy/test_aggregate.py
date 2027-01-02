"""Aggregate tests.

Verify the interval amounts, the hour and day totals, the week profile and the sensor configuration of ``aggregate``.
"""

import unittest
from datetime import datetime, timedelta
from typing import Any

from energy.aggregate.series import Series, interval_amount
from energy.model.model import EnergyModel
from energy.rule_1_calculators.aggregate.aggregate import Aggregate
from energy.rule_1_calculators.week_profile.profile import WeekProfile

MON = datetime(2024, 1, 1, 10)
NEXT_MON = datetime(2024, 1, 8, 10)
THIRD_MON = datetime(2024, 1, 15, 10)


def near(case: unittest.TestCase, actual: float | None, expected: float) -> None:
  """Assert a value is not None and equal to the expected one."""
  case.assertIsNotNone(actual)
  case.assertAlmostEqual(actual or 0.0, expected)


def feed(series: Series, start: datetime, kw: float, count: int = 30) -> list[tuple[str, dict[str, Any]]]:
  """Feed ``count`` intervals of 120 s at a constant power, then the first interval of the next hour."""
  done: list[tuple[str, dict[str, Any]]] = []
  for index in range(1, count + 1):
    done += series.add(start + timedelta(seconds=index * 120 - 1), 120, kw * 120 / 3600)
  done += series.add(start + timedelta(hours=1), 120, 0.0)
  return done


class IntervalAmountTests(unittest.TestCase):
  """Verify how one reading becomes an amount."""

  def test_reading_is_power_times_time(self) -> None:
    """Verify 2 kW for 1800 s is 1 kWh."""
    self.assertEqual(interval_amount(None, 2.0, False, 1800), 1.0)

  def test_meter_is_its_difference_and_restarts_from_zero(self) -> None:
    """Verify a growing meter gives the difference and a meter that drops gives its new value."""
    self.assertAlmostEqual(interval_amount(10.0, 10.5, True, 120) or 0.0, 0.5)
    self.assertEqual(interval_amount(10.0, 0.2, True, 120), 0.2)

  def test_missing_reading_gives_none(self) -> None:
    """Verify a missing value, or a meter without a previous value, gives no amount."""
    self.assertIsNone(interval_amount(1.0, None, True, 120))
    self.assertIsNone(interval_amount(None, 1.0, True, 120))


class SeriesTests(unittest.TestCase):
  """Verify the hours and days that a series completes."""

  def test_hour_completes_when_the_next_hour_starts(self) -> None:
    """Verify the record of an hour at 3 kW."""
    done = feed(Series(10), MON, 3.0)
    self.assertEqual([period for period, _ in done], ["hour"])

  def test_completed_hour_carries_amount_and_mean(self) -> None:
    """Verify the amount, covered time and mean of a completed hour."""
    series = Series(10)
    done = feed(series, MON, 3.0)
    record = done[0][1]
    near(self, record["amount"], 3.0 * 30 * 120 / 3600)
    near(self, record["mean"], 3.0)

  def test_hour_with_too_few_intervals_is_dropped(self) -> None:
    """Verify an hour below ``min_samples`` is not reported."""
    series = Series(31)
    self.assertEqual(feed(series, MON, 3.0), [])

  def test_gap_is_not_counted_as_covered_time(self) -> None:
    """Verify an interval without an amount does not lower the mean."""
    series = Series(1)
    series.add(MON + timedelta(seconds=119), 120, 1.0 * 120 / 3600)
    series.add(MON + timedelta(seconds=1000), 0.0, None)
    done = series.add(MON + timedelta(hours=1), 120, 0.0)
    near(self, done[0][1]["mean"], 1.0)

  def test_day_is_the_sum_of_its_hours(self) -> None:
    """Verify the day completes when the date changes and totals the completed hours."""
    series = Series(1, day=True)
    done: list[tuple[str, dict[str, Any]]] = []
    for hour in (22, 23):
      start = datetime(2024, 1, 1, hour)
      done += series.add(start + timedelta(seconds=10), 3600, 2.0)
    done += series.add(datetime(2024, 1, 2, 0, 0, 10), 10, 0.0)
    self.assertEqual([period for period, _ in done], ["hour", "hour", "day"])
    near(self, done[-1][1]["amount"], 4.0)
    self.assertEqual(done[-1][1]["start"], datetime(2024, 1, 1))


class WeekProfileTests(unittest.TestCase):
  """Verify slots, spread, limits and storage of the profile."""

  def test_slot_has_no_data_before_an_hour_is_added(self) -> None:
    """Verify None before the first hour."""
    profile = WeekProfile(8)
    self.assertIsNone(profile.expected(MON))
    self.assertIsNone(profile.deviation(MON))

  def test_mean_and_deviation_over_weeks(self) -> None:
    """Verify two weeks of 1 and 3 give a mean of 2 and a deviation of 1."""
    profile = WeekProfile(8)
    profile.add_hour(MON, 1.0)
    near(self, profile.deviation(MON), 0.0)
    profile.add_hour(NEXT_MON, 3.0)
    near(self, profile.expected(MON), 2.0)
    near(self, profile.deviation(MON), 1.0)

  def test_slot_follows_only_the_last_weeks(self) -> None:
    """Verify a slot becomes a running average once it holds ``weeks`` weeks."""
    profile = WeekProfile(2)
    for start, value in ((MON, 1.0), (NEXT_MON, 3.0), (THIRD_MON, 5.0)):
      profile.add_hour(start, value)
    near(self, profile.expected(MON), 3.5)
    near(self, (profile.deviation(MON) or 0.0) ** 2, 2.75)

  def test_state_round_trip(self) -> None:
    """Verify a saved profile restores the same values."""
    profile = WeekProfile(8)
    profile.add_hour(MON, 1.0)
    profile.add_hour(NEXT_MON, 3.0)
    restored = WeekProfile(8)
    self.assertTrue(restored.load_state(profile.to_state()))
    near(self, restored.expected(MON), 2.0)
    near(self, restored.deviation(MON), 1.0)

  def test_stored_count_above_weeks_is_lowered(self) -> None:
    """Verify a stored count above ``weeks`` is lowered to ``weeks``."""
    profile = WeekProfile(8)
    self.assertTrue(profile.load_state({"slots": [[0.5, 0.1, 9]] * 168}))
    self.assertEqual(profile.counts[0], 8)

  def test_invalid_state_leaves_the_profile_unchanged(self) -> None:
    """Verify a malformed mapping is refused."""
    profile = WeekProfile(8)
    for state in (None, {"slots": []}, {"slots": [[1.0, -1.0, 1]] * 168}, {"slots": [[0.5, 9]] * 168}):
      self.assertFalse(profile.load_state(state))
    self.assertEqual(profile.counts, [0] * 168)


class AggregateRuleTests(unittest.TestCase):
  """Verify the sensors of the rule."""

  @staticmethod
  def rule(sensors: dict[str, Any]) -> tuple[Aggregate, list[str]]:
    """Return a rule with only the fields that the sensor building reads, and the problems it found."""
    model = EnergyModel({"home": {"total": {"datasource": {"power_in": "sensor.p", "energy_in": "sensor.e"}}}, "car": {"car": {"datasource": {"power_out": "sensor.c"}}}})
    rule = Aggregate.__new__(Aggregate)
    rule._model = model
    problems: list[str] = []
    rule._sensors = []
    for name, spec in sensors.items():
      sensor = rule._build_sensor(name, name, spec, 1, problems)
      if sensor is not None:
        rule._sensors.append(sensor)
    return rule, problems

  def test_valid_sensor_is_built(self) -> None:
    """Verify plus, minus and per are accepted."""
    rule, problems = self.rule({"base": {"source": "total.energy_in", "minus": ["car.power_out"], "per": ["hour", "day"]}})
    self.assertEqual(problems, [])
    self.assertEqual(rule._sensors[0].terms, [("total", "energy_in", 1), ("car", "power_out", -1)])

  def test_invalid_sensors_are_reported(self) -> None:
    """Verify an unknown field, a bad period and an unknown key are problems."""
    bad = [
      {"source": "total.nope"},
      {"source": "total.power_in", "per": "week"},
      {"source": "total.power_in", "profile_weeks": 8},
      {"source": "total.power_in", "minus": "car.power_out"},
      {},
    ]
    for spec in bad:
      _, problems = self.rule({"x": spec})
      self.assertTrue(problems, spec)

  def test_amount_is_clamped_at_zero(self) -> None:
    """Verify a meter minus a larger reading never goes below 0, and a missing term gives None."""
    rule, _ = self.rule({"base": {"source": "total.energy_in", "minus": ["car.power_out"]}})
    rule._previous = {"total.energy_in": 10.0, "car.power_out": 5.0}
    sensor = rule._sensors[0]
    cumulative = {"total": {"energy_in": True}}
    self.assertEqual(rule._amount(sensor, {"total.energy_in": 10.01, "car.power_out": 5.0}, cumulative, 3600), 0.0)
    near(self, rule._amount(sensor, {"total.energy_in": 12.0, "car.power_out": 1.0}, cumulative, 3600), 1.0)
    self.assertIsNone(rule._amount(sensor, {"total.energy_in": 12.0}, cumulative, 3600))


if __name__ == "__main__":
  unittest.main()
