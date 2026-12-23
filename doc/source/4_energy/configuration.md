# Configuration

All configuration is in `project/apps/a_controller/energy_controller.yaml`. The app does not start when the file is missing or empty. Every problem found while reading it is reported together at startup.

```yaml
settings:                 # base tick and the Home Assistant helper entities
  tick_seconds: 5
  mode: input_select.energy_ms_balance_mode
  policy: input_select.energy_ms_balance_policy
  peak_preset: input_number.energy_ms_peak_preset_kw
calculators: {}           # see below
arbitrators: {}
actors: {}
topology: {}              # devices and their sensors
```

## `settings`

| Key | Meaning |
|---|---|
| `tick_seconds` | Required. Base tick in seconds, a number of at least 1. |
| any other name | A *runtime setting*: the name maps to a Home Assistant helper entity (`input_select`, `input_number`). |

The `measurements` calculator snapshots the runtime settings every tick as lower-case text, so all rules of a tick see the same mode and presets and a change is seen on the next tick. The helper entities come from the Home Assistant packages; the controller does not create them.

Used by the shipped rules: `mode` (the balance mode, for example `manual_idle`, `quarter_peak_preset`, `quarter_peak_target`, `night_tariff_boost`), `policy` (`solar_first` or other) and `peak_preset` (the preset limit in kW).

## Rule sections

`calculators`, `arbitrators` and `actors` map an **instance name** to its settings:

| Key | Default | Meaning |
|---|---|---|
| `provides` | none, **required** | The quantity the rule provides. Unique over all rules. |
| `use` | the instance name | The registered rule class. Several instances may use one class. |
| `mode` | `on` | `on` or `off`; an actor may also use `observe`. An `off` rule is skipped and must not be an input of another rule. An `observe` actor runs, but its Home Assistant writes and events are only logged (`<name>: observe: ...`), so nothing is sent or changed. Use it to check a new rule before it acts. |
| `n_ticks` | 1 | The rule takes part in every n-th tick (whole number of at least 1). |
| `every_seconds` | none | Calculators only, instead of `n_ticks`: free-timed. Both together is an error. |
| `input` | empty | The quantities the rule reads. |
| `options` | empty | Settings owned by the rule. Unknown keys are rejected. Every rule also accepts `max_age_ticks`. |

Instance names are unique over all three sections. `use` must name a class of its section; an unknown name is an error that lists the known ones.

Example: two instances of one class, each providing its own quantity.

```yaml
calculators:
  quarterpeak_grid:
    use: quarterpeak_predict
    provides: quarterpeak_grid
    input: [measurements]
    options:
      devices:
        grid:
          run: sensor.ems_quart_grid_run
          predict: sensor.ems_quart_grid_predict
          predict_prev: sensor.ems_quart_grid_predict_prev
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

- `datasource`: field name to sensor entity. This is all the model itself checks. A value must be a sensor entity.
- `settings`, `inverter` and `functions`: owned by the rules that use them, and checked by those rules.

Fields in use: `power_in`, `power_out`, `energy_in`, `energy_out`, `tstamp`, `tariff` and `year_mean` (grid); `power_in_out` and `cap_pct` (battery); `active` (a load). The type of a field is fixed by its name (`FIELD_TYPES` in `model.py`): `tstamp` is a timestamp and `active` a switch; every other field, also one that is not listed, is a number.

### Device settings

| Kind | Setting | Used by |
|---|---|---|
| inverter | `power_out_max`, `power_in_max` (kW) | `peak_guard`, `surplus_loads`, the charge arbitrators |
| battery | `inverter` (owner), `power_out_max`, `power_in_max`, `cap_pct_min`, `cap_pct_max`, `energy` (kWh) | guard, charging, `battery_plan` (needs `energy`) |
| solar | `inverter`, panel values (`panel_tilt`, `panel_azimuth`, `panel_power`, `panels_n`, ...) | `solar_forecast` |
| home | `functions`, `power_in_min`, `power_in_max`, `priority`, `min_off_s` | `peak_guard`, `surplus_loads` |

A load's `functions` list says what the rules may do with it:

| Function | Meaning |
|---|---|
| `consumer` | A consumption device. |
| `consumer_ctrl` | The guard may switch it off. |
| `consumer_surplus` | `surplus_loads` may switch it on or set its power from the solar surplus (together with `consumer_ctrl`). |

## Validation at startup

The settings are read in one pass and every problem is listed: a missing `provides`, an unknown `use`, unknown rule keys, an input cycle, an input from a later phase, a missing device setting. The controller does not start while the list is not empty.
