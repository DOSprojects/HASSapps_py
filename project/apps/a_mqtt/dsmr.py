"""DSMR: smart-meter MQTT application.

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

Public API:

  - ``AppDsmr``: parses the meter messages into sensors:

    - ``on_p1(data)``: parse one P1 telegram and publish its readings
    - ``on_water(data)``: publish the water meter reading
    - ``on_uptime(data)``: publish the uptime of the meter reader

Settings:

  - ``topics``: ``p1`` (``emon01/dev/p1_raw``, ``min_interval`` 15), ``water`` (``emon01/dev/water_cons``, 60) and ``uptime`` (``emon01/info/up_time``, 60): the filter and the
    minimum seconds between two accepted messages.
  - ``min_telegram_length``: a P1 message shorter than this many bytes is dropped as incomplete (default 1101; a complete telegram is longer than 1100 bytes).
  - ``check_crc`` and ``calc_crc``: check or calculate the CRC of the telegram (both false, as in the AppDaemon configuration).
  - ``tolerance``: the largest change between two readings of a signal that is not a spike: ``cons_t1``, ``cons_t2``, ``prod_t1``, ``prod_t2``, ``quart_run``, ``power_cons``
    and ``power_prod`` (5 each), ``current`` (10), ``voltage`` (250), ``sw_tariff`` and ``sw_pos`` (1 each).

Events:

  - The MQTT topics of ``topics``, listened to: the message is in ``data["payload"]``.
  - ``sensor.dsmr_*``, written: the timestamp, ``elek_cons_t1``, ``elek_cons_t2``, ``elek_cons``, ``elek_prod_t1``, ``elek_prod_t2``, ``elek_prod``, ``elek_sw_tariff``,
    ``power_cons``, ``power_prod``, ``elek_current``, ``elek_voltage``, ``elek_sw_pos``, ``elek_quart_run``, ``elek_quart_month``, ``elek_quart_mean``, ``elek_quart_rmean``,
    ``gas_cons``, ``water_cons`` and ``uptime``.
  - ``sensor.dsmr_elek_quart_month``, written: the state is the current month peak in kW. The attributes are ``time``, ``peaks`` (a list of ``{m, t, v}`` with the month,
    the time and the peak), ``mpeak`` (the mean of the 13 month peaks) and ``rpeak`` (the running mean of the latest 13 peaks).
  - ``sensor.dsmr_gas_cons``, written: the state is the reading in m3 and the attribute ``time`` is its time.

Behavior:

  - A message that is not a complete telegram is dropped without logging: it must be long enough and have four parts split at ``!``.
  - A reading that is missing or outside its tolerance (a spike) is skipped and does not stop the others.
  - The month peaks must be 13 and inside the range from 13 months before to one month after the start of this month; otherwise the step stops with an error.
  - The consumption and production totals add the two tariffs.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import re
from collections.abc import Callable
from datetime import timedelta
from functools import partial
from typing import Any

# OWN MODULES
from core import App, AppConfig
from core.utils_time import LocalTime
from integrations.mqtt import TrigMqtt
from modules.steps import steps_base, steps_conversion, steps_entities, steps_regex, steps_tolerance
from modules.steps.steps_base import PipelineState, PipelineStop, StopType

# =============================================================================
# GLOBALS
# =============================================================================
TIMESTAMP_FORMAT = "%y%m%d%H%M%S"
MONTH_PEAKS_PATTERN = re.compile(r"0-0:98\.1\.0\(13\)\(1-0:1\.6\.0\)\(1-0:1\.6\.0\)((?:\(\d{12}[SW]\)\(\d{12}[SW]\)\(\d{2}\.\d{3}\*kW\))*)")
MONTH_PEAK_ITEM = re.compile(r"\((\d{12}[SW])\)\((\d{12}[SW])\)\((\d{2}\.\d{3})\*kW\)")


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

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and application settings.

    Topics give the filter and the minimum seconds between two accepted messages.
    Tolerances are the largest change between two readings of a signal that is not a spike.
    CRC checks are off, as in the AppDaemon configuration. 
    A P1 message shorter than ``min_telegram_length`` bytes is dropped as incomplete; a complete telegram is longer than 1100 bytes.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(
      log_file="/applog/dsmr.log",
      log_level="INFO",
      settings={
        "check_crc": False,
        "calc_crc": False,
        "min_telegram_length": 1101,
        "topics": {
          "p1": {"topic": "emon01/dev/p1_raw", "min_interval": 15},
          "water": {"topic": "emon01/dev/water_cons", "min_interval": 60},
          "uptime": {"topic": "emon01/info/up_time", "min_interval": 60},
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
    """Create the tolerance gates and register a trigger per topic."""
    settings = self.ctx.config.settings
    topics = settings["topics"]
    self.ctx.state["gates"] = {key: steps_tolerance.in_tolerance(tolerance) for key, tolerance in settings["tolerance"].items()}
    accept = partial(AppDsmr._telegram_length, min_length=int(settings["min_telegram_length"]))
    self.add_handle("p1", TrigMqtt(**topics["p1"], accept=accept), AppDsmr.on_p1)
    self.add_handle("water", TrigMqtt(**topics["water"]), AppDsmr.on_water)
    self.add_handle("uptime", TrigMqtt(**topics["uptime"]), AppDsmr.on_uptime)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def on_p1(self, data: dict[str, Any]) -> None:
    """Parse one P1 telegram and publish its readings.

    Rejects a message that is not a complete telegram. The rejection is a warning when ``check_crc`` is set and a debug line otherwise, because
    the meter line is noisy and the readings are then checked against the previous ones. A message shorter than ``min_telegram_length`` is
    dropped earlier by the MQTT trigger, without a log. Then handles the timestamp, consumption and production per tariff
    with their totals, power, current, voltage, tariff and switch position, the quarter-hour run, the month peaks with their means, and the
    gas meter. Missing readings and spikes are skipped.

    Args:
      data: Event with the telegram in ``data["payload"]``.
    """
    settings = self.ctx.config.settings
    if not self._accept_p1(data["topic"], data["payload"], check_crc=bool(settings["check_crc"]), calc_crc=bool(settings["calc_crc"])):
      # With ``check_crc`` a drop is a real loss and a warning; without it only a malformed telegram is dropped, which the noisy line makes common.
      log = self.logger.warning if settings["check_crc"] else self.logger.debug
      log("dsmr_p1 telegram rejected (structure or CRC): length=%d parts=%d", len(data["payload"]), data["payload"].count("!") + 1)
      return
    gates = self.ctx.state["gates"]
    local_time = self.ctx.store.local_time
    to_timestamp = partial(local_time.timestr_marked_to_timestamp, pattern=TIMESTAMP_FORMAT, marks=("S", "W"))
    # Initialize the pipeline state for the P1 telegram processing.
    state = PipelineState.init_pipeline(self, data["payload"], trigger="dsmr_p1", has_buffer=True)
    state.logger.debug("dsmr_p1 telegram: %s", data["payload"])
    with steps_base.section(state, log=True):
      steps_regex.timestamp_re(state, pattern=r"0-0:1\.0\.0\((\d{12}[SW])\)", parse=to_timestamp)
      state.data = local_time.timestamp_to_timestr(state.data)
      steps_entities.set_timestamp(state, prefix="sensor.dsmr")
    # consumption T1, T2, total
    with steps_base.section(state, log=True, stop=StopType.SILENT):
      steps_regex.float_re(state, pattern=r"1-0:1\.8\.1\((\d{6}\.\d{3})\*kWh\)", digits=3)
      gates["cons_t1"](state)
      state.state["cons_t1"] = state.data
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_elek_cons_t1")
    with steps_base.section(state, log=True, stop=StopType.SILENT):
      steps_regex.float_re(state, pattern=r"1-0:1\.8\.2\((\d{6}\.\d{3})\*kWh\)", digits=3)
      gates["cons_t2"](state)
      state.state["cons_t2"] = state.data
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_elek_cons_t2")
    with steps_base.section(state, log=True):
      steps_base.apply_function(state, lambda first, second: round(first + second, 3), state.state.get("cons_t1"), state.state.get("cons_t2"))
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_elek_cons")
    # production T1, T2, total
    with steps_base.section(state, log=True, stop=StopType.SILENT):
      steps_regex.float_re(state, pattern=r"1-0:2\.8\.1\((\d{6}\.\d{3})\*kWh\)", digits=3)
      gates["prod_t1"](state)
      state.state["prod_t1"] = state.data
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_elek_prod_t1")
    with steps_base.section(state, log=True, stop=StopType.SILENT):
      steps_regex.float_re(state, pattern=r"1-0:2\.8\.2\((\d{6}\.\d{3})\*kWh\)", digits=3)
      gates["prod_t2"](state)
      state.state["prod_t2"] = state.data
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_elek_prod_t2")
    with steps_base.section(state, log=True):
      steps_base.apply_function(state, lambda first, second: round(first + second, 3), state.state.get("prod_t1"), state.state.get("prod_t2"))
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_elek_prod")
    # immediate readings: tariff, power, current, voltage, switch position
    with steps_base.section(state, log=True, stop=StopType.SILENT):
      steps_regex.int_re(state, pattern=r"0-0:96\.14\.0\((000[12])\)")
      gates["sw_tariff"](state)
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_elek_sw_tariff")
    with steps_base.section(state, log=True, stop=StopType.SILENT):
      steps_regex.float_re(state, pattern=r"1-0:1\.7\.0\((\d{2}\.\d{3})\*kW\)", digits=3)
      gates["power_cons"](state)
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_power_cons")
    with steps_base.section(state, log=True, stop=StopType.SILENT):
      steps_regex.float_re(state, pattern=r"1-0:2\.7\.0\((\d{2}\.\d{3})\*kW\)", digits=3)
      gates["power_prod"](state)
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_power_prod")
    with steps_base.section(state, log=True, stop=StopType.SILENT):
      steps_regex.float_re(state, pattern=r"1-0:31\.7\.0\((\d{3}\.\d{2})\*A\)", digits=3)
      gates["current"](state)
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_elek_current")
    with steps_base.section(state, log=True, stop=StopType.SILENT):
      steps_regex.float_re(state, pattern=r"1-0:32\.7\.0\((\d{3}\.\d)\*V\)", digits=3)
      gates["voltage"](state)
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_elek_voltage")
    with steps_base.section(state, log=True, stop=StopType.SILENT):
      steps_regex.int_re(state, pattern=r"0-0:96\.3\.10\(([012])\)")
      gates["sw_pos"](state)
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_elek_sw_pos")
    # quarter-hourly run and peaks
    with steps_base.section(state, log=True, stop=StopType.SILENT):
      steps_regex.float_re(state, pattern=r"1-0:1\.4\.0\((\d{2}\.\d{3})\*kW\)", digits=3)
      gates["quart_run"](state)
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_elek_quart_run")
    with steps_base.section(state, log=True, stop=StopType.SILENT):
      self._step_month_peaks(state, to_timestamp, local_time)
      state.state["qpeak"] = state.data
    with steps_base.section(state, log=True):
      steps_regex.float_and_timestamp_re(state, pattern=r"1-0:1\.6\.0\((\d{12}[SW])\)\((\d{2}\.\d{3})\*kW\)", digits=3, parse=to_timestamp)
      self._step_sensor_peak(state, "sensor.dsmr_elek_quart_month", local_time)
    with steps_base.section(state, log=True):
      state.data = state.state.get("meanpeak")
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_elek_quart_mean")
    with steps_base.section(state, log=True):
      state.data = state.state.get("runmeanpeak")
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_elek_quart_rmean")
    # gas meter reading
    with steps_base.section(state, log=True):
      steps_regex.float_and_timestamp_re(state, pattern=r"0-1:24\.2\.3\((\d{12}[SW])\)\(([\d.]+)\*m3\)", digits=3, parse=to_timestamp)
      steps_base.apply_function(state, lambda reading: {"state": reading["v"], "attr": {"time": reading["t"]}}, state.data)
      steps_entities.set_sensor_attr(state, entity_id="sensor.dsmr_gas_cons")

  def on_water(self, data: dict[str, Any]) -> None:
    """Publish the water meter reading.

    Args:
      data: Event with the reading in ``data["payload"]``.
    """
    state = PipelineState.init_pipeline(self, data["payload"], trigger="dsmr_water")
    state.logger.debug("dsmr_water payload: %s", data["payload"])
    with steps_base.section(state, log=True):
      steps_conversion.to_int(state)
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_water_cons")

  def on_uptime(self, data: dict[str, Any]) -> None:
    """Publish the uptime of the meter reader.

    Args:
      data: Event with the uptime in seconds in ``data["payload"]``.
    """
    state = PipelineState.init_pipeline(self, data["payload"], trigger="dsmr_uptime")
    state.logger.debug("dsmr_uptime payload: %s", data["payload"])
    with steps_base.section(state, log=True):
      steps_conversion.to_int(state)
      steps_entities.set_sensor(state, entity_id="sensor.dsmr_uptime")

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local steps
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @staticmethod
  def _step_month_peaks(state: PipelineState, to_timestamp: Callable[[str], float], local_time: LocalTime) -> None:
    """Parse the 13 month peaks from the telegram buffer into ``state.data``.

    Args:
      state: State whose buffer holds the telegram; data becomes ``[{"m": month, "t": time, "v": peak}, ...]``.
      to_timestamp: Timestamp parser.
      local_time: Time context of the meter.

    Raises:
      PipelineStop: The peaks are missing, not 13, or outside the accepted time range.
    """
    payload = state.buffer if isinstance(state.buffer, str) else state.data if isinstance(state.data, str) else None
    if payload is None:
      raise PipelineStop("Payload is not a string for month peak parsing", StopType.ERROR)
    found = MONTH_PEAKS_PATTERN.search(payload)
    if found is None:
      raise PipelineStop("Month peak section not found in payload", StopType.ERROR)
    items = MONTH_PEAK_ITEM.findall(found.group(1))
    if not items:
      raise PipelineStop("Month peak items not found in payload", StopType.ERROR)
    if len(items) != 13:
      raise PipelineStop(f"Month peak item count invalid: {len(items)}", StopType.ERROR)
    # accepted peak times: from 13 months before to one month after the start of this month
    now_local = local_time.now()
    month_start = (now_local - timedelta(days=now_local.day - 1)).timestamp()
    start, end = month_start - 31 * 13 * 86400, month_start + 31 * 86400
    peaks: list[dict[str, Any]] = []
    for month_text, time_text, value_text in items:
      month = int(month_text[:4])
      month -= 89 if month % 100 == 1 else 1
      timestamp = int(to_timestamp(time_text))
      if not start <= timestamp < end:
        raise PipelineStop(f"monthpeak {month} timestamp {timestamp} out of range", StopType.ERROR)
      peaks.append({"m": month, "t": timestamp, "v": round(float(value_text), 3)})
    state.data = peaks

  @staticmethod
  def _step_sensor_peak(state: PipelineState, sensor_id: str, local_time: LocalTime) -> None:
    """Publish the current month peak with the peaks and their means as attributes.

    Args:
      state: State whose data holds ``t`` and ``v`` and whose ``qpeak`` variable holds the 13 peaks.
      sensor_id: Entity ID.
      local_time: Time context of the meter.

    Raises:
      PipelineStop: The data lacks a timestamp or value.
    """
    value = state.data
    if not isinstance(value, dict) or "t" not in value or "v" not in value:
      raise PipelineStop("Missing timestamp/value payload for peak sensor update", StopType.ERROR)
    month = int(local_time.timestamp_to_datetime(value["t"]).strftime("%y%m"))
    peaks: list[dict[str, Any]] = state.state.setdefault("qpeak", [])
    mean_peak = sum(peak["v"] for peak in peaks) / 13 if len(peaks) == 13 else None
    if mean_peak is not None:
      state.state["meanpeak"] = mean_peak
    peaks.append({"m": month, "t": value["t"], "v": value["v"]})
    run_mean_peak = sum(peak["v"] for peak in peaks[1:]) / 13 if len(peaks) == 14 else None
    if run_mean_peak is not None:
      state.state["runmeanpeak"] = run_mean_peak
    state.data = {"state": value["v"], "attr": {"time": value["t"], "peaks": peaks, "mpeak": mean_peak, "rpeak": run_mean_peak}}
    steps_entities.set_sensor_attr(state, entity_id=sensor_id)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @staticmethod
  def _telegram_length(topic: str, payload: bytes, *, min_length: int) -> bool:  # pylint: disable=unused-argument
    """Check that a raw message is long enough to be a complete telegram; cheap, for the MQTT trigger.

    Args:
      topic: MQTT topic of the message.
      payload: Raw message.
      min_length: Minimum message length in bytes.

    Returns:
      bool: True when the message has at least ``min_length`` bytes.
    """
    return len(payload) >= min_length

  @staticmethod
  def _accept_p1(topic: str, payload: str, *, check_crc: bool = False, calc_crc: bool = False) -> bool:  # pylint: disable=unused-argument
    """Accept a message only when it has the structure of a complete telegram.

    A telegram has four parts split at ``!``: text, CRC, CRC of the ESP, and rest. The minimum length is checked by the MQTT trigger.

    Args:
      topic: MQTT topic of the message.
      payload: Text of the message.
      check_crc: Require the CRC of the telegram to equal the CRC sent by the meter reader.
      calc_crc: Calculate the CRC of the telegram text.

    Returns:
      bool: True when the message is a complete telegram.
    """
    parts = payload.split("!")
    if len(parts) != 4:
      return False
    crc_in = parts[1].strip()
    crc_calc = AppDsmr._crc16((parts[0].strip() + "\n!").replace("\n", "\r\n")) if calc_crc else ""
    return not (check_crc and (crc_in != parts[2].strip() or crc_in != crc_calc))

  @staticmethod
  def _crc16(text: str) -> str:
    """Calculate the CRC-16 of a text.

    Args:
      text: Text to checksum, encoded as UTF-8.

    Returns:
      str: Upper case hexadecimal CRC without padding.
    """
    crc = 0
    for byte in text.encode("utf-8"):
      crc = (CRC16[(crc ^ byte) & 0xFF] ^ (crc >> 8)) & 0xFFFF
    return f"{crc:X}"
