# HTTP listener

## Purpose

`http_listen` runs an asynchronous `aiohttp` HTTP/1.1 server. Apps register named routes; accepted requests become named engine events and are delivered to app callbacks through normal event triggers.

## Configuration and startup

List `http_listen` in `integrations.core`. Its `project.yaml` section is:

```yaml
integrations:
  http_listen:
    port: 8080
    host: 0.0.0.0
    retry: 5
    retry_max: 60
    retry_stable: 30
    max_body: 1048576
```

`port` is required and must be from 0 through 65535. `host` defaults to `0.0.0.0`; retry defaults are 5, 60 and 30 seconds. `max_body` defaults to 1 MiB and must be at least one byte. Port `0` is supported for tests; `bound_port` reports the selected port.

Startup creates and stores the `HttpListenServer` in `engine.integrations["http_listen"]`, then starts bind supervision. Bind failures are logged and retried with exponential backoff. The backoff resets after the listener has remained up for `retry_stable` seconds.

## App API and triggers

An app normally registers `TrigHttpListen`. The trigger creates the route when the handle is created and removes it when cancelled. Its event name is `http_<endpoint>`, and the callback receives the parsed mapping.

```python
self.add_handle(
  "pws",
  TrigHttpListen(endpoint="pws", path="pwsdata", method="POST",
                 min_interval=60, expect_every=300),
  AppPws.on_pws,
)
```

The equivalent server API is `add_endpoint(name, path=..., method=..., token=..., min_interval=..., expect_every=...)`. Paths are stripped of surrounding slashes. A route conflict for the same path and method raises `ValueError`. `expect_every` creates the health link `http_listen:<name>`.

## Request handling and payloads

The server accepts all HTTP methods at its aiohttp catch-all route, then matches the registered path and method. A missing route returns 404 and a wrong method returns 405. If a token was configured, the query-string `token` value is compared with the configured token using `hmac.compare_digest`; a mismatch returns 401.

Bodies larger than `max_body` are rejected by aiohttp with 413. Empty bodies, invalid UTF-8, invalid JSON, and JSON values that are not objects return 400. Content types containing `json` are decoded as a JSON object. Other content types are parsed as form data, with the last value retained for repeated keys. The callback payload is therefore a dictionary.

A valid request returns `{"status": "accepted"}` with HTTP 200 and fires the event. `min_interval` serializes rate-limit checks and suppresses publication until the endpoint's next allowed time; the HTTP response remains 200. Accepted and rate-limited requests update the endpoint health link before the rate-limit decision.

## Reconnect and cancellation

The listener has no request retry or circuit breaker. Only failed socket binds are retried. `stop()` cancels the supervisor, awaits its task, and cleans up the aiohttp runner and listening socket. Endpoint cancellation removes its health link. A cancelled request follows aiohttp cancellation semantics and does not publish an event.

## Failures and logging

Invalid listener, endpoint, path, interval, token and retry settings raise `ValueError` during construction or registration. Bind errors are warning-logged through the `http_listen` integration logger. HTTP validation failures are returned to the caller as status and JSON reason; they are not raised into app callbacks. Route registration and removal are part of trigger lifecycle, so a missing integration raises an explicit `RuntimeError` when a trigger is created.

## Testing

`tests/integrations/test_http.py` starts the listener on localhost with an ephemeral port. It verifies JSON event publication, unknown routes, token authentication and the body limit. `project/apps/a_http/pws.py` is the real usage pattern: a weather-station POST is parsed into a pipeline and published to Home Assistant. Tests can use the same local listener and send requests with `urllib` or `httpx`.
