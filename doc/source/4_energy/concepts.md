# Concepts

## Rules and roles

A **rule** is a step: a class with a `_run(self, state)` method (sync or async) that receives the `PipelineState` of the tick; the sequencer calls it through `execute`. There are three roles, each with its own section in the settings file:

| Role | Job |
|---|---|
| calculator | Derives values from values, for example the predicted quarter peak, and stores the result. |
| arbitrator | Decides. Arbitrators form a chain: each works on the result of the one before it, and the last one is the safeguard. |
| actor | Carries a result out: writes a Home Assistant sensor or fires a device command event. |

Rules never call each other. A rule writes its result to the shared **result store** and names what it reads as `input`.

## The tick

One timer fires every `tick_seconds`. Each firing is a tick with a counter and a timestamp. On a tick the sequencer (see [The sequencer](sequencer.md)) runs three phases in fixed order:

```text
tick ─► calculators ─► arbitrators ─► actors
        (derive)       (decide)       (carry out)
```

Inside a phase the rules run in input order, so a rule always runs after the rules it reads. A rule states how it is timed with `n_ticks` or `n_seconds` (one is required). A rule takes part in a tick only when `counter % n_ticks == 0`. A fast calculator has `n_ticks: 1`; a slow one or a Home Assistant writer can use `n_ticks: 12` (once a minute at a 5 s tick). The rule works from the counter, never from the number of ticks it has seen, so a dropped tick never shifts its rhythm.

## Quantities and inputs

A rule **provides** exactly one *quantity* (`provides`, required) and **reads** quantities named in `input`. A reader asks for what it needs and not for who makes it, so a producer can be replaced or renamed without touching its readers, as long as the new rule provides the same quantity.

Startup rejects:

- an unknown quantity, or a quantity with two providers;
- a switched-off provider;
- an input cycle, or a rule reading itself;
- an input from a later phase: a calculator reads only calculators, an arbitrator calculators and arbitrators, an actor any role.

All problems are collected and reported together.

## The result store

A stored result is a small frozen record: `value` (a plain dict whose shape the producer owns and documents), `tick` and `at`. The key is the provided quantity.

The age of a result is the current counter minus `tick`. A reader treats a result as **missing** when it is older than `max_age_ticks` (a rule setting; the default is twice the producer's period). What a missing input means is the reader's own policy: skip, hold the last decision, or use a safe value.

## Free-timed calculators

Phase rules never wait for slow I/O, because that would hold the app lock and delay the safeguard. A calculator that has to wait, such as the solar forecast, is driven by an event or by `n_seconds` instead of `n_ticks`. The phases read its latest stored result and apply the age check, so a decision may combine a current peak with an older forecast.

## The safeguard rule

The last arbitrator is the safeguard. A commanding actor (`device_commands`) may read only the last arbitrator, so no command can bypass it. A reporting actor only publishes values and may read a calculator directly. Startup rejects a violation.

## Failure behavior

A rule that fails is logged with the app context and counted in the runtime health data. The tick goes on and the failed rule's previous result ages. If the safeguard fails, the actors see only an old decision and do nothing.

All rules share one app: one lock, one bounded callback queue, one health record. A restart of the controller restarts every rule.
