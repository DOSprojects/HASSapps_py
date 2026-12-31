"""Engine health and supervision tests.

Verify callback statistics, stalled-app restarts, stop timeouts, automatic health checks, and health commands with test applications.
"""

import asyncio
import unittest
from functools import partial

from core import App, AppConfig, AppLockTimeout, Engine, ProjectStore, TrigEvent


def _on_ping(app: App, data: dict[str, object], name: str) -> None:
  """Accept a ping event; used as the wrapped function of a partial callback."""


class HealthApp(App):
  """Minimal app whose startup count exposes health-supervisor restarts."""

  starts = 0

  @classmethod
  def app_config(cls) -> AppConfig:
    """Return a short heartbeat timeout for restart detection."""
    return AppConfig(heartbeat_timeout=0.01)

  def initialize(self) -> None:
    """Record each app startup for supervisor assertions."""
    type(self).starts += 1


class BlockingApp(App):
  """App with a blocking event callback for stop-timeout coverage."""

  @classmethod
  def app_config(cls) -> AppConfig:
    """Return default callback settings for the blocking app."""
    return AppConfig()

  def initialize(self) -> None:
    """Register the blocking callback trigger."""
    self.add_handle("block", TrigEvent("block"), BlockingApp.block)

  def block(self, data: dict[str, object]) -> None:
    """Block long enough to exercise stop-timeout handling."""
    import time

    time.sleep(0.2)


class HealthTests(unittest.IsolatedAsyncioTestCase):
  """Verify callback health accounting and application restart supervision."""

  async def test_callback_stats_are_recorded(self) -> None:
    """Verify an event callback increments application success and trigger run statistics."""
    engine = Engine(ProjectStore.default("."))
    await engine.register_app("health", HealthApp)
    engine.bus.add_listener("health", TrigEvent("ping"), lambda _, __: None)
    run_task = asyncio.create_task(engine.run_engine())
    engine.fire_event("ping")
    await asyncio.sleep(0.05)
    snapshot = engine.health_snapshot()
    await engine.stop_engine()
    await run_task
    self.assertEqual(snapshot["apps"][0]["ok"], 1)
    self.assertEqual(snapshot["triggers"][0]["run"], 1)

  async def test_partial_callback_stats_use_wrapped_function_name(self) -> None:
    """Verify a ``functools.partial`` callback is recorded under the wrapped function name instead of failing."""
    engine = Engine(ProjectStore.default("."))
    await engine.register_app("health", HealthApp)
    engine.bus.add_listener("health", TrigEvent("ping"), partial(_on_ping, name="x"))
    run_task = asyncio.create_task(engine.run_engine())
    engine.fire_event("ping")
    await asyncio.sleep(0.05)
    snapshot = engine.health_snapshot()
    await engine.stop_engine()
    await run_task
    self.assertEqual(snapshot["apps"][0]["ok"], 1)
    self.assertEqual(snapshot["triggers"][0]["name"], _on_ping.__qualname__)

  async def test_stalled_app_restarts(self) -> None:
    """Verify a heartbeat timeout restarts the app and records one supervisor restart."""
    config = {
      "engine": {
        "app_dir": "apps",
        "integration_dir": "integrations",
        "module_dir": "modules",
        "supervisor": {"restart_delay": 0, "restart_throttle": 2, "restart_max": 10},
      },
    }
    engine = Engine(ProjectStore.from_config(".", config, {}))
    HealthApp.starts = 0
    await engine.register_app("health", HealthApp)
    await asyncio.sleep(0.03)
    await engine.check_health()
    self.assertEqual(HealthApp.starts, 2)
    self.assertEqual(engine.apps["health"].stats.restarts, 1)
    self.assertEqual(engine.apps["health"].stats.status, "running")
    await engine.stop_engine()

  async def test_stop_timeout_reports_blocking_callback(self) -> None:
    """Verify stopping during a blocking callback reports an app-lock timeout before cleanup completes."""
    engine = Engine(ProjectStore.default("."))
    app = await engine.register_app("blocking", BlockingApp)
    run_task = asyncio.create_task(engine.run_engine())
    engine.fire_event("block")
    await asyncio.sleep(0.03)
    with self.assertRaises(AppLockTimeout):
      await engine.stop_app("blocking", timeout=0.01)
    await asyncio.sleep(0.25)
    await engine.stop_engine()
    await run_task
    self.assertFalse(app.ctx.active)

  async def test_run_starts_automatic_health_loop(self) -> None:
    """Verify the engine run loop automatically performs repeated health checks."""
    config = {
      "engine": {
        "app_dir": "apps",
        "integration_dir": "integrations",
        "module_dir": "modules",
        "supervisor": {"scheduler_interval": 0.01, "restart_delay": 0, "restart_max": 10},
      },
    }
    engine = Engine(ProjectStore.from_config(".", config, {}))
    HealthApp.starts = 0
    await engine.register_app("health", HealthApp)
    run_task = asyncio.create_task(engine.run_engine())
    await asyncio.sleep(0.06)
    await engine.stop_engine()
    await run_task
    self.assertGreater(HealthApp.starts, 1)

  async def test_health_commands_and_hooks(self) -> None:
    """Verify health snapshot and restart commands work and invoke registered hooks."""
    engine = Engine(ProjectStore.default("."))
    HealthApp.starts = 0
    await engine.register_app("health", HealthApp)
    seen = []
    engine.add_health_hook("test", lambda _, snapshot: seen.append(snapshot["live"]))
    snapshot = await engine.health_command("health:snapshot")
    assert snapshot is not None
    self.assertEqual(snapshot["name"], "health")
    await asyncio.sleep(0)
    self.assertTrue(engine.health_snapshot()["apps"])
    await engine.health_command("health:restart")
    self.assertEqual(HealthApp.starts, 2)
    await engine.stop_engine()


if __name__ == "__main__":
  unittest.main()
