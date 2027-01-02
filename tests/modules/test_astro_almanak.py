"""Astronomical almanac application tests.

Verify the almanac sensor payload for the timer and the date command with a fake Home Assistant client.
"""

import logging
import sys
import unittest
from datetime import datetime
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "base"))
sys.path.insert(0, str(ROOT / "project" / "modules"))

import almanak  # noqa: E402
from core.utils_time import LocalTime  # noqa: E402

_spec = spec_from_file_location("astro_almanak_app", ROOT / "project" / "apps" / "a_nosort" / "astro_almanak.py")
assert _spec and _spec.loader
astro = module_from_spec(_spec)
_spec.loader.exec_module(astro)

BRUSSELS = ZoneInfo("Europe/Brussels")
LOCAL = LocalTime(BRUSSELS)
NO_DATE = LOCAL.timestr_to_datetime("2000-01-01 00:00:00", astro.COMMAND_FORMAT)


class FakeHass:
  """Record Home Assistant states and attributes."""
  entity_domains = "*"

  def __init__(self) -> None:
    self.states: dict[str, Any] = {}
    self.attrs: dict[str, dict[str, Any]] = {}

  def set_state(self, entity: str, value: Any, *, attributes: dict[str, Any] | None = None, replace: bool = False) -> None:
    """Record one entity.

    Args:
      entity (str): Entity ID.
      value (Any): State value.
      attributes (dict[str, Any] | None): Attributes.
      replace (bool): Ignored.
    """
    self.states[entity] = value
    self.attrs[entity] = attributes or {}

  def get_state(self, entity: str) -> dict[str, Any] | None:
    """Return the recorded state.

    Args:
      entity (str): Entity ID.

    Returns:
      dict[str, Any] | None: State mapping, or None when unknown.
    """
    return {"state": self.states[entity]} if entity in self.states else None


def _app() -> tuple[Any, FakeHass]:
  """Create a fake application at 51N 4E.

  Returns:
    tuple[Any, FakeHass]: The application and its Home Assistant client.
  """
  hass = FakeHass()
  state = {"hass": hass, "observer": almanak.AstroObserver.create(51.0, 4.0, 10.0), "local_time": LOCAL, "input_time": NO_DATE}
  config = type("Config", (), {"settings": astro.AppAstroAlmanak.app_config().settings})()
  ctx = type("Ctx", (), {"state": state, "config": config, "logger": logging.getLogger("test_astro_almanak"), "store": type("Store", (), {"local_time": LOCAL})()})()
  app = astro.AppAstroAlmanak.__new__(astro.AppAstroAlmanak)
  app.ctx = ctx
  return app, hass


class AstroAlmanakTests(unittest.TestCase):
  """Verify the almanac sensor."""

  def setUp(self) -> None:
    logging.disable(logging.CRITICAL)

  def tearDown(self) -> None:
    logging.disable(logging.NOTSET)

  def test_command_publishes_payload_for_the_date(self) -> None:
    """Verify the command date selects the calculation time and the sensor gets all attribute groups."""
    app, hass = _app()
    astro.AppAstroAlmanak.on_astro_command(app, {"new": "2025-06-21 12:00:00"})
    self.assertTrue(hass.states["sensor.astro_almanak"].startswith("2025-06-21T12:00:00"))
    attrs = hass.attrs["sensor.astro_almanak"]
    self.assertEqual(len(attrs["pos"]), 10)
    self.assertEqual([item["name"] for item in attrs["pos"][:3]], ["Zon", "Maan", "Mercurius"])
    sun = {item["event"]: item["time"] for item in attrs["sun_t"]}
    self.assertEqual(len(sun), 9)
    self.assertTrue(sun["sunset_end"].startswith("2025-06-21T22:"))
    self.assertEqual([item["event"] for item in attrs["moon_t"]], ["rise", "set", "culm"])
    self.assertEqual(len(attrs["moon_p"]["list"]), 8)
    self.assertGreater(attrs["pos"][0]["altitude"], 50)

  def test_command_ignores_empty_and_rejects_invalid_values(self) -> None:
    """Verify an empty state publishes nothing and a non-date command raises."""
    app, hass = _app()
    for command in ("unavailable", "", None):
      astro.AppAstroAlmanak.on_astro_command(app, {"new": command})
    for command in ("not a date", 5):
      with self.assertRaises(ValueError):
        astro.AppAstroAlmanak.on_astro_command(app, {"new": command})
    self.assertEqual(hass.states, {})
    self.assertEqual(app.ctx.state["input_time"], NO_DATE)

  def test_timer_uses_now_until_a_date_is_given(self) -> None:
    """Verify the timer calculates for now and then keeps the date from the command."""
    app, hass = _app()
    astro.AppAstroAlmanak.on_astro_timer(app, {})
    self.assertEqual(hass.states["sensor.astro_almanak"][:4], str(datetime.now(BRUSSELS).year))
    astro.AppAstroAlmanak.on_astro_command(app, {"new": "2024-01-15 08:00:00"})
    astro.AppAstroAlmanak.on_astro_timer(app, {})
    self.assertTrue(hass.states["sensor.astro_almanak"].startswith("2024-01-15T08:00:00"))


if __name__ == "__main__":
  unittest.main()
