---
applyTo: "project/apps/**"
---

# Applications

## Structure and state

- An application subclasses `App` from `base/core/app.py` and implements `initialize` and `terminate`.
- Put settings in `app_config` (a classmethod returning `AppConfig`): timers, entities, limits. List every retry and timeout there; no hidden defaults.
- Read the project location from `self.ctx.engine.store.config["location"]`. A missing key must fail loudly.
- Build values that stay the same for a run once in `initialize` and keep them in `self.ctx.state`.
- Register triggers with `self.add_handle(key, trigger, callback)`. Handles are cancelled on stop and reload.

## Callbacks

- A callback is a method of the app class, either `async def on_x(self, data)` or a plain `def on_x(self, data)`. Register it as `AppClass.on_x`; the engine calls it with the app as first argument. Plain methods run in the shared worker pool.
- Put no function at module level in an app file. Helpers are methods (`self`), `@staticmethod` or `@classmethod`.
- The per-application lock stays held for the whole callback, including awaited requests. Do not hold state across callbacks without it.
- Do not block in an `async def` callback. Use async clients, or `asyncio.to_thread()` for blocking libraries.
- A callback must end in bounded time; give every network call an explicit timeout.
- Call `self.heartbeat()` in long-running work so the health monitor does not flag the app as hung.

## Docstrings

- An app has a module docstring (summary, then `Settings:`, `Events:` and `Behavior:` where they apply) and a docstring on every method, following `copilot-instructions.md`. The settings it lists are the keys of `app_config` and its YAML file.

## Errors and logging

- Let unexpected exceptions propagate to the dispatcher; it logs them with the app name and updates the health counters. Catch only what you handle.
- Use the app logger from the context. Never log secrets or tokens.

## Entities and steps

- Read and write entity states with `self.entities` (the `Entities` router), not with `ctx.state["hass"]` or `ctx.state["mem"]` directly.
- Call the entity pipeline steps with the module prefix: `steps_entities.set_sensor(state, entity_id=...)`. Import the module next to the other `steps_*` modules.
- Put shared parsing, validation and math in `core/utils.py` and `core/utils_time.py`, not in the app.

## Files

- Open log files for every message instead of keeping a handle open, so external edits or truncation do not corrupt the file.
