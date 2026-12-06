"""Solis hybrid-inverter Modbus application.

Polls the inverter, PV, battery, grid, energy and charge schedule register blocks over Modbus TCP, publishes the decoded telemetry to the
``sensor.solis_*`` and ``binary_sensor.solis_*`` entities and writes single registers for commands in the input text ``input_text.solis_cmd``,
written as ``command:value`` (for example ``set_c_cur:16``).
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from core import App, AppConfig, TrigEvery, TrigState
from integrations.hass.steps import set_binary_sensor, set_sensor, set_timestamp
from integrations.modbus import Connection
from integrations.modbus import steps as modbus_steps
from modules.steps import steps_base, steps_buffer

# =============================================================================
# GLOBALS
# =============================================================================
Field = tuple[int, str, float | None, int, str]
"""Decoded value of a register block: 1-based byte position, type, scale, digits and entity ID."""

ENERGY_STATUS_FIELDS: tuple[Field, ...] = (
  (1, "u32", None, 0, "sensor.solis_pv_energy_t"),
  (5, "u32", None, 0, "sensor.solis_pv_energy_m"),
  (9, "u32", None, 0, "sensor.solis_pv_energy_m_1"),
  (13, "u16", 0.1, 1, "sensor.solis_pv_energy_d"),
  (15, "u16", 0.1, 1, "sensor.solis_pv_energy_d_1"),
  (17, "u32", None, 0, "sensor.solis_pv_energy_y"),
  (21, "u32", None, 0, "sensor.solis_pv_energy_y_1"),
  (85, "u16", 0.1, 1, "sensor.solis_inverter_dcbus_voltage"),
  (129, "u16", 0.1, 1, "sensor.solis_inverter_temp"),
  (131, "u16", 0.01, 2, "sensor.solis_grid_freq"),
  (175, "u16", None, 0, "sensor.solis_inverter_fault1"),
  (177, "u16", None, 0, "sensor.solis_inverter_fault2"),
  (179, "u16", None, 0, "sensor.solis_inverter_fault3"),
  (181, "u16", None, 0, "sensor.solis_inverter_fault4"),
  (183, "u16", None, 0, "sensor.solis_inverter_fault5"),
  (185, "u16", None, 0, "sensor.solis_inverter_status"),
)

PV_AC_FIELDS: tuple[Field, ...] = (
  (1, "u16", 0.1, 1, "sensor.solis_pv_dc1_voltage"),
  (3, "u16", 0.1, 1, "sensor.solis_pv_dc1_current"),
  (5, "u16", 0.1, 1, "sensor.solis_pv_dc2_voltage"),
  (7, "u16", 0.1, 1, "sensor.solis_pv_dc2_current"),
  (17, "u32", None, 0, "sensor.solis_pv_dc_power"),
  (49, "u16", 0.1, 1, "sensor.solis_inverter_voltage"),
  (53, "u16", 0.1, 1, "sensor.solis_inverter_current"),
  (57, "s32", 0.001, 3, "sensor.solis_inverter_power_act"),
  (61, "s32", 0.001, 3, "sensor.solis_inverter_power_react"),
  (65, "s32", 0.001, 3, "sensor.solis_inverter_power_appar"),
)

BATTERY_FIELDS_BEFORE_POWER: tuple[Field, ...] = (
  (1, "u16", 0.1, 1, "sensor.solis_battery_voltage"),
  (3, "s16", 0.1, 1, "sensor.solis_battery_current"),
  (5, "u16", None, 0, "sensor.solis_battery_direction"),
  (7, "u16", 0.1, 1, "sensor.solis_inverter_llcbus_voltage"),
  (9, "u16", 0.1, 1, "sensor.solis_backup_voltage"),
  (11, "u16", 0.1, 1, "sensor.solis_backup_current"),
  (13, "u16", None, 0, "sensor.solis_battery_cap"),
  (15, "u16", None, 0, "sensor.solis_battery_health"),
  (17, "u16", None, 0, "sensor.solis_battery_fault1"),
  (19, "u16", None, 0, "sensor.solis_battery_fault2"),
  (21, "u16", 0.001, 3, "sensor.solis_home_power"),
  (23, "u16", 0.001, 3, "sensor.solis_backup_power"),
)

BATTERY_FIELDS_AFTER_POWER: tuple[Field, ...] = (
  (29, "s32", 0.001, 3, "sensor.solis_inverter_grid_power"),
  (49, "u32", None, 0, "sensor.solis_battery_energy_charge_t"),
  (57, "u32", None, 0, "sensor.solis_battery_energy_discharge_t"),
  (65, "u32", None, 0, "sensor.solis_grid_energy_cons_t"),
  (73, "u32", None, 0, "sensor.solis_grid_energy_prod_t"),
  (81, "u32", None, 0, "sensor.solis_home_energy_t"),
  (53, "u16", 0.1, 1, "sensor.solis_battery_energy_charge_d"),
  (55, "u16", 0.1, 1, "sensor.solis_battery_energy_charge_d_1"),
  (61, "u16", 0.1, 1, "sensor.solis_battery_energy_discharge_d"),
  (63, "u16", 0.1, 1, "sensor.solis_battery_energy_discharge_d_1"),
  (69, "u16", 0.1, 1, "sensor.solis_grid_energy_cons_d"),
  (71, "u16", 0.1, 1, "sensor.solis_grid_energy_cons_d_1"),
  (77, "u16", 0.1, 1, "sensor.solis_grid_energy_prod_d"),
  (79, "u16", 0.1, 1, "sensor.solis_grid_energy_prod_d_1"),
  (85, "u16", 0.1, 1, "sensor.solis_home_energy_d"),
  (87, "u16", 0.1, 1, "sensor.solis_home_cons_d_1"),
)

GRID_FIELDS: tuple[Field, ...] = (
  (1, "u16", 0.1, 1, "sensor.solis_grid_voltage"),
  (3, "u16", 0.01, 2, "sensor.solis_grid_current"),
  (13, "s32", 0.001, 3, "sensor.solis_grid_power_act"),
  (25, "s32", 0.001, 3, "sensor.solis_grid_power_react"),
  (41, "s32", 0.001, 3, "sensor.solis_grid_power_appar"),
)

SCHEDULE_BITS: tuple[tuple[int, str], ...] = (
  (5, "binary_sensor.solis_s_gridcharge"),
  (3, "binary_sensor.solis_s_battwakeup"),
  (2, "binary_sensor.solis_s_offgrid"),
  (1, "binary_sensor.solis_s_tcharge"),
  (0, "binary_sensor.solis_s_spontaneous"),
)

SCHEDULE_FIELDS: tuple[Field, ...] = (
  (63, "u16", 0.1, 1, "sensor.solis_tcharge_current"),
  (65, "u16", 0.1, 1, "sensor.solis_tdischarge_current"),
  (67, "u16", None, 0, "sensor.solis_tcharge_hstart"),
  (69, "u16", None, 0, "sensor.solis_tcharge_mstart"),
  (71, "u16", None, 0, "sensor.solis_tcharge_hend"),
  (73, "u16", None, 0, "sensor.solis_tcharge_mend"),
  (75, "u16", None, 0, "sensor.solis_tdischarge_hstart"),
  (77, "u16", None, 0, "sensor.solis_tdischarge_mstart"),
  (79, "u16", None, 0, "sensor.solis_tdischarge_hend"),
  (81, "u16", None, 0, "sensor.solis_tdischarge_mend"),
)

COMMAND_ADDRESSES = {
  "set_c_cur": 43141,
  "set_c_hstrt": 43143,
  "set_c_mstrt": 43144,
  "set_c_hend": 43145,
  "set_c_mend": 43146,
  "set_d_cur": 43142,
  "set_d_hstrt": 43147,
  "set_d_mstrt": 43148,
  "set_d_hend": 43149,
  "set_d_mend": 43150,
  "set_mode": 43110,
}
"""Holding register of each command name."""

_PLAIN: dict[str, Callable[..., None]] = {
  "u16": steps_buffer.read_uint16,
  "s16": steps_buffer.read_sint16,
  "u32": steps_buffer.read_uint32,
  "s32": steps_buffer.read_sint32,
}
_SCALED: dict[str, Callable[..., None]] = {
  "u16": steps_buffer.read_uint16_scale,
  "s16": steps_buffer.read_sint16_scale,
  "u32": steps_buffer.read_uint32_scale,
  "s32": steps_buffer.read_sint32_scale,
}


# =============================================================================
# APP CLASS
# =============================================================================
class AppSolis(App):
  """Poll the Solis inverter and write its charge schedule registers."""

  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging, command and device settings.

    The ``modbus`` settings hold host, port, device id, ``timeout`` in s, ``retries`` and ``retry_delay`` per request,
    ``request_gap`` in s between requests, ``fail_after``, ``retry``, ``retry_max`` and ``retry_stable`` for a link
    that is down. The ``polls`` settings hold the ``offset`` and ``interval`` in s of the timer of each register block.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(
      monitor_prefix="solis",
      log_file="/applog/solis.log",
      log_level="INFO",
      commands={"command_entity": "input_text.solis_cmd"},
      settings={
        "modbus": {
          "host": "192.168.0.198",
          "port": 8899,
          "device_id": 1,
          "timeout": 4,
          "retries": 2,
          "retry_delay": 1.5,
          "request_gap": 0.5,
          "fail_after": 2,
          "retry": 10,
          "retry_max": 120,
          "retry_stable": 60,
        },
        "polls": {
          "energy_status": {"offset": 2, "interval": 121},
          "pv_ac": {"offset": 4, "interval": 31},
          "battery_energy": {"offset": 1, "interval": 32},
          "grid": {"offset": 3, "interval": 20},
          "schedule": {"offset": 6, "interval": 120},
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
      raise ValueError("Solis needs a host in AppConfig.settings.modbus")
    self.ctx.state["modbus"] = Connection(
      cfg["host"],
      cfg["port"],
      device_id=cfg["device_id"],
      timeout=cfg["timeout"],
      retries=cfg["retries"],
      retry_delay=cfg["retry_delay"],
      request_gap=cfg["request_gap"],
      fail_after=cfg["fail_after"],
      retry=cfg["retry"],
      retry_max=cfg["retry_max"],
      retry_stable=cfg["retry_stable"],
    )
    polls = self.ctx.config.settings["polls"]
    self.ctx.engine.link_expect(f"modbus:{cfg['host']}:{cfg['port']}", 5 * min(poll["interval"] for poll in polls.values()))
    self.add_handle("command", TrigState(self.ctx.config.commands["command_entity"]), on_solis_command)
    callbacks = (
      ("energy_status", on_solis_energy_status),
      ("pv_ac", on_solis_pv_ac),
      ("battery_energy", on_solis_battery_energy),
      ("grid", on_solis_grid),
      ("schedule", on_solis_schedule),
    )
    for key, callback in callbacks:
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
async def on_solis_energy_status(app: AppSolis, data: dict[str, Any]) -> None:
  """Poll the PV totals, inverter status, temperature, frequency and faults (registers 33029 to 33121).

  Args:
    app (AppSolis): Application receiving the periodic callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  conn = _conn(app)
  state = _new_state(app, "energy_status")
  if await _poll(state, conn, 4, 33029, 33121):
    _publish(state, ENERGY_STATUS_FIELDS)
    _timestamp(app)


