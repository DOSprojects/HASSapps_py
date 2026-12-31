"""Tests for the almanak project module, loaded the way the loader does."""

import math
import sys
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "base"))

from core.engine_services.file_loader import load_component  # noqa: E402

MODULE_DIR = ROOT / "project" / "modules"
almanak = load_component("modules", "almanak", "project", MODULE_DIR)
BRUSSELS = ZoneInfo("Europe/Brussels")


class AlmanakTest(unittest.TestCase):
  def setUp(self) -> None:
    self.observer = almanak.AstroObserver.create(51.0, 4.0, 10.0)
    self.time = almanak.AstroTime.create(datetime(2025, 6, 21, 12, tzinfo=BRUSSELS), BRUSSELS)

  def test_earth_position_matches_julia(self) -> None:
    """Verify the Earth VSOP87 position equals the Julia reference value."""
    earth = almanak.Earth(self.time)
    self.assertAlmostEqual(earth.longitude, 4.711318157159276, places=9)
    self.assertAlmostEqual(earth.radius, 1.016226110992371, places=9)

  def test_pluto_and_moon_match_julia(self) -> None:
    """Verify the Pluto and Moon series equal the Julia reference values."""
    pluto = almanak.Planet("pluto", self.time)
    self.assertAlmostEqual(pluto.longitude, 5.272135044440891, places=9)
    self.assertAlmostEqual(almanak.Moon(self.time).radius, 365219.6498060324, places=4)

  def test_sun_transit_and_circumpolar(self) -> None:
    """Verify sunset time equals the Julia result and a polar night gives no event."""
    sunset = almanak.Sun.transit_time(self.observer, self.time, math.radians(90.833), True)
    self.assertEqual(sunset.d.strftime("%H:%M:%S"), "22:04:29")
    polar = almanak.AstroObserver.create(89.0, 4.0)
    winter = almanak.AstroTime.create(datetime(2025, 12, 21, 12, tzinfo=BRUSSELS), BRUSSELS)
    self.assertIsNone(almanak.Sun.transit_time(polar, winter, math.radians(90.833), True))

  def test_moon_phases(self) -> None:
    """Verify the moon age, phase index, full moon time and moon rise/set times."""
    moon = almanak.Moon(self.time)
    age, phase = moon.phase
    self.assertAlmostEqual(age, 24.194899220764597, places=9)
    self.assertEqual(phase, 7)
    self.assertEqual(moon.phase_time(4).d.strftime("%Y-%m-%d %H:%M:%S"), "2025-08-09 09:56:16")
    times = almanak.Moon.rise_set_culm(self.observer, self.time)
    self.assertEqual(tuple(t.d.hour for t in times), (2, 17, 9))
    with self.assertRaises(ValueError):
      moon.phase_time(1)


if __name__ == "__main__":
  unittest.main()