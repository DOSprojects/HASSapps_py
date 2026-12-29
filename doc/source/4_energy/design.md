# Design rationale

This page explains why the energy module is built the way it is. The behavior itself is described in [Concepts](concepts.md), [Sequencer](sequencer.md) and [Configuration](configuration.md).

## Small rules, one clock

A rule is a small step with one job. Rules do not call each other. A rule writes its result to a shared store under the quantity it provides, and a rule that needs that result names the quantity as an input. One base tick drives everything: on every tick the phases run in a fixed order (calculators, arbitrators, actors), and a rule takes part only when its `n_ticks` matches.

This keeps every rule testable with a fake context, lets the order follow from the declared inputs, and makes a decision traceable: each result carries the tick and timestamp it was made in.

## Why the roles are separate

| Role | Why it is separate |
|---|---|
| Calculator | Derives values from values and has no side effects, so it can run often and be replaced freely. |
| Arbitrator | Decides between wishes. Each one works on the result of the previous one, so the last one is the single place where a safety limit can veto or clamp. |
| Actor | The only role that changes the outside world. It can be switched to observe mode and only log. |

The separation gives one safe path to the devices: a commanding actor may read only the last arbitrator, so no command can bypass the safeguard. A reporting actor only publishes values and may read a calculator directly.

## Quantities instead of rule names

A rule reads a quantity, not a producer. Replacing or renaming a producer does not touch its readers when the new rule provides the same quantity. Each quantity has exactly one provider. The shape of a quantity stays a contract between its producer and its readers, documented with the producer.

Startup rejects an unknown quantity, a second provider, a switched-off provider, an input cycle and an input from a later phase. All problems are collected and reported together, so a configuration is fixed in one round.

## Why all rules live in one app

All rules run inside the one controller app: one context, one app lock, one health record and one settings file. This was chosen over one runtime app per rule because:

- the controller can validate the whole configuration at startup;
- there is one topology model and one tick, so every rule sees the same instant;
- there is a single settings file.

The consequences are:

- the callbacks of all rules are serialized by the one app lock and share one bounded queue;
- a restart of the controller restarts every rule.

A rule should move to its own app only if a slow rule causes dropped ticks in the shared queue, or if the safeguard must survive a failure of the rest of the chain. To keep this possible, a rule uses only its context, its settings, its inputs and the result store. It never touches the controller or another rule.

## Time and age

- A rule computes from the tick counter, never from the number of ticks it has seen, so a dropped tick never shifts its rhythm.
- A reading rule uses the latest stored result of a slower rule. A result older than its maximum age counts as missing: by default twice the period of its producer. What a missing input means is the reading rule's own policy: skip, hold the last decision, or fall back to a safe value.
- A decision may combine a current peak with an older forecast. The age of each result shows it.

## Slow work stays out of the phases

A phase holds the app lock, so a slow call in a phase would delay the safeguard. Slow producers, such as a forecast fetched over the network, are therefore free-timed calculators: they start their work as independent work and return at once, never overlap with themselves, have their own timeout and are cancelled at shutdown. Arbitrators and actors are tick-driven only, because they are the control path and must run in order. See [Concepts](concepts.md).

## Failure favors doing nothing

A rule that fails is logged and counted in the health data, and the tick goes on with its previous result, which ages. If the safeguard fails, the actors see only an old decision and do nothing. A missing input stops a rule quietly instead of guessing. See [Sequencer](sequencer.md).

## Settings belong to their rule

The topology describes only the device tree and its data sources. Everything that belongs to one rule, such as the quarter-peak settings of a device, lives in that rule's `settings`, keyed by device id, and is checked by that rule. A rule rejects setting keys it does not know. `mode: off` skips a rule without deleting it.
