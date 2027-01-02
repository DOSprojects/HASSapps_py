"""Pond devices application tests.

Verify entity names against the Home Assistant package, controller commands, RF switching and publishing with a fake Home Assistant client.
"""

import unittest
from pathlib import Path
from typing import Any, cast

import yaml
from core import Engine, ProjectStore
from integrations.device import AUTO, MANUAL

from project.apps.a_device.devices import AppDevices

PACKAGE = Path(__file__).parents[2] / "hass" / "_packages" / "devices.yaml"


class FakeRfDomain:
  """Record RF commands like the rflink service domain."""

  def __init__(self, sent: list[dict[str, Any]]) -> None:
    """Keep the list that receives the commands."""
    self.sent = sent

  async def send_command(self, **data: Any) -> None:
    """Record one RF command."""
    self.sent.append(data)


class FakeServices:
  """Expose the rflink domain."""

  def __init__(self, sent: list[dict[str, Any]]) -> None:
    """Create the rflink domain."""
    self.rflink = FakeRfDomain(sent)


class FakeHass:
  """Record states and service calls without Home Assistant."""
  entity_domains = "*"

  def __init__(self, fail: bool = False) -> None:
    """Create empty state and command logs."""
    self.states: dict[str, tuple[Any, dict[str, Any]]] = {}
    self.sent: list[dict[str, Any]] = []
    self.services = FakeServices(self.sent)
    self.fail = fail

  def get_state(self, entity_id: str) -> dict[str, Any] | None:
    """Return a calm wind value for sensors and nothing for others."""
    return {"state": "1.0"} if entity_id.startswith("sensor.") else None

  def set_state(self, entity_id: str, state: Any, *, attributes: dict[str, Any] | None = None, replace: bool = False) -> None:
    """Record one state write, or fail like an unreachable Home Assistant."""
    if self.fail:
      raise OSError("offline")
    self.states[entity_id] = (state, dict(attributes or {}))


