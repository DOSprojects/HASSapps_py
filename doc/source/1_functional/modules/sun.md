# Sun module

`modules.sun` calculates UTC sunrise and sunset times and provides a daily engine trigger. It uses the project location and the standard solar-almanac calculation with zenith `90.833` degrees, including refraction. Results are normally accurate to a few minutes.

## Public API

```python
from modules.sun import TrigSun, sun_task

trigger = TrigSun("sunset", offset=10)
self.add_handle("sunset", trigger, sun_task(trigger, self.on_sunset))
```

`sun_time(date, latitude, longitude, event)` returns an aware UTC `datetime`, or `None` when the sun does not rise or set on that date. `event` must be `"sunrise"` or `"sunset"`.

`TrigSun(event, offset=0.0)` is a `TrigTask`. `offset` is minutes; negative values run earlier. Other event names raise `ValueError`.

`next_fire(trigger, store, after)` reads `location.latitude` and `location.longitude` from the project configuration and returns the next shifted event strictly after `after`. It searches the current date and the next two dates. A missing location raises `KeyError`; polar conditions or an otherwise absent event raise `ValueError` when no event occurs within three days.

`sun_task(trigger, callback)` creates the asynchronous task used with `add_handle`. It waits for each next event, schedules the supplied callback through the engine, then waits one second so the same event is not selected again. The callback receives the normal app and empty-dictionary payload shape.

## Behaviour and cancellation

The calculation always works in UTC. The trigger checks both its cancellation payload and `app.ctx.active` while waiting. Cancellation or app deactivation ends the task without scheduling another callback. Scheduled callbacks therefore use the normal engine dispatch path, including the app lock, queue limit, health accounting and logging.

The task recalculates the next event after every occurrence, so daily date changes and offsets are applied on each cycle. A `TrigSun` handle is a long-running task and is cancelled with the app handles during shutdown.

## Failure handling

Invalid event names fail immediately when constructing `TrigSun` or calling `sun_time`. Missing or invalid location configuration and a three-day search without an event propagate from `next_fire` through the task. The module does not add a retry or fallback policy for configuration errors.

## Testing

`tests/modules/test_sun.py` checks plausible Brussels midsummer sunrise and sunset times, the polar-day `None` result, `TrigSun` validation and its `TrigTask` type, offset application, and advancing to the next event after the previous one. Tests use a temporary `ProjectStore`; no external ephemeris or network service is used.

See also [Steps](steps.md) for pipeline-style reusable application logic.
