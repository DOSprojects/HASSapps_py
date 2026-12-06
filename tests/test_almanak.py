"""Tests for the almanak and solar project modules, loaded the way the loader does."""

import math
import sys
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "base"))

from core.loader import load_component  # noqa: E402

MODULE_DIR = ROOT / "project" / "modules"
almanak = load_component("modules", "almanak", "project", MODULE_DIR)
energy = load_component("modules", "energy", "project", MODULE_DIR)
BRUSSELS = ZoneInfo("Europe/Brussels")


class AlmanakTest(unittest.TestCase):
  def setUp(self) -> None:
    self.observer = almanak.AstroObserver.create(51.0, 4.0, 10.0)
    self.time = almanak.AstroTime.create(datetime(2025, 6, 21, 12, tzinfo=BRUSSELS), BRUSSELS)

  def test_earth_position_matches_julia(self) -> None:
    """Verify the Earth VSOP87 position equals the Julia reference value."""
    earth = almanak.celestial_data("earth", self.time)
    self.assertAlmostEqual(earth.longitude, 4.711318157159276, places=9)
    self.assertAlmostEqual(earth.radiusvector, 1.016226110992371, places=9)

  def test_pluto_and_moon_match_julia(self) -> None:
    """Verify the Pluto and Moon series equal the Julia reference values."""
    pluto = almanak.celestial_data("pluto", self.time)
    self.assertAlmostEqual(pluto.longitude, 5.272135044440891, places=9)
    moon = almanak.almanak.moon_celestial_data(self.time)
    self.assertAlmostEqual(moon.radiusvector, 365219.6498060324, places=4)

  def test_sun_transit_and_circumpolar(self) -> None:
    """Verify sunset time equals the Julia result and a polar night gives no event."""
    sunset = almanak.sun_transit_time(self.observer, self.time, math.radians(90.833), True)
    self.assertEqual(sunset.d.strftime("%H:%M:%S"), "22:04:29")
    polar = almanak.AstroObserver.create(89.0, 4.0)
    winter = almanak.AstroTime.create(datetime(2025, 12, 21, 12, tzinfo=BRUSSELS), BRUSSELS)
    self.assertIsNone(almanak.sun_transit_time(polar, winter, math.radians(90.833), True))

  def test_moon_phases(self) -> None:
    """Verify the moon age, phase index, full moon time and moon rise/set times."""
    phase = almanak.moon_phases(self.time)
    self.assertAlmostEqual(phase.age, 24.194899220764597, places=9)
    self.assertEqual(phase.phase, 7)
    self.assertEqual(almanak.moon_one_phase(self.time, 4).d.strftime("%Y-%m-%d %H:%M:%S"), "2025-08-09 09:56:16")
    times = almanak.moon_rise_set_culm(self.observer, self.time)
    self.assertEqual((times.rise.d.hour, times.set.d.hour, times.culm.d.hour), (2, 17, 9))
    with self.assertRaises(ValueError):
      almanak.moon_one_phase(self.time, 1)


class SolarTest(unittest.TestCase):
  def setUp(self) -> None:
    self.spec = energy.SolarSpec(51, 4, 35, 180, 0.4, 0.5, 2.0, 4, -0.004, 45, 25, 0.01, 10, BRUSSELS, [(0.0, 0.0, 1.0, 1.0, 0.0, 1.0)])
    self.tstamp = 1706702400.0

  def test_power_matches_julia(self) -> None:
    """Verify instantaneous and daily PV power equal the documented Julia values."""
    self.assertAlmostEqual(energy.calc_pv_power(self.spec, self.tstamp, 25.0), 0.249805427871517, places=9)
    total, hourly = energy.calc_day_power(self.spec, self.tstamp)
    self.assertAlmostEqual(total, 1.4075542722261933, places=9)
    self.assertEqual(len(hourly), 24)

  def test_shadows_and_real_power(self) -> None:
    """Verify panel shadow flags and the cloud and shade attenuation equal the Julia results."""
    self.assertEqual(energy.calc_panel_shadows(self.spec, self.tstamp), [False, True, True, False])
    shadows = energy.calc_day_panel_shadows(self.spec, self.tstamp)
    total, _ = energy.calc_real_power_shadow([50] * 24, [2.0] * 24, shadows)
    self.assertAlmostEqual(total, 38.96875, places=6)
    with self.assertRaises(ValueError):
      energy.calc_real_power([1], [1, 2])

  def test_ometeo_clouds_default_to_full_cloud(self) -> None:
    """Verify missing forecast hours default to 100 percent cloud."""
    mean, hourly = energy.calc_ometeo_clouds(self.tstamp, ["2024-01-31T12:00"], [20])
    self.assertEqual(hourly[12], 20)
    self.assertEqual(hourly[0], 100)
    self.assertAlmostEqual(mean, 20 / 24)


if __name__ == "__main__":
  unittest.main()
