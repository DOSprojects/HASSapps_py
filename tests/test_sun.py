"""Sun module tests.

Cover sunrise and sunset calculation and the next-fire computation of the sun trigger.
"""

import datetime as dt
import tempfile
import unittest

from core import ProjectStore, TrigTask
from modules.sun import TrigSun, next_fire, sun_time


class SunTests(unittest.TestCase):
  """Verify sunrise and sunset times and the trigger schedule."""

  def test_sun_time(self) -> None:
    """Verify Brussels midsummer times are plausible and the polar day has no sunrise."""
    rise = sun_time(dt.date(2026, 6, 21), 50.85, 4.35, "sunrise")
    sunset = sun_time(dt.date(2026, 6, 21), 50.85, 4.35, "sunset")
    assert rise is not None and sunset is not None
    self.assertTrue(dt.time(3, 0) < rise.time() < dt.time(4, 0))
    self.assertTrue(dt.time(19, 0) < sunset.time() < dt.time(20, 30))
    self.assertIsNone(sun_time(dt.date(2026, 6, 21), 80.0, 0.0, "sunrise"))

  def test_trigger_is_a_task_trigger_and_validates_event(self) -> None:
    """Verify TrigSun is a TrigTask and rejects an unknown event."""
    self.assertIsInstance(TrigSun("sunrise"), TrigTask)
    with self.assertRaises(ValueError):
      TrigSun("noon")

  def test_next_fire_applies_offset_and_moves_forward(self) -> None:
    """Verify the next event follows the start, the offset shifts it, and the next search skips it."""
    config = {
      "engine": {"app_dir": "apps", "integration_dir": "integrations", "module_dir": "modules"},
      "location": {"latitude": 50.85, "longitude": 4.35, "elevation": 0.0, "time_zone": "UTC"},
    }
    store = ProjectStore.from_config(tempfile.mkdtemp(), config, {})
    start = dt.datetime(2026, 6, 21, tzinfo=dt.UTC)
    first = next_fire(TrigSun("sunset"), store, start)
    later = next_fire(TrigSun("sunset", 10), store, start)
    self.assertGreater(first, start)
    self.assertEqual(later - first, dt.timedelta(minutes=10))
    self.assertGreater(next_fire(TrigSun("sunset"), store, first + dt.timedelta(seconds=1)), first)


if __name__ == "__main__":
  unittest.main()
