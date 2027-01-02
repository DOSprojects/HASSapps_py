"""Weather application tests.

Verify weather helper calculations and PWS state publishing by loading application modules and using a fake Home Assistant client.
"""

import asyncio
import logging
import unittest
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

from core.utils_time import LocalTime
from modules.steps.steps_stat import rolling_average


def _load(name: str):
  """Load a weather application module from the project apps directory.

  Args:
    name (str): Application module name without its ``.py`` suffix.

  Returns:
    module: Loaded weather application module.
  """
  path = Path(__file__).parents[2] / "project" / "apps" / "a_http" / f"{name}.py"
  spec = spec_from_file_location(name, path)
  assert spec and spec.loader
  module = module_from_spec(spec)
  spec.loader.exec_module(module)
  return module

LOG = logging.getLogger("test_weather_apps")


class WeatherAppTests(unittest.TestCase):
  """Verify weather application calculations, publishing, and imports."""

  def test_on_pws_publishes_sensors_and_isolates_failures(self) -> None:
    """Verify PWS callback publishes converted sensors while omitting invalid VPD data."""
    pws = _load("pws")
    states: dict[str, object] = {}

    class Hass:
      entity_domains = "*"
      """Record Home Assistant state updates in an in-memory mapping."""

      def set_state(self, entity: str, value: object, attributes: dict[str, object] | None = None, replace: bool = False) -> None:
        """Record one entity state value.

        Args:
          entity (str): Home Assistant entity identifier.
          value (object): State value to record.
        """
        states[entity] = value

    class Ctx:
      """Provide the fake application context required by the PWS callback."""

      state = {"hass": Hass()}
      logger = None
      config = type("Config", (), {"settings": {"average_points": 10}})()

    app = type("App", (), {"ctx": Ctx(), "logger": LOG, "wind_mean": rolling_average(size=10, digits=1), "gust_mean": rolling_average(size=10, digits=1)})()
    data = {
      "dateutc": "2024-01-01 10:00:00",
      "tempinf": "68",
      "humidityin": "50",
      "tempf": "32",
      "humidity": "80",
      "baromrelin": "30",
      "winddir": "90",
      "windspeedmph": "10",
      "rainratein": "1",
      "uv": "3",
      "wh65batt": "0",
    }
    pws.AppPws.on_pws(app, data)
    self.assertEqual(states["sensor.pws_in_temp"], 20.0)
    self.assertEqual(states["sensor.pws_out_temp"], 0.0)
    self.assertEqual(states["sensor.pws_out_windcardinal"], "E")
    self.assertEqual(states["sensor.pws_out_rain"], 25.4)
    self.assertEqual(states["sensor.pws_out_batt"], 90)
    self.assertNotIn("sensor.pws_out_vpd", states)
    self.assertIn("sensor.pws_out_dewpoint", states)

  def test_openmeteo_weather_publishes_mapped_sensors_cloud_and_cardinal(self) -> None:
    """Verify the weather callback publishes mapped fields, hourly cloud attributes, and the wind compass point, skipping null readings."""
    openmeteo: Any = _load("openmeteo")
    states: dict[str, object] = {}
    attrs: dict[str, object] = {}

    class Hass:
      entity_domains = "*"
      """Record Home Assistant state updates and attributes in memory."""

      def set_state(self, entity: str, value: object, attributes: dict[str, object] | None = None, replace: bool = False) -> None:
        """Record one entity state and optional attributes.

        Args:
          entity (str): Home Assistant entity identifier.
          value (object): State value to record.
          attributes (dict[str, object] | None): Optional attributes to record.
        """
        states[entity] = value
        if attributes is not None:
          attrs[entity] = attributes

    answer = {
      "current": {"temperature_2m": 12.5, "dew_point_2m": None, "cloud_cover": 40, "wind_direction_10m": 90},
      "hourly": {"time": ["2024-01-01T00:00", "2024-01-01T01:00", "2024-01-02T00:00"], "cloud_cover": [10, 20, 30]},
    }

    async def fake_fetch(*, state, **_kwargs) -> None:
      """Put the canned answer in the pipeline state instead of calling the web service."""
      state.data = answer

    openmeteo.fetch_http = fake_fetch
    stored: list[tuple[str, dict[str, Any]]] = []
    mem = SimpleNamespace(entity_domains=("mem",), set_state=lambda tag, payload, **_: stored.append((tag, payload)))
    config = SimpleNamespace(settings={"http": {}, "cloud_tag": "mem.clouds_forecast"})
    ctx = SimpleNamespace(state={"hass": Hass(), "weather_query": {}, "mem": mem}, logger=LOG, config=config, store=SimpleNamespace(local_time=LocalTime(ZoneInfo("Europe/Brussels"))))
    app = openmeteo.AppOpenMeteo.__new__(openmeteo.AppOpenMeteo)
    app.ctx = ctx
    with self.assertLogs(LOG, "WARNING") as logs:
      asyncio.run(app.on_weather({}))
    self.assertIn("cut to 2 hours: gap in the time labels at index 2", logs.output[0])
    self.assertNotIn("sensor.ometeo_dewpoint", states)
    self.assertEqual(states["sensor.ometeo_windcardinal"], "E")
    cloud: dict[str, list[int | None]] = attrs["sensor.ometeo_clouds"]  # type: ignore[assignment]
    self.assertEqual(states["sensor.ometeo_clouds"], 40)
    self.assertEqual((cloud["today"][:3], cloud["tomorrow"][:2]), ([10, 20, None], [30, None]))
    self.assertEqual(stored, [("mem.clouds_forecast", {"start": 1704067200 - 3600, "step": 3600, "clouds": [10, 20]})])

  def test_weather_modules_import(self) -> None:
    """Verify the OpenMeteo and PWS modules expose their application classes."""
    self.assertTrue(hasattr(_load("openmeteo"), "AppOpenMeteo"))
    self.assertTrue(hasattr(_load("pws"), "AppPws"))


if __name__ == "__main__":
  unittest.main()
