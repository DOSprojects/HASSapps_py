# Energy module

The `energy` module (`project/modules/energy`) is a Home Assistant independent energy library built from small pluggable rules. The app `energy_controller` is the caller: it reads the yaml, builds the rules and runs them on one base tick.

The full documentation is the chapter [Energy](../../7_energy/index.md): concepts, configuration, and the options and results of every rule. The design notes and build steps are in `project/modules/energy/analysis.md`.

There are three roles, run in this order on every tick:

- Calculators derive values: `measurements`, `tariff`, `solar_surplus`, `solar_forecast`, `peak_limit`, `quarterpeak_predict`, `home_profile`, `battery_plan` and `cost`.
- Arbitrators decide: `peak_guard`, `surplus_loads`, `grid_charge`, `plan_charge` and `quarterpeak_log`. The last one in a chain is the safeguard.
- Actors carry a result out: `device_commands`, `quarterpeak_hass` and `cost_hass`.

The module also holds `prices.py`, the price file of the `energy_prices` app.

Tests need no Home Assistant: see `tests/test_energy.py`, `tests/test_energy_controller.py` and `tests/test_energy_prices.py`.
