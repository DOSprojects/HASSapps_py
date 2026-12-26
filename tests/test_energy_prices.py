"""Energy prices tests.

Verify the price document validation and that the energy prices application stores valid documents, rejects invalid ones and publishes the result.
"""

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast

from core import Engine, ProjectStore
from energy import PriceError, PriceStore, validate_prices
from energy.prices import SECTIONS, empty_calendar, empty_usage

from project.apps.a_controller.energy_prices import AppEnergyPrices


def version(start: str = "2026-01-01") -> dict[str, Any]:
  """Return one valid electricity version."""
  return {
    "from": start,
    "supplier": {key: 0.1 for key in SECTIONS["electricity"]["supplier"]},
    "network": {key: 0.05 for key in SECTIONS["electricity"]["network"]},
    "levies": {key: 0.01 for key in SECTIONS["electricity"]["levies"]},
  }


def gas_version(start: str = "2026-01-01") -> dict[str, Any]:
  """Return one valid gas version."""
  return {section: {key: 0.2 for key in keys} for section, keys in SECTIONS["gas"].items()} | {"from": start}


def document(**changes: Any) -> dict[str, Any]:
  """Return a valid price document with one electricity version, changed by the keyword arguments."""
  return {"schema": 2, "electricity": [version()], "gas": [gas_version()], "calendar": calendar(), "usage": empty_usage(), **changes}


def calendar() -> dict[str, Any]:
  """Return a calendar with a low tariff window on weekdays only."""
  days = {day: [{"start": "01:00", "end": "07:00"}, {"start": "22:00", "end": "24:00"}, {"start": "", "end": ""}, {"start": "", "end": ""}] for day in ("mon", "tue", "wed", "thu", "fri")}
  return {**empty_calendar(), **days}


class FakeHass:
  """Record state writes and fired events without Home Assistant."""
  entity_domains = "*"

  def __init__(self) -> None:
    """Create empty logs."""
    self.states: dict[str, tuple[Any, dict[str, Any]]] = {}
    self.events: list[tuple[str, dict[str, Any]]] = []

  async def set_state(self, entity_id: str, state: Any, *, attributes: dict[str, Any] | None = None, replace: bool = False) -> None:
    """Record one state write."""
    self.states[entity_id] = (state, dict(attributes or {}))

  async def fire_event(self, event: str, **data: Any) -> None:
    """Record one fired event."""
    self.events.append((event, data))