async def on_solis_pv_ac(app: AppSolis, data: dict[str, Any]) -> None:
  """Poll the PV strings and the inverter AC values (registers 33049 to 33084).

  Args:
    app (AppSolis): Application receiving the periodic callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  conn = _conn(app)
  state = _new_state(app, "pv_ac")
  if await _poll(state, conn, 4, 33049, 33084):
    _publish(state, PV_AC_FIELDS)


async def on_solis_battery_energy(app: AppSolis, data: dict[str, Any]) -> None:
  """Poll the battery, home, backup, grid power and energy totals (registers 33133 to 33180).

  The battery power is signed with the battery direction register.

  Args:
    app (AppSolis): Application receiving the periodic callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  conn = _conn(app)
  state = _new_state(app, "battery_energy")
  if await _poll(state, conn, 4, 33133, 33180):
    direction = 1
    for field in BATTERY_FIELDS_BEFORE_POWER:
      _publish(state, (field,))
      if field[0] == 5 and state.stop == steps_base.StopType.OK:
        direction = state.data
    with steps_base.section(state, log=True):
      steps_buffer.set_buffer_pos(state, 25)
      steps_buffer.read_sint32_scale(state, scale=0.001, digits=3)
      state.data *= direction
      set_sensor(state, entity_id="sensor.solis_battery_power")
    _publish(state, BATTERY_FIELDS_AFTER_POWER)
    _timestamp(app)


