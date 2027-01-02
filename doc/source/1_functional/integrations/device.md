# Devices (`device`)

## Purpose

The `device` integration is a load-only library for controllable outputs. It does not open a connection or start a background task from YAML. Apps create `DeviceRF` or `DeviceModbus` objects, apply commands, and publish the resulting state, commonly through the Home Assistant integration.

## Configuration and startup

Add `device` to `integrations.core` when apps import it. It has no `integrations.device` mapping and no `start_from_config` function. The app supplies device fields and the transmission callback or Modbus `Connection`.

A device has `name`, Home Assistant `entity`, `command_entity`, `out` (initial physical output, default `False`), `mode` (`AUTO` by default), and `auto_request` (default `False`). `DeviceRF` adds `command_on`, `command_off`, and a synchronous or asynchronous `send_command` callback. `DeviceModbus` adds `connection`, `pattern`, on/off addresses and values, and optional `read_start`, `read_end`, and `read_fc` (default `4`).

```python
device = DeviceRF(
  name="pump", entity="binary_sensor.pump", command_entity="input_number.pump",
  command_on={"device_id": "pump_on"}, command_off={"device_id": "pump_off"},
  send_command=send_rf,
)
```

## Commands and state

`process_command(device, command, publish_state=None)` accepts a numeric command or a mapping whose value is in `new`. Boolean, zero, `unknown` and `unavailable` commands are ignored; a value that is no number or an unknown code raises `ValueError`. The command constants are:

| Constant | Effect |
|---|---|
| `MAN_OFF` / `MAN_ON` | Switch off or on in manual control. |
| `AUTO_OFF` / `AUTO_ON` | Change the automatic request; switch immediately when the device is in auto mode. |
| `MODE_MAN` / `MODE_AUTO` | Change mode; entering auto synchronizes output to `auto_request`. |
| `REFRESH` | Run the device refresh operation. |

A switch calls `send_out` first and records `out` only after it succeeds. RF sends the selected payload and awaits it when necessary. Modbus with `pattern == "coil"` writes a coil at the selected address; other patterns write the configured on/off register value. For Modbus, `refresh()` reads the configured inclusive register range and stores the result in `readback`; for RF, it sends the payload of the current output again, because RF gives no readback.

`set_auto(device, value, publish_state=None)` changes the automatic request only when it differs and synchronizes the physical output in auto mode. The optional publication callback may be synchronous or asynchronous and is called after a handled command or changed automatic request.

`device_state(device)` returns the pipeline shape used by `set_sensor_attr`:

```python
{"state": "on" if device.out else "off", "attr": device.attributes()}
```

Common attributes are `mode` (true in auto mode), `iauto` (automatic request), and `cmd: 0`. Modbus devices also publish `modbus_pattern`, `modbus_host`, `modbus_port`, and `modbus_readback` when present.

## Failure handling and cancellation

The device library does not add retries, timeouts, logging, or reconnect supervision. Transmission and refresh failures propagate to the awaiting caller; `out` is not changed when a transmission fails. An invalid nonzero command raises `ValueError` and does not publish. A command value of zero returns without publishing.

Cancellation of an awaited RF callback or Modbus operation propagates normally. Apps decide how to log and retry. For example, `project/apps/a_device/devices.py` catches Home Assistant, OS, and timeout errors, logs a warning with the device name, and retries publication on its timer.

## Real app usage

The device app builds RF devices from its `AppConfig.settings["devices"]`, registers `TrigState` on each command entity, and publishes with `device_state` and `hass.set_state`. It uses `asyncio.wait_for` around the Home Assistant RFLink service with the configured RF timeout. The result of each command is reported on the health link `rflink`: ok when the service accepted it, failed when it raised or timed out. A fake or real Modbus connection can be supplied to `DeviceModbus`.

```python
async def on_command(self, data, device):
  try:
    await process_command(device, data, self._publish)
  except (HassError, OSError, TimeoutError) as error:
    self.logger.warning("Device command failed; reason=%s", error)
```

## Testing with fakes

Tests use a fake RF sender that records payload dictionaries and a fake Modbus connection with async `write_coil`, `write_registers`, and `read_registers` methods. They verify manual/automatic transitions, register and coil writes, refresh readback attributes, RF refresh, mode synchronization, and rejection of invalid commands without hardware. See `tests/integrations/test_device.py`.

See [steps](../modules/steps.md) for publishing `device_state`, and [Home Assistant](hass.md) for the client and `set_sensor_attr` step.
