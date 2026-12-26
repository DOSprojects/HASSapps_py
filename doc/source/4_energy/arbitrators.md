# Arbitrators

Arbitrators decide. They run after the calculators, in input order, and form a chain. The shipped chain is:

```text
peak_guard ─► surplus_loads ─► grid_charge ─► plan_charge ─► device_commands (actor)
```

Each link extends the result of the one before it. Protection and the tactical hold of the guard pass through every link, so a later link never overrides the safeguard. The chain ends at `plan_charge`, which `device_commands` reads.

## Decision result

`peak_guard`, `surplus_loads`, `grid_charge` and `plan_charge` all store the same shape:

```text
{"reason", "actions", "active", "peak", "limit", "hold_until", "load_off_ts"}
```

An action is `{"device", "verb", "target"}`.

| Verb | Device | Meaning |
|---|---|---|
| `discharge` | battery group | Discharge up to `target` kW. |
| `charge` | inverter | Charge with `target` kW. |
| `idle` | battery group | Stop charging or discharging. |
| `off` | load | Switch off. |
| `on` | load | Switch on. |
| `set` | modulated load | Set the power to `target` kW. |

A device that already has an action keeps it: a later link never adds a second action for the same device.

## peak_guard

Keeps the predicted quarter peak of the grid under the guard.

**Inputs** (all three required)

- `measurements`, `quarterpeak_limit`, and a `quarterpeak_predict` that follows the grid (`quarterpeak_grid`).

**Settings**

- `measurements`, `limit`, `peak`: name the inputs.
- `grid`: the grid device in the peak result.
- `mode`: the setting with the balance mode.
- `max_fast_actions` (2), `tactical_hold_s` (120), `min_remaining_s` (60).

**Behaviour**

- Protection starts when the predicted peak reaches `enter` and ends at or below `release` (hysteresis).
- Above the guard, in this order, in at most `max_fast_actions` actions per tick:
  - stop battery charging;
  - discharge the batteries (PV keeps priority);
  - switch off loads with `consumer_ctrl`.
- The excess is spread over the time left in the quarter, but over at least `min_remaining_s`.
- After an action the other rules wait `tactical_hold_s` seconds (`hold_until`).
- Control is blocked while the mode setting is missing or `manual_idle`.

**Reasons**

- `manual_idle`, `below_threshold`, `watch`, `peak_protect`, `no_capacity`.

## surplus_loads

Uses the solar surplus.

**Inputs** (all required)

- `measurements`, `solar_surplus`, `peak_guard`.

**Settings**

- `measurements`, `surplus`, `guard`: name the inputs.
- `charge_min` (0.1 kW): the smallest change sent to a modulated load.
- `surplus_on_margin` (0.1 kW): surplus kept free when a load is switched on.
- `surplus_min_off_s` (300 s): a load's `min_off_s` overrides it. A load stays off for that time after the guard or this rule switched it off.

**Behaviour**

- While the guard is active, blocked or in its hold, it passes the guard result on and switches nothing.
- Otherwise the batteries take the surplus first.
- The rest raises running modulated loads (`set`) and switches on loads (`on`) in priority order (lower `priority` first).
- A load takes part with `consumer_ctrl` and `consumer_surplus` in its `functions` and `power_in_max` in its settings; with `power_in_min` as well it is modulated.
- It never reduces or switches off a load: the surplus is never negative, so only the guard switches loads off.

**Reasons**

- `surplus_on`, `surplus_set`, `no_change`, `no_loads`, or the guard's reason.

## grid_charge

Charges the batteries from the solar surplus and, in the mode `night_tariff_boost` during the low tariff, from the grid.

**Inputs**

- The shared inputs of the charge arbitrators (below), plus `solar_surplus` and `tariff`.

**Settings**

- `mode`, `policy`.
- `policy` `solar_first` serves the solar surplus before the grid; any other policy prefers the grid in the low tariff.

**Behaviour**

- It extends the earlier arbitrator (setting `previous`, default `surplus_loads`).
- The charge wanted is the solar surplus, plus, only in `night_tariff_boost` during the low tariff, as much grid power as fits under the guard.
- It also stops charging that is no longer wanted.

**Reasons**

- `charge_solar`, `charge_tariff`, `stop_charge`. Without any, the earlier result stays.

## plan_charge

Charges from the grid in a planned slot.

**Inputs**

- The shared inputs of the charge arbitrators (below), plus `plan` (setting `plan`, default `battery_plan`).

**Behaviour**

- It extends the earlier arbitrator (setting `previous`); put it after `grid_charge`.
- It adds `charge` actions only in a planned charge slot, never a stop, limited by the room under the guard and the inverter caps.
- There is no observe-only mode for this rule: it acts. To see its result without effect, run the actor that reads it (`device_commands`) with `mode: observe`.

**Reasons**

- `charge_plan`. Without a plan, in an `auto` slot or without room, the earlier result stays.

## Shared settings of the charge arbitrators

- `previous` (`surplus_loads`), `measurements`, `limit` (`quarterpeak_limit`), `peak` (`quarterpeak_grid`), `grid` (`grid`).
- `charge_min` (0.1 kW), `min_remaining_s` (60 s).
- Every input named by a setting must also be in `input`.

## quarterpeak_log

A pass-through arbitrator for the quarter-peak reporting chain.

**Inputs**

- One or more `quarterpeak_predict` quantities.

**Settings**

- `log_every_ticks` (default 12).

**Behaviour**

- It merges their `peaks` into one result, stores it as its own decision and logs one line per device every `log_every_ticks` ticks.
- It passes its result on every tick, so a reading actor is never one log period behind.
- Missing inputs are left out; with none, nothing is stored.