async def on_solis_grid(app: AppSolis, data: dict[str, Any]) -> None:
  """Poll the grid voltage, current and power (registers 33251 to 33274).

  Args:
    app (AppSolis): Application receiving the periodic callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  conn = _conn(app)
  state = _new_state(app, "grid")
  if await _poll(state, conn, 4, 33251, 33274):
    _publish(state, GRID_FIELDS)


async def on_solis_schedule(app: AppSolis, data: dict[str, Any]) -> None:
  """Poll the charge schedule: mode bits, charge and discharge currents and times (registers 43110 to 43150).

  Args:
    app (AppSolis): Application receiving the periodic callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  conn = _conn(app)
  state = _new_state(app, "schedule")
  if await _poll(state, conn, 3, 43110, 43150):
    for bit, entity in SCHEDULE_BITS:
      with steps_base.section(state, log=True):
        steps_buffer.set_buffer_pos(state, 1)
        steps_buffer.read_uint16(state)
        state.data = (state.data & (1 << bit)) != 0
        set_binary_sensor(state, entity_id=entity)
    _publish(state, SCHEDULE_FIELDS)
    _timestamp(app)


async def on_solis_command(app: AppSolis, data: dict[str, Any]) -> None:
  """Write one register for a command ``name:value`` of the command entity, for example ``set_c_cur:16``.

  Unknown names are ignored; values that are no integer are logged.

  Args:
    app (AppSolis): Application receiving the state-change callback.
    data (dict[str, Any]): State change of the command entity; ``new`` holds the command text.
  """
  command = data.get("new")
  if not isinstance(command, str) or ":" not in command:
    return
  name, value = command.split(":", 1)
  address = COMMAND_ADDRESSES.get(name)
  if address is None:
    return
  try:
    parsed = int(value.strip())
  except ValueError:
    app.logger.error("Solis command %s: value is no number", command)
    return
  app.logger.info("Solis %s: write %s", name, value)
  state = _new_state(app, "solis_command", parsed)
  async with steps_base.asection(state, log=True):
    await modbus_steps.write_data(conn=_conn(app), fc=6, addr=address, state=state)


