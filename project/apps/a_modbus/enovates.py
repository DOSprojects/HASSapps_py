"""Enovates: EV charger Modbus application.

Reads the register blocks of the charger over Modbus TCP, publishes the readings to the ``sensor.enovates_*`` entities and writes the current
setpoint for commands in the input text ``input_text.enovates_cmd``, written as ``command:value``:

- ``set_c_cur:16`` sets the charging current to 16 A.
- ``set_c_pwr:3.7`` sets the charging power to 3.7 kW (at 230 V).

The app also carries out the actions of the energy controller: the event ``<action_event>_<device>`` (settings ``energy``; an empty ``device``
or ``action_event`` disables it) writes ``target_kw`` for the verbs ``on`` and ``set`` as the current per phase, ``target_kw / (voltage * phases)``,
and 0 for ``off``.

The write goes to register 400 in mA and the setpoint sensors are read again at once. The state of the connection is reported by the link health,
not by sensors.

Public API:

  - ``AppEnovates``: polls the charger and writes its setpoint:

    - ``on_version(data)``: poll the firmware version (registers 0 to 1)
    - ``on_state(data)``: poll the OCPP, load shedding, load, contactor and LED states (registers 52 to 56)
    - ``on_power(data)``: poll the current, voltage, power, wallbox current and total energy (registers 200 to 217)
    - ``on_mode3(data)``: poll the mode 3 state (registers 300 to 307)
    - ``on_current_set(data)``: poll the current setpoint (register 400) and publish it as current and power
    - ``on_command(data)``: write the setpoint for a command ``name:value``
    - ``on_energy_action(data)``: carry out an energy controller action

Settings:

  - ``modbus``: the connection: ``host`` (default ``192.168.0.145``, required), ``port`` (502), ``device_id`` (1), ``timeout`` in seconds (2), ``retries`` (2) and ``retry_delay`` (0.25) per request,
    ``fail_after`` (1), ``retry`` (10), ``retry_max`` (120) and ``retry_stable`` (30) for a link that is down, and ``reconnect_each_request`` (false).
  - ``polls``: ``offset`` and ``interval`` in seconds of the timer of each register block: ``version`` (1 and 14600), ``state`` (2 and 240), ``power`` (4 and 240),
    ``mode3`` (6 and 240) and ``current_set`` (8 and 240).
  - ``energy``: the energy controller link: ``device`` (``car``), ``action_event`` (``energy_action``), ``voltage`` (230) and ``phases`` (1).
  - ``commands.command_entity``: the command entity (``input_text.enovates_cmd``).
  - ``monitor_prefix``: ``enovates``, the prefix of the timestamp sensors.

Events:

  - ``input_text.enovates_cmd``, listened to: the new value is the command ``set_c_cur:<A>`` or ``set_c_pwr:<kW>``.
  - ``energy_action_car`` (``<action_event>_<device>``), listened to: the payload keys are ``device``, ``verb``, ``target_kw``, ``loop``, ``reason`` and ``ts``.
  - ``sensor.enovates_*``, written: ``version``, ``occp_state``, ``load_shedding``, ``load_state``, ``cont_state``, ``led_idx``, ``current``, ``voltage``, ``power``,
    ``wallbox_current``, ``e_total``, ``mode3_state``, ``current_set`` and ``power_set``, and the timestamp sensors.

Behavior:

  - The setpoint is written to register 400 in mA, and must be within 0 to 65535 mA; a value out of range or that is no number is logged as an error and not written.
  - Unknown command names are ignored. An energy action with another verb than ``on``, ``set`` or ``off`` is logged as an error and ignored.
  - After a write the setpoint sensors are read again at once.
  - The health report expects the link ``modbus:<host>:<port>`` every five times the shortest poll interval.
  - ``initialize`` raises ``ValueError`` when no host is configured; ``terminate`` closes the connection.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from typing import Any

# OWN MODULES
from core import App, AppConfig, TrigEvent, TrigEvery, TrigState
from integrations.modbus import Connection
from integrations.modbus import steps as modbus_steps
from modules.steps import steps_base, steps_buffer, steps_conversion, steps_entities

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

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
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
        "energy": {"device": "car", "action_event": "energy_action", "voltage": 230, "phases": 1},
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
    self.ctx.link.expect(f"modbus:{cfg['host']}:{cfg['port']}", 5 * min(poll["interval"] for poll in polls.values()))
    self.add_handle("command", TrigState(self.ctx.config.commands["command_entity"]), AppEnovates.on_command)
    energy = self.ctx.config.settings["energy"]
    if energy["device"] and energy["action_event"]:
      self.add_handle("energy_action", TrigEvent(f"{energy['action_event']}_{energy['device']}"), AppEnovates.on_energy_action)
    handlers = (
      ("version", AppEnovates.on_version),
      ("state", AppEnovates.on_state),
      ("power", AppEnovates.on_power),
      ("mode3", AppEnovates.on_mode3),
      ("current_set", AppEnovates.on_current_set),
    )
    for key, callback in handlers:
      self.add_handle(key, TrigEvery(polls[key]["offset"], polls[key]["interval"]), callback)

  def terminate(self) -> None:
    """Close the Modbus connection."""
    conn = self.ctx.state.get("modbus")
    if conn is not None:
      conn.close()

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def on_version(self, data: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Poll the firmware version (registers 0 to 1).

    Args:
      data (dict[str, Any]): Timer payload, unused by this callback.
    """
    conn = self._conn()
    state = steps_base.PipelineState.init_pipeline(self, trigger="enovates_version")
    async with steps_base.asection(state, log=True):
      await modbus_steps.read_buffer(conn=conn, fc=3, first=0, last=1, state=state)
      state.logger.debug("%s registers 0: %s", state.trigger, modbus_steps.registers_text(state.buffer, 0))
      steps_buffer.read_uint32(state)
      raw = state.data
      state.data = round((raw >> 16) + (raw & 0xFFFF) / 100, 2)
      steps_entities.set_sensor(state, entity_id="sensor.enovates_version")
    self._publish_timestamp()

  async def on_state(self, data: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Poll the OCPP, load shedding, load, contactor and LED states (registers 52 to 56).

    Args:
      data (dict[str, Any]): Timer payload, unused by this callback.
    """
    conn = self._conn()
    state = steps_base.PipelineState.init_pipeline(self, trigger="enovates_state")
    if await AppEnovates._poll(state, conn, 52, 56):
      for entity in ("occp_state", "load_shedding", "load_state", "cont_state", "led_idx"):
        with steps_base.section(state, log=True):
          steps_buffer.read_sint16(state)
          steps_entities.set_sensor(state, entity_id=f"sensor.enovates_{entity}")
    self._publish_timestamp()

  async def on_power(self, data: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Poll the current, voltage, power, wallbox current and total energy (registers 200 to 217).

    Args:
      data (dict[str, Any]): Timer payload, unused by this callback.
    """
    conn = self._conn()
    state = steps_base.PipelineState.init_pipeline(self, trigger="enovates_power")
    if await AppEnovates._poll(state, conn, 200, 217):
      with steps_base.section(state, log=True):
        steps_buffer.read_sint16_scale(state, scale=0.001, digits=3)
        steps_entities.set_sensor(state, entity_id="sensor.enovates_current")
      with steps_base.section(state, log=True):
        steps_buffer.move_buffer_pos(state, 4)
        steps_buffer.read_sint16(state)
        steps_entities.set_sensor(state, entity_id="sensor.enovates_voltage")
      with steps_base.section(state, log=True):
        steps_buffer.move_buffer_pos(state, 4)
        steps_buffer.read_sint16_scale(state, scale=0.001, digits=3)
        steps_entities.set_sensor(state, entity_id="sensor.enovates_power")
      with steps_base.section(state, log=True):
        steps_buffer.move_buffer_pos(state, 4)
        steps_buffer.read_sint32_scale(state, scale=0.001, digits=3)
        steps_entities.set_sensor(state, entity_id="sensor.enovates_wallbox_current")
      with steps_base.section(state, log=True):
        steps_buffer.move_buffer_pos(state, 8)
        steps_buffer.read_sint32_scale(state, scale=0.001, digits=3)
        steps_entities.set_sensor(state, entity_id="sensor.enovates_e_total")
    self._publish_timestamp()

  async def on_mode3(self, data: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Poll the mode 3 state (registers 300 to 307).

    Args:
      data (dict[str, Any]): Timer payload, unused by this callback.
    """
    conn = self._conn()
    state = steps_base.PipelineState.init_pipeline(self, trigger="enovates_mode3")
    if await AppEnovates._poll(state, conn, 300, 307):
      with steps_base.section(state, log=True):
        steps_buffer.read_sint16(state)
        steps_entities.set_sensor(state, entity_id="sensor.enovates_mode3_state")
    self._publish_timestamp()

  async def on_current_set(self, data: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Poll the current setpoint and publish it as current and power.

    Args:
      data (dict[str, Any]): Timer payload, unused by this callback.
    """
    conn = self._conn()
    state = steps_base.PipelineState.init_pipeline(self, trigger="enovates_current_set")
    if await AppEnovates._poll(state, conn, SETPOINT_REG, SETPOINT_REG):
      with steps_base.section(state, log=True):
        steps_buffer.read_uint16_scale(state, scale=0.001, digits=3)
        steps_entities.set_sensor(state, entity_id="sensor.enovates_current_set")
        steps_conversion.float_scale(state, scale=VOLTAGE / 1000, digits=3)
        steps_entities.set_sensor(state, entity_id="sensor.enovates_power_set")
    self._publish_timestamp()

  async def on_command(self, data: dict[str, Any]) -> None:
    """Write the setpoint for a command ``name:value`` and read the setpoint sensors again.

    The command is ``set_c_cur:16`` in A or ``set_c_pwr:3.7`` in kW; the setpoint is written in mA. Unknown names are ignored, values that are no
    number or out of range are logged.

    Args:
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
      self.logger.error("Enovates command %s: value is no number", command)
      return
    milliamps = math.floor(value * 1_000_000 / VOLTAGE) if name == "set_c_pwr" else int(value * 1000)
    if not 0 <= milliamps <= 0xFFFF:
      self.logger.error("Enovates command %s: %s mA is out of range", command, milliamps)
      return
    self.logger.info("Enovates %s: write %s = %s mA", name, text, milliamps)
    await self._write_setpoint(milliamps, "enovates_command")

  async def on_energy_action(self, data: dict[str, Any]) -> None:
    """Carry out an energy controller action.

    The event is ``<action_event>_<device>`` with the payload ``{device, verb, target_kw, loop, reason, ts}``. ``on`` and ``set`` write
    ``target_kw`` as the setpoint and ``off`` writes 0. Other verbs and targets outside the setpoint range are logged and ignored.

    Args:
      data (dict[str, Any]): Action payload of the energy controller.
    """
    verb = data.get("verb")
    target = data.get("target_kw")
    if verb == "off":
      milliamps = 0
    elif verb in ("on", "set") and isinstance(target, (int, float)) and math.isfinite(target):
      energy = self.ctx.config.settings["energy"]
      milliamps = math.floor(target * 1_000_000 / (energy["voltage"] * energy["phases"]))
    else:
      self.logger.error("Enovates ignores energy action; verb=%s target_kw=%s", verb, target)
      return
    if not 0 <= milliamps <= 0xFFFF:
      self.logger.error("Enovates energy action %s: %s mA is out of range", verb, milliamps)
      return
    self.logger.info("Enovates energy action %s: write %s mA", verb, milliamps)
    await self._write_setpoint(milliamps, "enovates_energy")

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local steps
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @staticmethod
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
    if state.stop == steps_base.StopType.OK:
      state.logger.debug("%s registers %s: %s", state.trigger, first, modbus_steps.registers_text(state.buffer, first))
    return state.stop == steps_base.StopType.OK

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _conn(self) -> Connection:
    """Return the Modbus connection of the app.

    Returns:
      Connection: Connection created by ``initialize``.
    """
    return self.ctx.state["modbus"]

  async def _write_setpoint(self, milliamps: int, trigger: str) -> bool:
    """Write the current setpoint in mA and read the setpoint sensors again.

    Args:
      milliamps (int): Setpoint in mA, within the register range.
      trigger (str): Name of the pipeline run for the log.

    Returns:
      bool: True when the write succeeded.
    """
    state = steps_base.PipelineState.init_pipeline(self, milliamps, trigger=trigger)
    async with steps_base.asection(state, log=True):
      await modbus_steps.write_data(conn=self._conn(), fc=6, addr=SETPOINT_REG, state=state)
    await self.on_current_set({})
    return state.stop == steps_base.StopType.OK

  def _publish_timestamp(self) -> None:
    """Publish the timestamp and refresh sensors."""
    state = steps_base.PipelineState.init_pipeline(self, self.ctx.store.local_time.iso(), trigger="timestamp")
    with steps_base.section(state, log=True):
      steps_entities.set_timestamp(state, prefix=f"sensor.{self.ctx.config.monitor_prefix}")
