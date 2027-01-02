"""Tests for the solar array model of the energy project module, loaded the way the loader does."""

import importlib
import sys
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "base"))

from core.engine_services.file_loader import load_component  # noqa: E402

MODULE_DIR = ROOT / "project" / "modules"
load_component("modules", "energy", "project", MODULE_DIR)
energy = importlib.import_module("project_modules_energy.rule_1_calculators.solar_forecast.array_forecast")
BRUSSELS = ZoneInfo("Europe/Brussels")


class SolarArrayTest(unittest.TestCase):
  def setUp(self) -> None:
    self.spec = energy.SolarArray(51, 4, 35, 180, 0.4, 0.5, 2.0, 4, -0.004, 45, 25, 0.01, 10, BRUSSELS, [(0.0, 0.0, 1.0, 1.0, 0.0, 1.0)])
    self.timestamp = 1706702400.0

  def test_power_matches_julia(self) -> None:
    """Verify instantaneous and daily PV power equal the documented Julia values."""
    self.assertAlmostEqual(self.spec.power(self.timestamp, 25.0), 0.249805427871517, places=9)
    total, hourly = self.spec.day_power(self.timestamp)
    self.assertAlmostEqual(total, 1.4075542722261933, places=9)
    self.assertEqual(len(hourly), 24)

  def test_shadows_and_real_power(self) -> None:
    """Verify panel shadow flags and the cloud and shade attenuation equal the Julia results."""
    self.assertEqual(self.spec.panel_shadows(self.timestamp), [False, True, True, False])
    shadows = self.spec.day_panel_shadows(self.timestamp)
    total, _ = energy.SolarArray.attenuate_shaded([50] * 24, [2.0] * 24, shadows)
    self.assertAlmostEqual(total, 38.96875, places=6)
    with self.assertRaises(ValueError):
      energy.SolarArray.attenuate([1], [1, 2])


if __name__ == "__main__":
  unittest.main()
