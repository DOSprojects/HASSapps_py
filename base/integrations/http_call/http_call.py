"""HTTP call: asynchronous outbound HTTP integration.

Sends requests with ``httpx``, decodes response bodies, and applies retry and host-breaker policies.

Public API:

  - ``HttpResponse``: a decoded HTTP response.
  - ``request(method, url, *, query=None, headers=None, json_body=None, timeout=10, retries=0, retry_delay=1, fail_after=3, retry=5, retry_max=120, max_bytes=None, attempts=None)``:
    send a request, decode the response and retry transient GET failures.
  - ``start_from_config(engine, store)``: apply the ``integrations.http_call`` settings; the requests themselves keep no connection.

Settings:

  - ``max_response_bytes``: the largest response body (default 10000000).

Behavior:

  - Raises ``ValueError`` when the method or the timeout, retry, size or host-breaker settings are invalid, or the response body is too large.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import json
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

# THIRD PARTY
import httpx

# OWN MODULES
from core.utils_time import now_monotonic

if TYPE_CHECKING:
  from core import Engine, ProjectStore


# =============================================================================
# GLOBALS
# =============================================================================
MAX_RESPONSE_BYTES = 10_000_000
_max_response_bytes = MAX_RESPONSE_BYTES
_host_failures: dict[str, tuple[int, float]] = {}


# =============================================================================
# RESPONSE MODEL
# =============================================================================
@dataclass(frozen=True)
class HttpResponse:
  """Decoded HTTP response.

  Attributes:
    status: Numeric HTTP response status.
    data: JSON value or decoded text response body.
    is_json: Whether data was decoded from JSON.
  """

  status: int
  data: Any
  is_json: bool


# =============================================================================
# CONFIGURATION
# =============================================================================
def start_from_config(engine: Engine, store: ProjectStore) -> None:
  """Apply the ``integrations.http_call`` settings; the requests themselves keep no connection.

  Args:
    engine: Engine that starts the integration; not used.
    store: Project configuration with the optional ``max_response_bytes`` setting.

  Raises:
    ValueError: ``max_response_bytes`` is not positive.
  """
  global _max_response_bytes  # pylint: disable=global-statement
  config = store.config.get("integrations", {}).get("http_call") or {}
  limit = int(config.get("max_response_bytes", MAX_RESPONSE_BYTES))
  if limit <= 0:
    raise ValueError("max_response_bytes must be positive")
  _max_response_bytes = limit


# =============================================================================
# HTTP REQUESTS
# =============================================================================
async def request(
  method: str,
  url: str,
  *,
  query: Mapping[str, Any] | None = None,
  headers: Mapping[str, str] | None = None,
  json_body: Any = None,
  timeout: float = 10,  # noqa: ASYNC109 - httpx applies it per phase (connect, read, write, pool)
  retries: int = 0,
  retry_delay: float = 1,
  fail_after: int = 3,
  retry: float = 5,
  retry_max: float = 120,
  max_bytes: int | None = None,
  attempts: list[int] | None = None,
) -> HttpResponse:
  """Send an HTTP request, decode its response, and retry transient GET failures.

  Args:
    method: HTTP method; only supported standard methods are accepted.
    url: Request URL.
    query: Optional query parameters.
    headers: Optional request headers.
    json_body: Optional JSON body for methods that support payloads.
    timeout: Timeout in seconds for connecting, writing, reading and pool access; must be positive.
    retries: Number of retries for transient GET failures.
    retry_delay: Initial delay between retries in seconds.
    fail_after: Failures before the host circuit breaker opens.
    retry: Initial host circuit-breaker delay in seconds.
    retry_max: Maximum host circuit-breaker delay in seconds.
    max_bytes: Largest accepted response body; ``None`` uses ``integrations.http_call.max_response_bytes`` from the project configuration.
    attempts: Optional mutable list updated with the one-based attempt number.

  Returns:
    HttpResponse: Decoded response status and body.

  Raises:
    ValueError: When method or retry/payload settings are invalid, or the response body is too large.
    OSError: When the host circuit breaker is open.
    httpx.HTTPError: When the request fails or the status is not a success.
  """
  verb = method.upper()
  max_bytes = _max_response_bytes if max_bytes is None else max_bytes
  if verb not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
    raise ValueError(f"Unsupported HTTP method: {method}")
  if timeout <= 0 or retries < 0 or fail_after < 0 or retry <= 0 or retry_max < retry or max_bytes <= 0:
    raise ValueError("Invalid HTTP timeout, retry, size or host-breaker settings")
  if retries and verb != "GET":
    raise ValueError("HTTP retries are only for GET")
  if json_body is not None and verb not in {"POST", "PUT", "PATCH"}:
    raise ValueError(f"HTTP {verb} does not send a payload")
  host = urllib.parse.urlsplit(url).netloc
  _check_host(host)
  for attempt in range(retries + 1):
    if attempts is not None:
      attempts[:] = [attempt + 1]
    try:
      result = await _send(verb, url, query, headers, json_body, timeout, max_bytes)
      _host_ok(host)
      return result
    except httpx.HTTPError as error:
      status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else 0
      transient = status == 0 or status == 429 or status >= 500
      if attempt >= retries or not transient:
        if status == 0:
          _host_failed(host, fail_after, retry, retry_max)
        raise
      wait = retry_delay * (2**attempt)
      if isinstance(error, httpx.HTTPStatusError) and status == 429:
        try:
          wait = min(float(error.response.headers["Retry-After"]), 30.0)
        except (KeyError, ValueError):
          pass
      await asyncio.sleep(wait)
  raise RuntimeError("HTTP request retry loop ended unexpectedly")


async def _send(verb: str, url: str, query: Mapping[str, Any] | None, headers: Mapping[str, str] | None, json_body: Any, timeout: float, max_bytes: int) -> HttpResponse:  # noqa: ASYNC109 - httpx applies it per phase
  """Send one request and read its body up to the size limit.

  Args:
    verb: Upper-case HTTP method.
    url: Request URL.
    query: Optional query parameters.
    headers: Optional request headers.
    json_body: Optional JSON body.
    timeout: Timeout in seconds.
    max_bytes: Largest accepted response body.

  Returns:
    HttpResponse: Decoded response.

  Raises:
    ValueError: The body is larger than ``max_bytes``.
    httpx.HTTPError: The request failed or the status is not a success.
  """
  async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
    async with client.stream(verb, url, params=query, headers=headers, json=json_body) as response:
      response.raise_for_status()
      body = bytearray()
      async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > max_bytes:
          raise ValueError(f"HTTP response larger than {max_bytes} bytes")
      status = response.status_code
  data, is_json = _decode(body.decode("utf-8", errors="replace"))
  return HttpResponse(status, data, is_json)


# =============================================================================
# RESPONSE HELPERS
# =============================================================================
def _decode(body: str) -> tuple[Any, bool]:
  """Decode a response body as JSON when possible.

  Args:
    body: Response text.

  Returns:
    tuple[Any, bool]: Decoded value and whether JSON decoding succeeded.
  """
  try:
    return json.loads(body), True
  except json.JSONDecodeError:
    return body, False


def _check_host(host: str) -> None:
  """Reject requests while the host circuit breaker is open.

  Args:
    host: Network location used as the breaker key.

  Raises:
    OSError: When the host is temporarily marked unreachable.
  """
  state = _host_failures.get(host)
  if state is not None and state[1] > now_monotonic():
    raise OSError(f"HTTP host {host} is unreachable")


def _host_failed(host: str, fail_after: int, retry: float, retry_max: float) -> None:
  """Record a failed host request and open or extend its circuit breaker.

  Args:
    host: Network location used as the breaker key.
    fail_after: Failure count at which blocking begins.
    retry: Initial breaker delay in seconds.
    retry_max: Maximum breaker delay in seconds.
  """
  if fail_after == 0:
    return
  failures = _host_failures.get(host, (0, 0.0))[0] + 1
  if failures >= fail_after:
    wait = min(retry * 2 ** (failures - fail_after), retry_max)
    _host_failures[host] = (failures, now_monotonic() + wait)
  else:
    _host_failures[host] = (failures, 0.0)


def _host_ok(host: str) -> None:
  """Clear recorded failures after a successful host request.

  Args:
    host: Network location whose breaker should be cleared.
  """
  _host_failures.pop(host, None)