class ValidationTests(unittest.TestCase):
  """Verify the validation of a price document."""

  def test_valid_document_has_no_problems(self) -> None:
    """Verify a complete document is accepted."""
    self.assertEqual(validate_prices(document()), [])

  def test_every_problem_is_listed(self) -> None:
    """Verify unknown fields, bad numbers, bad dates, duplicate dates and a VAT above 100 are all reported."""
    bad = version()
    bad["supplier"]["import_day"] = -1
    bad["extra"] = 1
    bad["levies"]["vat"] = 150
    problems = validate_prices(document(electricity=[bad, version("2026-1-1"), version(), version()], gas=[gas_version(), gas_version()]))
    text = "\n".join(problems)
    expected = ("electricity[0].extra: unknown field", "electricity[0].supplier.import_day", "electricity[1].from", "electricity[0].levies.vat: must be a percentage")
    for part in (*expected, "electricity[3].from: 2026-01-01 occurs twice", "gas[1].from: 2026-01-01 occurs twice"):
      self.assertIn(part, text)

  def test_gas_and_usage_fields_are_checked(self) -> None:
    """Verify a missing gas field and a missing usage input are reported."""
    gas = gas_version()
    del gas["levies"]["taxes"]
    usage = empty_usage()
    del usage["gas_m3"]
    problems = validate_prices(document(gas=[gas], usage=usage))
    self.assertEqual(
      problems, ["usage.gas_m3: must be a number from 0 to 1e+06", "gas[0].levies.taxes: must be a number from 0 to 1e+06"]
    )

  def test_store_sorts_versions_and_refuses_invalid_documents(self) -> None:
    """Verify only a valid document is stored, sorted by start date."""

    class Memory:
      """Keep one value in memory."""

      value: Any = None

      def load(self, default: Any = None) -> Any:
        """Return the value."""
        return default if self.value is None else self.value

      def save(self, value: Any) -> bool:
        """Keep the value."""
        self.value = value
        return True

    memory = Memory()
    store = PriceStore(memory)
    self.assertEqual(store.load(), {"schema": 2, "electricity": [], "gas": [], "calendar": empty_calendar(), "usage": empty_usage()})
    with self.assertRaises(PriceError):
      store.save(document(electricity=[{"from": "2026-01-01"}]))
    self.assertIsNone(memory.value)
    store.save(document(electricity=[version("2026-03-01"), version("2026-01-01")]))
    self.assertEqual([item["from"] for item in store.load()["electricity"]], ["2026-01-01", "2026-03-01"])

  def test_schema1_file_is_converted_when_read(self) -> None:
    """Verify an old file becomes electricity versions in euro cents, with the VAT as a percentage, an invalid one stays an error, and short calendars are padded."""

    class Memory:
      """Hold a stored schema 1 file."""

      def __init__(self, value: Any) -> None:
        """Keep the value."""
        self.value = value

      def load(self, default: Any = None) -> Any:
        """Return the value."""
        return self.value

      def save(self, value: Any) -> bool:
        """Accept a write."""
        return True

    old = {
      "from": "2026-01-01",
      "vat": 0.06,
      "supplier": {"import_day": 0.1, "import_night": 0.08, "export": 0.03, "fixed_year": 50},
      "network": {"distribution_day": 0.05, "distribution_night": 0.03, "transmission": 0.01, "capacity_kw_month": 4.5, "capacity_min_kw": 2.5, "fixed_year": 20},
      "levies": {"green_certificates": 0.01, "chp": 0.002, "excise": 0.05},
    }
    loaded = PriceStore(Memory({"schema": 1, "versions": [old], "calendar": calendar()})).load()
    first = loaded["electricity"][0]
    self.assertEqual((first["supplier"]["import_day"], first["supplier"]["fixed_fee_year"], first["supplier"]["export_single"]), (10, 50, 3))
    self.assertEqual((first["network"]["transport"], first["network"]["capacity_tariff_year"], first["network"]["meter_reading_year"]), (1, 54, 20))
    self.assertEqual((first["levies"]["green_chp"], first["levies"]["federal_excise"]), (1.2, 5))
    self.assertEqual((first["levies"]["vat"], loaded["usage"], loaded["gas"], loaded["calendar"]), (6, empty_usage(), [], calendar()))
    with self.assertRaises(PriceError):
      PriceStore(Memory({"schema": 1, "versions": [{"from": "2026-01-01"}], "calendar": calendar()})).load()
    short = {day: windows[:2] for day, windows in calendar().items()}
    self.assertEqual(PriceStore(Memory(document(calendar=short))).load()["calendar"], calendar())
    retired = {**empty_usage(), "consumption_single": 5, "injection_single": 1, "vat": 21}
    versions_without_vat = [{**version(), "levies": {k: v for k, v in version()["levies"].items() if k != "vat"}}]
    upgraded = PriceStore(Memory(document(usage=retired, electricity=versions_without_vat))).load()
    self.assertEqual((upgraded["usage"], upgraded["electricity"][0]["levies"]["vat"]), (empty_usage(), 21))

  def test_calendar_rules(self) -> None:
    """Verify an empty day and an end of 24:00 are allowed, and a half filled, backwards, malformed or unknown day is reported."""
    def problems(day: str, windows: list[dict[str, str]]) -> str:
      """Validate a document with one day of the calendar changed and return the problems as text."""
      return "\n".join(validate_prices(document(electricity=[], gas=[], calendar={**empty_calendar(), day: windows})))

    empty = {"start": "", "end": ""}
    self.assertEqual(problems("mon", [empty] * 4), "")
    self.assertEqual(problems("mon", [{"start": "01:00", "end": "07:00"}, {"start": "22:00", "end": "24:00"}, empty, empty]), "")
    self.assertIn("calendar.mon[1]: start and end must both be filled or both be empty", problems("mon", [empty, {"start": "22:00", "end": ""}, empty, empty]))
    self.assertIn("calendar.tue[0]: end must be after start", problems("tue", [{"start": "06:00", "end": "06:00"}, empty, empty, empty]))
    self.assertIn("calendar.tue[0]: end must be after start", problems("tue", [{"start": "22:00", "end": "06:00"}, empty, empty, empty]))
    self.assertIn("calendar.tue[0].start: not a time HH:MM", problems("tue", [{"start": "24:00", "end": "24:00"}, empty, empty, empty]))
    self.assertIn("calendar.wed[0].start: not a time HH:MM", problems("wed", [{"start": "25:00", "end": "06:00"}, empty, empty, empty]))
    self.assertIn("calendar.thu: must be a list of 4 windows", problems("thu", [empty]))
    self.assertIn("calendar.xyz: unknown day", "\n".join(validate_prices(document(calendar={**empty_calendar(), "xyz": []}))))
    self.assertIn("calendar: must be an object", "\n".join(validate_prices({k: v for k, v in document().items() if k != "calendar"})))


