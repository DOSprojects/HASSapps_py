"""DSMR smart-meter MQTT application.

Subscribes to the P1, water, and uptime topics, validates and parses telegram fields, applies tolerance gates, and publishes the readings
to Home Assistant entities ``sensor.dsmr_*``.

The ESP meter reader publishes the P1 telegram as text. Timestamps in the telegram are local time; the letter after them tells summer (S)
or winter (W) time, which settles the hour that occurs twice when the clock goes back.

Sample telegram (the month peak list ``0-0:98.1.0`` is one line in the real message)::

  /FLU5\\123456789_A

  0-0:96.1.4(50217)
  0-0:1.0.0(251002214330S)
  1-0:1.8.1(002304.161*kWh)
  1-0:1.8.2(005028.787*kWh)
  1-0:2.8.1(002893.287*kWh)
  1-0:2.8.2(000887.760*kWh)
  0-0:96.14.0(0001)
  1-0:1.4.0(00.007*kW)
  1-0:1.6.0(251001180000S)(00.806*kW)
  0-0:98.1.0(13)(1-0:1.6.0)(1-0:1.6.0)(241001000000S)(240921191500S)(04.874*kW)... 13 items
  1-0:1.7.0(00.004*kW)
  1-0:2.7.0(00.000*kW)
  1-0:32.7.0(224.3*V)
  1-0:31.7.0(001.97*A)
  0-0:96.3.10(1)
  0-1:24.2.3(251002214002S)(05347.848*m3)
  !C2E7
  !C2E7
  !2
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from core import App, AppConfig, TrigEvent
from integrations.hass.steps import set_sensor, set_sensor_attr, set_timestamp
from modules.steps import steps_base, steps_buffer, steps_conversion, steps_regex, steps_tolerance
from modules.steps.steps_base import PipelineState, PipelineStop, StopType

# =============================================================================
# GLOBALS
# =============================================================================
MONTH_PEAKS_PATTERN = re.compile(r"0-0:98\.1\.0\(13\)\(1-0:1\.6\.0\)\(1-0:1\.6\.0\)((?:\(\d{12}[SW]\)\(\d{12}[SW]\)\(\d{2}\.\d{3}\*kW\))*)")
MONTH_PEAK_ITEM = re.compile(r"\((\d{12}[SW])\)\((\d{12}[SW])\)\((\d{2}\.\d{3})\*kW\)")
MIN_TELEGRAM_LENGTH = 1100


def _now(zone: ZoneInfo) -> datetime:
  """Return the current time of a time zone; tests replace ``CLOCK``.

  Args:
    zone (ZoneInfo): Time zone of the meter.

  Returns:
    datetime: Current aware time.
  """
  return datetime.now(zone)


CLOCK: Callable[[ZoneInfo], datetime] = _now


def _crc_table() -> list[int]:
  """Build the CRC-16 lookup table for polynomial 0xA001.

  Returns:
    list[int]: 256 table entries.
  """
  table = []
  for index in range(256):
    crc = index
    for _ in range(8):
      crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    table.append(crc)
  return table


CRC16 = _crc_table()


# =============================================================================
# APP CLASS
# =============================================================================
class AppDsmr(App):
  """Parse DSMR P1 telegrams, water meter and uptime messages into Home Assistant sensors."""

  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and application settings.

    Topics give the filter and the minimum seconds between two accepted messages. Tolerances are the largest change between two readings
    of a signal that is not a spike. CRC checks are off, as in the AppDaemon configuration.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(
      log_file="/applog/dsmr.log",
      log_level="INFO",
      settings={
        "check_crc": False,
        "calc_crc": False,
        "topics": {
          "p1": {"topic": "emon01/dev/p1_raw", "interval": 15},
          "water": {"topic": "emon01/dev/water_cons", "interval": 60},
          "uptime": {"topic": "emon01/info/up_time", "interval": 60},
        },
        "tolerance": {
          "cons_t1": 5,
          "cons_t2": 5,
          "prod_t1": 5,
          "prod_t2": 5,
          "quart_run": 5,
          "power_cons": 5,
          "power_prod": 5,
          "current": 10,
          "voltage": 250,
          "sw_tariff": 1,
          "sw_pos": 1,
        },
      },
    )

  def initialize(self) -> None:
    """Create the tolerance gates, subscribe the three topics, and register a handler per topic."""
    settings = self.ctx.config.settings
    mqtt = self.ctx.state.get("mqtt")
    if mqtt is None:
      raise RuntimeError("MQTT integration is not configured")
    self.ctx.state["gates"] = {key: steps_tolerance.in_tolerance(tolerance) for key, tolerance in settings["tolerance"].items()}
    check_crc, calc_crc = bool(settings["check_crc"]), bool(settings["calc_crc"])
    topics = settings["topics"]
    mqtt.add_topic(
      "dsmr_p1",
      topic=topics["p1"]["topic"],
      interval=topics["p1"]["interval"],
      accept=lambda topic, payload: dsmr_accept_p1(topic, payload, check_crc=check_crc, calc_crc=calc_crc),
    )
    mqtt.add_topic("dsmr_water", **topics["water"])
    mqtt.add_topic("dsmr_uptime", **topics["uptime"])
    self.add_handle("p1", TrigEvent("mqtt_dsmr_p1"), on_p1)
    self.add_handle("water", TrigEvent("mqtt_dsmr_water"), on_water)
    self.add_handle("uptime", TrigEvent("mqtt_dsmr_uptime"), on_uptime)

  def terminate(self) -> None:
    """Unsubscribe the three topics."""
    mqtt = self.ctx.state.get("mqtt")
    if mqtt is not None:
      for name in ("dsmr_p1", "dsmr_water", "dsmr_uptime"):
        mqtt.delete_topic(name)


# =============================================================================
# TELEGRAM CHECK
# =============================================================================
def dsmr_crc16(text: str) -> str:
  """Calculate the CRC-16 of a text.

  Args:
    text (str): Text to checksum, encoded as UTF-8.

  Returns:
    str: Upper case hexadecimal CRC without padding.
  """
  crc = 0
  for byte in text.encode("utf-8"):
    crc = (CRC16[(crc ^ byte) & 0xFF] ^ (crc >> 8)) & 0xFFFF
  return f"{crc:X}"


def dsmr_accept_p1(topic: str, payload: str | bytes, *, check_crc: bool = False, calc_crc: bool = False) -> bool:
  """Accept a message only when it is a complete telegram.

  A telegram is longer than 1100 characters and has four parts split at ``!``: text, CRC, CRC of the ESP, and rest.

  Args:
    topic (str): MQTT topic of the message.
    payload (str | bytes): Text of the message, or raw UTF-8 message bytes.
    check_crc (bool): Require the CRC of the telegram to equal the CRC sent by the meter reader.
    calc_crc (bool): Calculate the CRC of the telegram text.

  Returns:
    bool: True when the message is a complete telegram.
  """
  text = payload.decode("utf-8", errors="replace") if isinstance(payload, bytes) else payload
  if len(text) <= MIN_TELEGRAM_LENGTH:
    return False
  parts = text.split("!")
  if len(parts) != 4:
    return False
  crc_in = parts[1].strip()
  crc_calc = dsmr_crc16((parts[0].strip() + "\n!").replace("\n", "\r\n")) if calc_crc else ""
  return not (check_crc and (crc_in != parts[2].strip() or crc_in != crc_calc))


# =============================================================================
# HELPERS
# =============================================================================
def dsmr_tstamp_parser(zone: ZoneInfo) -> Callable[[str], float]:
  """Create a parser for timestamps like ``251002214330S``.

  The S or W letter settles the hour that occurs twice when the clock goes back.

  Args:
    zone (ZoneInfo): Time zone of the meter.

  Returns:
    Callable[[str], float]: Parser returning a Unix timestamp.
  """

  def parse(text: str) -> float:
    local = datetime.strptime(text[:12], "%y%m%d%H%M%S").replace(tzinfo=zone, fold=0 if text.endswith("S") else 1)
    return local.timestamp()

  return parse


def _fail(message: str) -> PipelineStop:
  """Create a pipeline stop of type ERROR.

  Args:
    message (str): Reason for the stop.

  Returns:
    PipelineStop: Exception to raise.
  """
  return PipelineStop(message, StopType.ERROR)


def _step_month_peaks(state: PipelineState, to_tstamp: Callable[[str], float], zone: ZoneInfo) -> None:
  """Parse the 13 month peaks from the telegram buffer into ``state.data``.

  Args:
    state (PipelineState): State whose buffer holds the telegram; data becomes ``[{"m": month, "t": time, "v": peak}, ...]``.
    to_tstamp (Callable[[str], float]): Timestamp parser, see ``dsmr_tstamp_parser``.
    zone (ZoneInfo): Time zone of the meter.

  Raises:
    PipelineStop: The peaks are missing, not 13, or outside the accepted time range.
  """
  payload = state.buffer if isinstance(state.buffer, str) else state.data if isinstance(state.data, str) else None
  if payload is None:
    raise _fail("Payload is not a string for month peak parsing")
  found = MONTH_PEAKS_PATTERN.search(payload)
  if found is None:
    raise _fail("Month peak section not found in payload")
  items = MONTH_PEAK_ITEM.findall(found.group(1))
  if not items:
    raise _fail("Month peak items not found in payload")
  if len(items) != 13:
    raise _fail(f"Month peak item count invalid: {len(items)}")
  # accepted peak times: from 13 months before to one month after the start of this month
  now_local = CLOCK(zone)
  month_start = (now_local - timedelta(days=now_local.day - 1)).timestamp()
  start, end = month_start - 31 * 13 * 86400, month_start + 31 * 86400
  peaks: list[dict[str, Any]] = []
  for month_text, time_text, value_text in items:
    month = int(month_text[:4])
    month -= 89 if month % 100 == 1 else 1
    timestamp = int(to_tstamp(time_text))
    if not start <= timestamp < end:
      raise _fail(f"monthpeak {month} timestamp {timestamp} out of range")
    peaks.append({"m": month, "t": timestamp, "v": round(float(value_text), 3)})
  state.data = peaks


def _step_sensor_peak(state: PipelineState, id: str, zone: ZoneInfo) -> None:
  """Publish the current month peak with the peaks and their means as attributes.

  Args:
    state (PipelineState): State whose data holds ``t`` and ``v`` and whose ``qpeak`` variable holds the 13 peaks.
    id (str): Entity ID.
    zone (ZoneInfo): Time zone of the meter.

  Raises:
    PipelineStop: The data lacks a timestamp or value.
  """
  value = state.data
  if not isinstance(value, dict) or "t" not in value or "v" not in value:
    raise _fail("Missing timestamp/value payload for peak sensor update")
  month = int(datetime.fromtimestamp(value["t"], zone).strftime("%y%m"))
  peaks: list[dict[str, Any]] = state.state.setdefault("qpeak", [])
  mean_peak = sum(peak["v"] for peak in peaks) / 13 if len(peaks) == 13 else None
  if mean_peak is not None:
    state.state["meanpeak"] = mean_peak
  peaks.append({"m": month, "t": value["t"], "v": value["v"]})
  run_mean_peak = sum(peak["v"] for peak in peaks[1:]) / 13 if len(peaks) == 14 else None
  if run_mean_peak is not None:
    state.state["runmeanpeak"] = run_mean_peak
  state.data = {"state": value["v"], "attr": {"time": value["t"], "peaks": peaks, "mpeak": mean_peak, "rpeak": run_mean_peak}}
  set_sensor_attr(state, entity_id=id)


# =============================================================================
# CALLBACKS
# =============================================================================
def _add(first: float, second: float) -> float:
  """Return the sum of two meter readings rounded to three decimals.

  Args:
    first (float): First reading.
    second (float): Second reading.

  Returns:
    float: Rounded sum.
  """
  return round(first + second, 3)


def on_p1(app: AppDsmr, data: dict[str, Any]) -> None:
  """Parse one P1 telegram and publish its readings.

  Handles the timestamp, consumption and production per tariff with their totals, power, current, voltage, tariff and switch position, the
  quarter-hour run, the month peaks with their means, and the gas meter. Missing readings and spikes are skipped.

  Args:
    app (AppDsmr): Application receiving the event callback.
    data (dict[str, Any]): Event with the telegram in ``data["payload"]``.
  """
  gates = app.ctx.state["gates"]
  zone = app.ctx.store.local_time.zone
  to_tstamp = dsmr_tstamp_parser(zone)
  state = PipelineState.from_data(data["payload"], trigger="dsmr_p1", context=app.ctx.state)
  state.logger = app.ctx.logger
  steps_buffer.init_buffer(state)

  with steps_base.section(state, log=True):
    steps_regex.tstamp_re(state, pattern=r"0-0:1\.0\.0\((\d{12}[SW])\)", parse=to_tstamp)
    state.data = datetime.fromtimestamp(state.data, zone).isoformat()
    set_timestamp(state, prefix="sensor.dsmr")
  # consumption T1, T2, total
  with steps_base.section(state, log=True, stop=StopType.SILENT):
    steps_regex.float_re(state, pattern=r"1-0:1\.8\.1\((\d{6}\.\d{3})\*kWh\)", digits=3)
    gates["cons_t1"](state)
    state.state["cons_t1"] = state.data
    set_sensor(state, entity_id="sensor.dsmr_elek_cons_t1")
  with steps_base.section(state, log=True, stop=StopType.SILENT):
    steps_regex.float_re(state, pattern=r"1-0:1\.8\.2\((\d{6}\.\d{3})\*kWh\)", digits=3)
    gates["cons_t2"](state)
    state.state["cons_t2"] = state.data
    set_sensor(state, entity_id="sensor.dsmr_elek_cons_t2")
  with steps_base.section(state, log=True):
    steps_base.apply_function(state, _add, state.state.get("cons_t1"), state.state.get("cons_t2"))
    set_sensor(state, entity_id="sensor.dsmr_elek_cons")
  # production T1, T2, total
  with steps_base.section(state, log=True, stop=StopType.SILENT):
    steps_regex.float_re(state, pattern=r"1-0:2\.8\.1\((\d{6}\.\d{3})\*kWh\)", digits=3)
    gates["prod_t1"](state)
    state.state["prod_t1"] = state.data
    set_sensor(state, entity_id="sensor.dsmr_elek_prod_t1")
  with steps_base.section(state, log=True, stop=StopType.SILENT):
    steps_regex.float_re(state, pattern=r"1-0:2\.8\.2\((\d{6}\.\d{3})\*kWh\)", digits=3)
    gates["prod_t2"](state)
    state.state["prod_t2"] = state.data
    set_sensor(state, entity_id="sensor.dsmr_elek_prod_t2")
  with steps_base.section(state, log=True):
    steps_base.apply_function(state, _add, state.state.get("prod_t1"), state.state.get("prod_t2"))
    set_sensor(state, entity_id="sensor.dsmr_elek_prod")
  # immediate readings: tariff, power, current, voltage, switch position
  with steps_base.section(state, log=True, stop=StopType.SILENT):
    steps_regex.int_re(state, pattern=r"0-0:96\.14\.0\((000[12])\)")
    gates["sw_tariff"](state)
    set_sensor(state, entity_id="sensor.dsmr_elek_sw_tariff")
  with steps_base.section(state, log=True, stop=StopType.SILENT):
    steps_regex.float_re(state, pattern=r"1-0:1\.7\.0\((\d{2}\.\d{3})\*kW\)", digits=3)
    gates["power_cons"](state)
    set_sensor(state, entity_id="sensor.dsmr_power_cons")
  with steps_base.section(state, log=True, stop=StopType.SILENT):
    steps_regex.float_re(state, pattern=r"1-0:2\.7\.0\((\d{2}\.\d{3})\*kW\)", digits=3)
    gates["power_prod"](state)
    set_sensor(state, entity_id="sensor.dsmr_power_prod")
  with steps_base.section(state, log=True, stop=StopType.SILENT):
    steps_regex.float_re(state, pattern=r"1-0:31\.7\.0\((\d{3}\.\d{2})\*A\)", digits=3)
    gates["current"](state)
    set_sensor(state, entity_id="sensor.dsmr_elek_current")
  with steps_base.section(state, log=True, stop=StopType.SILENT):
    steps_regex.float_re(state, pattern=r"1-0:32\.7\.0\((\d{3}\.\d)\*V\)", digits=3)
    gates["voltage"](state)
    set_sensor(state, entity_id="sensor.dsmr_elek_voltage")
  with steps_base.section(state, log=True, stop=StopType.SILENT):
    steps_regex.int_re(state, pattern=r"0-0:96\.3\.10\(([012])\)")
    gates["sw_pos"](state)
    set_sensor(state, entity_id="sensor.dsmr_elek_sw_pos")
  # quarter-hourly run and peaks
  with steps_base.section(state, log=True, stop=StopType.SILENT):
    steps_regex.float_re(state, pattern=r"1-0:1\.4\.0\((\d{2}\.\d{3})\*kW\)", digits=3)
    gates["quart_run"](state)
    set_sensor(state, entity_id="sensor.dsmr_elek_quart_run")
  with steps_base.section(state, log=True, stop=StopType.SILENT):
    _step_month_peaks(state, to_tstamp, zone)
    state.state["qpeak"] = state.data
  with steps_base.section(state, log=True):
    steps_regex.float_and_tstamp_re(state, pattern=r"1-0:1\.6\.0\((\d{12}[SW])\)\((\d{2}\.\d{3})\*kW\)", digits=3, parse=to_tstamp)
    _step_sensor_peak(state, "sensor.dsmr_elek_quart_month", zone)
  with steps_base.section(state, log=True):
    state.data = state.state.get("meanpeak")
    set_sensor(state, entity_id="sensor.dsmr_elek_quart_mean")
  with steps_base.section(state, log=True):
    state.data = state.state.get("runmeanpeak")
    set_sensor(state, entity_id="sensor.dsmr_elek_quart_rmean")
  # gas meter reading
  with steps_base.section(state, log=True):
    steps_regex.float_and_tstamp_re(state, pattern=r"0-1:24\.2\.3\((\d{12}[SW])\)\(([\d.]+)\*m3\)", digits=3, parse=to_tstamp)
    steps_base.apply_function(state, lambda reading: {"state": reading["v"], "attr": {"time": reading["t"]}}, state.data)
    set_sensor_attr(state, entity_id="sensor.dsmr_gas_cons")


def on_water(app: AppDsmr, data: dict[str, Any]) -> None:
  """Publish the water meter reading.

  Args:
    app (AppDsmr): Application receiving the event callback.
    data (dict[str, Any]): Event with the reading in ``data["payload"]``.
  """
  state = PipelineState.from_data(data["payload"], trigger="dsmr_water", context=app.ctx.state)
  state.logger = app.ctx.logger
  with steps_base.section(state, log=True):
    steps_conversion.to_int(state)
    set_sensor(state, entity_id="sensor.dsmr_water_cons")


def on_uptime(app: AppDsmr, data: dict[str, Any]) -> None:
  """Publish the uptime of the meter reader.

  Args:
    app (AppDsmr): Application receiving the event callback.
    data (dict[str, Any]): Event with the uptime in seconds in ``data["payload"]``.
  """
  state = PipelineState.from_data(data["payload"], trigger="dsmr_uptime", context=app.ctx.state)
  state.logger = app.ctx.logger
  with steps_base.section(state, log=True):
    steps_conversion.to_int(state)
    set_sensor(state, entity_id="sensor.dsmr_uptime")
