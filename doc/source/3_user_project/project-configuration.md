# Project configuration

`project/_config/project.yaml` configures the runtime. `project.example.yaml` is a template with the same structure. Values can be literals or secret references (see [Secrets](secrets.md)). A missing file or secret stops the startup with a clear error.

## Engine

```yaml
engine:
  app_dir: project/apps
  integration_dir: project/integrations
  max_queued_per_app: 50
  file_watch_interval: 60.0
```

| Key | Meaning |
|---|---|
| `app_dir`, `integration_dir` | Locations of the project code. |
| `max_queued_per_app` | Queue limit per app. Events beyond it are dropped with a warning in the runtime log. Default 50. |
| `slow_callback_ms` | A callback that runs at least this many milliseconds is logged as `status=slow` in the runtime log. Default `0` (off). |
| `file_watch_interval` | Seconds between hot-reload checks. `0` turns hot reload off. |

The health supervisor is configured in `engine.supervisor`: `scheduler_interval`, `startup_check_delay`, `log_interval`, `restart_delay`, `restart_throttle`, `restart_max` and `restart_lock_timeout`.

## Location

`location` has `latitude`, `longitude`, `elevation` and `time_zone`, normally taken from secrets.

## Integrations

```yaml
integrations:
  core: [http_listen, hass, mqtt, http_call, modbus, device]
  project: []
```

Each list names packages that are imported in the listed order: core from `base/integrations`, project from `project/integrations`. Order matters within a list only when one entry imports another; core always loads before project. A name that cannot be imported stops the startup. Integrations start before the apps. An integration with a `start_from_config` function is started with its `integrations.<name>` section; the others (`http_call`, `modbus`, `device`) are libraries that apps import.

## Retry settings

`http_listen`, `hass` and `mqtt` share the same reconnect keys, all in seconds:

| Key | Meaning |
|---|---|
| `retry` | First wait after a failure. |
| `retry_max` | Largest wait; the wait doubles per failure. |
| `retry_stable` | How long a connection must stay up before the wait resets to `retry`. |

## HTTP listener

```yaml
integrations:
  http_listen:
    port: {secret: app_port}
    host: 0.0.0.0
    max_body: 1048576
```

`port` is required. Endpoints are added by apps with `add_endpoint`. The listener runs on `aiohttp`. `max_body` is the largest accepted request body in bytes (default 1 MiB); larger requests get HTTP 413. Endpoint tokens are compared in constant time.

## Home Assistant

```yaml
integrations:
  hass:
    url: {secret: ha_url}
    port: {secret: ha_port}
    token: {secret: ha_token}
```

`url` and `token` are required. Optional keys: `port`, `events`, `timeout`, `refresh` and `max_pending`. The Julia `monitor` key is not supported.

### REST calls from apps

The state writes and REST calls of the client (`set_state`, `rest`, `arest`) use `httpx` and behave according to where they are called:

| Called from | Behaviour |
|---|---|
| A synchronous callback (worker pool) | Blocks until Home Assistant answers and returns the result. Raises `HassError` on a failure or a timeout. |
| An `async` callback (event loop) | Returns an `asyncio.Task` at once. `await` it to get the result or the `HassError`. Without `await` the write is fire-and-forget and a failure is only logged. |

Writes are sent one at a time in call order, so attribute merging stays consistent. The local state cache is updated from the answer of Home Assistant, not before. The loop accepts at most `max_pending` (default 200) unfinished requests; beyond that a call raises `HassError` with code `queue_full` and logs a warning. A call before the client has started raises `HassError` with code `not_started`. `set_state` accepts `attributes=`, as the simulator does.

## MQTT

```yaml
integrations:
  mqtt:
    client_host: {secret: mqtt_host}
    client_port: {secret: mqtt_port}
    client_user: {secret: mqtt_user}
    client_password: {secret: mqtt_password}
```

Optional: `client_id` (default `hassapps`) and `keep_alive` (default 30).

## HTTP call and Modbus

`http_call` and `modbus` have no section. `http_call.request` and the `fetch_http` step are coroutines built on `httpx`: they take a timeout, a response size limit and retries per request, retry GET requests only, and open a per-host circuit breaker after repeated connection failures. An app creates a `modbus.Connection(host, port, ...)` with its own timeout, retry and reconnect settings; the connection is asynchronous (`pymodbus`), and requests on one connection run one at a time, each caller awaiting its own answer.

## Logs

```yaml
logs:
  log_dir: log
  log_main: main.log
  log_health: health.log
  log_runtime: runtime.log
  log_size: 1048576
  log_generations: 2
  external_libraries:
    pymodbus: {integration: modbus}
```

`log_size` is a number of bytes or a string such as `"1MB"`. App configuration can override these values per app. `log_runtime` is the runtime log. It holds one `key=value` line for each callback that failed, was slow or was dropped. At `log_levels.runtime: DEBUG` it holds one line for every callback (see below). The `external_libraries` entry routes a third-party logger to the log of an integration; a change to this section needs a restart. Levels are not set here: the old `log_level`, `log_integration_level`, `log_runtime_level` and `level` keys raise an error at startup.

### Log levels

`project/_config/runtime.yaml` holds the app list and the log levels. The engine checks the file every `file_watch_interval` seconds, so a change applies without a restart. A removed entry returns to the default, and an invalid file is logged and ignored. A change to `project.yaml` needs a restart.

```yaml
apps:
  - a_demo/example2.py
  - file: solis/app_solis.py
    log_level: DEBUG         # per app file; overrides the log_level of the app itself
log_levels:
  engine: INFO               # engine and health logs
  runtime: DEBUG            # runtime.log: every callback, not only failed, slow and dropped ones; default INFO
  integrations: INFO         # all integration logs
  libraries:
    pymodbus: DEBUG          # third-party loggers, default WARNING
```

A step that stops silently writes a DEBUG line, so set `log_level: DEBUG` for an app to see why it did nothing.
