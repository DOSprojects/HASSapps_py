# Local run

Create `project/_config/project.yaml` and `project/_config/secrets.yaml` from the `*.example.yaml` files, then run:

```text
.venv\Scripts\python.exe base\hassapp.py
```

The VS Code task `HASSapps_PY: run local (new window)` starts the same command in a separate `cmd` window that stays open after the process exits.

The process puts `base/` on the Python path itself, so no `PYTHONPATH` is needed locally. In the container, `PYTHONPATH=/app/base:/app` does the same.

Use `Ctrl+C` for graceful shutdown. The console shows startup, running and stopped messages. Detailed engine logs are written to `log/main.log`; app logs are written under the configured app log paths.

A startup error, such as a missing configuration file, a missing secret or an integration that cannot be imported, is printed as `Startup failed: <ExceptionType>: <message>` and the process exits with code `1`.

To try the runtime without a Home Assistant instance, list `a_demo/example2.py` (which uses `hass_sim`) in `project/_config/runtime.yaml`.
