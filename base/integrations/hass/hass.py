"""Home Assistant: WebSocket and REST client.

Maintains a reconnecting connection, cached entity state, and convenient service and REST operations.

Public API:

  - ``HassError``: a Home Assistant request or connection failure.
  - ``HomeAssistantClient``: the reconnecting client owned by an engine. Reads and typed readers come from ``EntityStore``.

    - ``is_connected()``: whether the WebSocket client is connected
    - ``config()``: a copy of the server configuration
    - ``service_defs()``: a deep copy of the available service definitions
    - ``services()``: the dynamic service-domain proxy (``Services``, ``ServiceDomain``)
    - ``entity_exists(entity_id)``: whether a valid entity ID is in the state cache
    - ``start()``: start the background reconnecting WebSocket task
    - ``stop()``: stop the WebSocket task, cancel waiting REST requests and close the connections
    - ``call_service(service, *, target=None, entity_id=None, return_response=None, timeout=None, **data)``: call a service over the WebSocket API
    - ``fire_event(event, **data)``: fire an event over the WebSocket API
    - ``call_ws(payload, *, timeout=None)``: send an arbitrary WebSocket command
    - ``ping(*, timeout=1.0)``: measure the WebSocket ping round trip
    - ``rest(method, path, *, query=None, body=None)``: send an authenticated REST request
    - ``arest(method, path, *, query=None, body=None)``: the asynchronous form of ``rest``
    - ``set_state(entity_id, state, *, attributes=None, replace=False)``: set an entity state through the REST API
    - ``remove_entity(entity_id)``: remove an entity state through the REST API
    - ``render_template(template, *, variables=None)``: render a template through the REST API
    - ``template_value(expression, *, variables=None)``: render a template expression and decode its JSON value
    - ``get_history(entity_ids=None, *, days=None, start_time=None, end_time=None, **query)``: fetch historical state changes
    - ``get_logbook(entity_id=None, *, days=None, start_time=None, end_time=None)``: fetch logbook entries

Events:

  - ``plugin_started``: fired on the engine bus after each successful connection. The payload key is ``metadata``.
  - ``plugin_stopped``: fired on the engine bus when a connected session ends. The payload is empty.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import concurrent.futures
import datetime
import json
import logging
import re
import urllib.parse
from collections.abc import Coroutine, Mapping
from typing import Any

# THIRD PARTY
import httpx
import websockets
from core.backoff import Backoff
from core.engine import Engine
from core.entity_store import EntityStore, state_changed_data
from core.utils_time import iso_time_age_sec

# =============================================================================
# GLOBALS
# =============================================================================
_LOGGER = logging.getLogger("hassapps.hass")
# Attributes a package defines for an entity; a REST write replaces all attributes, so these are sent again with every write.
_STATIC_ATTRIBUTES = ("unit_of_measurement", "device_class", "state_class", "icon", "friendly_name")


class HassError(RuntimeError):
  """Home Assistant request or connection failure.

  Attributes:
    code: Machine-readable failure category.
    message: Human-readable failure description."""

  def __init__(self, code: str, message: str) -> None:
    """Create a Home Assistant request error with a machine-readable code.

    Args:
      code: Short error category used by callers.
      message: Human-readable description of the failure."""
    super().__init__(f"HassError({code}): {message}")
    self.code = code
    self.message = message


# =============================================================================
# HOME ASSISTANT CLIENT
# =============================================================================
class HomeAssistantClient(EntityStore):
  """Reconnecting Home Assistant client owned by an engine.

  It is the default backend of ``Entities`` (``entity_domains = "*"``), which adds the typed readers on top of ``get_state``.

  Attributes:
    connected: Whether an authenticated WebSocket is active.
    running: Whether the reconnect task should continue.
    n_reconnect: Number of reconnect attempts started.
    url: Configured Home Assistant HTTP base URL.
    entity_domains: Entity domains this backend owns; ``*`` makes it the default for every domain no other backend claims."""

  entity_domains = "*"

  def __init__(
    self,
    engine: Engine,
    url: str,
    token: str,
    *,
    events: list[str] | None = None,
    timeout: float = 10.0,
    retry: float = 5.0,
    retry_max: float = 60.0,
    stable: float = 30.0,
    refresh: float = 0.0,
    max_pending: int = 200,
    monitor_sensor: str = "",
    monitor_command: str = "",
    watch: list[dict[str, Any]] | None = None,
  ) -> None:
    """Create a reconnecting Home Assistant client.

    Args:
      engine: Runtime engine that owns integrations and events.
      url: Home Assistant HTTP base URL beginning with http:// or https://.
      token: Long-lived access token used for REST and WebSocket authentication.
      events: Optional event types to subscribe to; None subscribes to all events.
      timeout: Request and connection timeout in seconds; must be positive.
      retry: Initial reconnect delay in seconds.
      retry_max: Maximum reconnect delay in seconds.
      stable: Connection duration in seconds that resets reconnect backoff.
      refresh: Configured refresh interval in seconds.
      max_pending: Most REST requests that may wait at once when they are started from the event loop; further ones are refused.
      monitor_sensor: Entity that shows the engine health after every health cycle; empty disables it.
      monitor_command: input_text entity whose value runs an ``app:restart`` or ``app:snapshot`` command;       empty disables it.
            watch: Links of systems behind Home Assistant, checked every health cycle from the state of an entity. Each mapping has
              ``name``, ``entity``, optional ``up`` (states that mean up) and optional ``expect_every`` (seconds an update may take; 0 off)."""
    if not re.match(r"^https?://", url):
      raise ValueError("url must start with http:// or https://")
    if timeout <= 0 or retry < 0 or retry_max < retry or max_pending < 1:
      raise ValueError("timeout must be positive; retry values must be non-negative and ordered; max_pending must be at least 1")
    self.engine = engine
    self.url = url.rstrip("/")
    self.token = token
    self.events = events
    self.timeout = timeout
    self.retry = retry
    self.retry_max = retry_max
    self.stable = stable
    self.refresh = refresh
    self.n_reconnect = 0
    self.connected = False
    self.running = False
    self._task: asyncio.Task[None] | None = None
    self._socket: Any = None
    self._next_id = 0
    self._pending: dict[int, asyncio.Future[Any]] = {}
    self._states: dict[str, dict[str, Any]] = {}
    self._static: dict[str, dict[str, Any]] = {}
    self._config: dict[str, Any] = {}
    self._service_defs: dict[str, Any] = {}
    self._lock = asyncio.Lock()
    self.max_pending = max_pending
    self.monitor_sensor = monitor_sensor
    self.monitor_command = monitor_command
    for entity in (monitor_sensor, monitor_command):
      if entity:
        _check_entity(entity)
    self._loop: asyncio.AbstractEventLoop | None = None
    self._http: httpx.AsyncClient | None = None
    self._write_lock = asyncio.Lock()
    self._tasks: set[asyncio.Task[Any]] = set()
    self.engine.link.expect("hass:websocket")
    self.watch = list(watch or [])
    for link in self.watch:
      _check_entity(str(link["entity"]))
      self.engine.link.expect(str(link["name"]))

  def is_connected(self) -> bool:
    """Report whether the WebSocket client is currently connected.

    Returns:
      bool: True while the client has an active authenticated connection."""
    return self.connected

  def config(self) -> dict[str, Any]:
    """Return a copy of the Home Assistant server configuration.

    Returns:
      dict[str, Any]: Most recently received configuration."""
    return dict(self._config)

  def service_defs(self) -> dict[str, Any]:
    """Return a deep copy of the available Home Assistant service definitions.

    Returns:
      dict[str, Any]: Service definitions keyed by domain."""
    return json.loads(json.dumps(self._service_defs))

  @property
  def services(self) -> Services:
    """Create the dynamic service-domain proxy for this client.

    Returns:
      Services: Proxy whose attributes address Home Assistant service domains."""
    return Services(self)

  def entity_exists(self, entity_id: str) -> bool:
    """Check whether a valid entity ID is present in the state cache.

    Args:
      entity_id: Entity ID in domain.object format.

    Returns:
      bool: True when the entity is cached.

    Raises:
      ValueError: When entity_id has an invalid format."""
    _check_entity(entity_id)
    return entity_id in self._states

  def start(self) -> None:
    """Start the background reconnecting WebSocket task.

    Raises:
      RuntimeError: When the client has already been started."""
    if self.running:
      raise RuntimeError("Home Assistant client already started")
    self.running = True
    self._loop = asyncio.get_running_loop()
    self._task = asyncio.create_task(self._run())
    if self.monitor_sensor:
      self.engine.add_health_hook("hass", self._publish_monitor)
    if self.watch:
      self.engine.add_health_hook("hass_watch", self._check_watch)

  def _check_watch(self, engine: Engine, _: dict[str, Any]) -> None:
    """Health hook: report the state of each watched entity as the health of its link."""
    for link in self.watch:
      name = str(link["name"])
      if not self.connected:
        engine.link.unavailable(name)
        continue
      state = self.get_state(str(link["entity"]))
      if state is None:
        engine.link.fail(name, f"entity {link['entity']} not found")
      elif str(state.get("state")) not in {str(value) for value in link["up"]}:
        engine.link.fail(name, f"state is {state.get('state')}")
      else:
        expected = float(link["expect_every"])
        age = iso_time_age_sec(state.get("last_updated")) if expected > 0 else None
        if age is not None and age > expected:
          engine.link.fail(name, f"no update for {round(age)} s")
        else:
          engine.link.ok(name)

  def _publish_monitor(self, _: Engine, snapshot: dict[str, Any]) -> None:
    """Health hook: show the app, link and failed-app status in the monitor sensor; nothing is sent while disconnected."""
    if not self.connected:
      return
    apps = [
      {
        "name": row["name"],
        "mstat": 1,
        "astat": 1 if row["status"] == "running" else 0,
        "hb": row["heartbeat"],
        "run": row["run"],
        "ok": row["ok"],
        "fail": row["fail"],
        "retry": row["restarts"],
        "reconn": 0,
      }
      for row in snapshot["apps"]
    ]
    links = [
      {
        "name": row["name"],
        "state": row["status"],
        "last_ok": row["last_ok"],
        "ok": row["n_ok"],
        "fail": row["n_fail"],
        "reconn": row["reconnect"],
        "retry": row["retry"],
        "error": row["message"],
      }
      for row in snapshot["links"]
    ]
    attributes = {
      "apps": apps,
      "links": links,
      "links_down": sum(1 for link in links if link["state"] != "ok"),
      "failed_apps": snapshot["failed_apps"],
      "monitor_interval": snapshot["interval"],
    }
    self.set_state(self.monitor_sensor, "on" if snapshot["live"] else "off", attributes=attributes, replace=True)

  async def stop(self) -> None:
    """Stop the WebSocket task, cancel waiting REST requests and close the connections."""
    self.running = False
    self.engine.remove_health_hook("hass")
    self.engine.remove_health_hook("hass_watch")
    if self._socket is not None:
      await self._socket.close()
    if self._task is not None:
      await self._task
    self._task = None
    tasks = list(self._tasks)
    for task in tasks:
      task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    if self._http is not None:
      await self._http.aclose()
      self._http = None

  async def call_service(
    self,
    service: str,
    *,
    target: Mapping[str, Any] | None = None,
    entity_id: str | list[str] | None = None,
    return_response: bool | None = None,
    timeout: float | None = None,  # noqa: ASYNC109
    **data: Any,
  ) -> Any:
    """Call a Home Assistant service over the WebSocket API.

    Args:
      service: Service name in domain/service format.
      target: Optional target mapping sent to Home Assistant.
      entity_id: Optional entity ID or IDs used as the target.
      return_response: Whether Home Assistant should return a service response.
      timeout: Optional command timeout in seconds.
      data: Additional service data fields; None values are omitted.

    Returns:
      Any: The service response returned by Home Assistant.

    Raises:
      ValueError: When service is not in domain/service format."""
    parts = service.split("/", 1)
    if len(parts) != 2 or not all(parts):
      raise ValueError('Service must look like "domain/service"')
    payload: dict[str, Any] = {"type": "call_service", "domain": parts[0], "service": parts[1]}
    if data:
      payload["service_data"] = {key: value for key, value in data.items() if value is not None}
    if target is not None:
      payload["target"] = dict(target)
    elif entity_id is not None:
      payload["target"] = {"entity_id": entity_id}
    if return_response is not None:
      payload["return_response"] = return_response
    return await self._command(payload, timeout=timeout)

  async def fire_event(self, event: str, **data: Any) -> Any:
    """Fire a Home Assistant event over the WebSocket API.

    Args:
      event: Event type to publish.
      data: Event payload fields.

    Returns:
      Any: The command result."""
    return await self._command({"type": "fire_event", "event_type": event, "event_data": data})

  async def call_ws(self, payload: Mapping[str, Any], *, timeout: float | None = None) -> Any:  # noqa: ASYNC109
    """Send an arbitrary Home Assistant WebSocket command.

    Args:
      payload: Command mapping, without requiring an id field.
      timeout: Optional command timeout in seconds.

    Returns:
      Any: The command result."""
    return await self._command(dict(payload), timeout=timeout)

  async def ping(self, *, timeout: float = 1.0) -> float:  # noqa: ASYNC109
    """Measure a Home Assistant WebSocket ping round trip.

    Args:
      timeout: Maximum wait in seconds for the ping response.

    Returns:
      float: Elapsed round-trip time in seconds."""
    started = asyncio.get_running_loop().time()
    await self._command({"type": "ping"}, timeout=timeout)
    return asyncio.get_running_loop().time() - started

  def rest(self, method: str, path: str, *, query: Mapping[str, Any] | None = None, body: Any = None) -> Any:
    """Send an authenticated request to the Home Assistant REST API.

    From a worker thread this blocks until the answer arrives. From the event loop it returns a task: await it for the result;
    a failure of a task that is not awaited is logged.

    Args:
      method: HTTP method such as GET or POST.
      path: API path relative to the configured server URL.
      query: Optional query parameters; None values are omitted.
      body: Optional JSON-serializable request body.

    Returns:
      Any: Decoded JSON, text, or None for an empty response; a task of it when called on the event loop.

    Raises:
      HassError: When the server returns an HTTP error, cannot be reached or does not answer in time."""
    return self._dispatch(self.arest(method, path, query=query, body=body), f"{method} {path}")

  async def arest(self, method: str, path: str, *, query: Mapping[str, Any] | None = None, body: Any = None) -> Any:
    """Send an authenticated request to the Home Assistant REST API.

    Args:
      method: HTTP method such as GET or POST.
      path: API path relative to the configured server URL.
      query: Optional query parameters; None values are omitted.
      body: Optional JSON-serializable request body.

    Returns:
      Any: Decoded JSON, text, or None for an empty response.

    Raises:
      HassError: When the server returns an HTTP error or cannot be reached."""
    if self._http is None:
      self._http = httpx.AsyncClient(headers={"Authorization": f"Bearer {self.token}"}, timeout=self.timeout)
    params = {key: value for key, value in query.items() if value is not None} if query else None
    try:
      response = await self._http.request(method, f"{self.url}/{path.lstrip('/')}", params=params, json=body)
      response.raise_for_status()
    except httpx.HTTPStatusError as error:
      raise HassError(str(error.response.status_code), f"HTTP {method} {path} failed") from error
    except httpx.HTTPError as error:
      raise HassError("connection", f"HTTP {method} {path} failed") from error
    if not response.content:
      return None
    try:
      return response.json()
    except json.JSONDecodeError:
      return response.text

  def _dispatch(self, coro: Coroutine[Any, Any, Any], label: str) -> Any:
    """Run a REST coroutine on the client's event loop from either a worker thread or the loop itself.

    Args:
      coro: Coroutine to run.
      label: Short description used in log messages.

    Returns:
      Any: The result when called from a worker thread; a task when called on the event loop.

    Raises:
      HassError: The client is not started, too many requests wait, or the worker-thread wait timed out."""
    loop = self._loop
    if loop is None or loop.is_closed():
      coro.close()
      raise HassError("not_started", f"{label} needs a started client")
    try:
      on_loop = asyncio.get_running_loop() is loop
    except RuntimeError:
      on_loop = False
    if on_loop:
      if len(self._tasks) >= self.max_pending:
        coro.close()
        _LOGGER.warning("Home Assistant request dropped, %d are waiting; request=%s", len(self._tasks), label)
        raise HassError("queue_full", f"{label} dropped, too many requests waiting")
      task = loop.create_task(coro)
      self._tasks.add(task)
      task.add_done_callback(lambda done: self._finished(done, label))
      return task
    future = asyncio.run_coroutine_threadsafe(coro, loop)
    try:
      return future.result(self.timeout * 2)
    except concurrent.futures.TimeoutError:
      future.cancel()
      raise HassError("timeout", f"{label} did not finish in time") from None

  def _finished(self, task: asyncio.Task[Any], label: str) -> None:
    """Forget a finished request task and log its failure.

    Args:
      task: Finished task.
      label: Short description used in the log message."""
    self._tasks.discard(task)
    if not task.cancelled() and task.exception() is not None:
      _LOGGER.warning("Home Assistant request failed; request=%s reason=%s", label, task.exception())

  def set_state(self, entity_id: str, state: Any, *, attributes: Mapping[str, Any] | None = None, replace: bool = False) -> Any:
    """Set an entity state through the Home Assistant REST API.

    Writes are sent one at a time in call order, and the cache is updated with the answer, so attributes merge with the previous write.
    The static attributes of the entity (unit, device class, state class, icon, friendly name) seen in Home Assistant are always sent again,
    also with ``replace``, so a write never strips what a package defines.
    From a worker thread this blocks until Home Assistant answers; from the event loop it returns a task (see ``rest``).

    Args:
      entity_id: Valid Home Assistant entity ID.
      state: New state value converted to text for the API.
      attributes: Optional attributes to merge into the existing attributes.
      replace: If True, replace rather than merge existing attributes.

    Returns:
      Any: REST response from Home Assistant; a task of it when called on the event loop.

    Raises:
      ValueError: When entity_id has an invalid format.
      HassError: As for ``rest``."""
    _check_entity(entity_id)
    return self._dispatch(self._write_state(entity_id, state, attributes, replace), f"set_state {entity_id}")

  async def _write_state(self, entity_id: str, state: Any, attributes: Mapping[str, Any] | None, replace: bool) -> Any:
    """Send one state write and cache the answer.

    Args:
      entity_id: Entity ID to write.
      state: New state value.
      attributes: Attributes to merge or set.
      replace: Replace rather than merge the cached attributes.

    Returns:
      Any: REST response from Home Assistant."""
    async with self._write_lock:
      old = self._states.get(entity_id, {})
      merged = dict(self._static.get(entity_id, {}))
      if not replace:
        merged.update(old.get("attributes") or {})
      merged.update(dict(attributes or {}))
      result = await self.arest("POST", f"api/states/{entity_id}", body={"state": str(state), "attributes": merged})
      if isinstance(result, dict) and "state" in result:
        self._states[entity_id] = result
      return result

  def remove_entity(self, entity_id: str) -> Any:
    """Remove an entity state through the Home Assistant REST API.

    Args:
      entity_id: Valid Home Assistant entity ID.

    Returns:
      Any: REST response from Home Assistant; a task of it when called on the event loop.

    Raises:
      ValueError: When entity_id has an invalid format."""
    _check_entity(entity_id)
    return self._dispatch(self._remove_state(entity_id), f"remove_entity {entity_id}")

  async def _remove_state(self, entity_id: str) -> Any:
    """Delete one entity state in write order and drop it from the cache.

    Args:
      entity_id: Entity ID to delete.

    Returns:
      Any: REST response from Home Assistant."""
    async with self._write_lock:
      result = await self.arest("DELETE", f"api/states/{entity_id}")
      self._states.pop(entity_id, None)
      self._static.pop(entity_id, None)
      return result

  def _remember_static(self, entity_id: str, state: Mapping[str, Any]) -> None:
    """Remember the static attributes of a state so later writes do not strip them."""
    attributes = state.get("attributes") or {}
    found = {key: attributes[key] for key in _STATIC_ATTRIBUTES if attributes.get(key) is not None}
    if found:
      self._static.setdefault(entity_id, {}).update(found)

  def render_template(self, template: str, *, variables: Mapping[str, Any] | None = None) -> Any:
    """Render a Home Assistant template through the REST API.

    Args:
      template: Jinja template source.
      variables: Optional template variables.

    Returns:
      Any: Rendered template response."""
    body: dict[str, Any] = {"template": template}
    if variables is not None:
      body["variables"] = dict(variables)
    return self.rest("POST", "api/template", body=body)

  def template_value(self, expression: str, *, variables: Mapping[str, Any] | None = None) -> Any:
    """Render a template expression and decode its JSON value.

    Args:
      expression: Jinja expression to evaluate.
      variables: Optional template variables.

    Returns:
      Any: Value produced by the expression; a task of it when called on the event loop."""
    return self._dispatch(self._template_value(expression, variables), "template_value")

  async def _template_value(self, expression: str, variables: Mapping[str, Any] | None) -> Any:
    """Render a template expression and decode its JSON value.

    Args:
      expression: Jinja expression to evaluate.
      variables: Optional template variables.

    Returns:
      Any: Value produced by the expression."""
    body: dict[str, Any] = {"template": f"{{{{ ({expression}) | tojson }}}}"}
    if variables is not None:
      body["variables"] = dict(variables)
    rendered = await self.arest("POST", "api/template", body=body)
    if isinstance(rendered, str):
      return json.loads(rendered)
    return rendered

  def get_history(
    self,
    entity_ids: str | list[str] | None = None,
    *,
    days: int | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    **query: Any,
  ) -> Any:
    """Fetch historical state changes from Home Assistant.

    Args:
      entity_ids: Entity ID or IDs to filter.
      days: Number of days before end_time to request.
      start_time: ISO timestamp at which history begins.
      end_time: ISO timestamp at which history ends.
      query: Additional API query parameters.

    Returns:
      Any: REST response containing history records."""
    if days is not None:
      if end_time is None:
        end_time = datetime.datetime.now(datetime.UTC).isoformat()
      end = datetime.datetime.fromisoformat(end_time.replace("Z", "+00:00"))
      start_time = (end - datetime.timedelta(days=days)).isoformat()
    path = "api/history/period" if start_time is None else f"api/history/period/{urllib.parse.quote(start_time, safe='')}"
    if entity_ids is not None:
      query["filter_entity_id"] = ",".join(entity_ids) if isinstance(entity_ids, list) else entity_ids
    if end_time is not None:
      query["end_time"] = end_time
    return self.rest("GET", path, query=query)

  def get_logbook(self, entity_id: str | None = None, *, days: int | None = None, start_time: str | None = None, end_time: str | None = None) -> Any:
    """Fetch Home Assistant logbook entries.

    Args:
      entity_id: Optional entity ID filter.
      days: Number of days before end_time to request.
      start_time: ISO timestamp at which entries begin.
      end_time: ISO timestamp at which entries end.

    Returns:
      Any: REST response containing logbook entries."""
    if days is not None:
      if end_time is None:
        end_time = datetime.datetime.now(datetime.UTC).isoformat()
      end = datetime.datetime.fromisoformat(end_time.replace("Z", "+00:00"))
      start_time = (end - datetime.timedelta(days=days)).isoformat()
    path = "api/logbook" if start_time is None else f"api/logbook/{urllib.parse.quote(start_time, safe='')}"
    query = {"entity": entity_id, "end_time": end_time}
    return self.rest("GET", path, query=query)

  async def _run(self) -> None:
    """Maintain the reconnect loop until the client is stopped."""
    backoff = Backoff(self.retry, self.retry_max, self.stable)
    while self.running:
      connected_at = asyncio.get_running_loop().time()
      try:
        await self._connect_once()
      except asyncio.CancelledError:
        raise
      except Exception as error:  # pylint: disable=broad-exception-caught
        reason = str(error) or type(error).__name__
        self.engine.integration_logger("hass").warning("Home Assistant connection failed: %s", reason)
        self.engine.link.fail("hass:websocket", reason)
      if self.running:
        self.n_reconnect += 1
        self.engine.link.reconnect("hass:websocket")
        await backoff.wait(asyncio.get_running_loop().time() - connected_at)

  async def _connect_once(self) -> None:
    """Authenticate one WebSocket connection and process its messages."""
    websocket_url = re.sub(r"^http", "ws", self.url) + "/api/websocket"
    async with websockets.connect(websocket_url, open_timeout=self.timeout, close_timeout=self.timeout) as socket:
      self._socket = socket
      await self._authenticate(socket)
      # Command results are delivered by the reader, so it must run during the initial handshake too.
      reader = asyncio.create_task(self._read_messages(socket))
      try:
        if self.events:
          for event_type in self.events:
            await self._command({"type": "subscribe_events", "event_type": event_type}, socket=socket)
        else:
          await self._command({"type": "subscribe_events"}, socket=socket)
        self._config = await self._command({"type": "get_config"}, socket=socket)
        self._service_defs = await self._command({"type": "get_services"}, socket=socket)
        states = await self._command({"type": "get_states"}, socket=socket)
        self._states = {item["entity_id"]: item for item in states}
        for item in states:
          self._remember_static(item["entity_id"], item)
        self.connected = True
        self.engine.link.ok("hass:websocket")
        self.engine.fire_event("plugin_started", {"metadata": {}})
        await reader
      finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        was_connected = self.connected
        self.connected = False
        self._socket = None
        if was_connected:
          self.engine.fire_event("plugin_stopped", {})

  async def _read_messages(self, socket: Any) -> None:
    """Dispatch incoming messages until the socket closes and fail pending commands afterwards.

    Args:
      socket: Authenticated WebSocket to read from."""
    try:
      async for message in socket:
        await self._on_message(json.loads(message), socket)
    finally:
      self._fail_pending(HassError("disconnected", "Home Assistant connection lost"))

  async def _authenticate(self, socket: Any) -> None:
    """Perform the Home Assistant WebSocket authentication handshake.

    Args:
      socket: Connected WebSocket used for the handshake.

    Raises:
      HassError: When the server sends an unexpected or unsuccessful authentication response."""
    message = json.loads(await socket.recv())
    if message.get("type") != "auth_required":
      raise HassError("protocol", "Unexpected first message from Home Assistant")
    await socket.send(json.dumps({"type": "auth", "access_token": self.token}))
    message = json.loads(await socket.recv())
    if message.get("type") != "auth_ok":
      raise HassError("authentication", "Home Assistant authentication failed")

  async def _command(self, payload: dict[str, Any], *, socket: Any = None, timeout: float | None = None) -> Any:  # noqa: ASYNC109
    """Send a command and await its matching WebSocket result.

    Args:
      payload: Command fields to send.
      socket: Optional socket for an initial connection handshake.
      timeout: Optional response timeout in seconds.

    Returns:
      Any: Result payload returned by Home Assistant.

    Raises:
      HassError: When no socket is connected."""
    active_socket = socket or self._socket
    if active_socket is None:
      raise HassError("not_connected", "Home Assistant is not connected")
    self._next_id += 1
    request_id = self._next_id
    future = asyncio.get_running_loop().create_future()
    self._pending[request_id] = future
    payload = dict(payload)
    payload["id"] = request_id
    try:
      await active_socket.send(json.dumps(payload))
      return await asyncio.wait_for(future, self.timeout if timeout is None else timeout)
    finally:
      self._pending.pop(request_id, None)

  async def _on_message(self, message: dict[str, Any], socket: Any) -> None:
    """Route one decoded WebSocket message to result or event handling.

    Args:
      message: Decoded message received from Home Assistant.
      socket: Socket that delivered the message."""
    if message.get("type") == "result":
      request_id = message.get("id")
      future = self._pending.get(request_id) if isinstance(request_id, int) else None
      if future is None:
        return
      if message.get("success") is not True:
        error = message.get("error", {})
        future.set_exception(HassError(str(error.get("code", "unknown")), str(error.get("message", message))))
      else:
        future.set_result(message.get("result"))
    elif message.get("type") == "event":
      await self._on_event(message.get("event", {}))

  async def _on_event(self, event: dict[str, Any]) -> None:
    """Normalize a Home Assistant event and publish it on the engine bus.

    Args:
      event: Decoded Home Assistant event payload."""
    event_type = event.get("event_type", "")
    data = dict(event.get("data") or {})
    data["metadata"] = {key: event[key] for key in ("origin", "time_fired", "context") if key in event}
    if event_type == "state_changed":
      entity_id = data["entity_id"]
      old_state = data.get("old_state")
      new_state = data.get("new_state")
      self._states.pop(entity_id, None) if new_state is None else self._states.__setitem__(entity_id, new_state)
      if new_state is not None:
        self._remember_static(entity_id, new_state)
      data.update(state_changed_data(entity_id, old_state, new_state, data["metadata"]))
      if self.monitor_command and entity_id == self.monitor_command and data["new"]:
        task = asyncio.create_task(self._run_monitor_command(str(data["new"])))
        self._tasks.add(task)
        task.add_done_callback(lambda done: self._finished(done, "monitor command"))
    self.engine.fire_event(event_type, data)

  async def _run_monitor_command(self, text: str) -> None:
    """Run a command written to the monitor helper, then clear the helper so the same command can be sent again.

    Args:
      text: Command text, for example ``app:restart``."""
    try:
      await self.engine.health_command(text)
    finally:
      await self.call_service("input_text/set_value", entity_id=self.monitor_command, value="")

  def _fail_pending(self, error: Exception) -> None:
    """Fail every command future waiting on a disconnected socket.

    Args:
      error: Exception to set on each pending command."""
    for future in self._pending.values():
      if not future.done():
        future.set_exception(error)


# =============================================================================
# VALIDATION
# =============================================================================
def _check_entity(entity_id: str) -> None:
  """Validate the domain.object format required for an entity ID.

  Args:
    entity_id: Entity ID to validate.

  Raises:
    ValueError: When entity_id does not match the required format."""
  if not re.match(r"^[a-z0-9_]+\.[a-z0-9_]+$", entity_id):
    raise ValueError(f"Invalid entity id: {entity_id}")


# =============================================================================
# SERVICE PROXIES
# =============================================================================
class Services:
  """Dynamic proxy for Home Assistant service domains."""

  def __init__(self, client: HomeAssistantClient) -> None:
    """Create a Home Assistant request error with a machine-readable code.

    Args:
      code: Short error category used by callers.
      message: Human-readable description of the failure."""
    self._client = client

  def __getattr__(self, domain: str) -> ServiceDomain:
    """Return a proxy for one Home Assistant service domain.

    Args:
      domain: Service domain requested as an attribute.

    Returns:
      ServiceDomain: Dynamic service proxy for the domain."""
    return ServiceDomain(self._client, domain)


class ServiceDomain:
  """Dynamic proxy for services within one Home Assistant domain."""

  def __init__(self, client: HomeAssistantClient, domain: str) -> None:
    """Create a service proxy for one Home Assistant domain.

    Args:
      client: Home Assistant client that sends service calls.
      domain: Service domain represented by this proxy."""
    self._client = client
    self._domain = domain

  def __getattr__(self, service: str):
    """Return a callable proxy for one service in this domain.

    Args:
      service: Service name requested as an attribute.

    Returns:
      Callable: Async function that sends the selected service call."""

    async def call(**data: Any) -> Any:
      """Call the dynamically selected Home Assistant service.

      Args:
        data: Service data fields passed to Home Assistant.

      Returns:
        Any: Service response."""
      return await self._client.call_service(f"{self._domain}/{service}", **data)

    return call
