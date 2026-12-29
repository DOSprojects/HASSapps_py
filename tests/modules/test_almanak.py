"""Tests for the almanak and solar project modules, loaded the way the loader does."""

import importlib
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
load_component("modules", "energy", "project", MODULE_DIR)
energy = importlib.import_module("project_modules_energy.rule_1_calculators.solar_forecast.array_forecast")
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


class SolarTest(unittest.TestCase):
  def setUp(self) -> None:
    self.spec = energy.SolarArray(51, 4, 35, 180, 0.4, 0.5, 2.0, 4, -0.004, 45, 25, 0.01, 10, BRUSSELS, [(0.0, 0.0, 1.0, 1.0, 0.0, 1.0)])
    self.tstamp = 1706702400.0

  def test_power_matches_julia(self) -> None:
    """Verify instantaneous and daily PV power equal the documented Julia values."""
    self.assertAlmostEqual(self.spec.power(self.tstamp, 25.0), 0.249805427871517, places=9)
    total, hourly = self.spec.day_power(self.tstamp)
    self.assertAlmostEqual(total, 1.4075542722261933, places=9)
    self.assertEqual(len(hourly), 24)

  def test_shadows_and_real_power(self) -> None:
    """Verify panel shadow flags and the cloud and shade attenuation equal the Julia results."""
    self.assertEqual(self.spec.panel_shadows(self.tstamp), [False, True, True, False])
    shadows = self.spec.day_panel_shadows(self.tstamp)
    total, _ = energy.SolarArray.attenuate_shaded([50] * 24, [2.0] * 24, shadows)
    self.assertAlmostEqual(total, 38.96875, places=6)
    with self.assertRaises(ValueError):
      energy.SolarArray.attenuate([1], [1, 2])


if __name__ == "__main__":
  unittest.main()