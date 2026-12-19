# Energy: minimal pluggable design

Status: agreed direction, to be built from scratch in small steps. The current rule, action and runner code is a reference only and will be removed.

## 1. Idea

A rule is any class with `on_<event>(self, data)` methods, shaped like the handlers of an app (for example `AppOpenMeteo.on_weather`). The controller app reads the rules from the `calculators`, `arbitrators` and `actors` sections of its yaml and builds them. One clock, the base tick, drives them: on every tick the controller runs the three phases in a fixed order (all calculators, then all arbitrators, then all actors), and a rule takes part only when its `n_ticks` matches.

Rules do not call each other. A rule writes its result to a shared result store, and a rule that depends on another one names the quantity it needs as an `input` in its yaml entry.

## 2. Terms

"Rule" is the umbrella term. There are three roles, each with its own yaml section:

| Role | Job |
| --- | --- |
| calculator | Derives values from values (for example the quarter-hour peak prediction) and stores a wish. |
| arbitrator | Decides between wishes. There may be several in a chain: each works on the result of the previous one, and the last one is the safeguard. |
| actor | Carries a result out: writes a Home Assistant sensor, calls a service, commands a device. |

## 3. Layers

The runtime (`base/core`) is the base app and is not part of this design. Energy adds only two pieces:

| Piece | Owns |
| --- | --- |
| App (`energy_controller2`) with its yaml | The configuration: `tick_seconds`, `topology`, `calculators`, `arbitrators` and `actors`. It is an `App` subclass: it builds the model and the rules, registers one timer handle for the base tick, and on every tick runs the phases. The runtime does locking, health and logging. |
| Library (`energy`) | Topology model, the `Rule` base class, the result store, the sequencer that runs the phases, and the rules themselves. |

The `Rule` base class does not depend on `App`. It receives the controller's `AppContext` and offers the same `ctx`, `logger` and `hass` as `App`, so a rule reads like any app handler. Rules are testable with a fake context.

All rules run inside the one controller app: one context, one app lock, one health record and one yaml. This is a deliberate choice over one runtime app per rule. It lets the controller validate the whole configuration at startup, keeps one model and one tick, and keeps the single yaml. Consequences:

- Callbacks of all rules are serialized by the one app lock, and they share one bounded queue.
- A restart of the controller restarts every rule.
- Each rule keeps its private state under `ctx.state[<rule name>]`.

Switch a rule to its own `App` only if a slow rule causes dropped ticks in the shared queue, or the safeguard must survive a failure of the rest of the chain. To keep this possible, a rule uses only its `ctx`, its `options`, its inputs and the result store; it never touches the controller or another rule.

## 4. Configuration (first step)

```yaml
tick_seconds: 5          # base tick of the controller clock, in seconds
topology:
  ...                    # device tree and datasources only, copied from the old app without rule settings
calculators:
  measurements:          # reads the Home Assistant values of the topology once per tick
    n_ticks: 1
  quarterpeak_predict:   # instance name; `use` names the registered class and defaults to the key
    use: quarterpeak_predict
    mode: "on"
    n_ticks: 1           # the rule takes part in every n-th base tick
    input: [measurements]
    options:             # settings owned by that rule, per device id
      devices:
        grid: {}         # the rule's own settings for that device
arbitrators:
  quarterpeak_log:       # name of a registered arbitrator
    mode: "on"
    n_ticks: 1
    input: [quarterpeak_predict]
    options: {}
actors:
  quarterpeak_hass:      # name of a registered actor
    mode: "on"
    n_ticks: 1
    input: [quarterpeak_log]
    options: {}
```

Rules for reading it:

- `tick_seconds` is required: a positive number, at least 1.
- `topology` is required. The app only loads the yaml and passes the `topology` dict to `EnergyModel` (`model.py`). The model reads the topology in its constructor and validates it (`validate`), collecting all problems and reporting them together. It validates only the device tree and its sources. The topology holds no rule settings: everything that belongs to one rule (for example the quarter-peak settings of a device) lives in that rule's `options`, keyed by device id, and is checked by that rule.
- `calculators`, `arbitrators` and `actors` are maps from the instance name to `use`, `mode`, `n_ticks`, `input`, `provides` and `options`. All keys are optional except `provides`: `use` defaults to the instance name, `mode` to `on`, `n_ticks` to 1 (a whole number of at least 1), `input` to empty, `options` to empty. `provides` is required. A calculator may have `every_seconds` instead of `n_ticks` (see section 6); both together are a startup error, and arbitrators and actors accept only `n_ticks`. Instance names are unique across all three sections, because `input` refers to them. Several instances may use the same class with different options.
- `use` must name a class in the registry of its section. An unknown name is a startup error that lists the known names.
- A rule rejects option keys it does not know, with an error that names the rule and the keys.
- `mode: off` skips a rule without deleting it. A rule that is named as an input of another rule must not be switched off.
- All problems are collected and reported together at startup, not one at a time.
- `input` lists the quantities this rule reads. A rule provides one quantity, set with the required `provides`, so a reader names what it needs and not who produces it: replacing or renaming a producer does not touch its readers when the new rule provides the same quantity. Each quantity has exactly one provider. Startup rejects an unknown quantity, a second provider, a switched-off provider, an input cycle, and an input in a later phase (a calculator may read only calculators, an arbitrator calculators and arbitrators, an actor any role). The shape of a quantity's value stays a contract between producer and readers, documented in the producer.

## 5. Rule contract

- The constructor receives the controller's `ctx`, its `options`, its `input` names and a handle to the shared model.
- The main method is `on_tick(self, data: dict[str, Any]) -> None` (or `async def`). `data` holds the tick counter and the timestamp. The sequencer calls it only when the counter matches `n_ticks`.
- A rule reads the latest result of its inputs from the result store, and writes its own result there. A stored result is a small frozen record: `value` (a plain dict whose structure the producer owns), `tick` (the counter) and `at` (the timestamp). The key in the store is the quantity the rule provides.
- The age of a result in ticks is the current counter minus `tick`. A reading rule treats a result as missing when its age is above `max_age_ticks`, a rule option that defaults to twice the `n_ticks` of the producer (or twice `every_seconds / tick_seconds` for a free-timed one).
- A rule computes from the tick counter, never from the number of ticks it has seen, so a dropped tick never shifts its rhythm.
- A phase rule never awaits slow I/O (see section 6).
- A rule does not call another rule and does not know which rules exist except its named inputs.

## 6. Clock and phases

- The controller registers one timer handle that fires every `tick_seconds` and starts a tick with a counter and a timestamp.
- The sequencer runs the phases in order: calculators, arbitrators, actors. Inside a phase the rules run in input order, so a rule runs after the rules it reads.
- A rule takes part in a tick only when `counter % n_ticks == 0`. A fast calculator has `n_ticks: 1`, a slow one for example `n_ticks: 12` (once a minute at 5 s). The same option on an actor limits how often it writes.
- A rule that reads the result of a slower rule uses its latest stored result. A result older than the maximum age counts as missing. What a missing input means is the reading rule's own policy: skip, hold the last decision, or a safe value.
- The safeguard is the last arbitrator. It may veto or clamp, for example a command above a hard limit.
- A commanding actor (device command, service call) may read only arbitrators, and only the last one in a chain, so no command bypasses the safeguard. A reporting actor only publishes values (for example a sun prediction) and may read a calculator directly, at that calculator's rhythm. Each actor declares which kind it is with the class attribute `commands`. Startup rejects a violation.
- A rule that fails is logged and counted in the runtime health data, and the tick goes on with its previous result, which ages. If the safeguard fails, the actors see only an old decision and do nothing.
- A slow producer (for example a forecast that fetches over the network) must not run inside a phase, because it would hold the app lock and delay the safeguard. It is a free-timed calculator, described below.

