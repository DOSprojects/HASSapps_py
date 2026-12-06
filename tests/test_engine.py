"""Engine lifecycle and callback dispatch tests.

Use a recording application to verify event handling, triggers, and shutdown.
"""

import asyncio
import datetime as dt
import unittest

from core import App, AppConfig, Engine, ProjectStore, StopType, TrigDaily
from modules.steps.steps_base import PipelineStop
from modules.steps.steps_base import StopType as ProcStopType


class RecordingApp(App):
  """Record initialization and termination so lifecycle calls can be asserted."""

  initialized = 0
  terminated = 0

  @classmethod
  def app_config(cls) -> AppConfig:
    """Return the recording app configuration used by lifecycle tests."""
    return AppConfig(settings={"name": "recording"})

  def initialize(self) -> None:
    """Count each application initialization."""
    type(self).initialized += 1

  def terminate(self) -> None:
    """Count each application termination."""
    type(self).terminated += 1


class EngineTests(unittest.IsolatedAsyncioTestCase):
  """Verify engine registration, event callbacks, trigger timing, and shutdown lifecycle."""

  def setUp(self) -> None:
    """Reset lifecycle counters before each engine test."""
    RecordingApp.initialized = 0
    RecordingApp.terminated = 0

  async def test_register_fire_and_stop_sync_callback(self) -> None:
    """Verify a synchronous event callback receives its payload and the app stops cleanly."""
    engine = Engine(ProjectStore.default("."))
    app = await engine.register_app("recording", RecordingApp)
    received: list[dict[str, object]] = []
    listener_id = engine.add_event_listener("recording", "ping", lambda _, data: received.append(data))
    run_task = asyncio.create_task(engine.run_engine())
    engine.fire_event("ping", {"value": 1})
    await asyncio.sleep(0.05)
    await engine.stop_engine()
    await run_task
    self.assertIsNotNone(app.ctx)
    self.assertEqual(received, [{"value": 1}])
    self.assertEqual(RecordingApp.initialized, 1)
    self.assertEqual(RecordingApp.terminated, 1)
    engine.remove_event_listener(listener_id)

  async def test_async_callback_runs(self) -> None:
    """Verify an asynchronous event callback runs and receives the dispatched payload."""
    engine = Engine(ProjectStore.default("."))
    await engine.register_app("recording", RecordingApp)
    received: list[dict[str, object]] = []

    async def on_ping(_, data: dict[str, object]) -> None:
      await asyncio.sleep(0)
      received.append(data)

    engine.add_event_listener("recording", "ping", on_ping)
    run_task = asyncio.create_task(engine.run_engine())
    engine.fire_event("ping", {"value": 2})
    await asyncio.sleep(0.05)
    await engine.stop_engine()
    await run_task
    self.assertEqual(received, [{"value": 2}])

  async def test_pipeline_stop_is_classified(self) -> None:
    """Verify a silent pipeline stop increments the corresponding callback counter."""
    engine = Engine(ProjectStore.default("."))
    await engine.register_app("recording", RecordingApp)
    run_task = asyncio.create_task(engine.run_engine())

    def callback(_, __):
      """Raise the silent pipeline stop expected by the trigger classification assertion."""
      raise PipelineStop("expected", ProcStopType.SILENT)

    engine.add_event_listener("recording", "stop", callback)
    engine.fire_event("stop")
    await asyncio.sleep(0.05)
    self.assertEqual(engine.apps["recording"].stats.counters[StopType.SILENT], 1)
    await engine.stop_engine()
    await run_task

  async def test_daily_trigger_fires_at_next_occurrence(self) -> None:
    """Verify a daily trigger fires at its next scheduled occurrence with an empty payload."""
    engine = Engine(ProjectStore.default("."))
    app = await engine.register_app("recording", RecordingApp)
    run_task = asyncio.create_task(engine.run_engine())
    received: list[dict[str, object]] = []
    due = (app.ctx.store.local_time.now() + dt.timedelta(seconds=1)).time()
    app.add_handle("daily", TrigDaily(due), lambda _, data: received.append(data))
    await asyncio.sleep(1.6)
    await engine.stop_engine()
    await run_task
    self.assertEqual(received, [{}])

  async def test_stop_cancels_callback_after_grace(self) -> None:
    """Verify shutdown cancels a hung async callback once the grace period expires."""
    store = ProjectStore.default(".")
    store.config.setdefault("engine", {})["supervisor"] = {"shutdown_grace": 0.1}
    engine = Engine(store)
    await engine.register_app("recording", RecordingApp)

    async def hang(_, __) -> None:
      await asyncio.sleep(30)

    engine.add_event_listener("recording", "hang", hang)
    run_task = asyncio.create_task(engine.run_engine())
    engine.fire_event("hang")
    await asyncio.sleep(0.05)
    started = asyncio.get_running_loop().time()
    await engine.stop_engine()
    await run_task
    self.assertLess(asyncio.get_running_loop().time() - started, 2)
    self.assertEqual(RecordingApp.terminated, 1)

  async def test_stop_abandons_hung_terminate(self) -> None:
    """Verify shutdown ends within the shutdown timeout when an app terminate never returns."""

    class HungApp(RecordingApp):
      async def terminate(self) -> None:
        await asyncio.sleep(30)

    store = ProjectStore.default(".")
    store.config.setdefault("engine", {})["supervisor"] = {"shutdown_grace": 0.1, "shutdown_timeout": 0.5}
    engine = Engine(store)
    await engine.register_app("hung", HungApp)
    run_task = asyncio.create_task(engine.run_engine())
    await asyncio.sleep(0.05)
    started = asyncio.get_running_loop().time()
    with self.assertLogs(level="WARNING") as logs:
      await engine.stop_engine()
    await run_task
    self.assertLess(asyncio.get_running_loop().time() - started, 2)
    self.assertTrue(any("abandoned app hung" in line for line in logs.output))


if __name__ == "__main__":
  unittest.main()
