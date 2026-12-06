"""Energy model tests.

Cover settings, formulas, telemetry, summaries, and quarter-peak prediction.
"""

import unittest

from modules.energy import BalanceMode, EnergyModel, QuarterPeak, Settings, apply, snapshot


class EnergyTests(unittest.TestCase):
  """Verify energy settings, calculated metrics, telemetry, summaries, and peak prediction."""

  def test_settings_and_formula_snapshot(self) -> None:
    """Verify settings accept a balance mode and formula snapshots calculate referenced metrics."""
    settings = Settings()
    apply(settings, "mode", "only_solar")
    self.assertEqual(settings.mode, BalanceMode.ONLY_SOLAR)
    metrics = snapshot({"power": "sensor.power"}, {"total": "=power * 2"}, lambda entity: 3.0)
    self.assertEqual(metrics.get("total"), 6.0)

  def test_energy_model_telemetry_and_summary(self) -> None:
    """Verify telemetry maps datasource readings and empty summaries default power to zero."""
    model = EnergyModel({"grid": {"main": {"datasource": {"power": "sensor.power"}}}})
    self.assertEqual(model.telemetry({"main_I_power": 4.0})["main"]["power"], 4.0)
    self.assertEqual(model.summary({})["main"]["power"], 0.0)

  def test_quarter_peak_updates_and_rolls(self) -> None:
    """Verify quarter-peak updates roll readings forward and produce a positive prediction."""
    peak = QuarterPeak("power", "energy", "time", "run", "predict", "previous")
    self.assertTrue(peak.update(900, {"power": 2.0, "energy": 1.0, "time": 900}))
    self.assertTrue(peak.update(1200, {"power": 2.0, "energy": 1.2, "time": 1200}))
    self.assertGreater(peak.power_pred_pwr, 0)


if __name__ == "__main__":
  unittest.main()
