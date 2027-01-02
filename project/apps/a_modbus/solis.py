"""Solis: hybrid-inverter Modbus application.

Polls the inverter, PV, battery, grid, energy and charge schedule register blocks over Modbus TCP, publishes the decoded telemetry to the
``sensor.solis_*`` and ``binary_sensor.solis_*`` entities and writes single registers for commands in the input text ``input_text.solis_cmd``,
written as ``command:value`` (for example ``set_c_cur:16``).

Public API:

  - ``AppSolis``: polls the inverter and writes its charge schedule registers:

    - ``on_solis_energy_status(data)``: poll the PV totals, inverter status, temperature, frequency and faults (registers 33029 to 33121)
    - ``on_solis_pv_ac(data)``: poll the PV strings and the inverter AC values (registers 33049 to 33084)
    - ``on_solis_battery_energy(data)``: poll the battery, home, backup, grid power and energy totals (registers 33133 to 33180)
    - ``on_solis_grid(data)``: poll the grid voltage, current and power (registers 33251 to 33274)
    - ``on_solis_schedule(data)``: poll the charge schedule: mode bits, charge and discharge currents and times (registers 43110 to 43150)
    - ``on_solis_command(data)``: write one register for a command ``name:value``

Settings:

  - ``modbus``: the connection: ``host`` (default ``192.168.0.198``, required), ``port`` (8899), ``device_id`` (1), ``timeout`` in seconds (4), ``retries`` (2) and ``retry_delay`` (1.5) per request,
    ``request_gap`` in seconds between requests (0.5), and ``fail_after`` (2), ``retry`` (10), ``retry_max`` (120) and ``retry_stable`` (60) for a link that is down.
  - ``polls``: ``offset`` and ``interval`` in seconds of the timer of each register block: ``energy_status`` (2 and 121), ``pv_ac`` (4 and 31), ``battery_energy`` (1 and 32),
    ``grid`` (3 and 20) and ``schedule`` (6 and 120).
  - ``commands.command_entity``: the command entity (``input_text.solis_cmd``).
  - ``monitor_prefix``: ``solis``, the prefix of the timestamp sensors.

Events:

  - ``input_text.solis_cmd``, listened to: the new value is the command ``name:value``. The names are ``set_c_cur``, ``set_c_hstrt``, ``set_c_mstrt``, ``set_c_hend``,
    ``set_c_mend``, ``set_d_cur``, ``set_d_hstrt``, ``set_d_mstrt``, ``set_d_hend``, ``set_d_mend`` and ``set_mode``, each with its own holding register (43110 to 43150).
  - ``sensor.solis_*``, written: the telemetry of the register blocks, including ``sensor.solis_battery_power`` and the timestamp sensors.
  - ``binary_sensor.solis_*``, written: the schedule mode bits ``s_gridcharge``, ``s_battwakeup``, ``s_offgrid``, ``s_tcharge`` and ``s_spontaneous``.

Behavior:

  - The registers of a block are read with one request. A failed poll is logged and publishes nothing; a field that fails is logged and does not stop the others.
  - The battery power is signed with the battery direction register.
  - Unknown command names are ignored, and a value that is no integer is logged as an error and not written.
  - The health report expects the link ``modbus:<host>:<port>`` every five times the shortest poll interval.
  - ``initialize`` raises ``ValueError`` when no host is configured; ``terminate`` closes the connection.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from collections.abc import Callable
from typing import Any

# OWN MODULES
from core import App, AppConfig, TrigEvery, TrigState
from core.utils import split_command
from integrations.modbus import Connection
from integrations.modbus import steps as modbus_steps
from modules.steps import steps_base, steps_buffer, steps_entities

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
  (17, "u32", 0.001, 3, "sensor.solis_pv_dc_power"),
  (49, "u16", 0.1, 1, "sensor.solis_inverter_voltage"),
  (55, "u16", 0.1, 1, "sensor.solis_inverter_current"),
  (61, "s32", 0.001, 3, "sensor.solis_inverter_power_act"),
  (65, "s32", 0.001, 3, "sensor.solis_inverter_power_react"),
  (69, "s32", 0.001, 3, "sensor.solis_inverter_power_appar"),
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
  (29, "u16", 0.001, 3, "sensor.solis_home_power"),
  (31, "u16", 0.001, 3, "sensor.solis_backup_power"),
)

BATTERY_FIELDS_AFTER_POWER: tuple[Field, ...] = (
  (37, "s32", 0.001, 3, "sensor.solis_inverter_grid_power"),
  (57, "u32", None, 0, "sensor.solis_battery_energy_charge_t"),
  (65, "u32", None, 0, "sensor.solis_battery_energy_discharge_t"),
  (73, "u32", None, 0, "sensor.solis_grid_energy_cons_t"),
  (81, "u32", None, 0, "sensor.solis_grid_energy_prod_t"),
  (89, "u32", None, 0, "sensor.solis_home_energy_t"),
  (61, "u16", 0.1, 1, "sensor.solis_battery_energy_charge_d"),
  (63, "u16", 0.1, 1, "sensor.solis_battery_energy_charge_d_1"),
  (69, "u16", 0.1, 1, "sensor.solis_battery_energy_discharge_d"),
  (71, "u16", 0.1, 1, "sensor.solis_battery_energy_discharge_d_1"),
  (77, "u16", 0.1, 1, "sensor.solis_grid_energy_cons_d"),
  (79, "u16", 0.1, 1, "sensor.solis_grid_energy_cons_d_1"),
  (85, "u16", 0.1, 1, "sensor.solis_grid_energy_prod_d"),
  (87, "u16", 0.1, 1, "sensor.solis_grid_energy_prod_d_1"),
  (93, "u16", 0.1, 1, "sensor.solis_home_energy_d"),
  (95, "u16", 0.1, 1, "sensor.solis_home_cons_d_1"),
)

GRID_FIELDS: tuple[Field, ...] = (
  (1, "u16", 0.1, 1, "sensor.solis_grid_voltage"),
  (3, "u16", 0.01, 2, "sensor.solis_grid_current"),
  (25, "s32", 0.001, 3, "sensor.solis_grid_power_act"),
  (41, "s32", 0.001, 3, "sensor.solis_grid_power_react"),
  (45, "s32", 0.001, 3, "sensor.solis_grid_power_appar"),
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

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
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
          "energy_status": {"offset": 2, "interval": 120},
          "pv_ac": {"offset": 4, "interval": 30},
          "battery_energy": {"offset": 1, "interval": 30},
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
    self.ctx.link.expect(f"modbus:{cfg['host']}:{cfg['port']}", 5 * min(poll["interval"] for poll in polls.values()))
    self.add_handle("command", TrigState(self.ctx.config.commands["command_entity"]), AppSolis.on_solis_command)
    callbacks = (
      ("energy_status", AppSolis.on_solis_energy_status),
      ("pv_ac", AppSolis.on_solis_pv_ac),
      ("battery_energy", AppSolis.on_solis_battery_energy),
      ("grid", AppSolis.on_solis_grid),
      ("schedule", AppSolis.on_solis_schedule),
    )
    for key, callback in callbacks:
      self.add_handle(key, TrigEvery(polls[key]["offset"], polls[key]["interval"]), callback)

  def terminate(self) -> None:
    """Close the Modbus connection."""
    conn = self.ctx.state.get("modbus")
    if conn is not None:
      conn.close()

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def on_solis_energy_status(self, data: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Poll the PV totals, inverter status, temperature, frequency and faults (registers 33029 to 33121).

    Args:
      data: Timer payload, unused by this callback.
    """
    conn = self._conn()
    state = steps_base.PipelineState.init_pipeline(self, trigger="energy_status")
    if await AppSolis._poll(state, conn, 4, 33029, 33121):
      AppSolis._publish(state, ENERGY_STATUS_FIELDS)
      self._publish_timestamp()

  async def on_solis_pv_ac(self, data: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Poll the PV strings and the inverter AC values (registers 33049 to 33084).

    Args:
      data: Timer payload, unused by this callback.
    """
    conn = self._conn()
    state = steps_base.PipelineState.init_pipeline(self, trigger="pv_ac")
    if await AppSolis._poll(state, conn, 4, 33049, 33084):
      AppSolis._publish(state, PV_AC_FIELDS)

  async def on_solis_battery_energy(self, data: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Poll the battery, home, backup, grid power and energy totals (registers 33133 to 33180).

    The battery direction is published as 1 (discharging) or -1 (charging), and the battery power takes that sign.

    Args:
      data: Timer payload, unused by this callback.
    """
    conn = self._conn()
    state = steps_base.PipelineState.init_pipeline(self, trigger="battery_energy")
    if await AppSolis._poll(state, conn, 4, 33133, 33180):
      sign: int | None = None
      for field in BATTERY_FIELDS_BEFORE_POWER:
        if field[0] != 5:
          AppSolis._publish(state, (field,))
          continue
        with steps_base.section(state, log=True):
          steps_buffer.set_buffer_pos(state, field[0])
          _PLAIN[field[1]](state)
          sign = 1 if state.data else -1
          state.data = sign
          steps_entities.set_sensor(state, entity_id=field[4])
      if sign is not None:
        with steps_base.section(state, log=True):
          steps_buffer.set_buffer_pos(state, 33)
          steps_buffer.read_sint32_scale(state, scale=0.001, digits=3)
          state.data *= sign
          steps_entities.set_sensor(state, entity_id="sensor.solis_battery_power")
      AppSolis._publish(state, BATTERY_FIELDS_AFTER_POWER)
      self._publish_timestamp()

  async def on_solis_grid(self, data: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Poll the grid voltage, current and power (registers 33251 to 33274).

    Args:
      data: Timer payload, unused by this callback.
    """
    conn = self._conn()
    state = steps_base.PipelineState.init_pipeline(self, trigger="grid")
    if await AppSolis._poll(state, conn, 4, 33251, 33274):
      AppSolis._publish(state, GRID_FIELDS)

  async def on_solis_schedule(self, data: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Poll the charge schedule: mode bits, charge and discharge currents and times (registers 43110 to 43150).

    Args:
      data: Timer payload, unused by this callback.
    """
    conn = self._conn()
    state = steps_base.PipelineState.init_pipeline(self, trigger="schedule")
    if await AppSolis._poll(state, conn, 3, 43110, 43150):
      for bit, entity in SCHEDULE_BITS:
        with steps_base.section(state, log=True):
          steps_buffer.set_buffer_pos(state, 1)
          steps_buffer.read_uint16(state)
          state.data = (state.data & (1 << bit)) != 0
          steps_entities.set_binary_sensor(state, entity_id=entity)
      AppSolis._publish(state, SCHEDULE_FIELDS)
      self._publish_timestamp()

  async def on_solis_command(self, data: dict[str, Any]) -> None:
    """Write one register for a command ``name:value`` of the command entity, for example ``set_c_cur:16``.

    Unknown names, malformed commands and values that are no integer raise ``ValueError``; an empty, ``unknown`` or ``unavailable`` state is ignored.

    Args:
      data: State change of the command entity; ``new`` holds the command text.

    Raises:
      ValueError: The command is malformed, its name is unknown or its value is no integer.
    """
    command = split_command(data.get("new"))
    if command is None:
      return
    name, value = command
    if name not in COMMAND_ADDRESSES:
      raise ValueError(f"unknown Solis command: {name!r}")
    address = COMMAND_ADDRESSES[name]
    parsed = int(value.strip())
    self.logger.info("Solis %s: write %s", name, value)
    state = steps_base.PipelineState.init_pipeline(self, parsed, trigger="solis_command")
    async with steps_base.asection(state, log=True):
      await modbus_steps.write_data(conn=self._conn(), fc=6, addr=address, state=state)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local steps
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @staticmethod
  async def _poll(state: steps_base.PipelineState, conn: Connection, fc: int, first: int, last: int) -> bool:
    """Poll registers ``first`` to ``last`` into the buffer of ``state``; a failed poll is logged as a stop of the run.

    Args:
      state: State of the run.
      conn: Modbus connection.
      fc: Modbus function code.
      first: First register address.
      last: Inclusive last register address.

    Returns:
      bool: True when the registers were read.
    """
    async with steps_base.asection(state, log=True):
      await modbus_steps.read_buffer(conn=conn, fc=fc, first=first, last=last, state=state)
    if state.stop == steps_base.StopType.OK:
      state.logger.debug("%s registers %s: %s", state.trigger, first, modbus_steps.registers_text(state.buffer, first))
    return state.stop == steps_base.StopType.OK

  @staticmethod
  def _publish(state: steps_base.PipelineState, fields: tuple[Field, ...]) -> None:
    """Decode each field from the buffer and publish it; a failing field is logged and does not stop the others.

    Args:
      state: State of the run with the polled buffer.
      fields: Fields to decode and publish.
    """
    for position, kind, scale, digits, entity in fields:
      with steps_base.section(state, log=True):
        steps_buffer.set_buffer_pos(state, position)
        if scale is None:
          _PLAIN[kind](state)
        else:
          _SCALED[kind](state, scale=scale, digits=digits)
        steps_entities.set_sensor(state, entity_id=entity)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _conn(self) -> Connection:
    """Return the Modbus connection of the app.

    Returns:
      Connection: Connection created by ``initialize``.
    """
    return self.ctx.state["modbus"]

  def _publish_timestamp(self) -> None:
    """Publish the timestamp and refresh sensors of the app."""
    state = steps_base.PipelineState.init_pipeline(self, self.ctx.store.local_time.now_iso(), trigger="timestamp")
    with steps_base.section(state, log=True):
      steps_entities.set_timestamp(state, prefix=f"sensor.{self.ctx.config.monitor_prefix}")
