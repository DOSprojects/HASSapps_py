# Project overview

`project/` holds the user code that runs on the framework.

## Apps

| Package | App | Purpose |
|---|---|---|
| `a_demo` | `example1`, `example2`, `example_hass`, `example_oauth2` | Demonstrations of triggers, the simulator, the Home Assistant client and the OAuth2 device flow. |
| `a_controller` | `energy_controller` | Energy control: peak prediction, telemetry and balance decisions (see [Energy](#energy)). |
| `a_device` | `devices` | RF devices (pump, air, shutters) switched through Home Assistant with wind and day schedules. |
| `a_http` | `openmeteo`, `pws` | Weather data from HTTP sources. |
| `a_modbus` | `solis`, `enovates` | Solis inverter and Enovates charger, read and written over Modbus TCP. |
| `a_mqtt` | `dsmr` | Smart meter telegrams received over MQTT. |
| `a_nosort` | `astro_almanak`, `server_stats` | Sun and moon data, and host and Docker statistics (needs `/proc`, so Linux only). |

Systems behind Home Assistant that expose an entity are not an app. List them under `integrations.hass.watch` in `project.yaml`; the Home Assistant integration reads their entities every health cycle and reports them as links. `rflink` has no entity: the `devices` app reports the `rflink` link from the RF commands it sends.

`project/_config/runtime.yaml` lists the apps that are started. As in the Julia project, `enovates` and the demos are present but commented out.

## Modules

| Module | Location | Purpose |
|---|---|---|
| `sun` | `base/modules/sun` | Sun-based trigger (`TrigSun`, `sun_task`, `next_fire`, `sun_time`). |
| `almanak` | `project/modules/almanak` | Astronomical calculations for the sun, moon and planets. |
| `energy` | `project/modules/energy` | Home Assistant independent energy library: controller, settings, topology, quarter-peak prediction, balance strategy, solar forecast, tariff, consumption profile, battery plan and cost ledger. See [Energy](../4_energy/index.md). |

Add a package under `project/modules` and list it under `modules.project` in `project.yaml`. `project/integrations` is empty; shared code that belongs to the framework lives in `base/`.

## Energy

The library `project/modules/energy` decides; the app `energy_controller` talks to Home Assistant. Calculators, arbitrators and actors run on one base tick, configured by the YAML blocks `topology`, `calculators`, `arbitrators` and `actors` in `project/apps/a_controller/energy_controller.yaml`. The app does not start when that file is missing or empty.

The full documentation is the chapter [Energy](../4_energy/index.md):

| Topic | Page |
|---|---|
| Tick, phases, quantities, result store | [Concepts](../4_energy/concepts.md) |
| Settings file, topology, device settings | [Configuration](../4_energy/configuration.md) |
| Options and results of every rule | [Calculators](../4_energy/calculators.md), [Arbitrators](../4_energy/arbitrators.md), [Actors](../4_energy/actors.md) |
| Device events, published entities, persistence, forecast, troubleshooting | [Actors](../4_energy/actors.md), [Operation](../4_energy/operation.md) |

The module itself is listed under [Modules](#modules).

## Home Assistant packages

The `hass/` folder holds the Home Assistant side of the apps. See [Home Assistant packages](home-assistant-packages.md).

See the [project API reference](../5_reference/project-api.md) for the app classes.
