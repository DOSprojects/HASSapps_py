# The energy controller app

The energy system runs as one app, `AppEnergyController` in `project/apps/a_controller/energy_controller.py`. The app is small on purpose: it owns everything that belongs to an app, and hands the energy work to the library `project/modules/energy`.

| The app owns | The library owns |
|---|---|
| The clock: one timer, `tick_seconds`. | The order and the running of the rules ([the sequencer](sequencer.md)). |
| The settings file and its reload. | The validation of the settings and the topology model. |
| The Home Assistant client and the event bus. | The rules, the result store and the energy calculations. |
| The log file, the app lock, the callback queue and the health record. | |

## Settings

The app is started like any other app, by listing `a_controller/energy_controller.py` under `apps` in `runtime.yaml`. To improve readability the settings are not in the app itself but in a separate file next to it, `energy_controller.yaml`, which overrides the defaults of `app_config` (this is core functionality):

```text
settings:      the tick length (tick_seconds, default 5)
entities:      the runtime setting helpers
calculators:   the calculator rules
arbitrators:   the arbitrator rules
actors:        the actor rules
topology:      the devices and their datasource entities
```

The sections are described in [Configuration](configuration.md). The log goes to `/applog/energy_controller.log` at level `INFO`; the level can be changed live in `runtime.yaml`. Like every app, the controller is reloaded when its file or its yaml file changes.

## Startup

`initialize` runs once when the app starts or reloads, and does four things:

1. **Validate.** `Config.parse` checks the settings and puts the rules in running order. `EnergyModel` builds the topology from them.
2. **Build.** `Sequencer.build` creates the rules (see [the sequencer](sequencer.md)). The model then validates itself against the rules.
3. **Reset the clock.** `ctx.state["tick"]` is set to 0. The tick counter lives in the app state.
4. **Register the triggers.** One handle `tick` on a timer of `tick_seconds`, one handle `event_<name>` for every event that a rule listens to, and one handle `state_<tag>` for every `mem` tag that a rule subscribes to.

A settings error raises a `ValueError` that lists every problem; the app then does not start, and the error is in the log.

## The triggers

| Handle | Trigger | What it does |
|---|---|---|
| `tick` | A timer every `tick_seconds`. | `on_energy_tick` reads and increments the counter in `ctx.state["tick"]`, then calls `sequencer.run(tick, timestamp)` and waits for it. |
| `event_<name>` | A named event on the event bus. | Calls `on_event(payload)` of every rule that listens to that event. |
| `state_<tag>` | A change of a `mem` tag. | Calls `on_event(new_value)` of every rule that subscribes to that tag. |

Both are callbacks of the same app. The runtime therefore runs them one at a time (one app lock) and counts them in the health record of the app: a callback that takes too long, fails or is dropped from the bounded queue shows up there. A tick that is still running is not overlapped by the next one; a tick that has to wait is a slower tick, which the health record shows.

The timestamp that goes to the sequencer is the local time of the app (`ctx.store.local_time`), so every rule of one tick sees the same moment.

## What the rules get from the app

A rule receives the app context (`ctx`) and uses:

- `rule._logger`, the logger of the app, so every rule logs in the log file of the controller with its own name in the message;
- `ctx.state["hass"]`, the Home Assistant client from the app state (a `KeyError` when the integration is not configured). An actor in `observe` mode must not write through it: each writing actor logs its writes instead;
- `ctx.engine.fire_event`, to fire a named event on the event bus (a device command, for example);
- the project store (`ctx.store`) for the local time and the project settings.

## For rule authors

A rule derives from `Rule`. What it can use:

- Hooks to implement: `_run(state)` (the step of the tick, sync or async), `on_event(data)` for event-driven rules, and the class attributes `_SETTINGS`, `commands`, `event` and `entity`.
- Helpers to call: `_store_result` (publish the result), `_read_input` (one input, or None), `_read_all_inputs` (every input that is present) and `_read_inputs_or_stop` (the inputs that are needed, or stop the rule silently).
- Context to read: `_tick`, `_at`, `_settings`, `_model`, `_logger`, and the public `ctx`, `config` and `name`.

An underscore marks what only a rule (a subclass) uses; code outside the rule calls only `execute`, `on_event`, `event`, `entity`, `commands`, `config`, `name` and `ctx`. `_store`, `_max_age`, `_ttl` and `_pipeline` are internal to `Rule` itself; use `_store_result`, `_read_input` and `_read_inputs_or_stop` instead.

## Failure and restart

A failing rule does not stop the app (see [the sequencer](sequencer.md#handling-a-stop-or-an-error)). A failing app, for example one whose callbacks hang, is restarted by the supervision of the runtime with its backoff. A restart builds the rules again and resets the tick counter and all results, so the rules start with empty inputs and stop silently until their inputs have a current result. The state that must survive a restart is stored by the rules themselves, in files below `db_persistent/` (see [Operation](operation.md)).
