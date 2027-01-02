# Operation

## Data flow

```text
Home Assistant ─► state cache ─► measurements ─► calculators ─► arbitrator chain ─► actors ─┬─► Home Assistant sensors
                                      ▲                                                     └─► device events ─► device apps
                       weather app ───┴─ mem.clouds_forecast tag ─► solar_forecast
```

The controller never calls a device. Decisions are published as sensors and fired as events; a device app owns the command.

## Behavior of the balance modes

The `mode` helper changes what the rules do without a restart:

| Mode | Effect |
|---|---|
| `manual_idle` | The guard is blocked and nothing is switched. A missing mode counts as `manual_idle`. |
| `quarter_peak_preset` | The peak limit is the value of the preset helper. |
| `quarter_peak_year` | The peak limit is the year mean, at least `peak_floor`. |
| `quarter_peak_month` | The peak limit is the highest quarter peak of the month so far, at least `peak_floor`. |
| `night_tariff_boost` | `grid_charge` also charges from the grid during the low tariff. |

The `policy` helper (`solar_first` or another value) decides whether `grid_charge` serves the solar surplus before the grid.

The mode and the cadence of a rule are not changed at runtime: edit the YAML and the app reloads.

## Persistence

`week_profile`, `cost` and `bill` keep their data in JSON files under the project root (`db_persistent/energy_week_profile.json`, `db_persistent/energy_cost.json`, `db_persistent/energy_bill.json`). They are restored at start and saved in a worker thread. A path outside the project root is rejected. An empty `file` keeps the data in memory only. A crash loses at most the time since the last save (`save_every` for the cost).

## Published entities

| Entity | Content |
|---|---|
| `sensor.ems_quart_*` | Quarter-peak run, prediction, previous prediction and mean power per device. |
| `sensor.ems_balance_state` | State `<arbitrator>:<reason>`, attributes with the actions. |
| `sensor.ems_cost_day`, `sensor.ems_cost_month` | Cost so far, with the other totals as attributes. |
| `sensor.ems_bill_elek_variable`, `sensor.ems_bill_elek_all_in`, `sensor.ems_bill_gas_variable`, `sensor.ems_bill_gas_all_in` | Today's cost in EUR without and with the fixed costs; they start again at midnight. |

The Home Assistant packages define the helper entities and template sensors; see [Home Assistant packages](../3_user_project/home-assistant-packages.md).

## Troubleshooting

| Symptom | Check |
|---|---|
| The app does not start | The log lists every configuration problem. Typical: a missing `provides`, an unknown `rule`, a missing device setting. |
| Nothing is switched | The `mode` helper is `manual_idle` or missing; the guard is in its hold; check `sensor.ems_balance_state` for the reason. |
| A rule seems idle | Its input is older than `max_age_ticks` and counts as missing; check the producer's `n_ticks` and that its health counters do not show failures. |
| No solar forecast | The project `location` is missing, there is no `solar` device, or the weather app does not store `mem.clouds_forecast` (the `mem` integration is not running, a warning is logged). |
| No plan | No battery has `energy` and a level, the home profile has no data yet, or the PV forecast is stale. |
| A device does not react | Check that `prefix` matches the device app's `action_event`, and that the device app listens for `<prefix>_<device>`. |

## Testing

No Home Assistant is needed. The rules run on a fake context and fake state cache:

```text
tests/energy/test_energy.py              config, sequencer and every rule
tests/energy/test_energy_controller.py   the app against a fake Home Assistant client
tests/energy/test_energy_prices.py       the price file of the energy_prices app
```
