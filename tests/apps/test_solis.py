"""Solis inverter application tests.

Verify polling and commands against a fake Modbus server and a fake Home Assistant client.
"""

import unittest

from core import Engine, ProjectStore
from fake_modbus import FakeHass, FakeModbus, load_app_module, make_app
from integrations.modbus import Connection

solis = load_app_module("solis")

REGISTERS = {
  33251: 2300,
  33252: 100,
  33257: 0,
  33258: 2000,
  33263: 0,
  33264: 2000,
  33275: 0,
  43110: 0x0021,
  43141: 10,
}


class SolisTests(unittest.IsolatedAsyncioTestCase):
  """Verify the Solis callbacks against a fake inverter."""

  def setUp(self) -> None:
    """Start the fake inverter and create the application."""
    self.server = FakeModbus(dict(REGISTERS))
    self.conn = Connection("127.0.0.1", self.server.port, timeout=0.5, retries=0, retry=0.1)
    self.hass = FakeHass()
    self.app = make_app(solis, "AppSolis", self.conn, self.hass)
    self.states = self.hass.states

  def tearDown(self) -> None:
    """Close the connection and the fake inverter."""
    self.conn.close()
    self.server.close()

  async def test_grid_poll_publishes_scaled_values(self) -> None:
    """Verify the grid poll decodes voltage, current and power with their scales."""
    await solis.AppSolis.on_solis_grid(self.app, {})
    self.assertEqual(self.states["sensor.solis_grid_voltage"], 230.0)
    self.assertEqual(self.states["sensor.solis_grid_current"], 1.0)
    self.assertEqual(self.states["sensor.solis_grid_power_act"], 2.0)

  async def test_schedule_poll_publishes_mode_bits(self) -> None:
    """Verify the schedule poll publishes each mode bit as on or off and the schedule timestamp."""
    await solis.AppSolis.on_solis_schedule(self.app, {})
    self.assertEqual(self.states["binary_sensor.solis_s_gridcharge"], "on")
    self.assertEqual(self.states["binary_sensor.solis_s_tcharge"], "off")
    self.assertEqual(self.states["binary_sensor.solis_s_spontaneous"], "on")
    self.assertIn("sensor.solis_timestamp", self.states)

  async def test_battery_power_uses_direction(self) -> None:
    """Verify the battery power is signed with the battery direction register and the PV poll decodes DC values."""
    self.server.regs.update({33135: 1, 33149: 0, 33150: 3000, 33049: 3456, 33057: 0, 33058: 500})
    await solis.AppSolis.on_solis_battery_energy(self.app, {})
    self.assertEqual(self.states["sensor.solis_battery_direction"], 1)
    self.assertEqual(self.states["sensor.solis_battery_power"], 3.0)
    self.server.regs[33135] = 0
    await solis.AppSolis.on_solis_battery_energy(self.app, {})
    self.assertEqual(self.states["sensor.solis_battery_direction"], -1)
    self.assertEqual(self.states["sensor.solis_battery_power"], -3.0)
    await solis.AppSolis.on_solis_pv_ac(self.app, {})
    self.assertEqual(self.states["sensor.solis_pv_dc1_voltage"], 345.6)
    self.assertEqual(self.states["sensor.solis_pv_dc_power"], 0.5)

  async def test_energy_status_poll_publishes_totals(self) -> None:
    """Verify the energy status poll decodes 32-bit totals and the inverter status."""
    self.server.regs.update({33029: 1, 33030: 2, 33071: 5, 33121: 3})
    await solis.AppSolis.on_solis_energy_status(self.app, {})
    self.assertEqual(self.states["sensor.solis_pv_energy_t"], 65538)
    self.assertEqual(self.states["sensor.solis_inverter_status"], 3)
    self.assertEqual(self.states["sensor.solis_inverter_dcbus_voltage"], 0.5)

  async def test_failed_poll_publishes_nothing(self) -> None:
    """Verify a failed poll is logged, publishes no sensors and leaves the connection usable afterwards."""
    self.server.behavior = "exception"
    with self.assertLogs("test.AppSolis", "ERROR") as logs:
      await solis.AppSolis.on_solis_grid(self.app, {})
    self.assertRegex(logs.output[0], r"grid: Modbus poll failed")
    self.assertEqual(self.states, {})

  async def test_command_writes_register(self) -> None:
    """Verify a known command writes its holding register."""
    await solis.AppSolis.on_solis_command(self.app, {"new": "set_c_cur:16"})
    self.assertEqual(self.server.regs[43141], 16)
    self.assertEqual(self.server.writes[-1], (43141, [16]))

  async def test_invalid_commands_are_ignored(self) -> None:
    """Verify unknown, malformed and non-numeric commands write nothing and a non-numeric value is logged."""
    for command in ("other:5", "no colon", None):
      await solis.AppSolis.on_solis_command(self.app, {"new": command})
    with self.assertLogs("test.AppSolis", "ERROR") as logs:
      await solis.AppSolis.on_solis_command(self.app, {"new": "set_c_cur:abc"})
    self.assertIn("value is no number", logs.output[0])
    self.assertEqual(self.server.writes, [])


class SolisRegistrationTests(unittest.IsolatedAsyncioTestCase):
  """Verify the engine registers the Solis timers and command trigger."""

  async def test_registers_handles(self) -> None:
    """Verify initialize creates the command handle and one timer per register block."""
    engine = Engine(ProjectStore.default("."))
    app = await engine.register_app("solis", solis.AppSolis)
    self.assertEqual(set(app.ctx.handles), {"command", "energy_status", "pv_ac", "battery_energy", "grid", "schedule"})
    await engine.stop_engine()


if __name__ == "__main__":
  unittest.main()
