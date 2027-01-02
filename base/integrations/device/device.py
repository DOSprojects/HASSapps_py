"""Device: controllable RF and Modbus device semantics.

The devices share command handling and state publication; each subclass only implements how the physical output is changed.

Public API:

  - ``DeviceMode``: the operating mode of a controllable device.
  - ``Device``: the common state of a device; subclasses implement ``send_out``.

    - ``send_out(value)``: change the physical output
    - ``refresh()``: read the device state back when the device supports it
    - ``attributes()``: the Home Assistant attributes of the device
    - ``switch(value)``: change the output and record the resulting physical state
  - ``DeviceRF``: an RF device that sends predefined commands for output changes.
  - ``DeviceModbus``: a Modbus device that writes output commands and optionally reads the state back.
  - ``process_command(device, command, publish_state=None)``: apply a numeric device command and optionally publish the resulting state.
  - ``set_auto(device, value, publish_state=None)``: change the automatic-mode target and synchronize the controlled output.
  - ``device_state(device)``: build the Home Assistant state and attributes of a device.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

# OWN MODULES
from integrations.modbus import Connection

# =============================================================================
# GLOBALS
# =============================================================================

MAN_OFF = 1
MAN_ON = 2
AUTO_OFF = 4
AUTO_ON = 8
MODE_MAN = 16
MODE_AUTO = 32
REFRESH = 256


# =============================================================================
# DEVICES
# =============================================================================
class DeviceMode(StrEnum):
  """Operating mode for a controllable device."""

  MANUAL = "MANUAL"
  AUTO = "AUTO"


MANUAL = DeviceMode.MANUAL
AUTO = DeviceMode.AUTO


@dataclass(kw_only=True)
class Device:
  """Common state of a controllable device; subclasses implement `send_out`.

  Attributes:
    name (str): Human-readable device name.
    entity (str): Home Assistant state entity.
    command_entity (str): Entity receiving commands.
    out (bool): Current physical output state; the initial value is the state assumed at start.
    mode (DeviceMode): Manual or automatic control mode.
    auto_request (bool): Desired output in automatic mode.
  """

  name: str
  entity: str
  command_entity: str
  out: bool = False
  mode: DeviceMode = AUTO
  auto_request: bool = False

  async def send_out(self, value: bool) -> None:
    """Change the physical output.

    Args:
      value: Requested output state.

    Raises:
      NotImplementedError: Always; subclasses override it.
    """
    raise NotImplementedError

  async def refresh(self) -> None:
    """Read the device state back when the device supports it."""

  def attributes(self) -> dict[str, Any]:
    """Return the Home Assistant attributes of the device.

    Returns:
      dict[str, Any]: Attributes published next to the on or off state.
    """
    return {"mode": self.mode == AUTO, "iauto": self.auto_request, "cmd": 0}

  async def switch(self, value: bool) -> None:
    """Change the output and record the resulting physical state.

    Args:
      value: Requested output state; it is only recorded when the output change succeeded.
    """
    await self.send_out(value)
    self.out = value


@dataclass(kw_only=True)
class DeviceRF(Device):
  """RF device that sends predefined commands for output changes.

  Attributes:
    command_on (dict[str, Any]): RF payload used for on.
    command_off (dict[str, Any]): RF payload used for off.
    send_command (Callable[[dict[str, Any]], Awaitable[None] | None]): Sync or async callback transmitting a payload.
  """

  command_on: dict[str, Any]
  command_off: dict[str, Any]
  send_command: Callable[[dict[str, Any]], Awaitable[None] | None]

  async def send_out(self, value: bool) -> None:
    """Transmit the command corresponding to the requested output state.

    Args:
      value: Requested output state.
    """
    await _maybe_await(self.send_command(self.command_on if value else self.command_off))

  async def refresh(self) -> None:
    """Send the command of the current output state again, because the RF link gives no readback."""
    await self.send_out(self.out)


@dataclass(kw_only=True)
class DeviceModbus(Device):
  """Modbus-backed device that writes output commands and optionally reads state.

  Attributes:
    connection (Connection): Modbus transport.
    pattern (str): Coil or register output protocol.
    on_addr (int): Modbus address used for on.
    off_addr (int): Modbus address used for off.
    on_value (int): Register value used for on.
    off_value (int): Register value used for off.
    read_start (int | None): First optional readback register.
    read_end (int | None): Last optional readback register.
    read_fc (int): Modbus read function code.
    readback (list[int]): Most recently read register words.
  """

  connection: Connection
  pattern: str
  on_addr: int
  off_addr: int
  on_value: int
  off_value: int
  read_start: int | None = None
  read_end: int | None = None
  read_fc: int = 4
  readback: list[int] = field(default_factory=list)

  def __post_init__(self) -> None:
    """Reject a readback range that is half set or inverted.

    Raises:
      ValueError: Only one of ``read_start`` and ``read_end`` is set, or ``read_end`` is below ``read_start``.
    """
    if (self.read_start is None) != (self.read_end is None):
      raise ValueError("DeviceModbus needs both read_start and read_end, or neither")
    if self.read_start is not None and self.read_end is not None and self.read_end < self.read_start:
      raise ValueError(f"DeviceModbus read_end {self.read_end} is below read_start {self.read_start}")

  async def send_out(self, value: bool) -> None:
    """Transmit the command corresponding to the requested output state.

    Args:
      value: Requested output state.
    """
    address = self.on_addr if value else self.off_addr
    if self.pattern == "coil":
      await self.connection.write_coil(address, value)
    else:
      await self.connection.write_registers(address, self.on_value if value else self.off_value)

  async def refresh(self) -> None:
    """Read the registers back when a valid range is configured."""
    if self.read_start is not None and self.read_end is not None and self.read_end >= self.read_start:
      self.readback = await self.connection.read_registers(self.read_fc, self.read_start, self.read_end)

  def attributes(self) -> dict[str, Any]:
    """Return the common attributes plus the Modbus connection and the last readback.

    Returns:
      dict[str, Any]: Attributes published next to the on or off state.
    """
    attrs = super().attributes()
    attrs.update({"modbus_pattern": self.pattern, "modbus_host": self.connection.host, "modbus_port": self.connection.port})
    if self.readback:
      attrs["modbus_readback"] = list(self.readback)
    return attrs


# =============================================================================
# COMMANDS AND STATE
# =============================================================================
async def _maybe_await(result: object) -> None:
  """Await the result of a callback that may be synchronous or asynchronous."""
  if inspect.isawaitable(result):
    await result


async def process_command(device: Device, command: Any, publish_state: Callable[[Device], object] | None = None) -> None:
  """Apply a numeric device command and optionally publish the resulting state.

  A zero, a boolean, or an ``unknown``/``unavailable`` value is ignored.

  Args:
    device: Device receiving the command.
    command: Device command value or mapping with the value in ``new``.
    publish_state: Optional state publication callback, sync or async.

  Raises:
    ValueError: The command is no number or is not a known command code.
  """
  value = command.get("new") if isinstance(command, dict) else command
  if isinstance(value, bool) or value is None or str(value).lower() in ("unknown", "unavailable"):
    return
  code = int(float(str(value)))
  if code == 0:
    return
  if code == MAN_OFF:
    if device.out:
      await device.switch(False)
  elif code == MAN_ON:
    if not device.out:
      await device.switch(True)
  elif code == AUTO_OFF:
    device.auto_request = False
    if device.mode == AUTO and device.out:
      await device.switch(False)
  elif code == AUTO_ON:
    device.auto_request = True
    if device.mode == AUTO and not device.out:
      await device.switch(True)
  elif code == MODE_MAN:
    device.mode = MANUAL
  elif code == MODE_AUTO:
    device.mode = AUTO
    if device.out != device.auto_request:
      await device.switch(device.auto_request)
  elif code == REFRESH:
    await device.refresh()
  else:
    raise ValueError(f"unknown device command code: {code}")
  if publish_state is not None:
    await _maybe_await(publish_state(device))


async def set_auto(device: Device, value: bool, publish_state: Callable[[Device], object] | None = None) -> None:
  """Change the automatic-mode target and synchronize the controlled output.

  Args:
    device: Device receiving the request.
    value: Desired output in automatic mode.
    publish_state: Optional sync or async state publication callback, called only when the request changed.
  """
  if device.auto_request == value:
    return
  device.auto_request = value
  if device.mode == AUTO and device.out != value:
    await device.switch(value)
  if publish_state is not None:
    await _maybe_await(publish_state(device))


def device_state(device: Device) -> dict[str, Any]:
  """Build the Home Assistant state and attributes of a device.

  Args:
    device: Device to describe.

  Returns:
    dict[str, Any]: ``state`` (``on`` or ``off``) and ``attr``, the shape the ``set_sensor_attr`` step publishes.
  """
  return {"state": "on" if device.out else "off", "attr": device.attributes()}
