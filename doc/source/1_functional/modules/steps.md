# Steps

A step is one small action on a value: read registers, convert a number, suppress a spike, publish a sensor.
An app callback chains steps to turn an incoming event or a device answer into Home Assistant sensors.
The step modules are `steps_base`, `steps_buffer`, `steps_common`, `steps_conversion`, `steps_detect`, `steps_interval`, `steps_meteo`, `steps_regex`, `steps_signal`, `steps_stat` and `steps_tolerance` in `modules.steps`, and the steps that belong to an integration: `modules.steps.steps_entities`, `integrations.modbus.steps`, `integrations.http_call.steps`, `integrations.mqtt.steps`, `integrations.database.steps`, `integrations.timeseries.steps` and `integrations.serial.steps`.

## Why steps

Almost every app does the same thing: get a raw value from somewhere, clean it up, and publish it. Written by hand, each app repeats that chain for every signal, and every link in it can fail. Steps exist to solve three problems:

- **One way to fail.** Without steps, every read, conversion and publish needs its own `try`/`except`, its own log message and its own decision whether to go on. With steps, a step that cannot continue stops its group in the same way (see [Sections and stops](#sections-and-stops)), the failure is logged once with the name of the run, and the rest of the callback goes on. One unreadable register does not take down the other sensors.
- **Small parts that can be reused and tested.** "Scale by 0.1", "ignore a spike" and "keep a daily total" are written and tested once in a step module. Apps combine them, so a new device is mostly a list of steps and sensor names, not new code.
- **A callback that reads like the data flow.** The steps in a section are read top to bottom: read, decode, convert, filter, publish.

What a step does to a value stays visible in the run state (see [The run state](#the-run-state)), so the same step works for a Modbus answer, an HTTP reply or an MQTT message.

A callback is still an ordinary function, so plain code can sit between steps, and [a custom step](#custom-steps-in-an-app) is just a function that follows the same rules.

## The run state

Every callback creates one `PipelineState` and passes it from step to step:

```python
state = steps_base.PipelineState.init_pipeline(self, data, trigger="grid")
```

| Field | Purpose |
|---|---|
| `data` | The value that goes from step to step. A step reads it and replaces it with its result. |
| `buffer`, `buffer_pos` | The raw input of steps that parse in sequence (for example Modbus registers) and the read position. |
| `state` | A dictionary of named values that live for one run. A step stores a value here for a later step; the app can use it too. |
| `trigger` | The name of the run, used in log messages. |
| `stop`, `message` | How the last `section` ended and its message. |
| `context` | The integrations a step needs. `init_pipeline` passes `app.ctx.state`: `set_sensor` finds the Home Assistant client in `context["hass"]`. |
| `logger` | Logger used by `section(log=True)`; `init_pipeline` sets the app logger. |

`init_pipeline` copies `data`, so a step never changes the event payload of the callback.

## Calling a step

A step is a function that takes the `state` first, followed by keyword arguments:

```python
steps_conversion.float_scale(state, scale=0.1, digits=1)
```

- Most steps read `data`. A step that has a `value` keyword uses that value instead, when you give one.
- The result is stored in `data`, so the next step continues with it.
- Steps that need memory (a total, a moving average, a gate) are objects built once and called with the state. They are created outside the callback, for example in `initialize`, one per signal:

```python
gate = steps_tolerance.in_tolerance(5)
gate(state)
```

## Sections and stops

A step that cannot continue raises a `PipelineStop`; it never returns an error code. You can handle it in two ways.

**Without a section.** Let it escape the callback. The engine ends the callback and counts the stop under its type. `error` is logged with the stack trace, `soft` as info, `silent` and `spawn` not at all. Use this for a callback that must stop at the first failure:

```python
async def on_status(self, data: dict[str, Any]) -> None:
  state = steps_base.PipelineState.init_pipeline(self, trigger="status")
  await modbus_steps.read_buffer(conn=self.conn, fc=4, first=33029, last=33121, state=state)
  steps_buffer.read_uint16(state)
  set_sensor(state, entity_id="sensor.solis_pv_dc_power")
```

**With a section.** `steps_base.section` catches the stop, so one failing group does not stop the rest of the callback:

```python
with steps_base.section(state, log=True):
  steps_buffer.read_uint16(state)
  set_sensor(state, entity_id="sensor.solis_pv_dc_power")
```

`section` resets `state.stop` to `OK`, runs the group, and stores the result in `state.stop` and `state.message`. With `log=True` an `ERROR` is logged as an error and a `SOFT` stop as info. Any other exception inside the section also ends it as `ERROR`. Use a section for each group that the next groups must not depend on.

| Stop type | Meaning | Logged |
|---|---|---|
| `OK` | The group ended normally. | no |
| `ERROR` | A failure, for example a failed request or a value that cannot be converted. | yes |
| `SOFT` | A deliberate stop that you want to see in the log. | yes (info) |
| `SILENT` | A deliberate stop that is not a failure, for example a rejected spike. | no |
| `SPAWN` | A deliberate stop that is not a failure: the rest of the work continues in a separate task that was started. No step uses it yet. | no |

Every step has a stop type keyword (`stop_type`) that sets how that step ends a failed run. Use `StopType.SILENT` for a failure you expect and do not want in the log.

## The step modules

### steps_base

`PipelineState`, `PipelineStop`, `StopType`, `section`, `asection` (the same for `async with`, used around awaited steps such as the Modbus steps) and `apply_function`. A `PipelineStop` that escapes a callback is handled by the engine like in the first case above. `apply_function(state, function, *args)` runs your own calculation and stores its result in `data`; it stores `None` when an argument is `None`, unless you pass `skip_missing=False`.

### steps_buffer

Reads a buffer in sequence. `init_buffer`, `set_buffer_pos` and `move_buffer_pos` position the read pointer; `dict_get` takes a key out of a decoded JSON object. The `read_uint16`, `read_sint16`, `read_uint32` and `read_sint32` steps (and the `_scale` variants that also scale and round) read a value at the position and advance it. A short or missing buffer stops the run with `ERROR`.

### steps_conversion

Converts `data`: `to_bool`, `to_int`, `to_float`, `float_scale`, `float_o_scale` (offset, scale, offset), `timestr_to_timestamp` and `timestamp_to_timestr`. A value that cannot be converted stops the run with `stop_type`.

### steps_regex

Takes numbers and timestamps out of text: `int_re`, `float_re`, `timestamp_re` and `float_and_timestamp_re`. `custom_re` takes any value: it passes the capture groups to a function you give, for example a text, a scaled number or a tuple.

### steps_tolerance

`in_tolerance(tolerance)` passes a value only when it is within `tolerance` of the previous value, and ends the run with `SILENT` otherwise. Use it to keep a spike out of Home Assistant. The first value is stored but not confirmed.

### steps_stat

Statistics, each with its own state: `totalise`, `rolling_average`, `aggregate_simple`, `aggregate_run`, `difference`, `derivate` and `predict`. Time based steps take a `clock` keyword, which makes them testable.

### steps_detect

`peak_detect_d`, `outlier_detect_m` and `outlier_detect_z` flag spikes and outliers.

### steps_signal

Signal conditioning: `merge_signals`, `digital_filter`, `analog_threshold`, `time_limiter` and `time_limiter_hyst`.

### steps_interval and steps_common

`min_interval` limits how often a pipeline continues. `steps_common` has the shared helpers `period_start`, `get_input` and `get_number`.

### steps_meteo

`compass_point`, `to_compass` (degrees to N, NNE, ...), `dewpoint` and `windchill`.

### Integration steps

| Module | Steps | Purpose |
|---|---|---|
| `modules.steps.steps_entities` | `get_state`, `set_state`, `set_sensor`, `set_sensor_attr`, `set_binary_sensor`, `set_refresh`, `set_timestamp` | Read or publish an entity; `get_state` and `set_state` use `mem` for `mem.` IDs and Home Assistant otherwise. |
| `integrations.http_call.steps` | `fetch_http` | Fetch a URL into `data`. |
| `integrations.mqtt.steps` | `write_data` | Publish `data` to a topic. |
| `integrations.modbus.steps` | `read_buffer`, `write_data`, `write_bool` | Async: read registers into the buffer; write `data` to a register or a coil. |
| `integrations.database.steps` | `write_row`, `read_rows` | Async: run a parameterized statement; `data` supplies the parameters, `read_rows` replaces `data` with the rows. |
| `integrations.timeseries.steps` | `write_point`, `query_rows` | `write_point` queues `data` (fields) as a point and does not wait for the write; `query_rows` is async and replaces `data` with the rows of a Flux query. |
| `integrations.serial.steps` | `write_bytes`, `read_line` | Async: `write_bytes` sends `data` (a str is UTF-8 encoded); `read_line` replaces `data` with the next line, without its line ending. A serial error stops the pipeline. |

The Modbus steps are coroutines: call them with `await`, inside `async with steps_base.asection(...)` when you want a section.

## A complete example

A callback that reads a register block and publishes sensors. Each signal has its own section, its own spike filter and its own choice of how a failure ends. The gates are created once in `initialize`, because each one remembers the previous value of its signal:

```python
class AppSolis(App):
  def initialize(self) -> None:
    self.conn = modbus.Connection(...)
    self.voltage_gate = steps_tolerance.in_tolerance(10)  # a spike ends SILENT (default)
    self.power_gate = steps_tolerance.in_tolerance(5000, stop_type=StopType.SOFT)  # a spike shows in the log as info
    self.add_handle("grid", TrigEvery(5, 30), AppSolis.on_grid)

  async def on_grid(self, data: dict[str, Any]) -> None:
    state = steps_base.PipelineState.init_pipeline(self, trigger="grid")

    # 1. read the block; no section: a failure ends the callback, and the engine logs it
    await modbus_steps.read_buffer(conn=self.conn, fc=4, first=33251, last=33274, state=state)

    # 2. voltage: a rejected spike is skipped without a log line
    with steps_base.section(state, log=True):
      steps_buffer.set_buffer_pos(state, 1)
      steps_buffer.read_uint16_scale(state, scale=0.1, digits=1)
      self.voltage_gate(state)
      set_sensor(state, entity_id="sensor.solis_grid_voltage")

    # 3. power: a 32-bit signed value; a rejected spike is logged as info
    with steps_base.section(state, log=True):
      steps_buffer.set_buffer_pos(state, 5)
      steps_buffer.read_sint32_scale(state, scale=0.001, digits=3)
      self.power_gate(state)
      set_sensor(state, entity_id="sensor.solis_grid_power")

    # 4. an optional register: when it is missing this is expected, so it must not be logged as an error
    with steps_base.section(state, log=True):
      steps_buffer.set_buffer_pos(state, 39)
      steps_buffer.read_uint16(state, stop_type=StopType.SILENT)
      set_sensor(state, entity_id="sensor.solis_grid_option")
```

1. The block read is not in a section. If the request fails, `read_buffer` stops with `ERROR`, the callback ends and the engine logs the error. Nothing else can run without the block.
2. A failure in one of the sections ends only that section. The sections below it still run, so a bad voltage does not stop the power sensor.
3. The stop type decides what you see: the spike gate ends `SILENT` by default, the power gate ends `SOFT` (an info line), and the optional register uses `stop_type=StopType.SILENT`, so a missing value does not show up as an error. A step you do not configure ends `ERROR`.
4. `read_buffer` stores the registers as a byte buffer, two bytes per register. `set_buffer_pos` takes a 1-based byte position, so register `n` (counted from the first one) starts at position `2 * n + 1`. A 16-bit read moves the position by two bytes and a 32-bit read by four. The project apps set the position at the start of each section, so a section does not depend on the sections before it.

## Custom steps in an app

When no ready-made step does what you need, write an app-local step. It is a static method of the app class, in the same shape as the ready-made steps, so it can sit between them in a section.

```python
@staticmethod
def _step_dewpoint(state: PipelineState, *, humidity: float | None = None, digits: int = 1, stop_type: StopType = StopType.ERROR) -> None:
  """Store the dew point of `state.data` (temperature) and the humidity in `state.data`."""
  humidity = state.state.get("humidity") if humidity is None else humidity
  temperature = state.data
  if not isinstance(temperature, (int, float)) or not isinstance(humidity, (int, float)):
    raise PipelineStop(f"dewpoint needs temperature and humidity, got {temperature!r} and {humidity!r}", stop_type)
  if not 0 < humidity <= 100:
    raise PipelineStop(f"dewpoint humidity {humidity} is outside 0..100", stop_type)
  state.data = dewpoint(temperature, humidity, digits)
```

What to take into account:

- **Name.** Start the name with `_step_`. The `_` keeps it internal to the app.
- **Signature.** Take the `state` first, then keywords only: the settings of the step and a stop type, like the ready-made steps. Take the stop type as a keyword, so the caller decides per call how a failure ends.
- **Input and output.** Read `state.data` (or `state.buffer` / `state.state`) and put the result back in `state.data`. The next step continues with it, so a publishing step such as `set_sensor` can follow directly. Return `None`.
- **Failure.** Raise `PipelineStop(message, stop_type)` and never return an error code or log it yourself. Use `ERROR` for something that should not happen, `SILENT` for an expected skip such as a missing optional value, and `SOFT` for a stop that should be in the log as info. Any other exception is caught by `section` as an `ERROR` too, but a `PipelineStop` gives a clear message and the stop type you chose.
- **Section or not.** A `PipelineStop` that escapes the callback ends it without a stack trace. Put the step in a `section` when the rest of the callback must continue after a failure.
- **Wrap a plain function.** For a calculation that already exists, `steps_base.apply_function(state, function, *args)` is enough: it stores `function(*args)` in `data` and stores `None` when an argument is `None`. Pass `skip_missing=False` to give the function the `None` as well.
- **State between calls.** `PipelineState` lives for one callback run only. A value that must survive the run (a rolling mean, the previous reading) goes in an attribute of the app or in `app.ctx.state`, not in a global. A step with memory of its own that is reused for several signals is a class with a `__call__(self, state)` method, like `in_tolerance`; create one per signal.
- **Test it.** Build a `PipelineState`, call the step and check `state.data`; check a failing input with `section` and `state.stop`.
