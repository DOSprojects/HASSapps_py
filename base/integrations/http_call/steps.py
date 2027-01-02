"""HTTP call steps: pipeline steps for calling a web service.

Steps for pipelines that call a web service. A failed request or a rejected payload ends the run with the given stop type.
The steps are coroutines: await them from an asynchronous callback or pipeline.

Public API:

  - ``fetch_http(*, url, state, stop_type=StopType.ERROR, method="GET", query=None, headers=None, json_body=None, timeout=10, retries=0, retry_delay=1, fail_after=3,
    retry=5, retry_max=120, accept=None)``: fetch a URL and put the decoded response in the pipeline state
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import logging
import urllib.parse
from collections.abc import Callable, Mapping
from typing import Any

# THIRD PARTY
import httpx
from modules.steps.steps_base import PipelineState, PipelineStop, StopType, report_link

# OWN MODULES
from .http_call import request

# =============================================================================
# GLOBALS
# =============================================================================
_LOGGER = logging.getLogger("hassapps.http_call")


# =============================================================================
# PIPELINE STEPS
# =============================================================================
async def fetch_http(
  *,
  url: str,
  state: PipelineState,
  stop_type: StopType = StopType.ERROR,
  method: str = "GET",
  query: Mapping[str, Any] | None = None,
  headers: Mapping[str, str] | None = None,
  json_body: Any = None,
  timeout: float = 10,  # noqa: ASYNC109 - passed to httpx, which applies it per phase
  retries: int = 0,
  retry_delay: float = 1,
  fail_after: int = 3,
  retry: float = 5,
  retry_max: float = 120,
  accept: Callable[[Any], bool] | None = None,
) -> None:
  """Fetch a URL and put the decoded response in the pipeline state.

  Sets `data` and `buffer`, resets the read position and keeps whether the response was JSON in `state.state["is_json"]`.
  A request that needed more than one attempt logs a warning, unless `stop_type` is SILENT.
  The outcome is reported to the engine health as link `http:<host>`: every extra attempt is a retry, a request that ends is `ok` or `fail`.

  Args:
    url: URL to call.
    state: Pipeline state whose data and buffer are set.
    stop_type: Stop type when the request fails or the payload is not accepted.
    method: HTTP method.
    query: Optional query parameters.
    headers: Optional request headers.
    json_body: Optional JSON body for POST, PUT and PATCH.
    timeout: Request timeout in seconds.
    retries: Number of retries for transient GET failures.
    retry_delay: Initial delay between retries in seconds.
    fail_after: Failures before the host circuit breaker opens.
    retry: Initial host circuit-breaker delay in seconds.
    retry_max: Maximum host circuit-breaker delay in seconds.
    accept: Optional predicate on the decoded payload; a payload that is not accepted stops the run.

  Raises:
    PipelineStop: When the request fails or the payload is rejected.
  """
  attempts: list[int] = [0]
  link = f"http:{urllib.parse.urlsplit(url).netloc}"
  try:
    result = await request(
      method,
      url,
      query=query,
      headers=headers,
      json_body=json_body,
      timeout=timeout,
      retries=retries,
      retry_delay=retry_delay,
      fail_after=fail_after,
      retry=retry,
      retry_max=retry_max,
      attempts=attempts,
    )
  except (httpx.HTTPError, OSError, ValueError) as error:
    for _ in range(attempts[0] - 1):
      report_link(state, link, "retry")
    report_link(state, link, "fail", str(error)[:300])
    tries = f" after {attempts[0]} attempts" if attempts[0] > 1 else ""
    raise PipelineStop(f"HTTP request failed{tries}: {str(error)[:300]}", stop_type) from error
  for _ in range(attempts[0] - 1):
    report_link(state, link, "retry")
  report_link(state, link, "ok")
  if stop_type != StopType.SILENT and attempts[0] > 1:
    (state.logger or _LOGGER).warning("HTTP %s %s succeeded at attempt %d", method, url, attempts[0])
  if accept is not None and not accept(result.data):
    raise PipelineStop("HTTP payload rejected", stop_type)
  state.data = result.data
  state.buffer = result.data
  state.buffer_pos = 0
  state.state["is_json"] = result.is_json
