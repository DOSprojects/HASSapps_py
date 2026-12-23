"""Energy controller application tests.

Verify the app wiring against a fake Home Assistant client.
"""

import inspect
import unittest
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from core import Engine, ProjectStore
from core.time_util import LocalTime
from integrations.hass import StateReaders

from project.apps.a_controller.energy_controller import AppEnergyController


class FakeHass(StateReaders):
  """Hold entity states and record state writes without Home Assistant."""

  def __init__(self, states: dict[str, str]) -> None:
    """Create the readable states and an empty write log."""
    self.states = states
    self.written: dict[str, tuple[Any, dict[str, Any]]] = {}

  def get_state(self, entity_id: str) -> dict[str, Any] | None:
    """Return the state of an entity, or None when it is unknown."""
    return {"state": self.states[entity_id]} if entity_id in self.states else None

  async def set_state(self, entity_id: str, state: Any, *, attributes: dict[str, Any] | None = None, replace: bool = False) -> None:
    """Record one state write."""
    self.written[entity_id] = (state, dict(attributes or {}))


def project_store() -> ProjectStore:
  """Return a project store with a location, which the solar forecast needs."""
  config = {"engine": {"app_dir": "apps", "integration_dir": "integrations"}, "location": {"latitude": 50.8, "longitude": 4.35, "time_zone": "Europe/Brussels"}}
  return ProjectStore.from_config(".", config, {})


class EnergyControllerTests(unittest.IsolatedAsyncioTestCase):
  """Verify the energy controller against a fake Home Assistant."""

  async def register(self, hass: FakeHass) -> AppEnergyController:
    """Register the app on an engine with the fake client."""
    engine = Engine(project_store())
    engine.integrations["hass"] = hass
    return cast(AppEnergyController, await engine.register_app("energy", AppEnergyController, Path(inspect.getfile(AppEnergyController))))

  async def test_ticks_publish_the_grid_quarter_peak_sensors(self) -> None:
    """Verify two ticks write the run, predict and mean sensors of the grid."""
    hass = FakeHass({"sensor.dsmr_elek_cons": "1.0", "sensor.dsmr_power_cons": "2.0", "sensor.dsmr_tstamp": "900"})
    app = await self.register(hass)
    with patch.object(LocalTime, "timestamp_int", side_effect=[900, 960]):
      await app.on_energy_tick({})
      hass.states.update({"sensor.dsmr_elek_cons": "1.1", "sensor.dsmr_tstamp": "960"})
      await app.on_energy_tick({})
    self.assertGreater(hass.written["sensor.ems_quart_grid_run"][0], 0)
    self.assertIn("sensor.ems_quart_grid_predict", hass.written)
    self.assertIn("sensor.ems_quart_grid_pwr_mean", hass.written)

  async def test_the_forecast_event_reaches_the_solar_forecast_rule(self) -> None:
    """Verify the cloud event is subscribed and handed to the rule."""
    app = await self.register(FakeHass({}))
    self.assertIn("event_clouds_forecast", app.ctx.handles)
    rule = next(rule for rule in app.ctx.state["sequencer"].rules if rule.name == "solar_forecast")
    with patch.object(rule, "on_event") as handler:
      await AppEnergyController._event_callback([rule])(app, {"clouds": [0]})
    handler.assert_called_once_with({"clouds": [0]})

  async def test_the_tick_counter_advances(self) -> None:
    """Verify every call is the next tick."""
    app = await self.register(FakeHass({}))
    with patch.object(LocalTime, "timestamp_int", return_value=900):
      await app.on_energy_tick({})
      await app.on_energy_tick({})
    self.assertEqual(app.ctx.state["tick"], 2)


if __name__ == "__main__":
  unittest.main()
