"""Pond devices and wind-based controller.

Builds RF-backed pond devices from `AppConfig.settings`, routes their commands to the shared device module, publishes the device
state once Home Assistant is connected, and evaluates PWS and Open-Meteo wind thresholds for the automatic pump, UV-lamp and air requests.
Controller commands change the operating state and the schedule times.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import asyncio
from datetime import datetime
from functools import partial
from typing import Any

from core import App, AppConfig, TrigEvent, TrigEvery, TrigState
from integrations.device import AUTO, MANUAL, DeviceModbus, DeviceRF, device_state, process_command, set_auto
from integrations.hass.hass import HassError
from modules.steps import steps_signal
from modules.steps.steps_base import PipelineState

# =============================================================================
# GLOBALS
# =============================================================================
RF_TIMEOUT = 10.0
CONTROLLER_STATES = ("off", "manual", "auto")
SCHEDULE_KEYS = ("pump_start", "pump_end", "air_start", "air_end")
WIND_KEYS = ("pws_speed", "pws_gust", "meteo_speed", "meteo_gust")
STATE_VALUES = {"off": 0, "manual": 1, "auto": 2}
HASS_ERRORS = (HassError, OSError, TimeoutError)


def _device(name: str, entity: str, command: str, tristate: str) -> dict[str, Any]:
  """Build the settings of one RF pond device.

  Args:
    name: Device name.
    entity: Entity that shows the output.
    command: Entity that receives the commands.
    tristate: RFLink tristate identifier of the device without the channel suffix.

  Returns:
    dict[str, Any]: Device settings.
  """
  return {
    "name": name,
    "entity": entity,
    "command": command,
    "init_out": False,
    "init_mode": True,
    "interval": 3600,
    "offset": 3,
    "rf_on": {"device_id": f"{tristate}_1", "command": "ON"},
    "rf_off": {"device_id": f"{tristate}_2", "command": "ON"},
  }


def _wind(entity: str, low: float, high: float) -> dict[str, Any]:
  """Build the settings of one wind threshold.

  Args:
    entity: Wind sensor entity.
    low: Value at or below which the wind is calm.
    high: Value at or above which the wind is strong.

  Returns:
    dict[str, Any]: Threshold settings with wait and glitch times in seconds.
  """
  return {"entity": entity, "min": low, "max": high, "wait2on": 3600, "wait2off": 300, "glitch2on": 600, "glitch2off": 180}


# =============================================================================
# APP CLASS
# =============================================================================
class AppDevices(App):
  """Run three RF pond devices and their wind controller."""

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
          _device("dev_vijverpomp", "binary_sensor.dev_vijver_pomp", "input_number.dev_vijver_pomp_cmd", "tristate_02a2aa"),
          _device("dev_vijverlamp", "binary_sensor.dev_vijver_uvlamp", "input_number.dev_vijver_uvlamp_cmd", "tristate_02a8aa"),
          _device("dev_vijverlucht", "binary_sensor.dev_vijver_lucht", "input_number.dev_vijver_lucht_cmd", "tristate_0a2a2a"),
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
          "pws_speed": _wind("sensor.pws_out_windspeed_mean", 12, 15),
          "pws_gust": _wind("sensor.pws_out_windgust_mean", 14, 17),
          "meteo_speed": _wind("sensor.ometeo_windspeed", 18, 20),
          "meteo_gust": _wind("sensor.ometeo_windgust", 30, 35),
        },
      },
    )

  def app_names(self) -> list[str]:
    """Return the names of the devices and the controller, shown in the health sensor.

    Returns:
      list[str]: Device names followed by the controller name.
    """
    return [spec["name"] for spec in self.ctx.config.settings["devices"]] + ["dev_controller"]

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
        send_command=partial(_send_rf, self),
        out=spec["init_out"],
        mode=AUTO if spec["init_mode"] else MANUAL,
      )
      self.add_handle(f"{spec['name']}_command", TrigState(spec["command"]), partial(on_device_command, name=spec["name"]))
      self.add_handle(f"{spec['name']}_update", TrigEvery(spec["offset"], spec["interval"]), partial(on_device_update, name=spec["name"]))
    self.ctx.state["devices"] = devices
    controller = settings["controller"]
    self.ctx.state["controller"] = {"state": "auto", "pump_auto": None, "air_auto": None, **{key: controller[key] for key in SCHEDULE_KEYS}}
    self.ctx.state["thresholds"] = {key: _threshold(controller[key]) for key in WIND_KEYS}
    self.add_handle("hass_started", TrigEvent("plugin_started"), on_hass_started)
    self.add_handle("hass_retry", TrigEvery(settings["hass_retry"]["offset"], settings["hass_retry"]["interval"]), on_hass_retry)
    self.add_handle("controller_command", TrigState(self.ctx.config.commands["controller"]), on_controller_command)
    self.add_handle("controller_update", TrigEvery(controller["offset"], controller["interval"]), on_controller_update)


# =============================================================================
# CALLBACKS
# =============================================================================
async def on_hass_started(app: AppDevices, _: dict[str, Any]) -> None:
  """Publish all devices and the controller once Home Assistant is up.

  A failure is logged and `on_hass_retry` tries again.

  Args:
    app (AppDevices): Application receiving the event callback.
    _ (dict[str, Any]): Event payload, unused.
  """
  try:
    for device in app.ctx.state["devices"].values():
      await _publish(app, device)
    await on_controller_update(app, {})
    app.ctx.state["hass_published"] = True
  except HASS_ERRORS as error:
    app.ctx.state["hass_published"] = False
    app.logger.warning("Device publication waiting for Home Assistant; reason=%s", error)


async def on_hass_retry(app: AppDevices, _: dict[str, Any]) -> None:
  """Publish the devices again until the first publication succeeded.

  Args:
    app (AppDevices): Application receiving the timer callback.
    _ (dict[str, Any]): Timer payload, unused.
  """
  if not app.ctx.state.get("hass_published", False):
    await on_hass_started(app, {})


async def on_device_update(app: AppDevices, _: dict[str, Any], *, name: str) -> None:
  """Publish the state of one device; a failure is logged.

  Args:
    app (AppDevices): Application receiving the timer callback.
    _ (dict[str, Any]): Timer payload, unused.
    name: Device name.
  """
  try:
    await _publish(app, app.ctx.state["devices"][name])
  except HASS_ERRORS as error:
    app.logger.warning("Device publication failed; device=%s reason=%s", name, error)


async def on_device_command(app: AppDevices, data: dict[str, Any], *, name: str) -> None:
  """Pass a command from the command entity of a device to the device.

  Args:
    app (AppDevices): Application receiving the state-change callback.
    data (dict[str, Any]): State change of the command entity; the command is in `new`.
    name: Device name.
  """
  device = app.ctx.state["devices"][name]
  try:
    await process_command(device, data, partial(_publish, app))
  except HASS_ERRORS as error:
    app.logger.warning("Device command failed; device=%s reason=%s", name, error)


async def on_controller_command(app: AppDevices, data: dict[str, Any]) -> None:
  """Apply a controller command, then update the controller.

  The command is `state:off|manual|auto` or one of `pump_start`, `pump_end`, `air_start`, `air_end` with an HHMM value, for example `pump_start:730`.

  Args:
    app (AppDevices): Application receiving the state-change callback.
    data (dict[str, Any]): State change of the controller command entity.
  """
  command = data.get("new")
  if not isinstance(command, str) or ":" not in command:
    return
  key, raw = command.split(":", 1)
  runtime = app.ctx.state["controller"]
  if key == "state":
    if raw not in CONTROLLER_STATES:
      app.logger.warning("Controller state ignored; value=%s", raw)
      return
    runtime["state"] = raw
  elif key in SCHEDULE_KEYS:
    try:
      hhmm = int(raw)
      _minutes(hhmm)
    except ValueError:
      app.logger.warning("Controller time ignored; key=%s value=%s", key, raw)
      return
    runtime[key] = hhmm
  await on_controller_update(app, {})


async def on_controller_update(app: AppDevices, _: dict[str, Any]) -> None:
  """Evaluate the wind thresholds and day schedules, switch the devices and publish the controller state.

  The pump and UV lamp follow the pump request, the air device follows the air request; a device is only changed when its request changed.

  Args:
    app (AppDevices): Application receiving the timer callback.
    _ (dict[str, Any]): Timer payload, unused.
  """
  config = app.ctx.config.settings["controller"]
  runtime = app.ctx.state["controller"]
  calm = {key: _wind_calm(app.ctx.state["thresholds"][key], _sensor_value(app, config[key]["entity"])) for key in WIND_KEYS}
  wind_ok = all(calm.values())
  now = app.ctx.engine.store.local_time.now()
  current = now.hour * 60 + now.minute
  pump_regime = _between(current, _minutes(runtime["pump_start"]), _minutes(runtime["pump_end"]))
  air_regime = _between(current, _minutes(runtime["air_start"]), _minutes(runtime["air_end"]))
  pump_auto = _request(runtime["state"], wind_ok, pump_regime)
  air_auto = _request(runtime["state"], wind_ok, air_regime)
  devices = app.ctx.state["devices"]

  async def publisher(device: DeviceRF | DeviceModbus) -> None:
    """Publish a device after the controller changed it."""
    await _publish(app, device)

  if pump_auto != runtime["pump_auto"]:
    runtime["pump_auto"] = pump_auto
    await set_auto(devices[config["pump"]], pump_auto, publisher)
    await set_auto(devices[config["uv"]], pump_auto, publisher)
  if air_auto != runtime["air_auto"]:
    runtime["air_auto"] = air_auto
    await set_auto(devices[config["air"]], air_auto, publisher)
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
  await _set_state(app, config["entity"], STATE_VALUES[runtime["state"]], attrs)


# =============================================================================
# HELPERS
# =============================================================================
def _threshold(spec: dict[str, Any]) -> steps_signal.AnalogThreshold:
  """Build a wind threshold whose output is true while the wind is calm.

  Args:
    spec: Threshold settings with min, max, wait and glitch times.

  Returns:
    steps_signal.AnalogThreshold: Threshold that starts false, so a restart waits for calm wind.
  """
  return steps_signal.analog_threshold(
    hyst_min=spec["min"],
    hyst_max=spec["max"],
    t_wait2on=spec["wait2on"],
    t_wait2off=spec["wait2off"],
    t_glitch2on=spec["glitch2on"],
    t_glitch2off=spec["glitch2off"],
    out_invert=True,
    out_init=False,
  )


def _wind_calm(threshold: steps_signal.AnalogThreshold, value: float) -> bool:
  """Run one wind threshold on a sensor value.

  Args:
    threshold: Threshold built in `initialize`.
    value: Current wind value.

  Returns:
    bool: True while the wind is calm.
  """
  state = PipelineState(value, trigger="wind")
  threshold(state)
  return bool(state.data)


def _request(state: str, wind_ok: bool, regime: bool) -> bool:
  """Return the automatic request for the controller state.

  Args:
    state: Controller state: off, manual or auto.
    wind_ok: Whether all wind thresholds report calm wind.
    regime: Whether the current time is inside the day schedule.

  Returns:
    bool: False when off, True when manual, otherwise calm wind inside the schedule.
  """
  if state == "off":
    return False
  return True if state == "manual" else wind_ok and regime


def _minutes(hhmm: int) -> int:
  """Convert an HHMM number to minutes since midnight.

  Args:
    hhmm: Time as HHMM, for example 730.

  Returns:
    int: Minutes since midnight.

  Raises:
    ValueError: When the hour or minute is out of range.
  """
  hours, minutes = divmod(hhmm, 100)
  if not (0 <= hours <= 23 and 0 <= minutes <= 59):
    raise ValueError(f"Invalid HHMM time: {hhmm}")
  return hours * 60 + minutes


def _between(now: int, start: int, end: int) -> bool:
  """Return whether `now` is from `start` up to `end`; a range may cross midnight.

  Args:
    now: Current time in minutes since midnight.
    start: Start of the range, included.
    end: End of the range, excluded.

  Returns:
    bool: True when inside the range.
  """
  return start <= now < end if start <= end else now >= start or now < end


def _sensor_value(app: AppDevices, entity: str) -> float:
  """Return the state of an entity as a number, or 0.0 when it is missing or not a number.

  Args:
    app: Application whose Home Assistant client is used.
    entity: Entity identifier.

  Returns:
    float: Numeric state.
  """
  state = _hass(app).get_state(entity)
  if state is None:
    return 0.0
  try:
    return float(state["state"])
  except (KeyError, TypeError, ValueError):
    return 0.0


async def _publish(app: AppDevices, device: DeviceRF | DeviceModbus) -> None:
  """Write the state of a device to Home Assistant.

  Args:
    app: Application whose Home Assistant client is used.
    device: Device to publish.
  """
  state = device_state(device)
  await _set_state(app, device.entity, state["state"], state["attr"])


async def _set_state(app: AppDevices, entity: str, state: Any, attributes: dict[str, Any]) -> None:
  """Write one entity state in a worker thread, because the Home Assistant REST call blocks.

  Args:
    app: Application whose Home Assistant client is used.
    entity: Entity ID to write.
    state: State value.
    attributes: Attributes to merge into the entity.
  """
  await asyncio.to_thread(_hass(app).set_state, entity, state, attributes=attributes)


async def _send_rf(app: AppDevices, payload: dict[str, Any]) -> None:
  """Send an RF command through the RFLink service of Home Assistant, ending after the configured timeout.

  Args:
    app: Application whose Home Assistant client is used.
    payload: RFLink `device_id` and `command`.
  """
  timeout = float(app.ctx.config.settings["rf_timeout"])
  await asyncio.wait_for(_hass(app).services.rflink.send_command(device_id=payload["device_id"], command=payload["command"]), timeout)


def _hass(app: AppDevices) -> Any:
  """Return the configured Home Assistant client.

  Args:
    app: Application whose state contains the client.

  Returns:
    Any: Configured Home Assistant client.

  Raises:
    RuntimeError: If Home Assistant is not configured.
  """
  hass = app.ctx.state.get("hass")
  if hass is None:
    raise RuntimeError("Home Assistant integration is not configured")
  return hass
