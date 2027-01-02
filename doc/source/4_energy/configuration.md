# Configuration

All configuration is in `project/apps/a_controller/energy_controller.yaml`. The app does not start when the file is missing or empty. Every problem found while reading it is reported together at startup.

```yaml
settings:                 # base tick
  tick_seconds: 5
entities:                 # runtime setting name to Home Assistant helper entity
  mode: input_select.energy_ms_balance_mode
  policy: input_select.energy_ms_balance_policy
  quarterpeak_mode: input_select.ems_quarterpeak_mode
  quarterpeak_preset: input_number.ems_quarterpeak_preset
calculators: {}           # see below
arbitrators: {}
actors: {}
topology: {}              # devices and their sensors
```

## `settings`

| Key | Meaning |
|---|---|
| `tick_seconds` | Required. Base tick in seconds, a number of at least 1. |

## `entities`

Each key is a *runtime setting*: the name maps to a Home Assistant helper entity (`input_select`, `input_number`). Rules refer to these names in their own `settings`.

The `read_measurements` calculator snapshots the runtime settings every tick as lower-case text, so all rules of a tick see the same mode and presets and a change is seen on the next tick. The helper entities come from the Home Assistant packages; the controller does not create them.

Used by the shipped rules:

- `mode`: the balance mode, for example `manual_idle` or `night_tariff_boost`.
- `policy`: `solar_first` or other.
- `quarterpeak_mode`: for `quarterpeak_limit`, one of `quarter_peak_preset`, `quarter_peak_year`, `quarter_peak_month` (`quarterpeak_limit` maps its `mode` setting to it).
- `quarterpeak_preset`: the preset limit in kW.

## Rule sections

`calculators`, `arbitrators` and `actors` map an **instance name** to its settings:

| Key | Default | Meaning |
|---|---|---|
| `provides` | none, **required** | The quantity the rule provides. Unique over all rules. |
| `rule` | the instance name | The registered rule. Several instances may use one rule. |
| `mode` | none, **required** | `on` or `off`; an actor may also use `observe`. An `off` rule is skipped and must not be an input of another rule. An `observe` actor runs, but its Home Assistant writes and events are only logged (`<name>: observe: ...`), so nothing is sent or changed. Use it to check a new rule before it acts. |
| `n_ticks` | none | The rule takes part in every n-th tick (whole number of at least 1). Exactly one of `n_ticks` or `n_seconds` is **required**. |
| `n_seconds` | none | Calculators only, instead of `n_ticks`: free-timed, for a calculator that waits on slow I/O and so must not run inside a tick. The tick loop skips it and nothing schedules it yet: today it runs only when something else, such as an event, calls it, so no shipped rule uses it. Both together, or neither, is an error. |
| `input` | empty | The quantities the rule reads. |
| `settings` | empty | Settings owned by the rule. Unknown keys are rejected. Every rule also accepts `max_age_ticks`. |

Instance names are unique over all three sections. `rule` must name a rule of its section; an unknown name is an error that lists the known ones.

A setting that names another input, a device, a field or an entity has no default and must be written in the YAML. A missing one stops the start with an error that names the setting. Only `measurements_input` defaults to the quantity `measurements`. Numeric tuning settings do have defaults.

The key of such a setting is `<role>_<kind>`, where the kind is `input`, `device`, `field` or `entity`: for example `limit_input`, `grid_device`, `tariff_field` and `prices_entity`. An `_entity` setting that names a key of the top-level `entities:` section, such as `mode_entity` and `policy_entity`, holds that key and not a Home Assistant entity ID.

Example: two instances of one class, each providing its own quantity.

```yaml
calculators:
  quarterpeak_grid:
    rule: quarterpeak_predict
    provides: quarterpeak_grid
    input: [measurements]
    settings:
      peak_device: grid
      run_entity: sensor.ems_quart_grid_run
      predict_entity: sensor.ems_quart_grid_predict
      predict_prev_entity: sensor.ems_quart_grid_predict_prev
```

## `topology`

The topology maps a device kind to named devices. Kinds are `grid`, `inverter`, `solar`, `battery` and `home`.

```yaml
topology:
  inverter:
    solis:
      datasource: {power_out: sensor.solis_power_out, power_in: sensor.solis_power_in}
      settings: {power_out_max: 3.68, power_in_max: 3.68}
  battery:
    battery_1:
      inverter: solis
      datasource: {power_in_out: sensor.dsmr_power_bat_1, cap_pct: sensor.battery_soc_1}
      settings: {power_out_max: 3.68, power_in_max: 3.68, cap_pct_min: 20.0, cap_pct_max: 100.0, energy: 6.0}
  home:
    car:
      functions: [consumer, consumer_ctrl, consumer_surplus]
      datasource: {power_out: sensor.enovates_power, active: binary_sensor.ev_connected}
      settings: {power_in_min: 1.5, power_in_max: 7.0}
```

A device has:

- `datasource`: field name to sensor entity, or `{entity: sensor.x, cumulative: true}` for a meter that only grows and may restart from 0 (energy, volume). `cumulative` is optional and `false` by default, and `read_measurements` publishes it. A value must be a sensor entity, and `cumulative` must be `true` or `false`.
- `settings`, `inverter` and `functions`: owned by the rules that use them, and checked by those rules.

Fields in use: `power_in`, `power_out`, `energy_in`, `energy_out`, `timestamp`, `tariff`, `year_mean` and `month_peak` (grid); `power_in_out` and `cap_pct` (battery); `active` (a load). The type of a field is fixed by its name (`FIELD_TYPES` in `model.py`): `timestamp` is a timestamp and `active` a switch; every other field, also one that is not listed, is a number.

### Device settings

| Kind | Setting | Used by |
|---|---|---|
| inverter | `power_out_max`, `power_in_max` (kW) | `quarterpeak_guard`, `surplus_loads`, the charge arbitrators |
| battery | `inverter` (owner), `power_out_max`, `power_in_max`, `cap_pct_min`, `cap_pct_max`, `energy` (kWh) | guard, charging, `battery_plan` (needs `energy`) |
| solar | `inverter`, panel values (`panel_tilt`, `panel_azimuth`, `panel_power`, `panels_n`, ...) | `solar_forecast` |
| home | `functions`, `power_in_min`, `power_in_max`, `priority`, `min_off_s` | `quarterpeak_guard`, `surplus_loads` |

A load's `functions` list says what the rules may do with it:

| Function | Meaning |
|---|---|
| `consumer` | A consumption device. |
| `consumer_ctrl` | The guard may switch it off. |
| `consumer_surplus` | `surplus_loads` may switch it on or set its power from the solar surplus (together with `consumer_ctrl`). |

## Validation at startup

The settings are read in one pass and every problem is listed: a missing `provides`, an unknown `rule`, unknown rule keys, an input cycle, an input from a later phase, a missing device setting. The controller does not start while the list is not empty.
