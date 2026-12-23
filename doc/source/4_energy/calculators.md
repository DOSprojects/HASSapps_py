# Calculators

Calculators derive values. They run first in every tick. Quantities named below are the default names; an option can point a rule at another quantity.

| Calculator | Reads | Provides |
|---|---|---|
| [measurements](#measurements) | Home Assistant state cache | values and runtime settings |
| [quarterpeak_predict](#quarterpeak_predict) | measurements | quarter peak per device |
| [tariff](#tariff) | measurements | prices and low flag |
| [solar_surplus](#solar_surplus) | measurements | PV above home consumption |
| [peak_limit](#peak_limit) | measurements | limit and protection levels |
| [solar_forecast](#solar_forecast) | cloud forecast event | expected PV power |
| [home_profile](#home_profile) | measurements | expected home power |
| [battery_plan](#battery_plan) | measurements, profile, forecast, tariff | grid-charge plan |
| [cost](#cost) | measurements, tariff | day and month totals |

## measurements

One snapshot of every datasource field of the topology per tick. It reads the Home Assistant state cache, so it costs no network call, and every rule of the tick sees the same values.

- Option `max_age_seconds`: a value whose `last_updated` is older counts as missing (default: no age check).
- Result `{"values": {device: {field: number}}, "settings": {name: text}}`. A field without a usable value is left out, never set to zero. Each field is read with the typed reader of its type (`get_float` by default, `get_bool` for `active`, `get_timestamp` for `tstamp`; see `FIELD_TYPES` in `model.py`) and the result is a number (a switch is 1 or 0, a timestamp Unix time).

## quarterpeak_predict

Follows the running quarter-hour energy of the configured devices and predicts the completed quarter peak.

- Input: `measurements`.
- Option `devices`: device id to `run`, `predict`, `predict_prev` (output entities that an actor publishes), optionally `power_mean`, and optionally `energy`, `power` and `tstamp` (datasource fields; defaults `energy_in`, `power_in`, current time).
- Result `{"peaks": {device: {"result", "duration_left", "updated", "run", "predict", "predict_prev"}}}`. `updated` is false when the tick had no usable reading and the values are the previous ones.

Use one instance per device (for example `quarterpeak_grid` and `quarterpeak_home`).

## tariff

The prices and the low-tariff flag of the moment.

- Input: `measurements`.
- Options: `tariff` (the schedule of dated versions with default prices and periods; without it there are no prices), `low_value` (default 1, the meter reading that means low), `device` (`grid`) and `field` (`tariff`).
- The tariff is low when the meter reading equals `low_value`; without a reading the schedule decides.
- Result `{"import_price", "export_price", "low", "schedule"}`.

## solar_surplus

The PV production above the home consumption.

- Input: `measurements`. Option `home` (default `total`).
- Production is the sum of `power_out` of all `solar` devices, each at least 0.
- Result `{"surplus": kW}`, never below zero.

## peak_limit

The quarter-peak limit and the protection levels of the current balance mode.

- Input: `measurements`.
- The limit depends on the mode setting: `quarter_peak_preset` uses the preset, `quarter_peak_target` the year mean plus `target_margin` (at least `peak_floor`), any other mode `peak_default`. The guard sits `guard_margin` below the limit and never below `peak_floor`. Protection starts at `enter_ratio` of the guard and ends at `release_ratio` of it.
- Options: `mode`, `preset` (names of runtime settings), `year_mean_device` (`grid`), `year_mean_field` (`year_mean`), `peak_default` 2.5, `peak_floor` 2.5, `guard_margin` 0.2, `enter_ratio` 0.90, `release_ratio` 0.80, `target_margin` 0.3.
- A missing or non-numeric setting counts as mode `manual_idle` and preset `peak_default`.
- Result `{"limit", "guard", "enter", "release"}` in kW.

## solar_forecast

The expected PV power from the cloud forecast of a weather app (the `openmeteo` app fires the event).

- No input. Needs at least one `solar` device with panel settings and an inverter, and the project `location`.
- Options: `event` (default `clouds_forecast`), `max_age` (seconds, default 21600).
- The controller subscribes to the event; the rule keeps the last valid payload (an invalid one is logged and the old forecast stays) and every tick stores the power expected now.
- Result `{"expected": kW or None, "current", "source"}`. `expected` is None while the forecast is stale or missing.

## home_profile

Learns the home power per weekday and hour.

- Input: `measurements`.
- Options: `home` (`total`), `file` (JSON file inside the project root that restores and saves the profile; the shipped yaml uses `db_persistent/energy_profile.json`), `weeks` (8), `min_samples` (30).
- The file is saved in a worker thread when an hour completed.
- Result `{"expected": kW or None, "source"}`; None while the slot has no data.

## battery_plan

Projects the batteries over the next hours and adds the grid charging that lowers the cost. Nothing is executed.

- Inputs: `measurements`, `home_profile`, `solar_forecast`, `tariff` (all four must be listed; the options `measurements`, `profile`, `forecast`, `tariff` name them).
- Options: `hours` (24), `efficiency` (0.9, above 0 up to 1).
- The batteries count as one pack; batteries without `energy` or a level are left out.
- Result `{"plan": Plan or None, "target": {"mode": "charge" | "auto", "kw"} or None}`. There is no plan without a battery level, profile data or a current PV forecast.

## cost

Counts the grid cost and the savings per day and month.

- Inputs: `measurements`, `tariff`. Options: `grid` (`grid`), `home` (`total`), `file` (restores totals; shipped yaml `db_persistent/energy_cost.json`), `save_every` (300 s), `max_gap` (300 s, the longest span a reading stands for).
- Result `{"day": totals, "month": totals}`: import and export energy, home and PV energy, unpriced energy and the savings from PV and battery.
