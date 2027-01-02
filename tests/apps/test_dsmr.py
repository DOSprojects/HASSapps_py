"""DSMR application tests.

Verify the CRC, telegram acceptance, timestamp parsing and sensor publishing of the DSMR application with a fake Home Assistant client.
"""

import logging
import unittest
from datetime import datetime
from functools import partial
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from core.utils_time import LocalTime

ZONE = ZoneInfo("Europe/Brussels")
SETTINGS = type("Config", (), {"settings": {"check_crc": False, "calc_crc": False}})()
CLOCK_NOW = datetime(2025, 10, 15, 12, tzinfo=ZONE)
PEAKS = (
  "(241001000000S)(240921191500S)(04.874*kW)(241101000000W)(241030183000W)(05.042*kW)(241201000000W)(241124211500W)(07.090*kW)"
  "(250101000000W)(241225193000W)(06.964*kW)(250201000000W)(250123064500W)(05.336*kW)(250301000000W)(250207174500W)(06.967*kW)"
  "(250401000000S)(250322193000W)(05.177*kW)(250501000000S)(250421183000S)(04.276*kW)(250601000000S)(250528174500S)(03.340*kW)"
  "(250701000000S)(250601031500S)(02.743*kW)(250801000000S)(250713171500S)(02.730*kW)(250901000000S)(250810170000S)(03.466*kW)"
  "(251001000000S)(250927163000S)(03.639*kW)"
)
PEAK_VALUES = [4.874, 5.042, 7.090, 6.964, 5.336, 6.967, 5.177, 4.276, 3.340, 2.743, 2.730, 3.466, 3.639]
TELEGRAM = f"""
/FLU5\\123456789_A

0-0:96.1.4(50217)
0-0:96.1.1(1234567891234567891234567891)
0-0:1.0.0(251002214330S)
1-0:1.8.1(002304.161*kWh)
1-0:1.8.2(005028.787*kWh)
1-0:2.8.1(002893.287*kWh)
1-0:2.8.2(000887.760*kWh)
0-0:96.14.0(0001)
1-0:1.4.0(00.007*kW)
1-0:1.6.0(251001180000S)(00.806*kW)
0-0:98.1.0(13)(1-0:1.6.0)(1-0:1.6.0){PEAKS}
1-0:1.7.0(00.004*kW)
1-0:2.7.0(00.000*kW)
1-0:21.7.0(00.004*kW)
1-0:22.7.0(00.000*kW)
1-0:32.7.0(224.3*V)
1-0:31.7.0(001.97*A)
0-0:96.3.10(1)
0-0:17.0.0(999.9*kW)
1-0:31.4.0(999*A)
0-0:96.13.0()
0-1:24.1.0(003)
0-1:96.1.1(1234567891234567891234567891)
0-1:24.4.0(1)
0-1:24.2.3(251002214002S)(05347.848*m3)
!C2E7
!C2E7
!2"""


def _load() -> Any:
  """Load the DSMR application module from the project apps directory.

  Returns:
    Any: Loaded module.
  """
  path = Path(__file__).parents[2] / "project" / "apps" / "a_mqtt" / "dsmr.py"
  spec = spec_from_file_location("dsmr_app", path)
  assert spec and spec.loader
  module = module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


dsmr = _load()


class FakeHass:
  """Record Home Assistant states and attributes in memory."""
  entity_domains = "*"

  def __init__(self) -> None:
    self.states: dict[str, Any] = {}
    self.attrs: dict[str, dict[str, Any]] = {}
    self.missing: set[str] = set()

  def set_state(self, entity: str, value: Any, *, attributes: dict[str, Any] | None = None, replace: bool = False) -> None:
    """Record one entity.

    Args:
      entity (str): Entity ID.
      value (Any): State value.
      attributes (dict[str, Any] | None): Attributes.
      replace (bool): Ignored.
    """
    self.states[entity] = value
    if attributes is not None:
      self.attrs[entity] = attributes

  def get_state(self, entity: str) -> dict[str, Any] | None:
    """Return the recorded state of an entity.

    Args:
      entity (str): Entity ID.

    Returns:
      dict[str, Any] | None: State mapping, or None when unknown.
    """
    return {"state": self.states[entity]} if entity in self.states else None


