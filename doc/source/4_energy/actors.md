# Actors

Actors run last. They carry a result out and do not decide.

| Actor | Kind | Reads | Writes |
|---|---|---|---|
| `device_commands` | commanding | the last arbitrator | device events, `sensor.ems_balance_state` |
| `quarterpeak_hass` | reporting | `quarterpeak_log` (arbitrators passing quarter peaks) | `sensor.ems_quart_*` |
| `cost_hass` | reporting | `cost` | `sensor.ems_cost_day`, `sensor.ems_cost_month` |

A commanding actor may read only the last arbitrator of the chain; a reporting actor may read any phase before it. Use `n_ticks` on an actor to limit how often it writes, since state writes are the costly part.

## device_commands

Fires one event per action of the decision. The device apps listen to it.

**Inputs**

- The last arbitrator.

**Settings**

- `prefix` (default `energy_action`): empty sends no event and only logs.
- `resend` (900 s).
- `entity` (default `sensor.ems_balance_state`): empty writes no state.

**Output**

- The event `<prefix>_<device>`, for example `energy_action_solis`, with the payload `{device, verb, target_kw, loop, reason, ts}`:
  - `loop` is the rule that decided.
  - `verb` is one of `discharge`, `charge`, `idle`, `off`, `on`, `set`.
  - `target_kw` is the power to apply.
- The state entity gets `<arbitrator>:<reason>`, with the actions as attributes.

**Behaviour**

- An action equal to the last one sent for its device is sent again only after `resend` seconds, so a device app can treat the event as a level that is refreshed.
- The controller gets no answer: a failed write is retried when the action changes or after `resend`.

Device apps subscribe with `TrigEvent`. The `enovates` app is the device app of the `car` load: `on` and `set` write `target_kw / (voltage * phases)` as the current setpoint per phase, `off` writes 0, and any other verb or an out-of-range target is logged and ignored. Its `energy` settings hold `device`, `action_event`, `voltage` and `phases` (defaults `car`, `energy_action`, 230, 1); the first two must match the controller. No device app exists yet for the inverter and batteries.

## quarterpeak_hass

Publishes the quarter-hour peaks per device.

**Inputs**

- One or more arbitrators that pass on the `quarterpeak_predict` results.

**Settings**

- None. The entities are the output entities named in the `quarterpeak_predict` settings.

**Output**

- The running energy, with the 30 second history in the attributes `idx`, `ac` and `ap`.
- The prediction and the previous prediction, with the attributes `l` and `a`.
- The mean power, when that entity is set.

## cost_hass

Writes the day and month cost sensors.

**Inputs**

- The `cost` calculator.

**Settings**

- `day` (default `sensor.ems_cost_day`), `month` (default `sensor.ems_cost_month`).

**Output**

- The state is the cost of the period in rounded currency units (import cost minus export income).
- The attributes are the other totals: `import_kwh`, `export_kwh`, `home_kwh`, `pv_kwh`, `unpriced_kwh`, `savings_pv`, `savings_battery`.
