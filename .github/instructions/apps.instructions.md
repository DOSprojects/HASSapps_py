---
applyTo: "project/apps/**"
---

# Applications

## Structure and state

- An application subclasses `App` from `base/core/app_base.py` and implements `initialize` and `terminate`.
- Put settings in `app_config` (a classmethod returning `AppConfig`): timers, entities, limits. List every retry and timeout there; no hidden defaults.
- Read the project location from `self.ctx.engine.store.config["location"]`. A missing key must fail loudly.
- Build values that stay the same for a run once in `initialize` and keep them in `self.ctx.state`.
- Register triggers with `self.add_handle(key, trigger, callback)`. Handles are cancelled on stop and reload.

## Callbacks

- A callback is either `async def callback(app, data)` or a plain `def callback(app, data)`. Plain functions run in the shared worker pool.
- The per-application lock stays held for the whole callback, including awaited requests. Do not hold state across callbacks without it.
- Do not block in an `async def` callback. Use async clients, or `asyncio.to_thread()` for blocking libraries.
- A callback must end in bounded time; give every network call an explicit timeout.
- Call `self.heartbeat()` in long-running work so the health monitor does not flag the app as hung.

## Errors and logging

- Let unexpected exceptions propagate to the dispatcher; it logs them with the app name and updates the health counters. Catch only what you handle.
- Use the app logger from the context. Never log secrets or tokens.

## Files

- Open log files for every message instead of keeping a handle open, so external edits or truncation do not corrupt the file.
