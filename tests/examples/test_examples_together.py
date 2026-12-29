"""Integration tests for the example applications.

Verify event interaction between Example 1 and Example 2 in one engine.
"""

import asyncio
import logging
import unittest
from typing import cast

from core import Engine, ProjectStore

from project.apps.a_demo.example1 import AppExample1
from project.apps.a_demo.example2 import AppExample2


class ExamplesTogetherTests(unittest.IsolatedAsyncioTestCase):
  """Verify Example 2 events are observed and logged by Example 1."""

  async def test_example2_events_reach_example1(self) -> None:
    """Verify Example 2 sensor publication reaches Example 1 as temperature and ping log messages."""
    engine = Engine(ProjectStore.default("."))
    await engine.register_app("example1", AppExample1)
    example2 = cast(AppExample2, await engine.register_app("example2", AppExample2))
    run_task = asyncio.create_task(engine.run_engine())
    with self.assertLogs("hassapps.example1", logging.INFO) as logs:
      AppExample2.on_sensor(example2, {})
      await asyncio.sleep(0.05)
    await engine.stop_engine()
    await run_task
    messages = "\n".join(logs.output)
    self.assertIn("temp", messages)
    self.assertIn("ping", messages)


if __name__ == "__main__":
  unittest.main()
