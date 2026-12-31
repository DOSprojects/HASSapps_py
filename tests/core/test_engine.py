"""Engine lifecycle and callback dispatch tests.

Use a recording application to verify event handling, triggers, and shutdown.
"""

import asyncio
import datetime as dt
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from core import App, AppConfig, Engine, ProjectStore, StopType, TrigDaily, TrigEvent, TrigState
from core.engine_services.event_bus import EngineEvent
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
    listener_id = engine.bus.add_listener("recording", TrigEvent("ping"), lambda _, data: received.append(data))
    run_task = asyncio.create_task(engine.run_engine())
    engine.fire_event("ping", {"value": 1})
    await asyncio.sleep(0.05)
    await engine.stop_engine()
    await run_task
    self.assertIsNotNone(app.ctx)
    self.assertEqual(received, [{"value": 1}])
    self.assertEqual(RecordingApp.initialized, 1)
    self.assertEqual(RecordingApp.terminated, 1)
    engine.bus.remove_listener(listener_id)

  async def test_async_callback_runs(self) -> None:
    """Verify an asynchronous event callback runs and receives the dispatched payload."""
    engine = Engine(ProjectStore.default("."))
    await engine.register_app("recording", RecordingApp)
    received: list[dict[str, object]] = []

    async def on_ping(_, data: dict[str, object]) -> None:
      await asyncio.sleep(0)
      received.append(data)

    engine.bus.add_listener("recording", TrigEvent("ping"), on_ping)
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

    engine.bus.add_listener("recording", TrigEvent("stop"), callback)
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

    engine.bus.add_listener("recording", TrigEvent("hang"), hang)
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

  async def test_app_yaml_merges_over_default_settings(self) -> None:
    """Verify the sibling YAML overrides nested defaults key by key and replaces lists, and a typo is refused."""
    class TunedApp(RecordingApp):
      @classmethod
      def app_config(cls) -> AppConfig:
        return AppConfig(settings={"interval": 60, "loops": ["fast", "slow"], "limits": {"low": 1, "high": 2}})

    with tempfile.TemporaryDirectory() as directory:
      file = Path(directory) / "tuned.py"
      file.with_suffix(".yaml").write_text("interval: 30\nloops: [fast]\nlimits: {high: 5}\n", encoding="utf-8")
      engine = Engine(ProjectStore.default("."))
      config = await engine._app_config(TunedApp, file)
      self.assertEqual(config.settings, {"interval": 30, "loops": ["fast"], "limits": {"low": 1, "high": 5}})
      file.with_suffix(".yaml").write_text("intervall: 30\n", encoding="utf-8")
      with self.assertRaisesRegex(ValueError, "Unknown settings in tuned.yaml: intervall"):
        await engine.register_app("tuned", TunedApp, file=file)
      self.assertNotIn("tuned", engine.apps)
      file.with_suffix(".yaml").write_text("limits: 3\n", encoding="utf-8")
      with self.assertRaisesRegex(ValueError, "limits must be a mapping"):
        await engine._app_config(TunedApp, file)

  async def test_app_yaml_resolves_secret_references(self) -> None:
    """Verify a secret reference in the sibling YAML is replaced, and a missing secret is named without a value."""
    class KeyedApp(RecordingApp):
      @classmethod
      def app_config(cls) -> AppConfig:
        return AppConfig(settings={"token": "", "api": {"key": None}})

    with tempfile.TemporaryDirectory() as directory:
      file = Path(directory) / "keyed.py"
      file.with_suffix(".yaml").write_text("token: {secret: tok}\napi: {key: {secret: tok}}\n", encoding="utf-8")
      store = replace(ProjectStore.default("."), secrets={"tok": "s3cret"})
      config = await Engine(store)._app_config(KeyedApp, file)
      self.assertEqual(config.settings, {"token": "s3cret", "api": {"key": "s3cret"}})
      with self.assertRaisesRegex(ValueError, "keyed.yaml: Secret 'tok' is not configured"):
        await Engine(replace(ProjectStore.default("."), secrets={}))._app_config(KeyedApp, file)

  async def test_app_without_yaml_keeps_default_settings(self) -> None:
    """Verify an app with no sibling YAML file and an app without a source file keep their code settings."""
    engine = Engine(ProjectStore.default("."))
    with tempfile.TemporaryDirectory() as directory:
      self.assertEqual((await engine._app_config(RecordingApp, Path(directory) / "none.py")).settings, {"name": "recording"})
    self.assertEqual((await engine._app_config(RecordingApp, None)).settings, {"name": "recording"})

  def test_yaml_change_is_seen_by_the_watcher(self) -> None:
    """Verify the modification record changes when the sibling YAML appears or is removed."""
    engine = Engine(ProjectStore.default("."))
    with tempfile.TemporaryDirectory() as directory:
      file = Path(directory) / "watched.py"
      file.write_text("", encoding="utf-8")
      without = engine._reload.app_modified(file)
      file.with_suffix(".yaml").write_text("a: 1\n", encoding="utf-8")
      self.assertNotEqual(engine._reload.app_modified(file), without)
      self.assertIsNone(without[1])

  async def test_bus_min_interval_drops_fast_state_changes(self) -> None:
    """Verify a state trigger with ``min_interval`` accepts one change, drops the next, and a non-matching value does not use the interval."""
    engine = Engine(ProjectStore.default("."))
    await engine.register_app("recording", RecordingApp)
    engine.bus.add_listener("recording", TrigState("sensor.a", new="on", min_interval=60), lambda *_: None)
    change = lambda new: EngineEvent("state_changed", {"entity": "sensor.a", "new": new})  # noqa: E731
    self.assertEqual(engine.bus.matching(change("off")), [])
    self.assertEqual(len(engine.bus.matching(change("on"))), 1)
    self.assertEqual(engine.bus.matching(change("on")), [])
    self.assertEqual(engine.bus.matching(EngineEvent("state_changed", {"entity": "sensor.b", "new": "on"})), [])

  async def test_bus_listener_removal_and_unknown_app(self) -> None:
    """Verify listeners of a stopped app are removed and a listener for an unknown app is refused."""
    engine = Engine(ProjectStore.default("."))
    await engine.register_app("recording", RecordingApp)
    engine.bus.add_listener("recording", TrigEvent("ping"), lambda *_: None)
    self.assertEqual(len(engine.bus.matching(EngineEvent("ping", {}))), 1)
    engine.bus.remove_app_listeners("recording")
    self.assertEqual(engine.bus.matching(EngineEvent("ping", {})), [])
    with self.assertRaisesRegex(RuntimeError, "App 'ghost' is not running"):
      engine.bus.add_listener("ghost", TrigEvent("ping"), lambda *_: None)

  async def test_shutdown_cancels_callback_after_grace_and_drains(self) -> None:
    """Verify shutdown cancels a callback that outlives the grace period, then leaves no callback task behind."""
    store = replace(ProjectStore.default("."), config={"engine": {"supervisor": {"shutdown_grace": 0.1, "shutdown_timeout": 3}}})
    engine = Engine(store)
    await engine.register_app("recording", RecordingApp)
    state = {"started": False, "cancelled": False}

    async def slow(_app: object, _data: dict[str, object]) -> None:
      state["started"] = True
      try:
        await asyncio.sleep(10)
      except asyncio.CancelledError:
        state["cancelled"] = True
        raise

    engine.bus.add_listener("recording", TrigEvent("slow"), slow)
    run_task = asyncio.create_task(engine.run_engine())
    engine.fire_event("slow")
    await asyncio.sleep(0.05)
    self.assertTrue(state["started"])
    started = asyncio.get_running_loop().time()
    await engine.stop_engine()
    await run_task
    self.assertLess(asyncio.get_running_loop().time() - started, 2)
    self.assertTrue(state["cancelled"])
    self.assertFalse(engine._dispatcher._tasks)
    self.assertEqual(RecordingApp.terminated, 1)

  async def test_callback_trace_is_one_key_value_line(self) -> None:
    """Verify each callback writes one key=value line, with the error quoted on a failure."""
    engine = Engine(ProjectStore.default("."))
    await engine.register_app("recording", RecordingApp)

    async def good(_app: object, _data: dict[str, object]) -> None:
      return None

    async def bad(_app: object, _data: dict[str, object]) -> None:
      raise ValueError("no good")

    engine.bus.add_listener("recording", TrigEvent("good"), good)
    engine.bus.add_listener("recording", TrigEvent("bad"), bad)
    run_task = asyncio.create_task(engine.run_engine())
    with self.assertLogs("hassapps.engine.runtime", level="DEBUG") as logs:
      engine.fire_event("good")
      engine.fire_event("bad")
      await asyncio.sleep(0.1)
    await engine.stop_engine()
    await run_task
    lines = sorted(record.getMessage() for record in logs.records)
    self.assertRegex(lines[0], r"^callback app=recording cb=\S*bad status=failed ms=\d+( queued=\d+ wait=\d+)? error=\"ValueError: no good\"$")
    self.assertRegex(lines[1], r"^callback app=recording cb=\S*good status=ok ms=\d+( queued=\d+ wait=\d+)?$")

  async def test_runtime_log_warns_on_slow_and_dropped_callbacks(self) -> None:
    """Verify a slow callback and a callback dropped by the queue limit are warnings of the runtime log."""
    store = replace(ProjectStore.default("."), config={"engine": {"max_queued_per_app": 1, "slow_callback_ms": 10}})
    engine = Engine(store)
    await engine.register_app("recording", RecordingApp)

    async def slow(_app: object, _data: dict[str, object]) -> None:
      await asyncio.sleep(0.05)

    engine.bus.add_listener("recording", TrigEvent("slow"), slow)
    run_task = asyncio.create_task(engine.run_engine())
    with self.assertLogs("hassapps.engine.runtime", level="WARNING") as logs:
      engine.fire_event("slow")
      engine.fire_event("slow")
      await asyncio.sleep(0.15)
    await engine.stop_engine()
    await run_task
    lines = sorted(record.getMessage() for record in logs.records)
    self.assertRegex(lines[0], r"^callback app=recording cb=\S*slow status=dropped queued=1 limit=1$")
    self.assertRegex(lines[1], r"^callback app=recording cb=\S*slow status=slow ms=\d+$")


if __name__ == "__main__":
  unittest.main()
