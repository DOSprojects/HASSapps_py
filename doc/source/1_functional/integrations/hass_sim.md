# Home Assistant simulator (`hass_sim`)

## Purpose

`LibHassSim` is an in-memory Home Assistant entity store for deterministic tests and demonstrations. It has no network connection and no YAML startup section. An app creates it directly and normally stores it in `app.ctx.state`.

## Starting and configuring

There is no `start_from_config` function and no `integrations.hass_sim` configuration mapping. The package is loaded when the app imports it. Construct the simulator with an optional entity-to-domain mapping:

```python
self.ctx.state["hass"] = LibHassSim(
  {"sensor.temp": "sensor", "binary_sensor.motion": "binary_sensor"},
  on_change=self._on_change,
)
```

Entity IDs are stored as strings. Domain hyphens are normalized to underscores. `rng` accepts a `random.Random` instance for reproducible initial and randomized values. `connected` chooses the initial connection state. `on_change(entity_id, old, new, attributes)` receives changes, and `on_connection(connected)` receives connection transitions.

## API for apps and tests

- `configured_entities()` returns configured IDs in sorted order.
- `get_state(entity_id)` returns `entity_id`, normalized `domain`, `state`, and copied `attributes`.
- `get_states()` returns a state record for every configured entity.
- `set_state(entity_id, value, attributes=None)` stores a value and optionally replaces that entity's attributes. The change callback runs only when the value changes.
- `randomize()` assigns a representative random value for each configured domain and returns all states.
- `is_connected()`, `connect()`, and `disconnect()` expose and change connectivity.

A typical timer-driven app randomizes a sensor, reads it, and fires a normal engine event:

```python
hass.randomize()
state = hass.get_state("sensor.temp")
self.ctx.engine.fire_event("ping", {"state": state})
```

Domain defaults are generated for binary sensors and common Home Assistant domains such as `sensor`, `light`, `switch`, `cover`, `number`, `input_select`, `climate`, and `media_player`. Unknown domains receive `on` or `off`.

## Connection, errors and callbacks

The simulator does not reconnect or retry. `disconnect()` causes `get_state`, `get_states`, `set_state`, and `randomize` to raise `RuntimeError("Home Assistant is not connected")`; `connect()` permits them again. A request for an entity not in the configured mapping raises `ValueError` identifying the entity.

`set_state` updates the stored value before calling `on_change`. The callback receives the previous value (or `None`), the new value, and a copy of the current attributes. Exceptions from callbacks are not caught by the simulator.

Connection callbacks run only when the connection value changes. Calling `connect()` while already connected, or `disconnect()` while already disconnected, produces no callback.

## Testing with a simulator

Use a seeded random generator when tests assert generated values, or set explicit values before reading them. The integration tests cover state and attribute storage, change callbacks, connection transitions, unknown entities, sorted entity lists, and randomized state generation:

```python
sim = LibHassSim({"sensor.temp": "sensor"}, rng=random.Random(1))
sim.set_state("sensor.temp", 21.5, attributes={"unit": "C"})
assert sim.get_state("sensor.temp")["attributes"] == {"unit": "C"}
```

`project/apps/a_demo/example2.py` demonstrates the complete pattern: it creates a simulator in `initialize`, forwards changes to the engine as `state_changed`, and uses `TrigEvery` to randomize and publish a sensor. The simulator can therefore exercise app event flow without a live Home Assistant connection.

See [the Home Assistant integration](hass.md) for the network client and its Home Assistant pipeline steps.
