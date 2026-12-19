"""Enovates charger application tests.

Verify polling, commands and failure handling against a fake Modbus server and a fake Home Assistant client.
"""

import time
import unittest

from core import Engine, ProjectStore
from fake_modbus import FakeHass, FakeModbus, load_app_module, make_app
from integrations.modbus import Connection
from modules.steps.steps_base import PipelineState

enovates = load_app_module("enovates")

REGISTERS = {
  0: 0x0003,
  1: 0x0019,
  52: 1,
  53: 2,
  54: 3,
  55: 4,
  56: 5,
  200: 0x0010,
  203: 230,
  206: 3700,
  209: 0x0001,
  210: 0x86A0,
  215: 0x0001,
  216: 0x86A0,
  300: 7,
  400: 16000,
}


class EnovatesTests(unittest.IsolatedAsyncioTestCase):
  """Verify the Enovates callbacks against a fake charger."""

  def setUp(self) -> None:
    """Start the fake charger and create the application."""
    self.server = FakeModbus(dict(REGISTERS))
    self.conn = Connection("127.0.0.1", self.server.port, timeout=0.5, retries=0, retry=0.2)
    self.hass = FakeHass()
    self.app = make_app(enovates, "AppEnovates", self.conn, self.hass)
    self.states = self.hass.states

  def tearDown(self) -> None:
    """Close the connection and the fake charger."""
    self.conn.close()
    self.server.close()

  async def test_polls_publish_sensors(self) -> None:
    """Verify every register block is decoded to its sensor entity with the documented scale."""
    await enovates.AppEnovates.on_version(self.app, {})
    self.assertEqual(self.states["sensor.enovates_version"], 3.25)
    await enovates.AppEnovates.on_state(self.app, {})
    names = ("occp_state", "load_shedding", "load_state", "cont_state", "led_idx")
    self.assertEqual([self.states[f"sensor.enovates_{name}"] for name in names], [1, 2, 3, 4, 5])
    await enovates.AppEnovates.on_power(self.app, {})
    self.assertEqual(self.states["sensor.enovates_current"], 0.016)
    self.assertEqual(self.states["sensor.enovates_voltage"], 230)
    self.assertEqual(self.states["sensor.enovates_power"], 3.7)
    self.assertEqual(self.states["sensor.enovates_wallbox_current"], 100.0)
    self.assertEqual(self.states["sensor.enovates_e_total"], 100.0)
    await enovates.AppEnovates.on_mode3(self.app, {})
    self.assertEqual(self.states["sensor.enovates_mode3_state"], 7)
    await enovates.AppEnovates.on_current_set(self.app, {})
    self.assertEqual(self.states["sensor.enovates_current_set"], 16.0)
    self.assertEqual(self.states["sensor.enovates_power_set"], 3.68)
    self.assertIn("sensor.enovates_timestamp", self.states)

  async def test_commands_write_the_setpoint(self) -> None:
    """Verify current and power commands write milliamps to register 400 and refresh the setpoint sensors."""
    await enovates.AppEnovates.on_command(self.app, {"entity": "input_text.enovates_cmd", "new": "set_c_cur:10.5"})
    self.assertEqual(self.server.regs[400], 10500)
    self.assertEqual(self.states["sensor.enovates_current_set"], 10.5)
    await enovates.AppEnovates.on_command(self.app, {"new": "set_c_pwr:3.7"})
    self.assertEqual(self.server.regs[400], 16086)
    self.assertEqual(self.server.writes[-1], (400, [16086]))

  async def test_invalid_commands_are_rejected(self) -> None:
    """Verify non-numeric and out-of-range commands are logged and unknown or malformed commands are ignored without a write."""
    with self.assertLogs("test.AppEnovates", "ERROR") as logs:
      await enovates.AppEnovates.on_command(self.app, {"new": "set_c_cur:abc"})
      await enovates.AppEnovates.on_command(self.app, {"new": "set_c_cur:70"})
      await enovates.AppEnovates.on_command(self.app, {"new": "set_c_cur:-1"})
    self.assertIn("value is no number", logs.output[0])
    self.assertIn("out of range", logs.output[1])
    self.assertIn("out of range", logs.output[2])
    for command in ("other:5", "no colon", None):
      await enovates.AppEnovates.on_command(self.app, {"new": command})
    self.assertEqual(self.server.writes, [])

  async def test_failed_poll_is_logged_and_recovers(self) -> None:
    """Verify a device exception logs the failed poll, publishes nothing, counts a retry and recovers after the backoff."""
    self.server.behavior = "exception"
    with self.assertLogs("test.AppEnovates", "ERROR") as logs:
      await enovates.AppEnovates.on_mode3(self.app, {})
    self.assertRegex(logs.output[0], r"enovates_mode3: Modbus poll failed")
    self.assertNotIn("sensor.enovates_mode3_state", self.states)
    self.assertEqual(self.conn.counters(), {"retry": 1, "reconn": 1})
    self.assertEqual(self.conn.status().status, "down")
    self.server.behavior = "ok"
    time.sleep(0.3)
    await enovates.AppEnovates.on_mode3(self.app, {})
    self.assertEqual(self.states["sensor.enovates_mode3_state"], 7)

  async def test_read_past_the_buffer_stops_the_section(self) -> None:
    """Verify reading a 32-bit value from a one-register buffer logs an error and publishes nothing."""
    state = PipelineState.init_pipeline(self.app, trigger="short")
    with self.assertLogs("test.AppEnovates", "ERROR") as logs:
      self.assertTrue(await enovates.AppEnovates._poll(state, self.conn, 400, 400))
      with enovates.steps_base.section(state, log=True):
        enovates.steps_buffer.read_uint32(state)
    self.assertRegex(logs.output[0], r"^ERROR:test.AppEnovates:short: Unable to read")

  async def test_connection_closes(self) -> None:
    """Verify terminate closes the connection."""
    await enovates.AppEnovates.on_mode3(self.app, {})
    self.assertEqual(self.conn.status().status, "up" if not self.conn.reconnect_each_request else "up")
    self.app.terminate()
    self.assertEqual(self.conn.status().status, "down")


class EnovatesRegistrationTests(unittest.IsolatedAsyncioTestCase):
  """Verify the engine registers the Enovates timers and command trigger."""

  async def test_registers_handles(self) -> None:
    """Verify initialize creates the command handle and one timer per register block."""
    engine = Engine(ProjectStore.default("."))
    app = await engine.register_app("enovates", enovates.AppEnovates)
    self.assertEqual(set(app.ctx.handles), {"command", "energy_action", "version", "state", "power", "mode3", "current_set"})
    await engine.stop_engine()


if __name__ == "__main__":
  unittest.main()