class EnergyPricesAppTests(unittest.IsolatedAsyncioTestCase):
  """Verify the energy prices application against a fake Home Assistant and a temporary project root."""

  async def _app(self, hass: FakeHass, root: Path) -> AppEnergyPrices:
    """Register the app with a fake client."""
    engine = Engine(ProjectStore.default(root))
    engine.integrations["hass"] = hass
    app = cast(AppEnergyPrices, await engine.register_app("energy_prices", AppEnergyPrices))
    self.addAsyncCleanup(engine.stop_engine)
    return app

  async def test_registers_save_and_publish_triggers(self) -> None:
    """Verify the save event, the reconnect event and the periodic publish are registered."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
      app = await self._app(FakeHass(), Path(directory))
      self.assertEqual(set(app.ctx.handles), {"save", "connected", "publish"})

  async def test_valid_save_writes_file_publishes_and_answers(self) -> None:
    """Verify a valid save is written sorted, published on the sensor and answered with ok."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
      hass = FakeHass()
      app = await self._app(hass, Path(directory))
      await app.on_prices_save({"request_id": "r1", **document(electricity=[version("2026-03-01"), version("2026-01-01")], gas=[]), "metadata": {}})
      written = json.loads((Path(directory) / "db_persistent" / "energy_prices.json").read_text(encoding="utf-8"))
      self.assertEqual([item["from"] for item in written["electricity"]], ["2026-01-01", "2026-03-01"])
      state, attributes = hass.states["sensor.ems_prices"]
      self.assertEqual(state, 2)
      self.assertEqual(attributes["electricity"], written["electricity"])
      self.assertEqual((attributes["calendar"], attributes["usage"]), (calendar(), empty_usage()))
      self.assertEqual(hass.events, [("energy_prices_result", {"request_id": "r1", "ok": True, "errors": []})])

  async def test_invalid_save_keeps_file_and_reports_problems(self) -> None:
    """Verify an invalid save leaves the stored file unchanged and answers with the problems."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
      hass = FakeHass()
      app = await self._app(hass, Path(directory))
      await app.on_prices_save({"request_id": "r1", **document()})
      path = Path(directory) / "db_persistent" / "energy_prices.json"
      before = path.read_text(encoding="utf-8")
      broken = version("2026-02-01")
      broken["supplier"]["import_day"] = "six"
      await app.on_prices_save({"request_id": "r2", **document(electricity=[broken])})
      self.assertEqual(path.read_text(encoding="utf-8"), before)
      event, data = hass.events[-1]
      self.assertEqual((event, data["request_id"], data["ok"]), ("energy_prices_result", "r2", False))
      self.assertIn("electricity[0].supplier.import_day: must be a number from 0 to 1e+06", data["errors"])

  async def test_missing_versions_is_rejected(self) -> None:
    """Verify a payload without prices is rejected, and an oversized request id is dropped."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
      hass = FakeHass()
      app = await self._app(hass, Path(directory))
      await app.on_prices_save({"request_id": "x" * 200})
      data = hass.events[-1][1]
      self.assertFalse(data["ok"])
      self.assertEqual(data["request_id"], "")

  async def test_publish_reports_an_invalid_stored_file(self) -> None:
    """Verify an invalid stored file is published as ``invalid`` instead of failing, and an empty one as zero versions."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
      hass = FakeHass()
      app = await self._app(hass, Path(directory))
      await app.on_prices_publish({})
      self.assertEqual(hass.states["sensor.ems_prices"][0], 0)
      path = Path(directory) / "db_persistent" / "energy_prices.json"
      path.parent.mkdir()
      path.write_text(json.dumps({"schema": 1, "versions": [{"from": "nope"}], "calendar": calendar()}), encoding="utf-8")
      await app.on_prices_publish({})
      state, attributes = hass.states["sensor.ems_prices"]
      self.assertEqual(state, "invalid")
      self.assertTrue(attributes["errors"])

  async def test_prices_file_must_stay_inside_project_root(self) -> None:
    """Verify a path that escapes the project root stops the app from starting."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
      engine = Engine(ProjectStore.default(Path(directory)))
      engine.integrations["hass"] = FakeHass()
      app_type = type("Escaping", (AppEnergyPrices,), {"app_config": classmethod(lambda cls: _escaping_config())})
      with self.assertRaises(ValueError):
        await engine.register_app("escaping", app_type)
      await engine.stop_engine()


def _escaping_config() -> Any:
  """Return the app configuration with a price file outside the project root."""
  config = AppEnergyPrices.app_config()
  config.settings["prices_file"] = "../outside.json"
  return config


if __name__ == "__main__":
  unittest.main()
