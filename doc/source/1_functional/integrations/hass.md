# Home Assistant (`hass`)

## Purpose

The `hass` integration is the authenticated Home Assistant client. It keeps a WebSocket connection for events, commands and an entity-state cache, and uses the Home Assistant REST API for state writes and REST operations. It starts before applications and publishes `plugin_started` and `plugin_stopped` events.

## Configuration and startup

Add `hass` to `integrations.core`; the client is `integrations/hass/hass.py` and is the default backend (`entity_domains = "*"`) of [entities](entities.md). Its `integrations.hass` mapping requires `url` and `token`; `url` must start with `http://` or `https://`. The optional keys are:

| Key | Behaviour |
|---|---|
| `port` | Appended to `url` when present. |
| `events` | List of WebSocket event types to subscribe to. An empty or omitted list subscribes to all events. |
| `timeout` | Request, WebSocket open/close, and command timeout in seconds; default `10.0`. |
| `retry`, `retry_max`, `retry_stable` | Reconnect backoff: initial delay, maximum delay, and stable connection time before reset; defaults are `5.0`, `60.0`, and `30.0`. |
| `refresh` | Stored on the client; it does not start a refresh loop. Default `0.0`. |
| `max_pending` | Maximum unfinished REST tasks created from the event loop; default `200`. |
| `monitor` | Optional mapping with `sensor` and `command` entity IDs for health reporting and commands. |
| `watch` | Optional list of mappings with `name`, `entity`, optional `up` states (default `on`, `online`, `connected`) and `expect_every` seconds (default `0`). |

For example, the connection section has this shape (runtime values are resolved from configuration before startup):

```yaml
integrations:
  hass:
    url: http://homeassistant
    port: 8123
    token: {secret: ha_token}
    timeout: 10.0
    retry: 5.0
    retry_max: 60.0
    retry_stable: 30.0
    events: []
    max_pending: 200
```

`start_from_config` of `entities` validates the mapping, creates and registers `HomeAssistantClient`, then starts its reconnect task. A missing section, `url`, or `token`, an invalid event list, or invalid watch mapping stops startup with `ValueError`.

## What apps receive

The client exposes cached state through `get_state(entity_id)`, `get_states(domain=None)`, `entity_exists`, `config`, and `service_defs`. The cache and its lookups come from the shared base `EntityStore`, which `mem` also uses. A state record contains Home Assistant's `entity_id`, `state`, `attributes`, and other returned fields.

```python
sensor = self.hass.get_state("sensor.temp")
if sensor is not None:
  self.logger.info("temperature %s", sensor["state"])
```

For a typed value use the readers `get_string`, `get_float`, `get_int`, `get_bool`, `get_time` and `get_timestamp`. Each returns `None` when the entity is unknown, `unavailable` or `unknown`, or the state cannot be converted. The keyword `max_age` (seconds, measured from `last_updated`) also gives `None` for a state that is too old, and `now` sets the time that age is measured against. `get_bool` accepts `on`/`off`, `true`/`false` and `1`/`0`, `get_int` only whole numbers, and a time without offset is read as UTC. The simulator `LibHassSim` has the same readers.

```python
power = self.hass.get_float("sensor.power", max_age=60)
```

Authenticated WebSocket methods are `call_service`, `fire_event`, `call_ws`, and `ping`. The dynamic service proxy maps attributes to `domain/service`:

```python
await self.hass.services.rflink.send_command(device_id="pump", command="on")
```

REST methods include `rest`, `arest`, `set_state`, `remove_entity`, `render_template`, `template_value`, `get_history`, and `get_logbook`. State writes are serialized and merge new attributes with cached attributes unless `replace=True`.

WebSocket events are forwarded to the named event bus. A `state_changed` event also updates the cache and adds `entity`, `old`, and `new` fields to its payload. The `TrigState` trigger can therefore consume a state change:

```python
self.add_handle("temp", TrigState("sensor.temp"), App.on_temp)
```

## Home Assistant steps

The integration's steps are used with the pipeline API described in [steps](../modules/steps.md):

- `get_state` and `set_state` are in `modules.steps.steps_entities`, like the steps below.
- `set_sensor(state, entity_id=...)` publishes the pipeline value.
- `set_sensor_attr(state, entity_id=...)` publishes `data["state"]` and `data["attr"]`; without a state it keeps the cached state.
- `set_binary_sensor(state, entity_id=...)` publishes a boolean as `on` or `off`.
- `set_refresh(state, entity_id=...)` publishes seconds since the previous call; the first call stops silently.
- `set_timestamp(state, prefix=...)` writes `<prefix>_timestamp` and the refresh entity while preserving the timestamp value.

```python
state = PipelineState.init_pipeline(self, value)
steps_conversion.to_float(state)
set_sensor(state, entity_id="sensor.room_temperature")
```

A missing integration is an `ERROR` pipeline stop. Missing values and expected first-refresh conditions use `SILENT` as implemented by the steps.

## Timeouts, reconnect and cancellation

WebSocket authentication, opening, commands and REST requests use `timeout`. A lost connection fails pending WebSocket commands with `HassError("disconnected", ...)`, marks the link down, and reconnects using exponential backoff bounded by `retry_max`; `retry_stable` resets the backoff after a stable connection.

From an async callback, REST methods return an `asyncio.Task`; await it to receive the result or `HassError`. From a worker thread they block for at most twice `timeout`. Calls before `start` fail with `not_started`. When `max_pending` is reached, the call fails with `queue_full` and logs a warning. Unawaited task failures are logged.

`stop()` closes the socket, waits for the reconnect task, cancels pending REST and monitor tasks, and closes the HTTP client. A command or REST failure raises `HassError` with a code such as `timeout`, `connection`, an HTTP status, `not_connected`, or `disconnected`.

## Health, failure and logging

Connection failures are warnings in the `hass` integration logger and update the `hass:websocket` health link. `monitor.sensor` publishes app and link health only while connected, replacing its attributes. `monitor.command` accepts engine health commands from the configured input entity and clears the helper afterward. Each `watch` link is `unavailable` while disconnected and otherwise fails when the entity is missing, has a non-up state, or is older than `expect_every`.

Entity IDs are validated as lowercase `domain.object` identifiers. Service calls reject malformed `domain/service` names. The client never logs the authentication token.

## Testing

Tests use local fake WebSocket and HTTP servers. They verify authentication, state caching, service proxy calls, ordered writes and merged attributes, bounded pending requests, timeout/error codes, monitor commands, and watched-link health without a live Home Assistant instance. See `tests/integrations/test_hass.py` and `test_hass_startup.py`.
