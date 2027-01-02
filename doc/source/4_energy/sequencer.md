# The sequencer

The sequencer (`energy.sequencer.Sequencer`) is the part of the library that builds the rules and runs them on every tick. The app `energy_controller` owns the clock and the Home Assistant client; the sequencer owns the order, the failure handling and the per-tick state of the rules.

## Building the rules

`Sequencer.build` runs once, in the `initialize` of the controller, after the settings are validated.

1. It creates one shared **result store** and keeps it in the app state of the controller (`ctx.state["results"]`), so it is visible like any other app state. A reload builds a new, empty one.
2. For every enabled rule of the settings it creates the rule object from its registered class (`rule`, looked up in the registry) with the app context, the rule's settings, the topology model, the store and the tick length. A rule that rejects its own settings (an unknown key, a wrong value) raises a `ValueError`.
3. It relies on `Config.parse` for the commanding check (a commanding actor reads only the last arbitrator), so the sequencer only builds rules.
4. All problems of all rules are collected and raised together as one `ValueError`, so you fix the settings in one go.

A rule switched off with `mode: off` is not built at all. A rule in `observe` mode (actors only) is built and runs, but its writes are only logged (see [Configuration](configuration.md)).

## The running order

The settings validation (`Config.parse`) fixes the order once; the sequencer does not sort at run time. The order is:

1. By phase: all calculators, then all arbitrators, then all actors.
2. Inside the list, a rule is placed only after every rule that provides one of its inputs. Rules that do not depend on each other keep the order of the settings file.

A rule that reads a quantity from a later phase, a quantity with no provider, itself, or a cycle, is rejected at startup. Because of this a rule always sees the results that its inputs produced in the same tick.

## What happens on a tick

The controller registers one timer (`TrigEvery`, `tick_seconds`). Each firing calls `Sequencer.run(tick, at)` with the tick counter and the timestamp. The counter starts at 0 and is incremented by the controller, never by the sequencer, so a dropped firing never shifts a rule's rhythm.

```text
run(tick, at)
  state = one PipelineState for the whole tick
  for each rule in running order:
    skip it when tick % n_ticks != 0      (free-timed rules have no n_ticks and are always skipped here)
    rule.execute(tick, at, state)         the rule notes the tick and the run state, resets stop, message and trigger
                                          (the rule name), then calls rule._run(state): sync, or awaited when it is a coroutine
    handle a stop or an error of the rule
```

Everything runs on the event loop of the app, one rule after the other. The whole tick is one callback of the controller app, so it holds the app lock, as every callback of the app does. A rule must therefore be quick and must never wait for slow I/O (see [Concepts](concepts.md)).

### The run state of a tick

The sequencer creates one `PipelineState` per tick and gives it to every rule that runs. It is the same object that steps use, so a rule can run steps on it.

| Field | In the energy sequencer |
|---|---|
| `data` | A dict with the results of this tick so far, by quantity. Each `_store_result` of a rule adds its quantity. It starts empty on every tick. |
| `trigger` | The name of the rule that runs. |
| `stop`, `message` | Reset for every rule; a step run in a section records its outcome here. |
| `logger`, `context` | The app logger and the app state (`ctx.state`). |
| `state` | A scratch dict for one run. |

`state.data` is a view for the tick only. The rules read what other rules produced through the result store (`_read_input` and `_read_inputs_or_stop`), never from `state.data`, so there is one source of truth.

## Handling a stop or an error

A rule that cannot do its work says so by raising `PipelineStop` with a stop type, or the rule has a bug and raises another exception. The sequencer handles it for that rule only; the tick goes on with the next rule, and the failed rule keeps its previous result, which then ages. A rule that runs longer than 30 seconds in one tick is cancelled, logged as an error and counted as a failure, so one hung rule cannot stall the other rules.

Each tick-driven rule has the health link `energy:<rule>`. A run that ends without error reports `ok`; an exception, a timeout or an `ERROR` stop reports `fail` with the message. A `SOFT` or `SILENT` stop reports nothing, so a rule that keeps stopping for lack of input turns `stale` after five periods of the rule (`n_ticks` times the base tick).

| What the rule raises | Logged | Counted in `failures` |
|---|---|---|
| `PipelineStop` type `ERROR` | error | yes |
| `PipelineStop` type `SOFT` | info | no |
| `PipelineStop` type `SILENT` | debug | no |
| `PipelineStop` type `SPAWN` | not at all | no |
| Any other exception | error with the stack trace | yes |

Most rules use `SILENT` through `_read_inputs_or_stop`: when an input has no current result, the rule stops quietly and does not publish anything this tick. Switch the logger of the app to debug to see these lines (`<rule> stopped in tick N: no current result of ...`).

`Sequencer.failures` is a dict with the number of failed runs per rule name.

## Stores and ages

The sequencer itself does not read or write results. A rule writes its result with `_store_result` (which also adds it to `state.data`) and reads its inputs with `_read_input` or `_read_inputs_or_stop`. Both use the shared store:

- A stored result has `value`, `tick` and `at` and a time to live of twice the producer's period.
- A reader treats a result as missing when `tick - result.tick` is above the reader's `max_age_ticks` setting, or above that time to live when the setting is not set.

See [Concepts](concepts.md) for the full story of quantities and ages.

## Events and free-timed rules

Not every rule is driven by the tick:

- A rule with `n_seconds` has no `n_ticks`, so the tick loop skips it. It runs when something else calls it, usually an event. No timer starts it by itself yet (see below).
- A rule that sets `event` listens to a named event of the event bus. `Sequencer.event_rules()` returns these rules by event name. At startup the controller registers one `TrigEvent` handle per event name, and its callback calls `rule.on_event(payload)` for each rule that listens.
- A rule that sets `entity` subscribes to a `mem` tag. `Sequencer.state_rules()` returns these rules by tag, the controller registers one `TrigState` handle per tag, and its callback calls `rule.on_event(new_value)`.

The solar forecast works like this: the weather app fires an event with the cloud forecast, and the rule keeps the payload. Its result is stored by the next tick, or when the rule puts it, and the other rules read it with the usual age check.

### Why `n_seconds` exists

A tick runs every rule in sequence inside one callback, which holds the app lock. A calculator that has to wait, such as one that fetches prices or weather over HTTP, would stall that tick and delay the safeguard and the actors. Such a calculator must therefore run outside the tick, on its own period, and leave its result in the store. The phases then only read the stored result and apply the usual age check, so a decision may combine a current peak with an older value.

`n_seconds` is how a calculator declares this in the configuration. The key means "free-timed": the tick loop skips the rule, and its period is `n_seconds`, which also sets the time to live of its result (twice the period). It is one of `n_ticks` or `n_seconds`, never both, and only for calculators, because arbitrators and actors must stay in the tick.

Current state: no shipped rule uses it, and no timer starts a free-timed rule yet. A rule with `n_seconds` runs only when something else calls it, usually an event. An example of the wanted use is a calculator with `n_seconds: 900` that fetches data every fifteen minutes. When the first such calculator is added, the controller must also start a repeating timer for it, as for event rules, and a test must cover that timer.

## What the sequencer does not do

- It does not retry a failed rule within the same tick.
- It does not run rules in parallel; one tick is one sequence.
- It does not call a rule that is switched off, and it does not know about Home Assistant. Rules reach Home Assistant through `ctx.state["hass"]` and `ctx.fire_event`. Each writing actor checks its own `observe` flag and logs instead of writing.
- It does not restart anything. The restart supervision belongs to the controller app, and a restart of the controller restarts every rule.
