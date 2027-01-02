"""Trigger and task lifecycle tests.

Verify event, delayed, repeating, task, and absolute triggers using an in-memory Engine and TriggerApp.
"""

import asyncio
import datetime as dt
import unittest

from core import App, Engine, ProjectStore, TrigAfter, TrigAt, TrigEvent, TrigEvery, TrigTask, cancellable_sleep, iscancelled


class TriggerApp(App):
  """Provide the minimal application type used by trigger lifecycle tests."""


class TriggerTests(unittest.IsolatedAsyncioTestCase):
  """Verify trigger handles dispatch callbacks and cleanly cancel their work."""

  async def asyncSetUp(self) -> None:
    """Create and start an Engine with one registered TriggerApp."""
    self.engine = Engine(ProjectStore.default("."))
    self.app = await self.engine.register_app("trigger", TriggerApp)
    self.run_task = asyncio.create_task(self.engine.run_engine())

  async def asyncTearDown(self) -> None:
    """Stop the Engine and await its run task after each trigger test."""
    await self.engine.stop_engine()
    await self.run_task

  async def test_event_handle_dispatches_and_can_be_deleted(self) -> None:
    """Verify an event handle receives one event and stops after deletion."""
    received: list[dict[str, object]] = []
    self.app.add_handle("ping", TrigEvent("ping"), lambda _, data: received.append(data))
    self.engine.fire_event("ping", {"value": 1})
    await asyncio.sleep(0.05)
    self.app.delete_handle("ping")
    self.engine.fire_event("ping", {"value": 2})
    await asyncio.sleep(0.05)
    self.assertEqual(received, [{"value": 1}])

  async def test_after_handle_runs_once(self) -> None:
    """Verify a delayed trigger invokes its callback exactly once."""
    calls = 0

    def callback(_, __):
      """Count one delayed or repeating trigger callback."""
      nonlocal calls
      calls += 1

    self.app.add_handle("once", TrigAfter(0.01), callback)
    await asyncio.sleep(0.08)
    self.assertEqual(calls, 1)

  async def test_repeating_handle_can_be_cancelled(self) -> None:
    """Verify a repeating trigger runs before deletion and not after cancellation."""
    calls = 0

    def callback(_, __):
      """Count each repeating trigger callback until cancellation."""
      nonlocal calls
      calls += 1

    self.app.add_handle("repeat", TrigEvery(0.01, 0.02), callback)
    await asyncio.sleep(0.08)
    self.app.delete_handle("repeat")
    await asyncio.sleep(0.05)
    count_after_cancel = calls
    await asyncio.sleep(0.05)
    self.assertGreaterEqual(count_after_cancel, 2)
    self.assertEqual(calls, count_after_cancel)

  async def test_task_handle_can_be_cancelled(self) -> None:
    """Verify deleting a task handle signals cancellation to its running callback."""
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def callback(_, data):
      """Signal start, then wait for the task handle cancellation event."""
      started.set()
      while not data["cancel"].is_set():  # noqa: ASYNC110
        await asyncio.sleep(0.01)
      stopped.set()

    self.app.add_handle("task", TrigTask(), callback)
    await asyncio.wait_for(started.wait(), 0.2)
    self.app.delete_handle("task")
    await asyncio.wait_for(stopped.wait(), 0.2)

  async def test_a_failing_task_callback_is_logged(self) -> None:
    """Verify an exception that ends a task callback is logged and not lost."""

    async def callback(_, __):
      """Fail at once."""
      raise RuntimeError("task boom")

    with self.assertLogs(self.app.ctx.logger or self.engine.runtime.logger, level="ERROR") as logs:
      self.app.add_handle("task", TrigTask(), callback)
      await asyncio.sleep(0.05)
    self.assertIn("task boom", "\n".join(logs.output))

  async def test_task_helpers_report_cancellation(self) -> None:
    """Verify iscancelled and cancellable_sleep observe a task cancellation event."""
    data = {"cancel": asyncio.Event()}
    self.assertFalse(iscancelled(data))
    data["cancel"].set()
    self.assertTrue(iscancelled(data))
    self.assertFalse(await cancellable_sleep(data, 0.1))

  async def test_absolute_trigger_runs(self) -> None:
    """Verify an aware absolute trigger fires once at its scheduled UTC time."""
    calls = 0
    target = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=0.05)

    def callback(_, __):
      """Count the aware absolute trigger callback."""
      nonlocal calls
      calls += 1

    self.app.add_handle("at", TrigAt(target), callback)
    await asyncio.sleep(0.15)
    self.assertEqual(calls, 1)

  async def test_naive_absolute_trigger_uses_project_timezone(self) -> None:
    """Verify a naive absolute trigger uses the project timezone and fires once."""
    calls = 0
    target = dt.datetime.now(dt.UTC).replace(tzinfo=None) + dt.timedelta(seconds=0.05)

    def callback(_, __):
      """Count the naive absolute trigger callback."""
      nonlocal calls
      calls += 1

    self.app.add_handle("at-local", TrigAt(target), callback)
    await asyncio.sleep(0.15)
    self.assertEqual(calls, 1)


if __name__ == "__main__":
  unittest.main()
