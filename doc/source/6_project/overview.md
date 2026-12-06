# Project overview

`project/` holds the user code that runs on the framework.

## Apps

| Package | App | Purpose |
|---|---|---|
| `a_demo` | `example1`, `example2`, `example_hass`, `example_oauth2` | Demonstrations of triggers, the simulator, the Home Assistant client and the OAuth2 device flow. |
| `a_controller` | `energy_controller` | Energy control logic. |
| `a_device` | `devices` | RF devices (pump, air, shutters) switched through Home Assistant with wind and day schedules. |
| `a_http` | `openmeteo`, `pws` | Weather data from HTTP sources. |
| `a_modbus` | `solis`, `enovates` | Solis inverter and Enovates charger, read and written over Modbus TCP. |
| `a_mqtt` | `dsmr` | Smart meter telegrams received over MQTT. |
| `a_nosort` | `astro_almanak`, `server_stats` | Sun and moon data, and host and Docker statistics (needs `/proc`, so Linux only). |

Systems behind Home Assistant (for example `rflink`) are not an app. List them under `integrations.hass.watch` in `project.yaml`; the Home Assistant integration reads their entities every health cycle and reports them as links.

`project/_config/runtime.yaml` lists the apps that are started. As in the Julia project, `enovates` and the demos are present but commented out.

## Modules

| Module | Location | Purpose |
|---|---|---|
| `sun` | `base/modules/sun` | Sun-based trigger (`TrigSun`, `sun_task`, `next_fire`, `sun_time`). |
| `almanak` | `project/modules/almanak` | Astronomical calculations for the sun, moon and planets. |
| `energy` | `project/modules/energy` | Solar position and production helpers (`solar`). |

Add a package under `project/modules` and list it under `modules.project` in `project.yaml`. `project/integrations` is empty; shared code that belongs to the framework lives in `base/`.

## Home Assistant packages

The `hass/` folder holds the Home Assistant side of the apps. See [Home Assistant packages](../3_install_config/home-assistant-packages.md).

See the [project API](api.md) for the app classes.