class DevicesAppTests(unittest.IsolatedAsyncioTestCase):
  """Verify the pond devices and the controller."""

  async def _app(self, hass: FakeHass) -> tuple[Engine, AppDevices]:
    """Register the app with a fake client."""
    engine = Engine(ProjectStore.default("."))
    app = cast(AppDevices, await engine.register_app("devices", AppDevices))
    app.ctx.state["hass"] = hass
    return engine, app

  def test_entities_match_home_assistant_package(self) -> None:
    """Verify device, command and controller entities and attributes exist in devices.yaml."""
    package = yaml.safe_load(PACKAGE.read_text(encoding="utf-8"))
    settings = AppDevices.app_config().settings
    binary = {item["name"]: item for item in package["template"][0]["binary_sensor"]}
    for spec in settings["devices"]:
      self.assertIn(spec["entity"].split(".", 1)[1], binary)
      self.assertIn(spec["command"].split(".", 1)[1], package["input_number"])
      self.assertNotIn("attributes", binary[spec["entity"].split(".", 1)[1]])
    self.assertIn(AppDevices.app_config().commands["controller"].split(".", 1)[1], package["input_text"])
    controller = package["template"][1]["sensor"][0]
    self.assertEqual(settings["controller"]["entity"], f"sensor.{controller['name']}")

  async def test_controller_attributes_and_manual_state_switches_devices(self) -> None:
    """Verify the manual controller state switches the pump, UV lamp and air device through RF and publishes yaml attributes."""
    hass = FakeHass()
    engine, app = await self._app(hass)
    try:
      await AppDevices.on_controller_command(app, {"new": "state:manual"})
      self.assertEqual({payload["device_id"] for payload in hass.sent}, {"tristate_02a2aa_1", "tristate_02a8aa_1", "tristate_0a2a2a_1"})
      self.assertEqual(hass.states["binary_sensor.dev_vijver_pomp"][0], "on")
      state, attrs = hass.states["sensor.dev_controller"]
      self.assertEqual(state, 1)
      package = yaml.safe_load(PACKAGE.read_text(encoding="utf-8"))
      self.assertNotIn("attributes", package["template"][1]["sensor"][0])
      self.assertEqual((attrs["pump_uv_auto"], attrs["air_auto"], attrs["wind_ok"]), (1, 1, 0))
      hass.sent.clear()
      await AppDevices.on_controller_command(app, {"new": "state:off"})
      self.assertEqual({payload["device_id"] for payload in hass.sent}, {"tristate_02a2aa_2", "tristate_02a8aa_2", "tristate_0a2a2a_2"})
    finally:
      await engine.stop_engine()

  async def test_invalid_controller_commands_raise_and_change_nothing(self) -> None:
    """Verify unknown states, keys, bad times and non-command text raise, while an empty or unavailable state is ignored."""
    hass = FakeHass()
    engine, app = await self._app(hass)
    try:
      for text in ("state:bogus", "pump_start:2561", "pump_start:abc", "nocolon", "bogus:1", 5):
        with self.assertRaises(ValueError):
          await AppDevices.on_controller_command(app, {"new": text})
      for text in ("", "unknown", "unavailable", None):
        await AppDevices.on_controller_command(app, {"new": text})
      self.assertEqual(app.ctx.state["controller"]["state"], "auto")
      self.assertEqual(app.ctx.state["controller"]["pump_start"], 730)
      self.assertEqual(hass.sent, [])
      await AppDevices.on_controller_command(app, {"new": "pump_start:600"})
      self.assertEqual(app.ctx.state["controller"]["pump_start"], 600)
    finally:
      await engine.stop_engine()

  async def test_device_command_and_publication_retry(self) -> None:
    """Verify a device command sends RF and publishes, and a failed first publication is retried."""
    hass = FakeHass()
    engine, app = await self._app(hass)
    try:
      await AppDevices.on_device_command(app, {"entity": "input_number.dev_vijver_pomp_cmd", "new": "2"}, name="dev_vijverpomp")
      self.assertEqual(hass.sent, [{"device_id": "tristate_02a2aa_1", "command": "ON"}])
      self.assertEqual(hass.states["binary_sensor.dev_vijver_pomp"][0], "on")
      hass.fail = True
      await AppDevices.on_hass_started(app, {})
      self.assertFalse(app.ctx.state["hass_published"])
      hass.fail = False
      await AppDevices.on_hass_retry(app, {})
      self.assertTrue(app.ctx.state["hass_published"])
      self.assertIn("sensor.dev_controller", hass.states)
    finally:
      await engine.stop_engine()

  async def test_the_state_of_home_assistant_is_restored_once_at_start(self) -> None:
    """Verify modes, controller state and schedule times come back from Home Assistant, and invalid values keep the settings."""
    hass = FakeHass()
    records = {
      "binary_sensor.dev_vijver_pomp": {"state": "on", "attributes": {"mode": False}},
      "binary_sensor.dev_vijver_uvlamp": {"state": "off", "attributes": {"mode": "junk"}},
      "sensor.dev_controller": {"state": "1", "attributes": {"pump_start": 600, "pump_end": 2561, "air_start": True}},
    }
    hass.get_state = lambda entity_id: records.get(entity_id)  # type: ignore[method-assign]
    engine, app = await self._app(hass)
    try:
      with self.assertLogs(app.logger.name, "WARNING") as logs:
        await AppDevices.on_hass_started(app, {})
      self.assertEqual(len(logs.output), 3)
      devices = app.ctx.state["devices"]
      self.assertEqual(devices["dev_vijverpomp"].mode, MANUAL)
      self.assertEqual(devices["dev_vijverlamp"].mode, AUTO)
      runtime = app.ctx.state["controller"]
      self.assertEqual((runtime["state"], runtime["pump_start"], runtime["pump_end"], runtime["air_start"]), ("manual", 600, 2200, 1))
      records["sensor.dev_controller"] = {"state": "0", "attributes": {}}
      await AppDevices.on_hass_started(app, {})
      self.assertEqual(runtime["state"], "manual")
    finally:
      await engine.stop_engine()

  async def test_rf_commands_report_the_rflink_link(self) -> None:
    """Verify the link is ok after a sent command and failed, with the error, after a timeout."""
    hass = FakeHass()
    engine, app = await self._app(hass)
    try:
      def status() -> tuple[str, str]:
        row = next(row for row in engine.link.snapshot() if row["name"] == "rflink")
        return row["status"], row["message"]

      await app._send_rf({"device_id": "x", "command": "ON"})
      self.assertEqual(status()[0], "ok")

      async def hang(**data: Any) -> None:
        raise TimeoutError

      hass.services.rflink.send_command = hang  # type: ignore[method-assign]
      with self.assertRaises(TimeoutError):
        await app._send_rf({"device_id": "x", "command": "ON"})
      self.assertEqual(status(), ("fail", "TimeoutError"))
    finally:
      await engine.stop_engine()


if __name__ == "__main__":
  unittest.main()
