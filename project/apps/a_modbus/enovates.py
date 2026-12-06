"""Enovates EV charger Modbus application.

Reads the register blocks of the charger over Modbus TCP, publishes the readings to the ``sensor.enovates_*`` entities and writes the current
setpoint for commands in the input text ``input_text.enovates_cmd``, written as ``command:value``:

- ``set_c_cur:16`` sets the charging current to 16 A.
- ``set_c_pwr:3.7`` sets the charging power to 3.7 kW (at 230 V).

The write goes to register 400 in mA and the setpoint sensors are read again at once. The state of the connection is reported by the link health,
not by sensors.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import math
from typing import Any

from core import App, AppConfig, TrigEvery, TrigState
from integrations.hass.steps import set_sensor, set_timestamp
from integrations.modbus import Connection
from integrations.modbus import steps as modbus_steps
from modules.steps import steps_base, steps_buffer, steps_conversion

# =============================================================================
# GLOBALS
# =============================================================================
SETPOINT_REG = 400
"""Register that holds the current setpoint in mA."""

VOLTAGE = 230
"""Voltage of one charger phase in V, used to convert between current and power."""


# =============================================================================
# APP CLASS
# =============================================================================
class AppEnovates(App):
  """Poll the Enovates charger and write its current setpoint."""

  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging, command and device settings.

    The ``modbus`` settings hold host, port, device id, ``timeout`` in s, ``retries`` and ``retry_delay`` per request, ``fail_after``, ``retry``,
    ``retry_max`` and ``retry_stable`` for a link that is down, and ``reconnect_each_request``. The ``polls`` settings hold the ``offset`` and
    ``interval`` in s of the timer of each register block.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(
      monitor_prefix="enovates",
      log_file="/applog/enovates.log",
      log_level="INFO",
      commands={"command_entity": "input_text.enovates_cmd"},
      settings={
        "modbus": {
          "host": "192.168.0.145",
          "port": 502,
          "device_id": 1,
          "timeout": 2,
          "retries": 2,
          "retry_delay": 0.25,
          "fail_after": 1,
          "retry": 10,
          "retry_max": 120,
          "retry_stable": 30,
          "reconnect_each_request": False,
        },
        "polls": {
          "version": {"offset": 1, "interval": 14600},
          "state": {"offset": 2, "interval": 240},
          "power": {"offset": 4, "interval": 240},
          "mode3": {"offset": 6, "interval": 240},
          "current_set": {"offset": 8, "interval": 240},
        },
      },
    )

  def initialize(self) -> None:
    """Create the Modbus connection and register the command handler and one timer per register block.

    Raises:
      ValueError: When no host is configured.
    """
    cfg = self.ctx.config.settings["modbus"]
    if not cfg["host"]:
      raise ValueError("Enovates needs a host in AppConfig.settings.modbus")
    self.ctx.state["modbus"] = Connection(
      cfg["host"],
      cfg["port"],
      device_id=cfg["device_id"],
      timeout=cfg["timeout"],
      retries=cfg["retries"],
      retry_delay=cfg["retry_delay"],
      fail_after=cfg["fail_after"],
      reconnect_each_request=cfg["reconnect_each_request"],
      retry=cfg["retry"],
      retry_max=cfg["retry_max"],
      retry_stable=cfg["retry_stable"],
    )
    polls = self.ctx.config.settings["polls"]
    self.ctx.engine.link_expect(f"modbus:{cfg['host']}:{cfg['port']}", 5 * min(poll["interval"] for poll in polls.values()))
    self.add_handle("command", TrigState(self.ctx.config.commands["command_entity"]), on_command)
    for key, callback in (("version", on_version), ("state", on_state), ("power", on_power), ("mode3", on_mode3), ("current_set", on_current_set)):
      self.add_handle(key, TrigEvery(polls[key]["offset"], polls[key]["interval"]), callback)

  def terminate(self) -> None:
    """Close the Modbus connection."""
    conn = self.ctx.state.get("modbus")
    if conn is not None:
      conn.close()

  def app_counters(self) -> dict[str, int]:
    """Return the retry and reconnect counters of the connection for the health report.

    Returns:
      dict[str, int]: Counters ``retry`` and ``reconn``; zero while there is no connection.
    """
    conn = self.ctx.state.get("modbus")
    return {"retry": 0, "reconn": 0} if conn is None else conn.counters()


# =============================================================================
# CALLBACKS
# =============================================================================
async def on_version(app: AppEnovates, data: dict[str, Any]) -> None:
  """Poll the firmware version (registers 0 to 1).

  Args:
    app (AppEnovates): Application receiving the periodic callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  conn = _conn(app)
  state = _new_state(app, "enovates_version")
  async with steps_base.asection(state, log=True):
    await modbus_steps.read_buffer(conn=conn, fc=3, first=0, last=1, state=state)
    steps_buffer.read_uint32(state)
    raw = state.data
    state.data = round((raw >> 16) + (raw & 0xFFFF) / 100, 2)
    set_sensor(state, entity_id="sensor.enovates_version")
  _finish(app)


