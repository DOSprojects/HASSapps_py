# System overview

HASSapps_PY is a small event-driven runtime. The container owns Python and the framework under `base/`; user code lives under `project/`.

## Runtime layers

```text
base/hassapp.py
  |
  ├── core package (engine, event bus, triggers, health, logging, project store)
  ├── built-in integrations under base/integrations/
  ├── built-in modules under base/modules/
  ├── YAML configuration and secrets
  ├── project integrations under project/integrations/
  ├── project modules under project/modules/
  └── user apps under project/apps/
```

The runtime has four important layers:

1. **Entry point** (`base/hassapp.py`) loads configuration, secrets, modules, integrations and apps.
2. **Project store** resolves paths and secret references.
3. **Engine** owns apps, the event queue, listeners, timers, the health supervisor and file watching.
4. **Apps** register callbacks through handles and keep their own state in `AppContext`.

## Execution model

One `asyncio` event loop runs the engine: timers, event delivery, lifecycle and the asynchronous integrations.

- An **`async def` callback** runs as a task on the event loop.
- A **plain `def` callback** runs in one bounded, shared worker pool (`[engine] worker_count`, default 8), so blocking code never runs on the event loop.
- A **lock per app** keeps the callbacks of one app from overlapping. The lock is held for the complete callback, including awaited network requests. Other apps continue meanwhile.
- A **bounded queue per app** (`[engine] max_queued_per_app`, default 50) limits the pending callbacks. A callback that does not fit is dropped and a warning is logged.

There is never one thread per app.

## Integrations, modules and steps

- An **integration** wraps one external system or protocol (Home Assistant, MQTT, HTTP, Modbus, OAuth2, databases, serial devices). It owns the connection, timeouts, retries and reconnects, and is started before the apps. See [Integrations](../integrations/index.md).
- A **module** is logic without I/O that apps share, such as the `steps` pipeline, the `energy` library, `persist` and `sun`. See [Modules](../modules/index.md).
- A **step** is one small action on a value (read registers, convert, filter, publish). A callback chains steps over one run state, and a step that cannot continue stops its group so one failure does not take down the rest of the callback. The `steps` module is explained completely in [Steps](../modules/steps.md); integrations contribute their own steps (`hass`, `modbus`, `http_call`, `mqtt`).

## Startup sequence

`base/hassapp.py` performs startup in this order:

1. Parse `project/_config/project.yaml`.
2. Parse `project/_config/secrets.yaml`.
3. Resolve values written as `{ secret = "name" }`. A missing secret stops the startup with an explicit error.
4. Create the `ProjectStore`, the main logger and the `Engine`.
5. Import the modules listed in `[modules]`.
6. Start the integrations listed in `[integrations]`, core first and then project, in the listed order. Integrations start before the apps, because apps copy the started integrations into their state at start.
7. Load every app file listed in `runtime.yaml`, construct each app and run its `initialize` method.
8. Start the engine event loop and log `Engine started`.

An app is therefore fully initialized before the event loop begins, but its timers start when each handle is registered during `initialize`.

## Event flow

```text
external source or timer
          |
          v
      event queue
          |
          v
   matching listeners
          |
          v
 callback dispatched as a task (or in the worker pool)
          |
          v
      app logger
```

The engine does not call every app for every event. It compares each event with the registered triggers and dispatches only the matching listeners.

## Shutdown sequence

Send `SIGINT` (`Ctrl+C`) or `SIGTERM` (`docker stop`) to the process. The entry point sets a stop event and then:

1. Stops the health supervisor and the file watcher.
2. Stops every running app: its `terminate` hook, its handles and its logger.
3. Stops the integrations.
4. Wakes the event loop and waits for the callbacks that are still running.
5. Shuts the worker pool down and closes the main logger.

Use `Ctrl+C` for a graceful shutdown. Closing the command window directly can terminate Python before this sequence runs.
