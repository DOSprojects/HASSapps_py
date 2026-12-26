# mem

In-memory tagged state with change events. It works like the Home Assistant state cache, but nothing is sent to Home Assistant. An app publishes a value under a tag, any app reads the last value at any time, and a change is published on the event bus as `state_changed`, so a `TrigState` subscribes to a tag like to a Home Assistant entity.

## Tags and values

- A tag is `mem.<name>`: lower-case letters, digits and underscores. It never collides with a Home Assistant entity.
- A value is any copyable, JSON-serializable object, for example a forecast payload.

## Use

In a pipeline, use the `entities` steps (`from modules.steps.steps_entities import set_state, get_state`); the `mem.` prefix selects this store:

```python
set_state(state, entity_id="mem.clouds_forecast")   # stores state.data
get_state(state, entity_id="mem.clouds_forecast")   # replaces state.data
```

Outside a pipeline, use the store from the app state:

```python
mem = ctx.state["mem"]
mem.set_state("mem.clouds_forecast", {"start": 0, "step": 3600, "clouds": [10, 20]})
mem.get_value("mem.clouds_forecast", max_age=7200)   # last value, or None
mem.get_states("mem")                                # all mem tags
```

`set_state` publishes `state_changed` only when the value or attributes changed (or with `force=True`). The event carries `entity`, `entity_id`, `old`, `new`, `old_state`, `new_state`, `attributes` and `metadata = {"origin": "mem"}`. Subscribe with `TrigState(entity="mem.clouds_forecast")`. The typed readers (`get_float`, `get_int`, `get_bool`, `get_string`, `get_time`, `get_timestamp`) work as on the hass client.

Attributes merge into the stored ones unless `replace=True`, as in Home Assistant. `Mem` and the hass client share the base `EntityStore` (`get_state`, `get_states(domain)`, `entity_exists`). Call `set_state` from the event loop; the event queue is not thread safe.

## Configuration

List `mem` in the integrations of the project config. The settings are optional:

```yaml
integrations:
  mem:
    max_tags: 200        # most tags held
    max_bytes: 1000000   # largest value, as JSON text
```

A value over the limit, an invalid tag or too many tags raise `ValueError`.