async def on_state(app: AppEnovates, data: dict[str, Any]) -> None:
  """Poll the OCPP, load shedding, load, contactor and LED states (registers 52 to 56).

  Args:
    app (AppEnovates): Application receiving the periodic callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  conn = _conn(app)
  state = _new_state(app, "enovates_state")
  if await _poll(state, conn, 52, 56):
    for entity in ("occp_state", "load_shedding", "load_state", "cont_state", "led_idx"):
      with steps_base.section(state, log=True):
        steps_buffer.read_sint16(state)
        set_sensor(state, entity_id=f"sensor.enovates_{entity}")
  _finish(app)


async def on_power(app: AppEnovates, data: dict[str, Any]) -> None:
  """Poll the current, voltage, power, wallbox current and total energy (registers 200 to 217).

  Args:
    app (AppEnovates): Application receiving the periodic callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  conn = _conn(app)
  state = _new_state(app, "enovates_power")
  if await _poll(state, conn, 200, 217):
    with steps_base.section(state, log=True):
      steps_buffer.read_sint16_scale(state, scale=0.001, digits=3)
      set_sensor(state, entity_id="sensor.enovates_current")
    with steps_base.section(state, log=True):
      steps_buffer.move_buffer_pos(state, 4)
      steps_buffer.read_sint16(state)
      set_sensor(state, entity_id="sensor.enovates_voltage")
    with steps_base.section(state, log=True):
      steps_buffer.move_buffer_pos(state, 4)
      steps_buffer.read_sint16_scale(state, scale=0.001, digits=3)
      set_sensor(state, entity_id="sensor.enovates_power")
    with steps_base.section(state, log=True):
      steps_buffer.move_buffer_pos(state, 4)
      steps_buffer.read_sint32_scale(state, scale=0.001, digits=3)
      set_sensor(state, entity_id="sensor.enovates_wallbox_current")
    with steps_base.section(state, log=True):
      steps_buffer.move_buffer_pos(state, 8)
      steps_buffer.read_sint32_scale(state, scale=0.001, digits=3)
      set_sensor(state, entity_id="sensor.enovates_e_total")
  _finish(app)


async def on_mode3(app: AppEnovates, data: dict[str, Any]) -> None:
  """Poll the mode 3 state (registers 300 to 307).

  Args:
    app (AppEnovates): Application receiving the periodic callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  conn = _conn(app)
  state = _new_state(app, "enovates_mode3")
  if await _poll(state, conn, 300, 307):
    with steps_base.section(state, log=True):
      steps_buffer.read_sint16(state)
      set_sensor(state, entity_id="sensor.enovates_mode3_state")
  _finish(app)


async def on_current_set(app: AppEnovates, data: dict[str, Any]) -> None:
  """Poll the current setpoint and publish it as current and power.

  Args:
    app (AppEnovates): Application receiving the periodic callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  conn = _conn(app)
  state = _new_state(app, "enovates_current_set")
  if await _poll(state, conn, SETPOINT_REG, SETPOINT_REG):
    with steps_base.section(state, log=True):
      steps_buffer.read_uint16_scale(state, scale=0.001, digits=3)
      set_sensor(state, entity_id="sensor.enovates_current_set")
      steps_conversion.float_scale(state, scale=VOLTAGE / 1000, digits=3)
      set_sensor(state, entity_id="sensor.enovates_power_set")
  _finish(app)


