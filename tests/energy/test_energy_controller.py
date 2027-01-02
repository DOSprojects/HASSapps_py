"""Energy controller application tests.

Verify the app wiring against a fake Home Assistant client.
"""

import inspect
import unittest
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import yaml
from core import Engine, ProjectStore
from core.utils_time import LocalTime

from project.apps.a_controller.energy_controller import AppEnergyController

PACKAGE = Path(__file__).parents[2] / "hass" / "_packages" / "energy_controller.yaml"


class FakeHass:
  """Hold entity states and record state writes without Home Assistant."""

  entity_domains = "*"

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
    hass = FakeHass({"sensor.dsmr_elek_cons": "1.0", "sensor.dsmr_power_cons": "2.0", "sensor.dsmr_timestamp": "900"})
    app = await self.register(hass)
    with patch.object(LocalTime, "now_timestamp_int", side_effect=[900, 960]):
      await app.on_energy_tick({})
      hass.states.update({"sensor.dsmr_elek_cons": "1.1", "sensor.dsmr_timestamp": "960"})
      await app.on_energy_tick({})
    self.assertGreater(hass.written["sensor.ems_quart_grid_run"][0], 0)
    self.assertIn("sensor.ems_quart_grid_predict", hass.written)
    self.assertIn("sensor.ems_quart_grid_pwr_mean", hass.written)

  async def test_the_attributes_written_match_the_package_passthrough(self) -> None:
    """Verify every quarter peak sensor passes through exactly the attributes the app writes."""
    hass = FakeHass({"sensor.dsmr_elek_cons": "1.0", "sensor.dsmr_power_cons": "2.0", "sensor.dsmr_timestamp": "900"})
    app = await self.register(hass)
    with patch.object(LocalTime, "now_timestamp_int", side_effect=[900, 960]):
      await app.on_energy_tick({})
      hass.states.update({"sensor.dsmr_elek_cons": "1.1", "sensor.dsmr_timestamp": "960"})
      await app.on_energy_tick({})
    package = yaml.safe_load(PACKAGE.read_text(encoding="utf-8"))
    sensors = {f"sensor.{item['name']}": item for block in package["template"] for item in block["sensor"]}
    quarter = {entity for entity in hass.written if entity.startswith("sensor.ems_quart_")}
    self.assertTrue(quarter)
    for entity in quarter:
      self.assertEqual(set(sensors[entity].get("attributes", {})), set(hass.written[entity][1]), entity)

  async def test_the_forecast_tag_reaches_the_solar_forecast_rule(self) -> None:
    """Verify the cloud tag is subscribed and its new value is handed to the rule."""
    app = await self.register(FakeHass({}))
    self.assertIn("state_mem.clouds_forecast", app.ctx.handles)
    rule = next(rule for rule in app.ctx.state["sequencer"].rules if rule.name == "solar_forecast")
    with patch.object(rule, "on_event") as handler:
      await AppEnergyController._state_callback([rule])(app, {"new": {"clouds": [0]}})
    handler.assert_called_once_with({"clouds": [0]})

  async def test_the_tick_counter_advances(self) -> None:
    """Verify every call is the next tick."""
    app = await self.register(FakeHass({}))
    with patch.object(LocalTime, "now_timestamp_int", return_value=900):
      await app.on_energy_tick({})
      await app.on_energy_tick({})
    self.assertEqual(app.ctx.state["tick"], 2)


if __name__ == "__main__":
  unittest.main()
