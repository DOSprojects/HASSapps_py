"""Local state store tests.

Verify tagged storage, change events that match ``TrigState``, limits and startup without a running engine.
"""

import time
import unittest
from types import SimpleNamespace
from typing import Any

from core.engine_services.event_bus import EngineEvent, EventBus
from core.entities import Entities
from core.triggers import TrigState
from integrations.mem import Mem
from integrations.mem.startup import start_from_config
from modules.steps.steps_base import PipelineState, PipelineStop
from modules.steps.steps_entities import get_state, set_state


class FakeEngine:
  """Collect the events that the store publishes."""

  def __init__(self) -> None:
    self.events: list[tuple[str, dict[str, Any]]] = []
    self.integrations: dict[str, Any] = {}

  def fire_event(self, name: str, data: dict[str, Any] | None = None) -> None:
    self.events.append((name, data or {}))


class MemTests(unittest.TestCase):
  """Verify the contract of the in-memory tagged state."""

  def setUp(self) -> None:
    self.engine = FakeEngine()
    self.state = Mem(self.engine)  # type: ignore[arg-type]

  def test_event_matches_state_trigger(self) -> None:
    """A change is published as ``state_changed`` that a ``TrigState`` on the tag accepts."""
    payload = {"start": 0, "step": 3600, "clouds": [10, 20]}
    self.assertTrue(self.state.set_state("mem.clouds", payload))
    name, data = self.engine.events[0]
    self.assertEqual((name, data["new"], data["old"]), ("state_changed", payload, None))
    bus = EventBus(SimpleNamespace(logger=SimpleNamespace(exception=lambda *args: None)))  # type: ignore[arg-type]
    self.assertTrue(bus._trigger_matches_event("app", TrigState("mem.clouds"), EngineEvent(name, data)))
    self.assertFalse(bus._trigger_matches_event("app", TrigState("mem.other"), EngineEvent(name, data)))

  def test_raising_predicate_is_logged_and_does_not_match(self) -> None:
    """A ``new`` predicate that raises is logged with the app and entity, and does not fire the callback."""
    logged: list[tuple[Any, ...]] = []
    bus = EventBus(SimpleNamespace(logger=SimpleNamespace(exception=lambda *args: logged.append(args))))  # type: ignore[arg-type]
    event = EngineEvent("state_changed", {"entity": "mem.x", "new": "text"})
    self.assertFalse(bus._trigger_matches_event("app", TrigState("mem.x", new=lambda value: value > 1), event))
    self.assertEqual(len(logged), 1)
    self.assertEqual(logged[0][1:3], ("app", "mem.x"))

  def test_unchanged_value_publishes_nothing_unless_forced(self) -> None:
    """The same value does not notify, ``force`` does."""
    self.state.set_state("mem.x", 1)
    self.assertFalse(self.state.set_state("mem.x", 1))
    self.assertTrue(self.state.set_state("mem.x", 1, force=True))
    self.assertTrue(self.state.set_state("mem.x", 2))
    self.assertEqual(len(self.engine.events), 3)
    self.assertEqual(self.engine.events[-1][1]["old"], 1)

  def test_late_reader_gets_copy_of_last_value(self) -> None:
    """The value stays readable, and changing the copy does not change the store."""
    self.state.set_state("mem.x", {"a": [1]})
    value = self.state.get_value("mem.x")
    value["a"].append(2)
    self.assertEqual(self.state.get_value("mem.x"), {"a": [1]})
    self.assertIsNone(self.state.get_value("mem.none"))

  def test_max_age_and_typed_reader(self) -> None:
    """An old value reads as None, and the typed readers work on scalars."""
    self.state.set_state("mem.n", 2.5)
    self.assertEqual(Entities({"mem": self.state}).get_float("mem.n"), 2.5)
    self.assertIsNone(self.state.get_value("mem.n", max_age=10, now=time.time() + 60))
    self.assertEqual(self.state.get_value("mem.n", max_age=10), 2.5)

  def test_validation_and_limits(self) -> None:
    """Bad tags, large values and too many tags are rejected."""
    with self.assertRaisesRegex(ValueError, "tag"):
      self.state.set_state("sensor.x", 1)
    with self.assertRaisesRegex(ValueError, "JSON"):
      self.state.set_state("mem.x", object())
    small = Mem(self.engine, max_tags=1, max_bytes=10)  # type: ignore[arg-type]
    small.set_state("mem.a", 1)
    with self.assertRaisesRegex(ValueError, "limit"):
      small.set_state("mem.b", 1)
    with self.assertRaisesRegex(ValueError, "max_bytes"):
      small.set_state("mem.a", "x" * 20)

  def _start(self, settings: dict[str, Any] | None) -> Mem:
    store = SimpleNamespace(config={"integrations": {"mem": settings}})
    return start_from_config(self.engine, store)  # type: ignore[arg-type]

  def test_create_from_settings(self) -> None:
    """The settings give the limits, an empty section gives the defaults and unknown keys are refused."""
    client = self._start({"max_tags": 5})
    self.assertEqual(client.max_tags, 5)
    self.engine.integrations.clear()
    self.assertEqual(self._start(None).max_tags, 200)
    with self.assertRaisesRegex(ValueError, "unknown"):
      self._start({"bogus": 1})

  def test_attributes_merge_and_domain(self) -> None:
    """Attributes merge unless ``replace`` is set, the event carries both records and ``get_states`` filters by domain."""
    self.state.set_state("mem.x", 1, attributes={"a": 1})
    self.state.set_state("mem.x", 2, attributes={"b": 2})
    self.assertEqual(self.state.get_state("mem.x")["attributes"], {"a": 1, "b": 2})  # type: ignore[index]
    data = self.engine.events[-1][1]
    self.assertEqual((data["old_state"]["state"], data["new_state"]["state"]), (1, 2))
    self.state.set_state("mem.x", 2, attributes={"c": 3}, replace=True)
    self.assertEqual(self.state.get_state("mem.x")["attributes"], {"c": 3})  # type: ignore[index]
    self.assertEqual(list(self.state.get_states("mem")), ["mem.x"])
    self.assertEqual(self.state.get_states("sensor"), {})

  def test_entities_routes_by_domain(self) -> None:
    """The facade sends ``mem.`` entities to the store, others to Home Assistant, and fails when a backend is missing."""
    hass = SimpleNamespace(entity_domains="*", get_state=lambda entity: {"state": "on"}, set_state=lambda *a, **k: "sent")
    self.engine.integrations.update({"mem": self.state, "hass": hass})
    facade = Entities(self.engine.integrations)  # type: ignore[arg-type]
    self.assertTrue(facade.set_state("mem.x", 5))
    self.assertEqual(facade.get_state("mem.x")["state"], 5)  # type: ignore[index]
    self.assertEqual(facade.set_state("sensor.y", 1), "sent")
    self.assertEqual(facade.get_state("sensor.y"), {"state": "on"})
    del self.engine.integrations["hass"]
    with self.assertRaisesRegex(RuntimeError, "no running backend"):
      facade.get_state("sensor.y")
    state = PipelineState(7, context=self.engine.integrations)
    set_state(state, entity_id="mem.z")
    get_state(state, entity_id="mem.z")
    self.assertEqual(state.data, 7)
    with self.assertRaises(PipelineStop):
      get_state(state, entity_id="sensor.y")


if __name__ == "__main__":
  unittest.main()
