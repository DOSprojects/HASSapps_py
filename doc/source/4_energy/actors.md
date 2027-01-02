# Actors

Actors run last. They carry a result out and do not decide.

| Actor | Kind | Reads | Writes |
|---|---|---|---|
| `device_commands` | commanding | the last arbitrator | device events, `sensor.ems_balance_state` |
| `quarterpeak_hass` | reporting | `quarterpeak_predict` (one or more) | `sensor.ems_quart_*` |
| `cost_hass` | reporting | `cost` | `sensor.ems_cost_day`, `sensor.ems_cost_month` |
| `bill_hass` | reporting | `bill` | `sensor.ems_bill_elek_variable`, `sensor.ems_bill_elek_all_in`, `sensor.ems_bill_gas_variable`, `sensor.ems_bill_gas_all_in` |
| `result_log` | reporting | any results | a JSON lines file |

A commanding actor may read only the last arbitrator of the chain; a reporting actor may read any phase before it. Use `n_ticks` on an actor to limit how often it writes, since state writes are the costly part.

## device_commands

Fires one event per action of the decision. The device apps listen to it.

**Inputs**

- The last arbitrator.

**Settings**

- `prefix` (required): empty sends no event and only logs.
- `resend` (900 s).
- `state_entity` (required): empty writes no state.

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

- One or more `quarterpeak_predict` calculators, for example one per device. Their devices are merged; if two inputs hold the same device, the later input wins.

**Settings**

- None. The entities are the output entities named in the `quarterpeak_predict` settings.

**Output**

- The running energy, with the 30 second slots in the attributes `idx`, `current` and `predict`.
- The prediction and the previous prediction, with the attributes `l` and `a`.
- The mean power, when that entity is set.

## cost_hass

Writes the day and month cost sensors.

**Inputs**

- The `cost` calculator.

**Settings**

- `day_entity` (required), `month_entity` (required).

**Output**

- The state is the cost of the period in rounded currency units (import cost minus export income).
- The attributes are the other totals: `import_kwh`, `export_kwh`, `home_kwh`, `pv_kwh`, `unpriced_kwh`, `savings_pv`, `savings_battery`.

## bill_hass

Writes the four day cost sensors of electricity and gas.

**Inputs**

- The `bill` calculator.

**Settings**

- `electricity_variable_entity`, `electricity_all_in_entity`, `gas_variable_entity`, `gas_all_in_entity` (all required): the entity of each sensor, for example `sensor.ems_bill_elek_variable`.

**Output**

- The state is today's cost in EUR, rounded to 3 decimals: `variable` has only the variable parts, `all_in` adds the fixed costs of the day so far.
- The attributes are `day` and the energy totals, including `unpriced_kwh`.

## result_log

Appends the results of its inputs to a JSON lines file, so a day can be reviewed afterwards. It only reports.

**Inputs**

- Any results, of any role. A missing or stale input is left out of the line.

**Settings**

- `file`: the file inside the project root (required).
- `max_mb`: size in megabytes at which the file is renamed to `<file>.1` and a new one starts (default 5).
- `levels`: the level (`info` or `debug`) per input name, for example `aggregate: debug`. An input that is not listed is reported at `info`.

**Output**

- One line per run: `{"ts": <Unix seconds>, "tick": <counter>, "results": {input: report}}`. The schedule (`n_ticks` or `n_seconds`) sets how often a line is written.
- The report of an input is what its rule returns from `snapshot(level)`: by default its result. `aggregate` adds the hour and day in progress, `week_profile` the filled slots, and `battery_plan` the whole plan, at `debug` level only.
- A value that is not plain JSON is converted: a dataclass becomes a dict, a set a list, anything else its text.
- One old file is kept, so the total size stays below twice `max_mb`.
