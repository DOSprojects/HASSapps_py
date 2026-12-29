# Repository ownership

```text
.
├── base/                   # Framework, built-in integrations and modules
│   ├── hassapp.py            # Process entry point
│   ├── core/                 # Framework core (engine, triggers, health, logging, project store)
│   │   └── engine_services/       # Services of the engine (runtime, settings, event bus, dispatcher, supervisors, file loader)
│   ├── integrations/         # Built-in integrations (hass, mqtt, modbus, ...)
│   └── modules/              # Built-in modules (shared code, e.g. steps, energy)
├── project/                # User project
│   ├── _config/              # Project YAML and local secrets
│   ├── apps/                 # User apps
│   ├── integrations/         # User integrations
│   └── modules/              # User modules
├── tests/                  # Tests (pytest), mirroring the code: core/, integrations/, modules/, apps/, examples/, support/ (shared fakes)
├── scripts/                # Development helper scripts (deploy to the Docker host)
├── hass/                   # Home Assistant packages: source/ YAML and generated _packages/ (run source/packager.py)
├── _docker/                # Dockerfile and entrypoint of the container
├── doc/                    # Sphinx documentation source and output
├── log/                    # Local runtime logs
├── db_sqlite/              # SQLite database files (git-ignored, mounted in Docker Compose)
└── pyproject.toml          # Dependencies, extras and tool settings
```

The Docker image contains Python and the runtime dependencies. Local Compose mounts `base/`, `project/` and `log/`, so development changes are visible without rebuilding the image. Mount `db_sqlite/` as well when a SQLite connection is configured, for example `./db_sqlite:/app/db_sqlite`; the deployment scripts neither upload nor delete it, so the databases survive a redeploy.

`base/` is on the Python path of the process, so the framework is imported as `core`, `integrations` and `modules`, and the apps import it the same way:

```python
from core import App, AppConfig, TrigEvery
from integrations.http_call import request
from modules.steps import steps_base
```
