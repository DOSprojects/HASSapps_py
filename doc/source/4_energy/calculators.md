# Calculators

Calculators derive values. They run first in every tick. Quantities named below are the default names; a setting can point a rule at another quantity.

| Calculator | Reads | Provides |
|---|---|---|
| [read_measurements](#read_measurements) | Home Assistant state cache | `measurements`: values and runtime settings |
| [read_prices](#read_prices) | price sensor | `prices`: the prices in force |
| [quarterpeak_predict](#quarterpeak_predict) | measurements | quarter peak per device |
| [current_tariff](#current_tariff) | measurements, prices | prices and low flag |
| [solar_surplus](#solar_surplus) | measurements | PV above home consumption |
| [quarterpeak_limit](#quarterpeak_limit) | measurements | limit and protection levels |
| [solar_forecast](#solar_forecast) | cloud forecast event | expected PV power |
| [aggregate](#aggregate) | measurements | derived sensors, hour and day totals |
| [week_profile](#week_profile) | aggregate | expected value per hour of the week |
| [battery_plan](#battery_plan) | measurements, week_profile, forecast, current_tariff | grid-charge plan |
| [cost](#cost) | measurements, current_tariff | day and month totals |

## read_measurements

One snapshot of every datasource field of the topology per tick, provided as `measurements`. It reads the Home Assistant state cache, so it costs no network call, and every rule of the tick sees the same values.

**Inputs**

- None.

**Settings**

- `max_age_seconds`: required. A value whose `last_updated` is older counts as missing; `0` switches the age check off.

**Behaviour**

- Each field is read with the typed reader of its type: `get_float` by default, `get_bool` for `active`, `get_timestamp` for `timestamp` (see `FIELD_TYPES` in `model.py`).
- The result is a number: a switch is 1 or 0, a timestamp is Unix time.
- A field without a usable value is left out, never set to zero.

**Result**

- `values`: `{device: {field: number}}`.
- `cumulative`: `{device: {field: true or false}}`, as declared in the topology.
- `settings`: `{name: text}`.

## read_prices

Reads the price sensor of the `energy_prices` app and provides the prices in force as `prices`. The rules that need a price read this result, never the sensor. It needs no more than one run per minute (`n_ticks: 12` in the shipped yaml).

**Inputs**

- None.

**Settings**

- `prices_entity` (required): the price sensor.

**Behaviour**

- The result is built again only when the sensor changes or the day changes.
- There is no result while the sensor has no complete price document or no electricity version applies today. The rules that read it then treat the prices as unknown.

**Result**

- `electricity`, `gas`: the version in force today, then the versions that start later. Older versions are left out.
- `calendar`: the low tariff windows per weekday.
- `usage`: `capacity_kw` and `gas_kwh_per_m3`.

## quarterpeak_predict

Follows the running quarter-hour energy of one device and predicts the completed quarter peak. Use one instance per device (for example `quarterpeak_grid` and `quarterpeak_home`).

**Inputs**

- `measurements`.

**Settings**

- `peak_device`: the device id.
- `run_entity`, `predict_entity`, `predict_prev_entity`: the output entities that an actor publishes.
- `power_mean_entity`: an output entity (optional).
- `energy_field` (default `energy_in`), `power_field` (default `power_in`), `timestamp_field` (default the current time): the datasource fields (optional).

**Result**

- `peaks`: `{device: {"result", "duration_left", "updated", "run", "predict", "predict_prev"}}`.
- `updated` is false when the tick had no usable reading and the values are the previous ones.

## current_tariff
The prices and the low-tariff flag of the moment.

**Inputs**

- `measurements`, and optionally `prices`.

**Settings**

- `tariff`: the fallback schedule of dated versions with default prices and periods, used only without `prices`. Without both there are no prices.
- `low_value` (default 1): the meter reading that means low.
- `grid_device` (required), `tariff_field` (required): the datasource field with that reading.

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

- `home_device` (required): the device whose `power_in` is the home consumption.
- `grid_device` (required): the device whose `power_out` is the power to the grid.

**Behaviour**

- Production is the sum of `power_out` of all `solar` devices, each at least 0.
- A missing reading counts as zero, also the grid `power_out`.

**Result**

- `surplus`: kW, never below zero. The power the batteries and the loads can share. The charge arbitrators use it.
- `export`: kW, never below zero. The grid `power_out`: what the batteries and the loads leave over. `surplus_loads` uses it.

## quarterpeak_limit

The quarter-peak limit and the protection levels of the current balance mode.

**Inputs**

- `measurements`.

**Settings**

- Required, no defaults:
  - `grid_device`: the topology device that carries the measured peaks.
  - `mode_entity`: name of the entity that selects the limit.
  - `preset_entity`: name of the entity with the preset limit in kW.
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
- A missing or non-numeric setting counts as mode `manual_idle` and preset `peak_floor`. A preset that is no number is logged as a warning, once for each value.

**Result**

- `limit`: kW, the quarter peak to stay below. It follows the mode (preset, year mean, month peak, or `peak_floor`).
- `guard`: kW, `max(peak_floor, limit - guard_margin)`. The working limit, a little below `limit`.
- `enter`: kW, `enter_ratio * guard`. `quarterpeak_guard` starts protecting when the predicted quarter average reaches it.
- `release`: kW, `release_ratio * guard`. `quarterpeak_guard` stops protecting when the prediction falls to it or below. It is lower than `enter`, so the protection does not flicker.
- Example: limit 5.0, margin 0.2, ratios 0.90 and 0.80 give guard 4.8, enter 4.32, release 3.84.

## solar_forecast

The expected PV power from the cloud forecast of a weather app (the `openmeteo` app fires the event).

**Inputs**

- None. Needs at least one `solar` device with panel settings and an inverter, and the project `location`.

**Settings**

- `clouds_entity` (required, for example `mem.clouds_forecast`): the `mem` tag that the weather app fills. The rule subscribes to it and reads the last value on its first tick. The `mem` integration must run.
- `max_age` (seconds, default 21600).

**Behaviour**

- The controller subscribes to the event.
- The rule keeps the last valid payload; an invalid one is logged and the old forecast stays.
- Every tick it stores the power expected now.

**Result**

- `expected`: kW, or None while the forecast is stale or missing.
- `current`: whether the forecast is current.
- `source`: the forecast object, for rules that look ahead.

## aggregate

Derives sensors from the measurements and totals them per hour and per day. It works on any unit: electricity, gas or water.

**Inputs**

- `measurements`.

**Settings**

- `min_samples` (required): the intervals an hour needs to count. At a 5 s tick, 360 is half an hour.
- `sensors` (required): name to its settings:
  - `source`: a `device.field`.
  - `plus`, `minus`: lists of `device.field` added or subtracted, for example `minus: [car.power_out]`.
  - `per`: `hour`, `day` or a list of both. Without it only `now` is derived.

**Behaviour**

- A field marked `cumulative` in the topology adds its difference over the interval (a drop is a reset); any other field adds its value times the hours of the interval. A result below 0 is 0.
- An interval is left out when a term has no value or it is longer than 600 s.
- A day is the sum of its completed hours.
- Nothing is saved; the hour and day in progress start again after a restart.

**Result**

One entry per sensor:

- `now`: the rate of the last interval (kW for kWh meters), or None.
- `last`: the last completed `hour` and `day` record (`start`, `amount`, `seconds`, `mean`).
- `per`: the totalled periods; `week_profile` checks that it has `hour`.

## week_profile

Learns the expected value per weekday and hour of `aggregate` sensors.

**Inputs**

- `aggregate`. One input.

**Settings**

- `file` (required): JSON file inside the project root that restores and saves the profiles (the shipped yaml uses `db_persistent/energy_week_profile.json`). An empty text keeps nothing.
- `sensors` (required): the `aggregate` sensor name to `{weeks: n}`, the weeks to average over. The sensor needs `hour` in its `per`.

**Behaviour**

- The mean of each newly completed hour is added to its weekday-hour slot. The file is saved in a worker thread then.

**Result**

One entry per sensor: `expected` (None while the slot has no data), `deviation` and `profile` (the profile object, for rules that look ahead).

## battery_plan

Projects the batteries over the next hours and adds the grid charging that lowers the cost. Nothing is executed.

**Inputs**

- `measurements`, `week_profile`, `solar_forecast`, `current_tariff`. All four must be listed; the settings `measurements_input`, `profile_input`, `forecast_input`, `tariff_input` name them.

**Settings**

- `profile_sensor` (required): the `week_profile` sensor to use, for example `home_base`.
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

- `measurements`, `current_tariff`.

**Settings**

- `grid_device` (required), `home_device` (required).
- `file` (required): restores the totals (shipped yaml `db_persistent/energy_cost.json`). An empty text keeps nothing.
- `save_every` (300 s).
- `max_gap` (300 s): the longest span a reading stands for.

**Result**

- `day`, `month`: import and export energy, home and PV energy, unpriced energy and the savings from PV and battery.

## bill

Counts today's cost of electricity and gas, once with only the variable parts and once with the fixed costs added. The totals start again at midnight. It reads the prices in force from `prices`.

**Inputs**

- `measurements`, and optionally `prices`.

**Settings**

- `grid_device` (required): the device whose `power_in` and `power_out` are counted.
- `gas_entity` (required): the entity of the gas meter in m3, a total that only grows. An empty text counts no gas.
- `file` (required): restores the totals of the day (shipped yaml `db_persistent/energy_bill.json`). An empty text keeps nothing.
- `save_every` (300 s), `max_gap` (300 s).

**Behaviour**

- The price version of the day applies. A two-rate contract (a day or night price above 0) uses the night price inside a low tariff window of the calendar and the day price outside; otherwise the single price applies.
- The variable price is the sum of the supply, distribution, transport and levies, with the VAT. Export income has no VAT.
- The fixed costs are the fixed fee, meter reading, capacity tariff times `capacity_kw`, the energy fund and for gas the fixed distribution and meter rental. `one_time_discount` is subtracted. The year is spread over 365 days and over the hours of the day, so the all-in total rises smoothly.
- Gas is the growth of the meter times `gas_kwh_per_m3`. A meter that goes down counts nothing.
- Energy without a price, or gas without `gas_kwh_per_m3`, is counted in `unpriced_kwh` and not as free.

**Result**

- `day` and for `electricity` and `gas`: `variable`, `all_in`, `unpriced_kwh` and the energy (`import_kwh` and `export_kwh`, or `m3` and `kwh`).
