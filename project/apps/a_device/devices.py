"""Devices: pond devices and wind-based controller.

Builds RF-backed pond devices from ``AppConfig.settings``, routes their commands to the shared device module, publishes the device
state once Home Assistant is connected, and evaluates PWS and Open-Meteo wind thresholds for the automatic pump, UV-lamp and air requests.
Controller commands change the operating state and the schedule times.

Public API:

  - ``AppDevices``: runs three RF devices and their controller:

    - ``on_hass_started(data)``: publish all devices and the controller once Home Assistant is up
    - ``on_hass_retry(data)``: publish again until the first publication succeeded
    - ``on_device_update(data, *, name)``: publish the state of one device
    - ``on_device_command(data, *, name)``: pass a command of a device command entity to the device
    - ``on_controller_command(data)``: apply a controller command, then update the controller
    - ``on_controller_update(data)``: evaluate wind and schedules, switch the devices and publish the controller state

Settings:

  - ``rf_timeout``: seconds before an RF command through the RFLink service is abandoned (default 10).
  - ``devices``: a list with, for each device, ``name``, ``entity``, ``command`` (the command entity), ``init_out`` and ``init_mode`` (initial output and automatic mode),
    ``interval`` and ``offset`` (refresh timer, default 3600 and 3) and ``rf_on`` and ``rf_off`` (RFLink ``device_id`` and ``command``). The defaults are
    ``dev_vijverpomp``, ``dev_vijverlamp`` and ``dev_vijverlucht``.
  - ``hass_retry``: ``offset`` and ``interval`` in seconds of the timer that publishes the devices until Home Assistant accepted them (defaults 1 and 5).
  - ``controller``: the controller:

    - ``interval`` and ``offset``: the update timer in seconds (defaults 180 and 1).
    - ``entity``: the controller sensor (default ``sensor.dev_controller``).
    - ``pump``, ``uv`` and ``air``: the names of the controlled devices.
    - ``pump_start``, ``pump_end``, ``air_start`` and ``air_end``: the day schedules in HHMM (defaults 730, 2200, 1 and 730).
    - ``pws_speed``, ``pws_gust``, ``meteo_speed`` and ``meteo_gust``: the wind sensor ``entity`` and its ``threshold`` settings of ``analog_threshold``: calm at or below
      ``hyst_min``, strong at or above ``hyst_max``, and the times in seconds ``t_wait2on``, ``t_wait2off``, ``t_glitch2on`` and ``t_glitch2off``.
  - ``commands.controller``: the entity that receives the controller commands (``input_text.dev_controller_cmd``).

Events:

  - ``plugin_started``, listened to: Home Assistant is connected, so the devices are published.
  - The command entity of every device, listened to: the new value is the command.
  - ``input_text.dev_controller_cmd``, listened to: the new value is ``state:off|manual|auto`` or one of ``pump_start``, ``pump_end``, ``air_start``, ``air_end``
    with an HHMM value, for example ``pump_start:730``. Other values are ignored; an invalid state or time is logged as a warning.
  - The device entities, written with the device state and attributes.
  - ``sensor.dev_controller``, written: the state is 0, 1 or 2 for ``off``, ``manual`` or ``auto``. The attributes are ``day_regime``, ``air_regime``, ``wind_ok``,
    ``pws_windspeed``, ``pws_windgust``, ``meteo_windspeed``, ``meteo_windgust``, ``pump_uv_auto``, ``air_auto`` and the four schedule times.

Behavior:

  - The controller starts in ``auto``, and every device in its configured mode, unless Home Assistant holds an earlier state: when it is first reachable after a start,
    the app restores the ``mode`` attribute of each device, the state of the controller sensor and its four schedule times. A missing or invalid value keeps the
    setting, and the output of a device is not restored, because the RF link gives no feedback. In ``off`` nothing is demanded, in ``manual`` everything is
    demanded, and in ``auto`` a device is demanded when all four wind
    sensors are calm and the time is inside its day schedule.
  - The pump and the UV lamp follow the pump request, the air device follows the air request; a device is only changed when its request changed.
  - A wind sensor that cannot be read is fed to its threshold as 0.0.
  - A failure towards Home Assistant is logged as a warning; ``on_hass_retry`` publishes again until the first publication succeeded.
  - The link ``rflink`` of the health report shows the last RF command: ok when the RFLink service accepted it, failed with the error when the call raised or timed out.
    The service gives no sign that the gateway received the command, so a gateway that is unplugged can still show ok.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
from functools import partial
from typing import Any

# OWN MODULES
from core import App, AppConfig, TrigEvent, TrigEvery, TrigState
from core.utils import split_command
from core.utils_time import hhmm_to_time
from integrations.device import AUTO, MANUAL, Device, DeviceRF, device_state, process_command, set_auto
from integrations.hass import HassError
from modules.steps import steps_base, steps_conversion, steps_entities, steps_signal

# =============================================================================
# GLOBALS
# =============================================================================
RF_TIMEOUT = 10.0
RF_LINK = "rflink"
CONTROLLER_STATES = ("off", "manual", "auto")
SCHEDULE_KEYS = ("pump_start", "pump_end", "air_start", "air_end")
WIND_KEYS = ("pws_speed", "pws_gust", "meteo_speed", "meteo_gust")
STATE_VALUES = {"off": 0, "manual": 1, "auto": 2}
HASS_ERRORS = (HassError, OSError, TimeoutError)


# =============================================================================
# APP CLASS
# =============================================================================
class AppDevices(App):
  """Run three RF pond devices and their wind controller."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and application settings.

    The settings hold `devices` (entities, RF payloads, initial state and refresh timer of each device), `hass_retry` (timer that publishes the
    devices until Home Assistant accepted them) and `controller` (timer, entity, controlled devices, day schedules in HHMM and the wind
    thresholds with their wait and glitch times in seconds).

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(
      log_file="/applog/device.log",
      log_level="INFO",
      commands={"controller": "input_text.dev_controller_cmd"},
      settings={
        "rf_timeout": RF_TIMEOUT,
        "devices": [
          {
            "name": "dev_vijverpomp",
            "entity": "binary_sensor.dev_vijver_pomp",
            "command": "input_number.dev_vijver_pomp_cmd",
            "init_out": False,
            "init_mode": True,
            "interval": 3600,
            "offset": 3,
            "rf_on": {"device_id": "tristate_02a2aa_1", "command": "ON"},
            "rf_off": {"device_id": "tristate_02a2aa_2", "command": "ON"},
          },
          {
            "name": "dev_vijverlamp",
            "entity": "binary_sensor.dev_vijver_uvlamp",
            "command": "input_number.dev_vijver_uvlamp_cmd",
            "init_out": False,
            "init_mode": True,
            "interval": 3600,
            "offset": 3,
            "rf_on": {"device_id": "tristate_02a8aa_1", "command": "ON"},
            "rf_off": {"device_id": "tristate_02a8aa_2", "command": "ON"},
          },
          {
            "name": "dev_vijverlucht",
            "entity": "binary_sensor.dev_vijver_lucht",
            "command": "input_number.dev_vijver_lucht_cmd",
            "init_out": False,
            "init_mode": True,
            "interval": 3600,
            "offset": 3,
            "rf_on": {"device_id": "tristate_0a2a2a_1", "command": "ON"},
            "rf_off": {"device_id": "tristate_0a2a2a_2", "command": "ON"},
          },
        ],
        "hass_retry": {"offset": 1, "interval": 5},
        "controller": {
          "interval": 180,
          "offset": 1,
          "entity": "sensor.dev_controller",
          "pump": "dev_vijverpomp",
          "uv": "dev_vijverlamp",
          "air": "dev_vijverlucht",
          "pump_start": 730,
          "pump_end": 2200,
          "air_start": 1,
          "air_end": 730,
          # Wind sensors with the `analog_threshold` settings: calm at or below hyst_min, strong at or above hyst_max; times in seconds
          "pws_speed": {
            "entity": "sensor.pws_out_windspeed_mean",
            "threshold": {"hyst_min": 12, "hyst_max": 15, "t_wait2on": 3600, "t_wait2off": 300, "t_glitch2on": 600, "t_glitch2off": 180},
          },
          "pws_gust": {
            "entity": "sensor.pws_out_windgust_mean",
            "threshold": {"hyst_min": 14, "hyst_max": 17, "t_wait2on": 3600, "t_wait2off": 300, "t_glitch2on": 600, "t_glitch2off": 180},
          },
          "meteo_speed": {
            "entity": "sensor.ometeo_windspeed",
            "threshold": {"hyst_min": 18, "hyst_max": 20, "t_wait2on": 3600, "t_wait2off": 300, "t_glitch2on": 600, "t_glitch2off": 180},
          },
          "meteo_gust": {
            "entity": "sensor.ometeo_windgust",
            "threshold": {"hyst_min": 30, "hyst_max": 35, "t_wait2on": 3600, "t_wait2off": 300, "t_glitch2on": 600, "t_glitch2off": 180},
          },
        },
      },
    )

  def initialize(self) -> None:
    """Build the devices, the wind thresholds and the triggers.

    Registers a command and an update handler per device, the Home Assistant start and retry handlers, and the controller command and timer.
    """
    settings = self.ctx.config.settings
    devices: dict[str, DeviceRF] = {}
    for spec in settings["devices"]:
      devices[spec["name"]] = DeviceRF(
        name=spec["name"],
        entity=spec["entity"],
        command_entity=spec["command"],
        command_on=spec["rf_on"],
        command_off=spec["rf_off"],
        send_command=self._send_rf,
        out=spec["init_out"],
        mode=AUTO if spec["init_mode"] else MANUAL,
      )
      self.add_handle(f"{spec['name']}_command", TrigState(spec["command"]), partial(AppDevices.on_device_command, name=spec["name"]))
      self.add_handle(f"{spec['name']}_update", TrigEvery(spec["offset"], spec["interval"]), partial(AppDevices.on_device_update, name=spec["name"]))
    self.ctx.link.expect(RF_LINK)
    self.ctx.state["devices"] = devices
    controller = settings["controller"]
    self.ctx.state["controller"] = {"state": "auto", "pump_auto": None, "air_auto": None, **{key: controller[key] for key in SCHEDULE_KEYS}}
    self.ctx.state["thresholds"] = {key: steps_signal.analog_threshold(**controller[key]["threshold"], out_invert=True, out_init=False) for key in WIND_KEYS}
    self.add_handle("hass_started", TrigEvent("plugin_started"), AppDevices.on_hass_started)
    self.add_handle("hass_retry", TrigEvery(settings["hass_retry"]["offset"], settings["hass_retry"]["interval"]), AppDevices.on_hass_retry)
    self.add_handle("controller_command", TrigState(self.ctx.config.commands["controller"]), AppDevices.on_controller_command)
    self.add_handle("controller_update", TrigEvery(controller["offset"], controller["interval"]), AppDevices.on_controller_update)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def on_hass_started(self, _: dict[str, Any]) -> None:
    """Publish all devices and the controller once Home Assistant is up.

    A failure is logged and `on_hass_retry` tries again.

    Args:
      _: Event payload, unused.
    """
    try:
      await self._restore()
      for device in self.ctx.state["devices"].values():
        await self._publish(device)
      await self.on_controller_update({})
      self.ctx.state["hass_published"] = True
    except HASS_ERRORS as error:
      self.ctx.state["hass_published"] = False
      self.logger.warning("Device publication waiting for Home Assistant; reason=%s", error)

  async def on_hass_retry(self, _: dict[str, Any]) -> None:
    """Publish the devices again until the first publication succeeded.

    Args:
      _: Timer payload, unused.
    """
    if not self.ctx.state.get("hass_published", False):
      await self.on_hass_started({})

  async def on_device_update(self, _: dict[str, Any], *, name: str) -> None:
    """Publish the state of one device; a failure is logged.

    Args:
      _: Timer payload, unused.
      name: Device name.
    """
    try:
      await self._publish(self.ctx.state["devices"][name])
    except HASS_ERRORS as error:
      self.logger.warning("Device publication failed; device=%s reason=%s", name, error)

  async def on_device_command(self, data: dict[str, Any], *, name: str) -> None:
    """Pass a command from the command entity of a device to the device.

    Args:
      data: State change of the command entity; the command is in `new`.
      name: Device name.
    """
    command = data.get("new")
    if str(command).strip() in ("0", "0.0"):
      return
    device = self.ctx.state["devices"][name]
    self.logger.debug("command: device=%s data=%s", name, command)
    try:
      await process_command(device, data, self._publish)
    except HASS_ERRORS as error:
      self.logger.warning("Device command failed; device=%s reason=%s", name, error)

  async def on_controller_command(self, data: dict[str, Any]) -> None:
    """Apply a controller command, then update the controller.

    The command is `state:off|manual|auto` or one of `pump_start`, `pump_end`, `air_start`, `air_end` with an HHMM value, for example `pump_start:730`.

    Args:
      data: State change of the controller command entity.

    Raises:
      ValueError: The command is not ``name:value``, the name or state is unknown, or a time is no valid HHMM.
    """
    command = split_command(data.get("new"))
    self.logger.debug("controller command: %r", command)
    if command is None:
      return
    key, raw = command
    runtime = self.ctx.state["controller"]
    if key == "state":
      if raw not in CONTROLLER_STATES:
        raise ValueError(f"controller state is not one of {CONTROLLER_STATES}: {raw!r}")
      runtime["state"] = raw
    elif key in SCHEDULE_KEYS:
      hhmm_to_time(int(raw))
      runtime[key] = int(raw)
    else:
      raise ValueError(f"unknown controller command: {key!r}")
    await self.on_controller_update({})

  async def on_controller_update(self, _: dict[str, Any]) -> None:
    """Evaluate the wind thresholds and day schedules, switch the devices and publish the controller state.

    The pump and UV lamp follow the pump request, the air device follows the air request; a device is only changed when its request changed.

    Args:
      _: Timer payload, unused.
    """
    config = self.ctx.config.settings["controller"]
    runtime = self.ctx.state["controller"]
    state = steps_base.PipelineState.init_pipeline(self, trigger="controller")
    # WIND THRESHOLDS
    calm: dict[str, bool] = {}
    for key in WIND_KEYS:
      with steps_base.section(state, log=True):
        steps_entities.get_state(state, entity_id=config[key]["entity"])
        steps_conversion.to_float(state, digits=2, stop_type=steps_base.StopType.SOFT)
      if state.stop != steps_base.StopType.OK:
        state.data = 0.0
      with steps_base.section(state, log=True):
        self.ctx.state["thresholds"][key](state)
      calm[key] = bool(state.data)
    wind_ok = all(calm.values())
    local_time = self.ctx.engine.store.local_time
    pump_regime = local_time.now_is_between(hhmm_to_time(runtime["pump_start"]), hhmm_to_time(runtime["pump_end"]))
    air_regime = local_time.now_is_between(hhmm_to_time(runtime["air_start"]), hhmm_to_time(runtime["air_end"]))
    pump_auto = self._auto_demand(runtime["state"], wind_ok, pump_regime)
    air_auto = self._auto_demand(runtime["state"], wind_ok, air_regime)
    self.logger.debug(
      "controller: state=%s calm=%s wind_ok=%s pump_regime=%s (%s-%s) air_regime=%s (%s-%s) now=%s pump_auto=%s air_auto=%s",
      runtime["state"], calm, wind_ok, pump_regime, runtime["pump_start"], runtime["pump_end"], air_regime, runtime["air_start"], runtime["air_end"],
      local_time.now().strftime("%H:%M"), pump_auto, air_auto,
    )
    # SWITCH DEVICES
    devices = self.ctx.state["devices"]
    if pump_auto != runtime["pump_auto"]:
      self.logger.debug("switch pump and uv: %s", pump_auto)
      runtime["pump_auto"] = pump_auto
      await set_auto(devices[config["pump"]], pump_auto, self._publish)
      await set_auto(devices[config["uv"]], pump_auto, self._publish)
    if air_auto != runtime["air_auto"]:
      self.logger.debug("switch air: %s", air_auto)
      runtime["air_auto"] = air_auto
      await set_auto(devices[config["air"]], air_auto, self._publish)
    # PUBLISH CONTROLLER STATE
    attrs = {
      "day_regime": int(pump_regime),
      "air_regime": int(air_regime),
      "wind_ok": int(wind_ok),
      "pws_windspeed": int(calm["pws_speed"]),
      "pws_windgust": int(calm["pws_gust"]),
      "meteo_windspeed": int(calm["meteo_speed"]),
      "meteo_windgust": int(calm["meteo_gust"]),
      "pump_uv_auto": int(pump_auto),
      "air_auto": int(air_auto),
      **{key: runtime[key] for key in SCHEDULE_KEYS},
    }
    await asyncio.to_thread(self.entities.set_state, config["entity"], STATE_VALUES[runtime["state"]], attributes=attrs)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @staticmethod
  def _auto_demand(controller_state: str, wind_ok: bool, in_regime: bool) -> bool:
    """Return the automatic demand of a device for the controller state."""
    if controller_state == "off":
      return False
    return True if controller_state == "manual" else wind_ok and in_regime

  async def _restore(self) -> None:
    """Take the device modes, the controller state and the schedule times that Home Assistant holds as the starting values, once per start.

    A value that is missing or invalid keeps the value of the settings. The device output is not restored, because the RF link gives no feedback.

    Raises:
      HassError: Home Assistant could not be read; ``on_hass_retry`` tries again.
    """
    if self.ctx.state.get("restored"):
      return
    for device in self.ctx.state["devices"].values():
      record = await asyncio.to_thread(self.entities.get_state, device.entity)
      mode = ((record or {}).get("attributes") or {}).get("mode")
      if isinstance(mode, bool):
        device.mode = AUTO if mode else MANUAL
      elif mode is not None:
        self.logger.warning("restore ignored an invalid mode; device=%s value=%r", device.name, mode)
    record = await asyncio.to_thread(self.entities.get_state, self.ctx.config.settings["controller"]["entity"])
    runtime = self.ctx.state["controller"]
    if record:
      by_value = {str(value): name for name, value in STATE_VALUES.items()}
      state = record.get("state")
      if (name := by_value.get(str(state))) is not None:
        runtime["state"] = name
      elif state is not None and str(state).lower() not in ("unknown", "unavailable"):
        self.logger.warning("restore ignored an invalid controller state; value=%r", state)
      for key in SCHEDULE_KEYS:
        value = (record.get("attributes") or {}).get(key)
        if value is None:
          continue
        try:
          if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("not an integer")
          hhmm_to_time(value)
        except ValueError:
          self.logger.warning("restore ignored an invalid time; key=%s value=%r", key, value)
          continue
        runtime[key] = value
    self.ctx.state["restored"] = True
    self.logger.info("restored: modes=%s controller=%s", {name: device.mode.value for name, device in self.ctx.state["devices"].items()}, runtime)

  async def _publish(self, device: Device) -> None:
    """Write the state of a device to Home Assistant.

    Args:
      device: Device to publish.
    """
    state = device_state(device)
    self.logger.debug("publish: entity=%s state=%s attr=%s", device.entity, state["state"], state["attr"])
    await asyncio.to_thread(self.entities.set_state, device.entity, state["state"], attributes=state["attr"])

  async def _send_rf(self, payload: dict[str, Any]) -> None:
    """Send an RF command through the RFLink service of Home Assistant, ending after the configured timeout.

    Args:
      payload: RFLink `device_id` and `command`.

    Raises:
      TimeoutError: The service call took longer than the configured timeout.
      HassError: Home Assistant rejected the call.
      OSError: The connection failed.
    """
    timeout = float(self.ctx.config.settings["rf_timeout"])
    self.logger.debug("rf send: device_id=%s command=%s", payload["device_id"], payload["command"])
    try:
      await asyncio.wait_for(self.hass.services.rflink.send_command(device_id=payload["device_id"], command=payload["command"]), timeout)
    except (TimeoutError, HassError, OSError) as error:
      self.ctx.link.fail(RF_LINK, f"{type(error).__name__}: {error}" if str(error) else type(error).__name__)
      raise
    self.ctx.link.ok(RF_LINK)
