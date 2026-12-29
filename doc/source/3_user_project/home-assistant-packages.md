# Home Assistant packages

The `hass/` folder holds the Home Assistant side of the apps: the helpers (`input_*`) and template sensors the apps read and write. It is shared with the Julia project, so both runtimes use the same entity layout.

```text
hass/
├── source/
│   ├── packager.py         # Generates the packages from the plain YAML files
│   └── <group>/<app>.yaml  # One file per app: entities and their attributes
└── _packages/              # Generated Home Assistant packages (copy to the HA config)
```

## Source files

Each source file lists the entities of one app by domain (`input_boolean`, `input_number`, `input_select`, `input_text`, `input_datetime`, `sensor`, `binary_sensor`) with only the attributes that matter, such as `icon`, `min`, `max` or `unit_of_measurement`. Unknown attributes produce a warning, not an error.

| Source | App |
|---|---|
| `a_controller/energy_controller.yaml` | `energy_controller` |
| `a_device/devices.yaml` | `devices` |
| `a_http/openmeteo.yaml`, `a_http/pws.yaml` | `openmeteo`, `pws` |
| `a_modbus/enovates.yaml`, `a_modbus/solis.yaml` | `enovates`, `solis` |
| `a_mqtt/dsmr.yaml` | `dsmr` |
| `a_nosort/astro_almanak.yaml`, `a_nosort/server_stats.yaml` | `astro_almanak`, `server_stats` |
| `a_rest/hassapps_py.yaml` | Command input and status sensor of the runtime itself. |

The monitor package is named `hassapps_py` (`hassapps_py_cmd`, `hassapps_py_status`), so the Python and Julia runtimes can run in parallel against one Home Assistant without sharing entities.

## Generating the packages

```text
.venv\Scripts\python.exe hass\source\packager.py
```

The packager needs `pyyaml`, which is a runtime dependency. It reads `hass/source` and writes one file per source to `hass/_packages`. The options `--source`, `--output` and `--name` select other locations or a single package.

Copy the generated files to the `packages/` folder of the Home Assistant configuration, check that `homeassistant: packages: !include_dir_named packages` is enabled in `configuration.yaml`, and reload or restart Home Assistant.

## Keeping apps and packages aligned

Entity names in the apps must match the packages. When an app gains or renames an entity, change its source file, run the packager and update the Home Assistant copy. A test of the app that checks its entity names against the source file catches drift early (see `tests/apps/test_devices_app.py`).

A package does not define attributes. The source file lists the entity, its helper settings (for example `min`, `max`, `options`) and static fields such as the icon. The app writes the attributes with the state at runtime, so do not add them to the source file.
