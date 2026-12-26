# Integrations

An integration wraps one external system or protocol. It owns the connection, the timeouts, the retries and the reconnects, and is started before the apps (see [System overview](../core/system-overview.md)). Apps get the started integrations in their state and call them; blocking libraries run in a worker thread, never on the event loop.

| Integration | Purpose |
|---|---|
| [hass](hass.md) | Home Assistant websocket and REST client. |
| [hass_sim](hass_sim.md) | Home Assistant simulator for tests and local runs. |
| [mem](mem.md) | In-memory tagged state with change events. |
| [entities](entities.md) | One facade and steps for entity states in Home Assistant or mem, chosen by the domain. |
| [mqtt](mqtt.md) | MQTT client. |
| [http_call](http_call.md) | Outgoing HTTP requests. |
| [http_listen](http_listen.md) | Incoming HTTP listener. |
| [modbus](modbus.md) | Modbus client. |
| [oauth2](oauth2.md) | OAuth2 token handling. |
| [database](database.md) | Database connections and the SQLite backend. |
| [timeseries](timeseries.md) | Time series storage and the InfluxDB backend. |
| [serial](serial.md) | Serial ports. |
| [device](device.md) | Device helpers. |

```{toctree}
:maxdepth: 1
:hidden:

hass
hass_sim
mem
entities
mqtt
http_call
http_listen
modbus
oauth2
database
timeseries
serial
device
```
