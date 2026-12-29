# HASSapps_PY

HASSapps_PY is a Python runtime for writing home automations as real programs. Each automation is an app that reacts to Home Assistant events, state changes, timers and scheduled times, and can also work with other systems such as HTTP services, MQTT and Modbus devices.

- Each automation is an *app*: a class with `initialize` and `terminate` hooks that registers callbacks for events, state changes and timers. Callbacks are synchronous or `async`.
- One `asyncio` event loop runs timers, events and the integrations. Synchronous callbacks run in a bounded worker pool. Callbacks of one app never overlap, and different apps run concurrently.
- Integrations are plug-ins: Home Assistant (`hass`), a simulator (`hass_sim`), HTTP listener and client (`http_listen`, `http_call`), MQTT (`mqtt`), Modbus (`modbus`), OAuth2 (`oauth2`) and devices (`device`).
- One rotating log file per app and per integration, health supervision with restarts of stalled apps, bounded callback queues, and hot reload of app files.

The framework (`base/`) ships in the Docker image. Your apps, modules and configuration stay in `project/`.

## Why HASSapps_PY

The main purpose of HASSapps_PY is to interact with Home Assistant. It is the result of several years of working with different automation tools.

I started with the automations built into Home Assistant. These proved very limited and difficult to test. I then switched to Node-RED, which makes it easy to try things out and to build flows quickly, and which has a large community with many ready-made building blocks. However, for larger installations it became very hard to keep an overview, and the flows were not easy to debug. Moreover, I ended up writing large function blocks in JavaScript, which defeated much of the purpose of Node-RED, since the logic was no longer expressed in the visual flow.

Next I moved to AppDaemon, in which apps are written as real code and can be developed in a proper IDE. To avoid repeating the same code in every app, I built a complete framework of my own on top of it. This framework added a great deal of monitoring, backoff and reconnect logic, together with Python integrations for the systems I use. After some time I asked myself whether it was still elegant to keep this framework as a layer on top of AppDaemon, particularly since many AppDaemon features, such as the dashboard, were not used at all. In addition, on several occasions I had to hack into the AppDaemon source code itself, which I consider poor practice.

That led to the question of why not build, from the ground up, something that contains only what is needed. With the help of AI agents this has become increasingly practical. I first built it in Julia ([HASSapps_JL](https://github.com/DOSprojects/HASSapps_JL)), as a test case to see how far this approach could be taken. HASSapps_PY is the port of that runtime to native Python, with the same concepts and behaviour.

## Documentation

Full documentation: https://dosprojects.github.io/HASSapps_py/.

The sources are in `doc/source/`. Build them locally with the task "Local: Rebuild docs", or run `python -m sphinx -E -b html doc/source doc/build/html` (output in `doc/build/html/`).

## Layout

| Folder | Content |
| --- | --- |
| `base/` | Runtime: `core/` (engine, engine services, logging), `integrations/` and `modules/` (shared step libraries). |
| `project/apps/` | Your apps, grouped in folders such as `a_modbus` and `a_demo`. |
| `project/_config/` | `project.yaml` (static settings), `runtime.yaml` (apps and log levels), `secrets.yaml`. |
| `tests/` | Tests; they use fakes and simulators, so no Home Assistant instance is needed. |
| `scripts/` | Deployment and maintenance scripts for the Docker host. |
| `_docker/` | Dockerfile and entrypoint. |
| `doc/source/` | Sphinx documentation. |

## Configuration

- `project/_config/project.yaml`: engine, integrations, logging. Read once at startup; a change needs a restart.
- `project/_config/runtime.yaml`: the `apps` list (optionally with a `log_level` per app file) and the `log_levels` section. It is watched, so a change applies without a restart.
- `project/_config/secrets.yaml`: secret values, referenced from `project.yaml` as `{secret: name}`. Never commit it. `secrets.example.yaml` shows the keys.
- `secrets.yaml` in the repository root holds the settings of the deployment scripts (Docker host, user, path). It stays on the dev PC.

## Develop

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[test,dev,deploy,docs]"
.venv\Scripts\python.exe -m pytest
.venv\Scripts\ruff.exe check .
```

Run locally, for example with the simulator app `a_demo/example2.py` enabled in `runtime.yaml`:

```powershell
.venv\Scripts\python.exe base\hassapp.py
```

The VS Code tasks in `.vscode/tasks.json` wrap these commands.

## Deploy to the Docker host

The container runs on a Docker host, for example a NUC (`420_hassapps_py`). The image is built there from `_docker/Dockerfile` and started as a Portainer stack. The image holds Python and the runtime dependencies, not your code: `base/`, `project/` and `log/` are mounted at runtime, so code and configuration changes need a restart, not a rebuild.

Fill in the root `secrets.yaml` first (`docker_host`, `docker_user`, `docker_root`, optionally `docker_pwd`). It is never uploaded. The runtime secrets are in `project/_config/secrets.yaml`, which is uploaded because the app needs them. Then use the tasks:

1. "HASSapps_PY Container: Copy to Docker host" uploads `base`, `project`, `_docker` and `pyproject.toml`.
2. "HASSapps_PY Container: build docker image" builds the image.
3. "HASSapps_PY Container: Restart" restarts the container.
4. "HASSapps_PY Container: Fix ownership" repairs file ownership of the project on the Docker host.
5. "HASSapps_PY Container: Delete base, project and logs" empties those folders for a clean redeploy.

Changes in `base/` or `project.yaml` need a rebuild or restart. Changes in `project/apps/` and `runtime.yaml` apply by hot reload. Details are in the *Install and configuration* and *Development* chapters of the documentation (`doc/source/3_user_project/`, `doc/source/2_install_dev/remote-deployment.md`).

## Home Assistant scrape

The task "Local: Scrape Home Assistant" (`scripts/scrape_hass.py`) writes the configuration, entities, registries and integrations of your Home Assistant to YAML files in `ha_scrape/`. The output holds personal data and is ignored by git.

## Credits

HASSapps_PY follows the app model of [AppDaemon](https://appdaemon.readthedocs.io/) by Andrew Cockburn and its contributors: apps are classes with initialize and terminate hooks that register callbacks for state changes, events, timers and scheduled triggers. A lot of the names and ideas (apps, handles, listeners, the plugin settings of an integration) come from that design. So all credits go to the AppDaemon authors for showing how well this approach works with Home Assistant.

HASSapps_PY is an independent project and is not affiliated with AppDaemon or Home Assistant.

<!-- page-end -->

## License

MIT. See [LICENSE](LICENSE).