**Two kinds of calculator.**
- A tick-driven calculator has `n_ticks`, runs inside the calculator phase, and must be quick (for example the peak limit and the `measurements` reader, which reads the Home Assistant state cache without waiting).
- A free-timed calculator has `every_seconds` instead. The controller registers its own timer handle for it, and its callback may be long. The callback starts the work as independent work (the runtime's spawn outcome) and returns at once, so the app lock is released and the phases keep running. When the work finishes it writes its result with `tick` and `at` to the store. It never overlaps with itself (a new run is skipped while one is active), has its own timeout, and is cancelled on shutdown. Blocking libraries run through `asyncio.to_thread`, and the store write happens back on the event loop.
- The phases read the latest stored result of a free-timed calculator with the age check above and never wait for it. A decision may therefore combine a fresh peak with an older forecast; the age shows it.
- Arbitrators and actors are tick-driven only, because they are the control path and must run in order.

## 7. First slice

- `measurements` (calculator) reads the Home Assistant values named in the topology once per tick from the integration's state cache (no network call) and stores them as one dict, so every rule sees the same instant. The cache is only as fresh as the websocket, so it also checks the age of each state (`last_updated`) and marks a value that is too old as missing, not only an absent one. State writes are the costly part (queued REST calls), which is why `n_ticks` on actors matters.
- `quarterpeak_predict` (calculator) reads `measurements`, calculates the quarter-hour peak and its prediction on every tick and stores them.
- `quarterpeak_log` (arbitrator, a dummy and the last one, so the safeguard position) reads that result, logs the current and the predicted quarter peak, makes no decision of its own, and stores the result unchanged as its decision.
- `quarterpeak_hass` (actor) reads that decision and writes the sensors.

## 8. Build order

1. Read and validate the config (section 4), with tests.
2. `Rule` base class, result store and the sequencer, with a fake context.
3. `measurements` and `quarterpeak_predict` calculators (done). `measurements` has the option `max_age_seconds` (default: no age check). `quarterpeak_predict` takes `options.devices`, a mapping of device id to its `run`, `predict`, `predict_prev` outputs and optional `energy`, `power`, `tstamp` sources. Its result is `{"peaks": {device id: {...}}}`. Rule classes are listed in `registry.py`. One `quarterpeak_predict` instance serves one or more devices; the yaml uses one instance per device (`quarterpeak_grid`, `quarterpeak_home`), each providing its own quantity. `quarterpeak_log` and `quarterpeak_hass` accept several inputs and merge their `peaks`.
4. `quarterpeak_log` arbitrator.
5. `quarterpeak_hass` actor.
6. App wiring (timer handle) and an app test with the fake Home Assistant client (done). `quarterpeak_log` has the option `log_every_ticks` (default 12) and passes its result on every tick, so a reading actor is never one log period behind.
7. `tariff` calculator, ported from the old `TariffRule` (done). Its input is `measurements`; options `tariff` (the schedule, see `calculators/tariff/schedule.py`), `low_value`, `device` and `field`. Result `{"import_price", "export_price", "low", "schedule"}` under the quantity `tariff`. The meter reading decides the low flag; without one the schedule does.
8. Each rule lives in its own folder with its helpers (for example `calculators/quarterpeak_predict/quarterpeak.py`).
9. `solar_surplus` and `peak_limit` calculators, ported from `derived.py` (done). `solar_surplus` gives `{"surplus": kW}`: the `power_out` of all devices of kind `solar` minus the `power_in` of the `home` device (default `total`). `peak_limit` gives `{"limit", "guard", "enter", "release"}` from its one input `measurements`. The old `year_mean` rule is gone: it only passed one reading through, so `year_mean` is a datasource field of the grid device that `peak_limit` reads (zero when the field is not configured).
10. Runtime settings (done). The yaml key `settings` maps a setting name (`mode`, `peak_preset`) to the Home Assistant helper entity. `measurements` snapshots them every tick as lower-case text in `{"settings": {name: text}}` (missing and unavailable ones are left out), so every rule of a tick sees the same values and a change is seen at the next tick. Creating the helper entities in Home Assistant is not done by energy (the old app does not do it either; they come from the Home Assistant packages).
11. `solar_forecast` calculator (done). It has no input. The controller subscribes to the named event (option `event`, default `clouds_forecast`) for every rule that sets `Rule.event`; the callback calls `Rule.on_event(data)`, and `Sequencer.event_rules()` lists them. The rule keeps the last cloud payload and each tick stores `{"expected": kW or None, "fresh", "source"}`. The PV maths in `calculators/solar_forecast/solar.py` is a copy of the old `energy/forecast/solar.py`. It needs `location` in the project config.
12. `peak_guard` arbitrator (done, decision only). It reads the peak prediction, the limit and the grid power, and stores `{"reason", "actions", "active", "peak", "limit", "hold_until", "load_off_ts"}`. An action is `{"device", "verb": discharge|idle|off, "target"}`. A later `device_commands` actor must carry the actions out; none exists yet. The old `enabled` and `hold` settings and the failure fallback are not ported.
13. `device_commands` actor (done). It reads one arbitrator (`peak_guard`) and fires the event `<prefix>_<device>` (default `energy_action_<device>`) with `{device, verb, target_kw, loop, reason, ts}` through `ctx.engine.fire_event`. An unchanged action is sent again only after `resend` seconds (default 900). It also writes `<arbitrator>:<reason>` with the actions as attributes to `sensor.ems_balance_state`. An empty `prefix` only logs, an empty `entity` writes no state. No device app listens to the events yet, and the old per-device `observe` mode is not ported.
14. `surplus_loads` arbitrator (done). It reads `peak_guard`, so it is the last arbitrator and `device_commands` reads it (not `peak_guard`). While the guard is active, blocked (`manual_idle`) or in its hold, it passes the guard result on and switches nothing. Otherwise the batteries take the surplus first, then running modulated loads are raised (`set`) and loads are switched on (`on`) in priority order, each after its minimum off time (also after a guard switch-off). The result has the shape of the guard result. The old deficit branch (reduce or switch off loads) is not ported: the surplus is never negative, so in the old rule it could not run either; only the guard switches loads off. The old `min_on_s`, `surplus_off_margin` and the `sensor.ems_surplus_state` entity are not ported.

15. `home_profile` and `battery_plan` calculators (done). `home_profile` (input `measurements`; options `home`, `file`, `weeks`, `min_samples`) learns the home power per weekday and hour (`calculators/home_profile/profile.py`, a copy of the old profile) and stores `{"expected", "source"}`. The optional `file` is a JSON file inside the project root, restored at start and saved in a worker thread when an hour completed; the yaml uses `db_persist/energy_profile.json`. `battery_plan` (inputs `measurements`, `home_profile`, `solar_forecast`, `tariff`; options `hours`, `efficiency`) treats the batteries as one pack (`calculators/battery_plan/plan.py`, a copy of the old planning maths) and stores `{"plan", "target": {"mode": charge|auto, "kw"}}` for the slot that covers now. It publishes nothing: the old `sensor.ems_plan` is not ported. There is no plan while the profile has no data, the PV forecast is stale or no battery has `energy` and a level.
16. `grid_charge` and `plan_charge` arbitrators (done). Both extend the result of the arbitrator before them (option `previous`; default `surplus_loads`, and `grid_charge` for `plan_charge`): protection, the hold and `manual_idle` pass through; otherwise their `charge` (or `idle`) actions for the inverters are added, except for a device that already has an action. The shared code is `charging.py` (base class) and `plant.py` (inverter and battery limits, also used by `surplus_loads`). `grid_charge` charges the solar surplus, plus grid power under the guard in the mode `night_tariff_boost` during the low tariff; it needs the setting `policy` (`solar_first` serves the solar first) and stops charging that is no longer wanted. `plan_charge` charges the plan target within the room under the guard. The chain ends with `plan_charge`, which `device_commands` reads. Not ported: the old observe mode of the plan (it acts here), `sensor.ems_plan_state` and the `entity` options.
17. `cost` calculator and `cost_hass` actor (done). `cost` (inputs `measurements`, `tariff`; options `grid`, `home`, `file`, `save_every`, `max_gap`) integrates the grid, home and PV powers with the ledger in `calculators/cost/ledger.py` (a copy of the old `CostLedger`) and stores `{"day": totals, "month": totals}`; the totals are restored from `file` (yaml: `db_persist/energy_cost.json`) and saved in a worker thread. `cost_hass` writes `sensor.ems_cost_day` and `sensor.ems_cost_month`. The charger needs no actor of its own: the Enovates app already listens to `energy_action_car`, which `device_commands` fires.

## 9. Open points

None at the moment. The decisions on the snapshot reader, the stored result, the instance names and the two kinds of calculator are in sections 4 to 7.