def _app() -> tuple[Any, FakeHass]:
  """Create a fake application with tolerance gates and a fake Home Assistant client.

  Returns:
    tuple[Any, FakeHass]: The application and its client.
  """
  hass = FakeHass()
  gates = {key: dsmr.steps_tolerance.in_tolerance(tolerance) for key, tolerance in dsmr.AppDsmr.app_config().settings["tolerance"].items()}
  store = type("Store", (), {"local_time": LocalTime(ZONE, clock=lambda: CLOCK_NOW)})()
  ctx = type("Ctx", (), {"state": {"gates": gates, "hass": hass}, "logger": logging.getLogger("test_dsmr"), "config": SETTINGS, "store": store})()
  app = dsmr.AppDsmr.__new__(dsmr.AppDsmr)
  app.ctx = ctx
  return app, hass

class DsmrTests(unittest.TestCase):
  """Verify DSMR parsing and publishing."""

  def setUp(self) -> None:
    logging.disable(logging.CRITICAL)

  def tearDown(self) -> None:
    logging.disable(logging.NOTSET)

  def test_crc_and_accept(self) -> None:
    """Verify the CRC16 check values, the length check and the acceptance rules for telegrams."""
    self.assertEqual(dsmr.AppDsmr._crc16("123456789"), "BB3D")
    self.assertEqual(dsmr.AppDsmr._crc16(""), "0")
    self.assertTrue(dsmr.AppDsmr._telegram_length("t", TELEGRAM.encode("utf-8"), min_length=1101))
    self.assertFalse(dsmr.AppDsmr._telegram_length("t", b"short", min_length=1101))
    self.assertTrue(dsmr.AppDsmr._accept_p1("t", TELEGRAM))
    self.assertFalse(dsmr.AppDsmr._accept_p1("t", TELEGRAM + "!extra"))
    self.assertFalse(dsmr.AppDsmr._accept_p1("t", TELEGRAM.replace("!C2E7\n!C2E7\n!2", "C2E7")))

  def test_rejected_telegram_logs_by_crc_option(self) -> None:
    """Verify a rejected telegram is a warning with ``check_crc`` and a debug line without it, and publishes nothing."""
    app, hass = _app()
    lines: list[tuple[str, str]] = []
    log = {name: (lambda self, message, *args, name=name: lines.append((name, message % args))) for name in ("warning", "debug")}
    app.ctx.logger = type("Log", (), log)()
    dsmr.AppDsmr.on_p1(app, {"topic": "t", "payload": TELEGRAM + "!extra"})
    app.ctx.config = type("Config", (), {"settings": {"check_crc": True, "calc_crc": True}})()
    dsmr.AppDsmr.on_p1(app, {"topic": "t", "payload": TELEGRAM + "!extra"})
    self.assertEqual([level for level, _ in lines], ["debug", "warning"])
    self.assertEqual(hass.states, {})

  def test_timestamps(self) -> None:
    """Verify summer, winter and the repeated hour of the clock change."""
    parse = partial(LocalTime(ZONE).timestr_marked_to_timestamp, pattern="%y%m%d%H%M%S", marks=("S", "W"))
    self.assertEqual(parse("251002214330S"), 1759434210.0)
    self.assertEqual(parse("251231120000W"), 1767178800.0)
    self.assertEqual(parse("251026023000S"), parse("251026023000W") - 3600)
  def test_telegram_gates_then_publishes(self) -> None:
    """Verify the first telegram only seeds the gates and the second publishes the confirmed readings."""
    app, hass = _app()
    data = {"topic": "emon01/dev/p1_raw", "payload": TELEGRAM}
    dsmr.AppDsmr.on_p1(app, data)
    s = hass.states
    self.assertEqual(s["sensor.dsmr_timestamp"], "2025-10-02T21:43:30+02:00")
    for name in ("elek_cons_t1", "elek_cons", "power_cons", "elek_voltage"):
      self.assertNotIn(f"sensor.dsmr_{name}", s)
    self.assertEqual(s["sensor.dsmr_gas_cons"], 5347.848)
    self.assertEqual(hass.attrs["sensor.dsmr_gas_cons"]["time"], 1759434002)
    self.assertEqual(s["sensor.dsmr_elek_quart_month"], 0.806)
    attrs = hass.attrs["sensor.dsmr_elek_quart_month"]
    self.assertEqual(len(attrs["peaks"]), 14)
    self.assertEqual((attrs["peaks"][0]["m"], attrs["peaks"][0]["v"], attrs["peaks"][13]["m"]), (2409, 4.874, 2510))
    self.assertEqual(attrs["time"], 1759334400)
    self.assertAlmostEqual(s["sensor.dsmr_elek_quart_mean"], sum(PEAK_VALUES) / 13)
    self.assertAlmostEqual(s["sensor.dsmr_elek_quart_rmean"], (sum(PEAK_VALUES) - 4.874 + 0.806) / 13)
    dsmr.AppDsmr.on_p1(app, data)
    self.assertEqual(s["sensor.dsmr_elek_cons"], 7332.948)
    self.assertEqual(s["sensor.dsmr_elek_prod"], 3781.047)
    self.assertEqual(s["sensor.dsmr_elek_sw_tariff"], 1)
    self.assertEqual(s["sensor.dsmr_power_cons"], 0.004)
    self.assertEqual(s["sensor.dsmr_elek_current"], 1.97)
    self.assertEqual(s["sensor.dsmr_elek_voltage"], 224.3)
    self.assertEqual(s["sensor.dsmr_elek_quart_run"], 0.007)

  def test_spike_and_bad_sections_are_skipped(self) -> None:
    """Verify a voltage spike, a missing reading and a short peak list only skip their own sensors."""
    app, hass = _app()
    dsmr.AppDsmr.on_p1(app, {"topic": "t", "payload": TELEGRAM})
    dsmr.AppDsmr.on_p1(app, {"topic": "t", "payload": TELEGRAM})
    hass.states.clear()
    dsmr.AppDsmr.on_p1(app, {"topic": "t", "payload": TELEGRAM.replace("1-0:32.7.0(224.3*V)", "1-0:32.7.0(999.9*V)")})
    self.assertNotIn("sensor.dsmr_elek_voltage", hass.states)
    self.assertEqual(hass.states["sensor.dsmr_elek_current"], 1.97)
    hass.states.clear()
    dsmr.AppDsmr.on_p1(app, {"topic": "t", "payload": TELEGRAM.replace("1-0:1.8.1(002304.161*kWh)\n", "")})
    self.assertNotIn("sensor.dsmr_elek_cons", hass.states)
    self.assertEqual(hass.states["sensor.dsmr_elek_prod"], 3781.047)
    hass.states.clear()
    dsmr.AppDsmr.on_p1(app, {"topic": "t", "payload": TELEGRAM.replace("(251001000000S)(250927163000S)(03.639*kW)", "")})
    self.assertNotIn("sensor.dsmr_elek_quart_mean", hass.states)
    self.assertEqual(hass.states["sensor.dsmr_gas_cons"], 5347.848)

  def test_water_and_uptime(self) -> None:
    """Verify integer payloads are published and bad payloads are rejected."""
    app, hass = _app()
    dsmr.AppDsmr.on_water(app, {"payload": "1234"})
    dsmr.AppDsmr.on_uptime(app, {"payload": "86400"})
    self.assertEqual((hass.states["sensor.dsmr_water_cons"], hass.states["sensor.dsmr_uptime"]), (1234, 86400))
    dsmr.AppDsmr.on_water(app, {"payload": "abc"})
    self.assertEqual(hass.states["sensor.dsmr_water_cons"], 1234)


if __name__ == "__main__":
  unittest.main()
