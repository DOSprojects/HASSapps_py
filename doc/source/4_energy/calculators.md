# Calculators

Calculators derive values. They run first in every tick. Quantities named below are the default names; a setting can point a rule at another quantity.

| Calculator | Reads | Provides |
|---|---|---|
| [measurements](#measurements) | Home Assistant state cache | values and runtime settings |
| [quarterpeak_predict](#quarterpeak_predict) | measurements | quarter peak per device |
| [tariff](#tariff) | measurements | prices and low flag |
| [solar_surplus](#solar_surplus) | measurements | PV above home consumption |
| [quarterpeak_limit](#quarterpeak_limit) | measurements | limit and protection levels |
| [solar_forecast](#solar_forecast) | cloud forecast event | expected PV power |
| [home_profile](#home_profile) | measurements | expected home power |
| [battery_plan](#battery_plan) | measurements, profile, forecast, tariff | grid-charge plan |
| [cost](#cost) | measurements, tariff | day and month totals |

## measurements

One snapshot of every datasource field of the topology per tick. It reads the Home Assistant state cache, so it costs no network call, and every rule of the tick sees the same values.

**Inputs**

- None.

**Settings**

- `max_age_seconds`: a value whose `last_updated` is older counts as missing (default: no age check).

**Behaviour**

- Each field is read with the typed reader of its type: `get_float` by default, `get_bool` for `active`, `get_timestamp` for `tstamp` (see `FIELD_TYPES` in `model.py`).
- The result is a number: a switch is 1 or 0, a timestamp is Unix time.
- A field without a usable value is left out, never set to zero.

**Result**

- `values`: `{device: {field: number}}`.
- `settings`: `{name: text}`.

## quarterpeak_predict

Follows the running quarter-hour energy of the configured devices and predicts the completed quarter peak. Use one instance per device (for example `quarterpeak_grid` and `quarterpeak_home`).

**Inputs**

- `measurements`.

**Settings**

- `device`: a mapping of device id to:
  - `run`, `predict`, `predict_prev`: the output entities that an actor publishes.
  - `power_mean`: an output entity (optional).
  - `energy` (default `energy_in`), `power` (default `power_in`), `tstamp` (default the current time): the datasource fields (optional).

**Result**

- `peaks`: `{device: {"result", "duration_left", "updated", "run", "predict", "predict_prev"}}`.
- `updated` is false when the tick had no usable reading and the values are the previous ones.

## tariff

The prices and the low-tariff flag of the moment.

**Inputs**

- `measurements`.

**Settings**

- `tariff`: the schedule of dated versions with default prices and periods. Without it there are no prices.
- `low_value` (default 1): the meter reading that means low.
- `device` (default `grid`), `field` (default `tariff`): the datasource field with that reading.

**Behaviour**

- The tariff is low when the meter reading equals `low_value`; without a reading the schedule decides.

**Result**

- `import_price`, `export_price`: per kWh, or None when unknown.
- `low`: the low flag.
- `schedule`: the schedule itself, for rules that look ahead.

## solar_surplus

The PV production above the home consumption.

**Inputs**

- `measurements`.

**Settings**

- `home` (default `total`): the device whose `power_in` is the home consumption.

**Behaviour**

- Production is the sum of `power_out` of all `solar` devices, each at least 0.
- A missing reading counts as zero.

**Result**

- `surplus`: kW, never below zero.

## quarterpeak_limit

The quarter-peak limit and the protection levels of the current balance mode.

**Inputs**

- `measurements`.

**Settings**

- Required, no defaults:
  - `device`: the topology device that carries the measured peaks.
  - `entities`:
    - `mode`: name of the entity that selects the limit.
    - `preset`: name of the entity with the preset limit in kW.
  - `thresholds`:
    - `peak_floor`: the lowest limit and guard in kW.
    - `guard_margin`: how far the guard sits below the limit in kW.
    - `enter_ratio`: protection starts at this fraction of the guard.
    - `release_ratio`: protection ends at this fraction of the guard.
- The device fields are fixed: `year_mean` and `month_peak`.

**Behaviour**

- The limit depends on the mode setting:
  - `quarter_peak_preset`: the preset.
  - `quarter_peak_year`: the year mean, at least `peak_floor`.
  - `quarter_peak_month`: the month peak so far, at least `peak_floor`.
  - any other mode: `peak_floor`.
- The guard sits `guard_margin` below the limit and never below `peak_floor`.
- Protection starts at `enter_ratio` of the guard and ends at `release_ratio` of it.
- A missing or non-numeric setting counts as mode `manual_idle` and preset `peak_floor`.

**Result**

- `limit`: kW, the quarter peak to stay below. It follows the mode (preset, year mean, month peak, or `peak_floor`).
- `guard`: kW, `max(peak_floor, limit - guard_margin)`. The working limit, a little below `limit`.
- `enter`: kW, `enter_ratio * guard`. `peak_guard` starts protecting when the predicted quarter average reaches it.
- `release`: kW, `release_ratio * guard`. `peak_guard` stops protecting when the prediction falls to it or below. It is lower than `enter`, so the protection does not flicker.
- Example: limit 5.0, margin 0.2, ratios 0.90 and 0.80 give guard 4.8, enter 4.32, release 3.84.

## solar_forecast

The expected PV power from the cloud forecast of a weather app (the `openmeteo` app fires the event).

**Inputs**

- None. Needs at least one `solar` device with panel settings and an inverter, and the project `location`.

**Settings**

- `tag` (default `mem.clouds_forecast`): the `mem` tag that the weather app fills. The rule subscribes to it and reads the last value on its first tick. The `mem` integration must run.
- `max_age` (seconds, default 21600).

**Behaviour**

- The controller subscribes to the event.
- The rule keeps the last valid payload; an invalid one is logged and the old forecast stays.
- Every tick it stores the power expected now.

**Result**

- `expected`: kW, or None while the forecast is stale or missing.
- `current`: whether the forecast is current.
- `source`: the forecast object, for rules that look ahead.

## home_profile

Learns the home power per weekday and hour.

**Inputs**

- `measurements`.

**Settings**

- `home` (default `total`).
- `file`: JSON file inside the project root that restores and saves the profile (the shipped yaml uses `db_persistent/energy_profile.json`).
- `weeks` (8), `min_samples` (30).

**Behaviour**

- The file is saved in a worker thread when an hour completed.

**Result**

- `expected`: kW, or None while the slot has no data.
- `source`: the profile object.

## battery_plan

Projects the batteries over the next hours and adds the grid charging that lowers the cost. Nothing is executed.

**Inputs**

- `measurements`, `home_profile`, `solar_forecast`, `tariff`. All four must be listed; the settings `measurements`, `profile`, `forecast`, `tariff` name them.

**Settings**

- `hours` (24).
- `efficiency` (0.9, above 0 up to 1).

**Behaviour**

- The batteries count as one pack; batteries without `energy` or a level are left out.
- There is no plan without a battery level, profile data or a current PV forecast.

**Result**

- `plan`: the plan, or None.
- `target`: `{"mode": "charge" | "auto", "kw"}` for the slot that covers now, or None.

## cost

Counts the grid cost and the savings per day and month.

**Inputs**

- `measurements`, `tariff`.

**Settings**

- `grid` (default `grid`), `home` (default `total`).
- `file`: restores the totals (shipped yaml `db_persistent/energy_cost.json`).
- `save_every` (300 s).
- `max_gap` (300 s): the longest span a reading stands for.

**Result**

- `day`, `month`: import and export energy, home and PV energy, unpriced energy and the savings from PV and battery.
