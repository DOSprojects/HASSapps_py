# App lifecycle

An app is a Python class extending `App`. The framework owns its lifecycle; app code only supplies configuration, initialization, callbacks and optional resource cleanup.

## App definition

```python
from typing import Any

from core import App, AppConfig, TrigEvery


class Example(App):
  @classmethod
  def app_config(cls) -> AppConfig:
    return AppConfig(log_file="/applog/example.log", log_level="INFO")

  def initialize(self) -> None:
    self.add_handle("tick", TrigEvery(1, 30), Example.on_tick)

  def on_tick(self, data: dict[str, Any]) -> None:
    self.logger.info("tick")
```

The constructor receives an `AppContext`, available as `app.ctx`. The context provides:

- `ctx.engine`: the engine that owns the app.
- `ctx.fire_event(name, data)`: publish a named event on the engine event bus.
- `ctx.link`: report the health of an external link of the app (`ctx.link.expect(name, expect_every)`, `ok`, `fail`, ...).
- `ctx.store`: project paths, resolved configuration and secrets.
- `ctx.state`: app-owned mutable state. It starts with a copy of the started integrations (`ctx.state["hass"]`, `ctx.state["mqtt"]`, ...).
- `ctx.handles`: registered trigger handles.
- `ctx.logger`: the per-app logger.
- `ctx.app_lock`: prevents callbacks of one app from overlapping.
- `ctx.config`: the `AppConfig` of the app type.

`AppConfig` holds the log file, log level, log size and generations, the health timeouts `heartbeat_timeout` and `lastrun_timeout` (seconds, `0` is off), free-form `settings` and `commands`, and the `monitor_prefix`.

## Start

For every `App` subclass defined in a listed file the engine:

1. Reads `app_config()`.
2. Creates an `AppEntry` with the health statistics.
3. Creates an `AppContext` with the app logger and the app lock, and the app instance.
4. Calls `initialize()` while holding the app lock. It may be a plain method or a coroutine.
5. Starts all handles registered by `initialize`.

`initialize` should register handles and initialize resources. It should not contain framework startup or shutdown logging.

If `initialize` raises, the app is not registered, its logger is closed and the error is raised to the loader.

## Callback execution

A matching trigger schedules its callback. The callback runs under the app lock, so callbacks of one app never overlap. If callbacks arrive faster than they finish, the pending callbacks are limited by `[engine] max_queued_per_app`; a callback beyond the limit is dropped with a warning.

An app callback receives:

```python
callback(app, data)
```

`data` is an empty dictionary for timers and contains event-specific values for event and state triggers. A callback can be a plain function, which runs in the worker pool, or a coroutine function, which runs on the event loop. Both forms keep the same lock, the same queue limit and the same health accounting.

How a callback ends is counted per app and per callback:

| Stop type | Meaning |
|---|---|
| `ok` | The callback returned normally. |
| `error` | It raised an exception. The exception is logged with the app context. |
| `soft` | A pipeline step stopped the callback on purpose. Logged as info. |
| `silent` | A pipeline step stopped the callback without a log line. |
| `spawn` | The work continues in another task. |

An exception with a `stop_type` attribute, such as `PipelineStop` from the [steps](../modules/steps.md), selects the type. Any other exception is an `error`.

## Stop and reload

Stopping an app:

1. Marks its context inactive, so no new callback starts.
2. Waits for the app lock (with an optional timeout), so a running callback finishes first.
3. Calls the optional `terminate()` hook.
4. Cancels all registered handles.
5. Closes the app logger.

The default `terminate()` does nothing. Define it only to close resources or perform app-specific cleanup.

Reload follows the same stop sequence, loads the app file again, reads `app_config()` again, then creates a fresh app instance and runs `initialize` again. When the new file does not load, the previous class and configuration are kept.

## Hot reload

While the engine runs, a change to an app file is applied without a restart.

A watcher task checks the modification time of every app file and of `runtime.yaml` every `file_watch_interval` seconds (`engine` in `project.yaml`). It is off when the value is `0` or not set. When a file changed, the app of that file is reloaded as described above.

What this means in practice:

- **Only the changed app restarts.** Other apps and the integrations keep running.
- **The running state of the app is lost.** The new instance has a new `AppContext`, so `ctx.state` starts again with the integrations only. Keep values that must survive a reload in Home Assistant or in a file, not in the app.
- **A failure keeps the old behaviour.** When the new file does not load, or `initialize` raises, the error is logged and the watcher tries again at the next change of that file.
- **`runtime.yaml` is watched too.** An app file added to the list is loaded at once. An app removed from the list is stopped and removed.
- **Secrets in the app YAML.** A value in the YAML file next to an app can be `{secret: name}`. It is replaced by the value from `secrets.yaml` when the app is loaded. A name that is not in `secrets.yaml` stops the load with an error that names the YAML file and the secret, never a value.
- **What needs a restart of the process.** Changes to a module, an integration, `project.yaml` or `secrets.yaml`; these are loaded only at startup. A module imported by an app is not reloaded either.

To control an app by hand, fire an `app_control` event with `{"action": "reload", "app": name}`. The actions are `start`, `stop` and `reload`.

## Health supervision

The engine counts how callbacks end and restarts an app that stalls. An app opts in through `AppConfig(heartbeat_timeout=300, lastrun_timeout=600)`: it is restarted when it did not call `app.heartbeat()` or finish a callback for that long. See [Project configuration](../../3_user_project/project-configuration.md) for the supervisor settings.
