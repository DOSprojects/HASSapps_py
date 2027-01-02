"""HTTP listen: inbound HTTP endpoint integration.

Runs a small asynchronous HTTP server that authenticates, rate-limits, parses, and publishes endpoint payloads.

Public API:

  - ``HttpListenServer``: the async HTTP/1.1 endpoint server that publishes accepted payloads as events.

    - ``add_endpoint(name, *, path, method="POST", min_interval=0, token=None, expect_every=0)``: register an authenticated, optionally rate-limited endpoint
    - ``delete_endpoint(name)``: remove an endpoint and its engine health link
    - ``start()``: start supervising the listener bind task
    - ``stop()``: cancel supervision and close the listening socket
    - ``bound_port()``: the TCP port the listener is bound to, which differs from ``port`` when that is 0
  - ``TrigHttpListen``: a trigger that fires when a request is accepted on an endpoint; it adds the endpoint on creation and removes it on cancel.
  - ``start_from_config(engine, store)``: create, register and start the listener from the YAML configuration.

Settings:

  - ``host``: the address to bind (default ``0.0.0.0``).
  - ``retry``, ``retry_max``, ``retry_stable``: bind retry backoff in seconds (defaults 5.0, 60.0 and 30.0).
  - ``max_body``: the largest request body in bytes (default 1048576).

Behavior:

  - Raises ``ValueError`` when the host, port, body limit or retry settings are invalid, when a path or interval is invalid, or when a route conflicts.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import hmac
import json
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

# OWN MODULES
from core.backoff import Backoff
from core.engine import Engine
from core.project_store import ProjectStore
from core.triggers import TrigEvent
from core.utils_time import now_monotonic

# =============================================================================
# GLOBALS
# =============================================================================

# =============================================================================
# ENDPOINT MODEL
# =============================================================================
@dataclass
class _Endpoint:
  """Configuration and rate-limit state for one HTTP route.

  Attributes:
    name: Endpoint name used in engine events and health links.
    path: Normalized URL path without surrounding slashes.
    method: Upper-case HTTP method accepted by the route.
    token: Optional query-string token required by the endpoint.
    min_interval: Minimum seconds between accepted requests.
    expect_every: Expected request interval used for monitoring.
    next_allowed: Monotonic time at which the next request may be accepted.
    lock: Lock serializing rate-limit checks and event publication.
  """

  name: str
  path: str
  method: str
  token: str | None
  min_interval: float
  expect_every: float
  next_allowed: float = 0.0
  lock: asyncio.Lock = field(default_factory=asyncio.Lock)


# =============================================================================
# HTTP LISTENER
# =============================================================================
class HttpListenServer:
  """Async HTTP/1.1 endpoint server that publishes accepted payloads as events."""

  def __init__(
    self, engine: Engine, host: str, port: int, *, retry: float = 5.0, retry_max: float = 60.0, retry_stable: float = 30.0, max_body: int = 1_048_576
  ) -> None:
    """Create an asynchronous HTTP endpoint server.

    Args:
      engine: Runtime engine that receives accepted endpoint events.
      host: Bind address.
      port: TCP port from 0 through 65535.
      retry: Initial bind retry delay in seconds.
      retry_max: Maximum bind retry delay in seconds.
      retry_stable: Stable runtime in seconds before retry delay resets.
      max_body: Largest accepted request body in bytes; larger requests get HTTP 413.

    Raises:
      ValueError: When the host, port, body limit, or retry settings are invalid.
    """
    if not host or port < 0 or port > 65535 or max_body < 1:
      raise ValueError("HTTP listener requires valid host, port and body limit")
    self.engine = engine
    self.host = host.removeprefix("http://").removeprefix("https://").rstrip("/")
    self.port = port
    if retry < 0 or retry_max < retry or retry_stable < 0:
      raise ValueError("Invalid HTTP listener retry settings")
    self.retry = retry
    self.retry_max = retry_max
    self.retry_stable = retry_stable
    self.max_body = max_body
    self.endpoints: dict[str, _Endpoint] = {}
    self._runner: web.AppRunner | None = None
    self._site: web.TCPSite | None = None
    self._task: asyncio.Task[None] | None = None

  def add_endpoint(
    self,
    name: str,
    *,
    path: str,
    method: str = "POST",
    min_interval: float = 0,
    token: str | None = None,
    expect_every: float = 0,
  ) -> None:
    """Register an authenticated, optionally rate-limited HTTP endpoint.

    Args:
      name: Endpoint name used in event names.
      path: URL path without surrounding slashes.
      method: HTTP method accepted by the route.
      min_interval: Minimum seconds between accepted payloads; 0 accepts every payload.
      token: Optional token required in the query string.
      expect_every: Expected interval used for endpoint monitoring.

    Raises:
      ValueError: When path or interval settings are invalid, or the route conflicts.
    """
    clean_path = path.strip("/")
    if not clean_path or min_interval < 0 or expect_every < 0:
      raise ValueError(f"HTTP endpoint {name} has invalid path or min_interval")
    endpoint = _Endpoint(name, clean_path, method.upper(), token, min_interval, expect_every)
    for existing in self.endpoints.values():
      if existing.name != name and existing.path == clean_path and existing.method == endpoint.method:
        raise ValueError(f"HTTP endpoint {name} uses an already registered route")
    self.endpoints[name] = endpoint
    self.engine.link.expect(f"http_listen:{name}", expect_every)

  def delete_endpoint(self, name: str) -> None:
    """Remove an endpoint and its engine health link.

    Args:
      name: Registered endpoint name.
    """
    self.endpoints.pop(name, None)
    self.engine.link.remove(f"http_listen:{name}")

  def start(self) -> None:
    """Start supervising the listener bind task.

    Raises:
      RuntimeError: When the listener is already bound.
    """
    if self._runner is not None:
      raise RuntimeError("HTTP listener already started")
    self._task = asyncio.create_task(self._supervise())

  async def stop(self) -> None:
    """Cancel supervision and close the listening socket."""
    if self._task is not None:
      self._task.cancel()
      try:
        await self._task
      except asyncio.CancelledError:
        pass
      self._task = None
    if self._runner is not None:
      await self._runner.cleanup()
      self._runner = None
      self._site = None

  async def _supervise(self) -> None:
    """Keep the listener bound, retrying failed binds with backoff."""
    backoff = Backoff(self.retry, self.retry_max, self.retry_stable)
    while True:
      started = now_monotonic()
      try:
        await self._bind()
        await asyncio.Event().wait()
      except asyncio.CancelledError:
        raise
      except OSError as error:
        self.engine.integration_logger("http_listen").warning("HTTP listener bind failed: %s", error)
      except Exception:  # pylint: disable=broad-exception-caught
        self.engine.integration_logger("http_listen").exception("HTTP listener failed; retrying")
      await backoff.wait(now_monotonic() - started)

  async def _bind(self) -> None:
    """Start the aiohttp site on the configured host and port.

    Raises:
      OSError: When the address cannot be bound.
    """
    app = web.Application(client_max_size=self.max_body)
    app.router.add_route("*", "/{tail:.*}", self._handle)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, self.host, self.port)
    try:
      await site.start()
    except OSError:
      await runner.cleanup()
      raise
    self._runner = runner
    self._site = site

  @property
  def bound_port(self) -> int:
    """Return the TCP port the listener is bound to, which differs from ``port`` when that is 0.

    Returns:
      int: Bound TCP port.

    Raises:
    """
    server = self._site._server if self._site is not None else None
    if not isinstance(server, asyncio.Server) or not server.sockets:
      raise RuntimeError("HTTP listener is not bound")
    return server.sockets[0].getsockname()[1]

  async def _handle(self, request: web.Request) -> web.Response:
    """Read one HTTP request, dispatch it, and answer with a JSON response.

    Args:
      request: Incoming aiohttp request. A body above ``max_body`` is answered with 413 by aiohttp.

    Returns:
      web.Response: JSON response.
    """
    body = await request.read()
    status, payload = await self._dispatch(request.method, request.path, request.query, request.content_type, body)
    return web.json_response(payload, status=status)

  async def _dispatch(self, method: str, path: str, query: Mapping[str, str], content_type: str, body: bytes) -> tuple[int, dict[str, str]]:
    """Authenticate, parse, rate-limit, and publish one endpoint request.

    Args:
      method: HTTP method of the request.
      path: Request path.
      query: Decoded query parameters.
      content_type: Content-Type of the request.
      body: Raw request body bytes.

    Returns:
      tuple[int, dict[str, str]]: HTTP status code and JSON response payload.
    """
    log = self.engine.integration_logger("http_listen")
    endpoint = next((item for item in self.endpoints.values() if item.path == path.strip("/")), None)
    if endpoint is None:
      log.warning("Request rejected: no endpoint for %s %s", method, path)
      return 404, {"status": "error", "reason": "not found"}
    if endpoint.method != method:
      log.warning("Request rejected: endpoint=%s expects %s, got %s", endpoint.name, endpoint.method, method)
      return 405, {"status": "error", "reason": "method not allowed"}
    if endpoint.token is not None and not hmac.compare_digest(query.get("token", "").encode(), endpoint.token.encode()):
      log.warning("Request rejected: unauthorized; endpoint=%s", endpoint.name)
      return 401, {"status": "error", "reason": "unauthorized"}
    payload = _parse_payload(content_type, body)
    if payload is None:
      self.engine.integration_logger("http_listen").warning("Bad payload rejected; endpoint=%s content_type=%s bytes=%d", endpoint.name, content_type, len(body))
      return 400, {"status": "error", "reason": "bad payload"}
    self.engine.link.ok(f"http_listen:{endpoint.name}")
    async with endpoint.lock:
      if now_monotonic() >= endpoint.next_allowed:
        endpoint.next_allowed = now_monotonic() + endpoint.min_interval
        self.engine.fire_event(f"http_{endpoint.name}", payload)
    return 200, {"status": "accepted"}


# =============================================================================
# TRIGGER
# =============================================================================
@dataclass(frozen=True)
class TrigHttpListen(TrigEvent):
  """Fire when an HTTP request is accepted on an endpoint.

  Registering the trigger adds the endpoint to the listener; cancelling it removes the endpoint. The callback receives the parsed payload.

  Attributes:
    name (str): Event name, ``http_<endpoint>``.
    endpoint (str): Endpoint name used in health links and logs.
    path (str): URL path without surrounding slashes.
    method (str): HTTP method accepted by the route.
    min_interval (float): Minimum seconds between accepted payloads; unrelated to the repeat period ``interval`` of ``TrigEvery``.
    token (str | None): Optional token required in the query string.
    expect_every (float): Expected interval used for endpoint monitoring.
  """

  name: str = field(init=False, default="")
  endpoint: str = ""
  path: str = ""
  method: str = "POST"
  min_interval: float = 0
  token: str | None = None
  expect_every: float = 0

  def __post_init__(self) -> None:
    """Generate the event name.

    Raises:
      ValueError: The endpoint name or path is empty.
    """
    if not self.endpoint or not self.path:
      raise ValueError("TrigHttpListen requires an endpoint name and a path")
    object.__setattr__(self, "name", f"http_{self.endpoint}")

  def on_create(self, app: Any) -> None:
    """Add the endpoint to the listener.

    Args:
      app: App that registers the trigger.

    Raises:
      RuntimeError: The HTTP listener is not configured.
      ValueError: The route or minimum interval is invalid.
    """
    listener = app.ctx.engine.integrations.get("http_listen")
    if listener is None:
      raise RuntimeError("HTTP listener integration is not configured")
    listener.add_endpoint(self.endpoint, path=self.path, method=self.method, min_interval=self.min_interval, token=self.token, expect_every=self.expect_every)

  def on_cancel(self, app: Any) -> None:
    """Remove the endpoint; ignored when the listener already stopped.

    Args:
      app: App that owns the trigger.
    """
    listener = app.ctx.engine.integrations.get("http_listen")
    if listener is not None:
      listener.delete_endpoint(self.endpoint)


# =============================================================================
# PAYLOAD HELPERS
# =============================================================================
def _parse_payload(content_type: str, body: bytes) -> dict[str, Any] | None:
  """Parse a JSON or form-encoded request body into a mapping.

  Args:
    content_type: Content-Type header value.
    body: Raw request body bytes.

  Returns:
    dict[str, Any] | None: Parsed object, or None for an empty or invalid payload.
  """
  if not body:
    return None
  try:
    text = body.decode("utf-8")
  except UnicodeDecodeError:
    return None
  if "json" in content_type.lower():
    try:
      value = json.loads(text)
    except json.JSONDecodeError:
      return None
    return value if isinstance(value, dict) else None
  return {key: values[-1] for key, values in urllib.parse.parse_qs(text).items()}


# =============================================================================
# STARTUP
# =============================================================================
def start_from_config(engine: Engine, store: ProjectStore) -> HttpListenServer:
  """Create, register, and start the HTTP listener from YAML configuration.

  Args:
    engine: Runtime engine that receives endpoint events.
    store: Resolved project configuration.

  Returns:
    HttpListenServer: The started listener.

  Raises:
    ValueError: When the required port setting is missing.
  """
  config = store.config.get("integrations", {}).get("http_listen")
  if not isinstance(config, dict) or "port" not in config:
    raise ValueError("Missing required configuration: [integrations.http_listen].port")
  server = HttpListenServer(
    engine,
    str(config.get("host", "0.0.0.0")),
    int(config["port"]),
    retry=float(config.get("retry", 5.0)),
    retry_max=float(config.get("retry_max", 60.0)),
    retry_stable=float(config.get("retry_stable", 30.0)),
    max_body=int(config.get("max_body", 1_048_576)),
  )
  engine.integrations["http_listen"] = server
  server.start()
  return server
