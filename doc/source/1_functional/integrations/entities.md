# Entities

One facade for entity states. The domain of the entity ID picks the backend: `mem.<name>` goes to the [mem](mem.md) store, every other domain to [hass](hass.md). Both backends publish the same `state_changed` event, so `TrigState` works for either.

The contract is in the core: `core/entities.py` (the `Entities` router with the typed readers) and `core/entity_store.py` (the cache base `EntityStore` and `state_changed_data`). The backends are the integrations `hass` and `mem`, listed in `integrations.core` as usual; a future backend (for example `keep.` or `db.`) only declares its domains. A backend declares `entity_domains`: a tuple of domains such as `("mem",)`, or `"*"` for the default backend that takes every other domain (`hass`). `ctx.state["entities"]` is the router and needs no settings; `ctx.state["hass"]` and `ctx.state["mem"]` stay available. The backends are looked up on every call, so a missing backend only fails the calls that need it (`RuntimeError`).

```python
entities = ctx.state["entities"]   # or Entities(ctx.state), which the steps use
entities.set_state("mem.clouds_forecast", payload)    # mem: any JSON value
entities.set_state("sensor.room", 21.5, attributes={"unit_of_measurement": "°C"})
entities.get_state("mem.clouds_forecast")             # record copy or None
entities.get_states("mem")                            # one domain; no argument = all running backends
```

`set_state(entity_id, state, *, attributes=None, replace=False)` returns what the backend returns: whether an event was published for mem, the response or task for Home Assistant. The typed readers (`get_float`, `get_bool` and so on) come from `StateReaders`.

## Pipeline steps

- `get_state(state, entity_id=...)` replaces the pipeline value with the state value; `SOFT` stop when unknown, `ERROR` when a backend is not running.
- `set_state(state, entity_id=...)` publishes the pipeline value; `SILENT` stop without a value, `ERROR` when refused.

The Home Assistant steps `set_sensor`, `set_sensor_attr`, `set_binary_sensor`, `set_refresh` and `set_timestamp` are in the same module, so apps import every entity step from `modules.steps.steps_entities`.

## Shared base

`EntityStore` (`core.entity_store`) holds the `_states` cache with `get_state` (deep copy), `get_states(domain)` and `entity_exists`. `HomeAssistantClient` and `Mem` both extend it.