async def on_command(app: AppEnovates, data: dict[str, Any]) -> None:
  """Write the setpoint for a command ``name:value`` and read the setpoint sensors again.

  The command is ``set_c_cur:16`` in A or ``set_c_pwr:3.7`` in kW; the setpoint is written in mA. Unknown names are ignored, values that are no
  number or out of range are logged.

  Args:
    app (AppEnovates): Application receiving the state-change callback.
    data (dict[str, Any]): State change of the command entity; ``new`` holds the command text.
  """
  command = data.get("new")
  if not isinstance(command, str) or ":" not in command:
    return
  name, text = command.split(":", 1)
  if name not in ("set_c_pwr", "set_c_cur"):
    return
  try:
    value = float(text.strip())
  except ValueError:
    value = math.nan
  if not math.isfinite(value):
    app.logger.error("Enovates command %s: value is no number", command)
    return
  milliamps = math.floor(value * 1_000_000 / VOLTAGE) if name == "set_c_pwr" else int(value * 1000)
  if not 0 <= milliamps <= 0xFFFF:
    app.logger.error("Enovates command %s: %s mA is out of range", command, milliamps)
    return
  app.logger.info("Enovates %s: write %s = %s mA", name, text, milliamps)
  state = _new_state(app, "enovates_command", milliamps)
  async with steps_base.asection(state, log=True):
    await modbus_steps.write_data(conn=_conn(app), fc=6, addr=SETPOINT_REG, state=state)
  await on_current_set(app, {})


# =============================================================================
# HELPERS
# =============================================================================
def _conn(app: AppEnovates) -> Connection:
  """Return the Modbus connection of the app.

  Args:
    app (AppEnovates): Application that owns the connection.

  Returns:
    Connection: Connection created by ``initialize``.
  """
  return app.ctx.state["modbus"]


def _new_state(app: AppEnovates, trigger: str, data: Any = None) -> steps_base.PipelineState:
  """Create the pipeline state of one run.

  Args:
    app (AppEnovates): Application whose context and logger the run uses.
    trigger (str): Name of the run, used in log messages.
    data (Any): Initial pipeline value.

  Returns:
    steps_base.PipelineState: New state for the run.
  """
  state = steps_base.PipelineState.from_data(data, trigger=trigger, context=app.ctx.state)
  state.logger = app.logger
  return state


async def _poll(state: steps_base.PipelineState, conn: Connection, first: int, last: int) -> bool:
  """Poll registers ``first`` to ``last`` into the buffer of ``state``; a failed poll is logged as a stop of the run.

  Args:
    state (steps_base.PipelineState): State of the run.
    conn (Connection): Modbus connection.
    first (int): First register address.
    last (int): Inclusive last register address.

  Returns:
    bool: True when the registers were read.
  """
  async with steps_base.asection(state, log=True):
    await modbus_steps.read_buffer(conn=conn, fc=3, first=first, last=last, state=state)
  return state.stop == steps_base.StopType.OK


def _finish(app: AppEnovates) -> None:
  """Publish the timestamp and refresh sensors.

  Args:
    app (AppEnovates): Application that finished a poll.
  """
  state = _new_state(app, "timestamp", app.ctx.store.local_time.iso())
  with steps_base.section(state, log=True):
    set_timestamp(state, prefix=f"sensor.{app.ctx.config.monitor_prefix}")
