# MQTT (`mqtt`)

## Purpose

The MQTT integration maintains one asynchronous broker connection, subscribes to app-registered topic filters, turns accepted messages into named engine events, and provides an async publish helper and pipeline step. It uses `aiomqtt` and does not create one thread per subscription.

## Configuration and startup

Add `mqtt` to `integrations.core`. Its `integrations.mqtt` mapping requires `client_host`, `client_port`, `retry`, `retry_max`, and `retry_stable`. Optional keys are `client_user`, `client_password`, `client_id` (default `hassapps`), and `keep_alive` (default `30`). The retry values are seconds.

```yaml
integrations:
  mqtt:
    client_host: broker.example
    client_port: 1883
    client_user: {secret: mqtt_user}
    client_password: {secret: mqtt_password}
    client_id: hassapps
    keep_alive: 30
    retry: 5.0
    retry_max: 60.0
    retry_stable: 30.0
```

`start_from_config` validates the section, creates `MqttClient`, registers it as `engine.integrations["mqtt"]`, and starts its background reconnect task. Host URL schemes are stripped. Invalid host, port, keep-alive, or retry ordering raises `ValueError`.

## Receiving messages and triggers

Apps register `TrigMqtt` with a topic filter, optional `min_interval`, and optional `accept(topic, payload)` predicate. Creating the trigger subscribes the filter; cancelling it removes the named registration and unsubscribes when no registration still uses that filter.

```python
self.add_handle(
  "water",
  TrigMqtt(topic="emon01/dev/water_cons", min_interval=60),
  AppDsmr.on_water,
)
```

The filter supports literal topic parts, `+`, and a terminal `#`. A matching accepted message becomes an event named `mqtt_<generated-name>` with this payload:

```python
{"topic": "emon01/dev/water_cons", "payload": "123"}
```

The predicate sees raw bytes and runs before interval gating. A rejected message does not consume the interval. Payload bytes are decoded as UTF-8 with replacement only after acceptance. The receive loop handles each matching registration independently and serializes its interval check with a lock.

## Publishing

`publish(client, topic, payload, retain=False, qos=0)` sends text or bytes when the client is connected. Wildcards are forbidden for publishing and QoS must be `0`, `1`, or `2`.

The async `write_data` step accepts text, bytes, numbers, and booleans; numbers and booleans are converted with `str()`. It wraps publish in `asyncio.wait_for` with a default ten-second timeout and raises a pipeline stop using its `stop_type` for invalid data, a disconnected client, broker errors, invalid topics, or timeout.

```python
state = PipelineState(21.5)
await write_data(client=mqtt, topic="home/temperature", state=state, qos=1, retain=True)
```

## Reconnect, cancellation and failure handling

The client runs one reconnect loop. On connection it subscribes each distinct registered filter, marks the `mqtt` link healthy, and receives messages until the connection ends. Exceptions are logged as warnings, the link is marked failed, and reconnect waits use exponential backoff bounded by `retry_max`; `retry_stable` resets the backoff after a stable connection.

`stop()` sets `running` false, cancels the receive task, waits for it, and lets the client context close the broker connection. Cancellation propagates through the receive loop. A failed message handler is caught and logged as a warning so it cannot terminate the library receive loop.

Publishing while disconnected raises `RuntimeError`. Publish errors are surfaced to `write_data` as pipeline stops. No retry is performed for an individual publish.

## Testing and logging

`tests/integrations/test_mqtt.py` calls `_on_message` directly with an in-memory engine and uses a fake broker for `write_data`. It covers topic matching, predicates, minimum intervals, payload conversion, wildcard rejection, disconnected publishing, cancellation of a blocked receive task, and invalid configuration. Integration connection warnings are written through the `mqtt` integration logger.

See [steps](../modules/steps.md) for pipeline stop types and [Home Assistant](hass.md) for a common publishing target.