# =============================================================================
# HELPERS
# =============================================================================
def _conn(app: AppSolis) -> Connection:
  """Return the Modbus connection of the app.

  Args:
    app (AppSolis): Application that owns the connection.

  Returns:
    Connection: Connection created by ``initialize``.
  """
  return app.ctx.state["modbus"]


def _new_state(app: AppSolis, trigger: str, data: Any = None) -> steps_base.PipelineState:
  """Create the pipeline state of one run.

  Args:
    app (AppSolis): Application whose context and logger the run uses.
    trigger (str): Name of the run, used in log messages.
    data (Any): Initial pipeline value.

  Returns:
    steps_base.PipelineState: New state for the run.
  """
  state = steps_base.PipelineState.from_data(data, trigger=trigger, context=app.ctx.state)
  state.logger = app.logger
  return state


async def _poll(state: steps_base.PipelineState, conn: Connection, fc: int, first: int, last: int) -> bool:
  """Poll registers ``first`` to ``last`` into the buffer of ``state``; a failed poll is logged as a stop of the run.

  Args:
    state (steps_base.PipelineState): State of the run.
    conn (Connection): Modbus connection.
    fc (int): Modbus function code.
    first (int): First register address.
    last (int): Inclusive last register address.

  Returns:
    bool: True when the registers were read.
  """
  async with steps_base.asection(state, log=True):
    await modbus_steps.read_buffer(conn=conn, fc=fc, first=first, last=last, state=state)
  return state.stop == steps_base.StopType.OK


def _publish(state: steps_base.PipelineState, fields: tuple[Field, ...]) -> None:
  """Decode each field from the buffer and publish it; a failing field is logged and does not stop the others.

  Args:
    state (steps_base.PipelineState): State of the run with the polled buffer.
    fields (tuple[Field, ...]): Fields to decode and publish.
  """
  for position, kind, scale, digits, entity in fields:
    with steps_base.section(state, log=True):
      steps_buffer.set_buffer_pos(state, position)
      if scale is None:
        _PLAIN[kind](state)
      else:
        _SCALED[kind](state, scale=scale, digits=digits)
      set_sensor(state, entity_id=entity)


def _timestamp(app: AppSolis) -> None:
  """Publish the timestamp and refresh sensors of the app.

  Args:
    app (AppSolis): Application that finished a poll.
  """
  state = _new_state(app, "timestamp", app.ctx.store.local_time.iso())
  with steps_base.section(state, log=True):
    set_timestamp(state, prefix=f"sensor.{app.ctx.config.monitor_prefix}")
