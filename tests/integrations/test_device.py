"""Device command and state tests.

Use a fake Modbus connection and captured RF commands to verify device behavior.
"""

import unittest

from integrations.device import (
  AUTO_OFF,
  AUTO_ON,
  MAN_ON,
  MODE_AUTO,
  MODE_MAN,
  REFRESH,
  DeviceModbus,
  DeviceRF,
  device_state,
  process_command,
  set_auto,
)


def rf_device(sent: list[dict[str, str]]) -> DeviceRF:
  """Create an RF device that records its transmitted commands."""
  return DeviceRF(name="pump", entity="binary_sensor.pump", command_entity="input_number.pump", command_on={"c": "on"}, command_off={"c": "off"}, send_command=sent.append)


class FakeConnection:
  """Record Modbus writes and return fixed registers without a network."""

  host = "plc.local"
  port = 502

  def __init__(self) -> None:
    """Create an empty write log."""
    self.writes: list[tuple[str, int, object]] = []

  async def write_coil(self, address: int, value: bool) -> None:
    """Record a coil write."""
    self.writes.append(("coil", address, value))

  async def write_registers(self, address: int, value: object) -> None:
    """Record a register write."""
    self.writes.append(("register", address, value))

  async def read_registers(self, function: int, first: int, last: int) -> list[int]:
    """Return one word per requested register."""
    return list(range(first, last + 1))


def modbus_device(pattern: str) -> tuple[DeviceModbus, FakeConnection]:
  """Create a Modbus device on a fake connection."""
  connection = FakeConnection()
  device = DeviceModbus(
    name="valve",
    entity="binary_sensor.valve",
    command_entity="input_number.valve",
    connection=connection,  # type: ignore[arg-type]
    pattern=pattern,
    on_addr=10,
    off_addr=11,
    on_value=1,
    off_value=0,
    read_start=20,
    read_end=21,
  )
  return device, connection


class DeviceModbusRangeTests(unittest.TestCase):
  """Verify the readback range check of a Modbus device."""

  def test_an_inverted_or_half_set_range_is_rejected(self) -> None:
    """Verify that a bad readback range fails at construction instead of being skipped silently."""
    for start, end in ((21, 20), (20, None), (None, 20)):
      with self.subTest(start=start, end=end), self.assertRaises(ValueError):
        DeviceModbus(
          name="valve",
          entity="binary_sensor.valve",
          command_entity="input_number.valve",
          connection=FakeConnection(),  # type: ignore[arg-type]
          pattern="coil",
          on_addr=10,
          off_addr=11,
          on_value=1,
          off_value=0,
          read_start=start,
          read_end=end,
        )


class DeviceRFTests(unittest.IsolatedAsyncioTestCase):
  """Verify command handling of an RF device."""

  async def test_manual_and_automatic_commands(self) -> None:
    """Verify manual, automatic, and mode commands update device state and send commands."""
    sent: list[dict[str, str]] = []
    device = rf_device(sent)
    await process_command(device, MAN_ON)
    self.assertTrue(device.out)
    self.assertEqual(sent, [{"c": "on"}])
    await process_command(device, MODE_MAN)
    self.assertEqual(device.mode.value, "MANUAL")
    await set_auto(device, True)
    self.assertTrue(device.auto_request)
    await process_command(device, AUTO_OFF)
    self.assertFalse(device.auto_request)
    await process_command(device, AUTO_ON)
    self.assertTrue(device.auto_request)

  async def test_refresh_sends_the_current_output_again(self) -> None:
    """Verify the refresh command transmits the command of the current output, also when nothing changed."""
    sent: list[dict[str, str]] = []
    device = rf_device(sent)
    await process_command(device, REFRESH)
    self.assertEqual(sent, [{"c": "off"}])
    await process_command(device, MAN_ON)
    await process_command(device, REFRESH)
    self.assertEqual(sent, [{"c": "off"}, {"c": "on"}, {"c": "on"}])

  async def test_state_contains_attributes(self) -> None:
    """Verify the state of a new device is off with the mode attribute set."""
    state = device_state(rf_device([]))
    self.assertEqual(state["state"], "off")
    self.assertEqual(state["attr"]["mode"], True)


class DeviceModbusTests(unittest.IsolatedAsyncioTestCase):
  """Verify Modbus device writes, readback, mode changes, and attributes."""

  async def test_register_and_coil_writes(self) -> None:
    """Verify on and off commands write the configured address and value for both patterns."""
    device, connection = modbus_device("register")
    await process_command(device, MAN_ON)
    await process_command(device, {"new": "1"})
    await process_command(device, {"new": "2.0"})
    self.assertEqual(connection.writes, [("register", 10, 1), ("register", 11, 0), ("register", 10, 1)])
    coil, coil_connection = modbus_device("coil")
    await process_command(coil, MAN_ON)
    self.assertEqual(coil_connection.writes, [("coil", 10, True)])

  async def test_refresh_adds_modbus_attributes(self) -> None:
    """Verify refresh stores the readback and the attributes report the Modbus connection."""
    device, _ = modbus_device("register")
    await process_command(device, REFRESH)
    attrs = device_state(device)["attr"]
    self.assertEqual(attrs["modbus_readback"], [20, 21])
    self.assertEqual((attrs["modbus_host"], attrs["modbus_port"], attrs["modbus_pattern"]), ("plc.local", 502, "register"))

  async def test_mode_auto_follows_request_and_invalid_command_raises(self) -> None:
    """Verify returning to auto mode applies the request, and an invalid or unknown command raises."""
    device, connection = modbus_device("register")
    await set_auto(device, True)
    self.assertEqual(connection.writes, [("register", 10, 1)])
    published: list[object] = []
    await process_command(device, MODE_AUTO, published.append)
    with self.assertRaises(ValueError):
      await process_command(device, "junk", published.append)
    with self.assertRaises(ValueError):
      await process_command(device, 99, published.append)
    await process_command(device, 0, published.append)
    await process_command(device, "unavailable", published.append)
    self.assertEqual(len(published), 1)


if __name__ == "__main__":
  unittest.main()
