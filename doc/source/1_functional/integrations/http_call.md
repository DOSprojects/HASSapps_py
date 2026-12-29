# HTTP calls

## Purpose

`http_call` provides asynchronous outbound HTTP requests for apps and the `fetch_http` pipeline step. It uses `httpx`, follows redirects, decodes JSON responses when possible, and keeps blocking work off the event loop. See the shared [steps](../modules/steps.md) rules for pipeline stops and sections.

## Configuration and startup

The integration is imported by listing `http_call` in the `integrations.core` list. It does not open a persistent connection. Its optional configuration is:

```yaml
integrations:
  http_call:
    max_response_bytes: 10000000
```

`max_response_bytes` must be positive and is the default response limit for requests that do not pass `max_bytes`. The default is 10,000,000 bytes. `request` also accepts per-call settings; those are normally kept in an app's `AppConfig.settings`, not in `project.yaml`.

## API and steps

`request(method, url, ...)` is a coroutine returning `HttpResponse(status, data, is_json)`. It accepts `GET`, `POST`, `PUT`, `PATCH` and `DELETE`, with optional `query`, `headers` and `json_body`. A JSON body is allowed only for `POST`, `PUT` and `PATCH`.

```python
result = await request("GET", settings["api"], headers=headers, timeout=8)
self.logger.info("call ok; claims=%d", len(result.data))
```

The `fetch_http` step writes the decoded response to `state.data` and `state.buffer`, resets `buffer_pos`, and stores the JSON flag in `state.state["is_json"]`. An optional `accept(payload)` predicate can reject an otherwise successful response.

```python
state = steps_base.PipelineState.init_pipeline(self, None, trigger="weather")
async with steps_base.asection(state, log=True):
  await fetch_http(state=state, url=URL, query=query,
                   timeout=8, retries=1, retry_delay=2,
                   accept=lambda value: isinstance(value, dict))
```

A step failure raises `PipelineStop` with the selected `stop_type`; use a section when later groups should still run. The step reports health links named `http:<host>`.

## Timeouts, retries and cancellation

Each request uses the supplied positive `timeout` for connection, writing, reading and pool access. A request can be cancelled while waiting or reading; the `httpx.AsyncClient` context then closes the request.

`retries` is the number of additional attempts and is valid only for `GET`. Only transport failures, status `429`, and statuses `500` or higher are transient. The delay starts at `retry_delay` and doubles for each retry. For `429`, a valid `Retry-After` header is used, capped at 30 seconds. Other HTTP status failures are not retried.

Transport failures are counted per URL host. After `fail_after` failures, the host circuit breaker rejects calls with `OSError` until its delay expires. The delay starts at `retry`, doubles after later failures, and is capped at `retry_max`; a successful request clears the host state. `fail_after=0` disables recording/opening the breaker.

## Payload limits and validation

The response body is streamed and rejected as soon as it exceeds `max_bytes` or the configured default. The body is decoded as UTF-8 with replacement for invalid bytes, then parsed as JSON; non-JSON text is returned as a string and `is_json` is false. Methods, timeout, retry, breaker and size values are validated before network I/O.

## Failures and logging

`request` raises `httpx.HTTPError` for request and unsuccessful-status failures, `ValueError` for invalid settings or an oversized response, and `OSError` while the host breaker is open. `fetch_http` converts these to a `PipelineStop`, truncating the message to 300 characters. It reports retries and success/failure to health; a multi-attempt success is warning-logged unless the stop type is `SILENT`.

## Testing

`tests/integrations/test_http.py` uses local standard-library HTTP servers. It verifies JSON decoding, unsupported methods, transient GET retry, non-retried 404 responses, response-size limits, accepted-payload validation and pipeline failures. Apps such as `project/apps/a_http/openmeteo.py` use `fetch_http` against a real service but can be tested with a local fake response server.
