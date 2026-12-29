# Operations and recovery

How to deploy, check, and recover the runtime on the Docker host. Setup is in [Docker installation](../2_install_dev/docker-installation.md) and [Remote deployment](../2_install_dev/remote-deployment.md).

## Deploy a change

1. Run the tests locally: `.venv\Scripts\python.exe -m pytest -q`.
2. Run the VS Code task `HASSapps_PY Container: Copy to Docker host`.
3. Run `HASSapps_PY Container: Restart`.
4. Check `log/main.log` for the startup lines and for warnings about missing secrets or integrations that failed to start.

A code change needs a restart, not a rebuild. Rebuild the image only when the dependencies in `pyproject.toml` change.

## Check health

- `log/health.log` has a periodic row per app: status, runs, failures, restarts and the age of the last run and heartbeat.
- `log/main.log` and one log per app hold the callback errors with the app name.
- `log/runtime.log` has one line per callback that failed (`status=failed`), was slow (`status=slow`, see `slow_callback_ms`) or was dropped because the queue was full (`status=dropped`). At `log_levels.runtime: DEBUG` in `runtime.yaml` it has a line for every callback. Example: `callback app=AppSolis cb=on_solis_grid status=ok ms=318`.
- `Engine.health_command("<app>:snapshot")` returns the row of one app and `"<app>:restart"` reloads it. No external trigger (such as the `hassapps_py_cmd` helper) is wired to it yet.

## What recovers by itself

| Failure | Behavior |
|---|---|
| Callback raises | The error is logged with the app name; the failure counter increases and the app continues. |
| Callback hangs or the heartbeat stops | The supervisor reloads the stalled app, one at a time, waiting `restart_delay` and multiplying the wait by `restart_throttle` up to `restart_max` after repeated restarts. |
| App lock cannot be taken | The restart ends as `lock_timeout` and is retried later with the same throttling. |
| Queue is full | The event is dropped and a warning is logged. |
| HTTP listener, Home Assistant or MQTT connection lost | The integration reconnects with the `retry`, `retry_max` and `retry_stable` settings. |
| App file changed | The app is reloaded when `file_watch_interval` is not 0. |
| Container stops | `docker stop` sends `SIGTERM`; apps stop first, then integrations, then the workers. The `unless-stopped` policy starts the container again after a host restart. |

## Manual recovery

1. **One app misbehaves.** The supervisor restarts a stalled app by itself. To force it, touch the app file (hot reload) or restart the container; if it keeps failing, comment it out in `project/_config/runtime.yaml` and restart.
2. **Startup stops with a configuration error.** The message names the missing file, secret key or module, never a secret value. Fix `project.yaml` or `secrets.yaml` and restart.
3. **A bad deployment.** Run `HASSapps_PY Container: Delete base, project and logs`, then `HASSapps_PY Container: Copy to Docker host` from the last good version, then restart. `clear_apps.py` removes the remote `base/`, `project/` and `log/`, so use it only when a clean copy is intended.
4. **Home Assistant entities missing.** Regenerate the packages (see [Home Assistant packages](home-assistant-packages.md)), copy them to Home Assistant and reload.
5. **Log files unreadable on the host.** Run `HASSapps_PY Container: Fix ownership`.
