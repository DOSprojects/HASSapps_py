# Examples

The demo apps live in `project/apps/a_demo/`. Enable them in `project/_config/runtime.yaml`.

## example2: simulated Home Assistant

`example2.py` drives a simulated sensor with `LibHassSim`. Every three seconds `on_sensor` randomizes the value and fires a `ping` event; the simulator also fires `state_changed` events, so no real Home Assistant is needed.

```python
class AppExample2(App):
  def initialize(self) -> None:
    self.ctx.state["hass"] = LibHassSim(
      {"sensor.temp": "sensor"},
      on_change=lambda entity, old, new, attrs: self.ctx.engine.fire_event("state_changed", {"entity": entity, "old": old, "new": new, "attrs": attrs}),
    )
    self.add_handle("sensor", TrigEvery(3, 3), AppExample2.on_sensor)

  def on_sensor(self, data: dict[str, object]) -> None:
    hass: LibHassSim = self.ctx.state["hass"]
    hass.randomize()
    self.ctx.engine.fire_event("ping", {"state": hass.get_state("sensor.temp")})
```

## example1: triggers and Home Assistant

`example1.py` shows four trigger types in one app:

| Handle | Trigger | Callback |
|---|---|---|
| `ping` | `TrigEvent("ping")` | Logs the event payload. |
| `temp` | `TrigState("sensor.temp")` | Logs the old and new state. |
| `tick` | `TrigEvery(1, 30)` | Logs every 30 seconds, first after 1 second. |
| `once` | `TrigAfter(5)` | Reads a sensor from the Home Assistant client once. |

With both apps running, `example2` produces the `ping` and `state_changed` events that `example1` receives. Tests run `example1` against a fake Home Assistant client, so no live instance is needed.

## Running the examples

1. List `a_demo/example1.py` and `a_demo/example2.py` in `runtime.yaml`.
2. Start the runtime ([Local run](../2_development/local-run.md)).
3. Watch `log/example1.log` and `log/example2.log`.
4. Edit an app file: when `file_watch_interval` is greater than 0, only that app reloads.
