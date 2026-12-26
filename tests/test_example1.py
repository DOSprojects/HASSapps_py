"""Example 1 application tests.

Use a fake Home Assistant client and captured application logs.
"""

import logging
import unittest
from typing import Any, cast

from core import Engine, ProjectStore

from project.apps.a_demo.example1 import SENSOR_ID, AppExample1


class FakeHass:
  """Return a fixed temperature state without connecting to Home Assistant."""
  entity_domains = "*"

  def get_state(self, entity_id: str) -> dict[str, Any] | None:
    """Return a Celsius sensor state for the requested entity."""
    return {"entity_id": entity_id, "state": "21.5", "attributes": {"unit": "C"}}


class Example1Tests(unittest.IsolatedAsyncioTestCase):
  """Verify Example 1 registers its triggers and reads from an injected Home Assistant client."""

  async def test_registers_all_basic_triggers(self) -> None:
    """Verify Example 1 registers ping, temperature, repeating-timer, and one-shot handles."""
    engine = Engine(ProjectStore.default("."))
    app = await engine.register_app("example1", AppExample1)
    self.assertEqual(set(app.ctx.handles), {"ping", "temp", "tick", "once"})
    await engine.stop_engine()

  async def test_delayed_callback_uses_injected_home_assistant_client(self) -> None:
    """Verify the one-shot callback reads the injected sensor and logs its entity identifier."""
    engine = Engine(ProjectStore.default("."))
    app = cast(AppExample1, await engine.register_app("example1", AppExample1))
    app.ctx.state["hass"] = FakeHass()
    with self.assertLogs("hassapps.example1", logging.INFO) as logs:
      AppExample1.on_once(app, {})
    self.assertTrue(any(SENSOR_ID in message for message in logs.output))
    await engine.stop_engine()


if __name__ == "__main__":
  unittest.main()
