"""Example 2 event publication tests.

Use an in-process observer application to capture emitted events.
"""

import asyncio
import unittest
from typing import Any, cast

from core import App, Engine, ProjectStore, TrigEvent

from project.apps.a_demo.example2 import AppExample2


class ObserverApp(App):
  """Collect state-change and ping events emitted by Example 2."""

  def __init__(self, context):
    """Initialize the observer with an event collection."""
    super().__init__(context)
    self.events: list[tuple[str, dict[str, Any]]] = []

  def initialize(self) -> None:
    """Subscribe to Example 2 state-change and ping events."""
    self.add_handle("state", TrigEvent("state_changed"), ObserverApp.on_state)
    self.add_handle("ping", TrigEvent("ping"), ObserverApp.on_ping)

  def on_state(self, data: dict[str, object]) -> None:
    """Record a state-change event and its payload."""
    self.events.append(("state_changed", data))

  def on_ping(self, data: dict[str, object]) -> None:
    """Record a ping event and its payload."""
    self.events.append(("ping", data))


class Example2Tests(unittest.IsolatedAsyncioTestCase):
  """Verify Example 2 publishes Home Assistant state and ping events."""

  async def test_example2_publishes_simulated_events(self) -> None:
    """Verify Example 2 publishes state_changed before ping with the simulated sensor entity."""
    engine = Engine(ProjectStore.default("."))
    example = cast(AppExample2, await engine.register_app("example2", AppExample2))
    observer = cast(ObserverApp, await engine.register_app("observer", ObserverApp))
    run_task = asyncio.create_task(engine.run_engine())
    AppExample2.on_sensor(example, {})
    await asyncio.sleep(0.05)
    await engine.stop_engine()
    await run_task
    self.assertIsNotNone(example.ctx.state["hass"])
    self.assertEqual([name for name, _ in observer.events], ["state_changed", "ping"])
    self.assertEqual(observer.events[1][1]["state"]["entity_id"], "sensor.temp")


if __name__ == "__main__":
  unittest.main()
