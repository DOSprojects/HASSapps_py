# OAuth2

## Purpose

`oauth2` manages OAuth2 access and refresh tokens with Authlib's asynchronous HTTP client. A `Session` can load a persisted token, obtain a client-credentials token, complete a device authorization flow, refresh an expired token, and produce a Bearer header.

## Configuration and startup

List `oauth2` in `integrations.core`. The integration has no `integrations.oauth2` project configuration section and no automatic startup function. Apps construct providers and sessions with their own settings and a token-file path.

```python
from integrations.oauth2 import Provider, Session

provider = Provider(token_url=settings["token_url"],
                   client_id=settings["client_id"],
                   scopes=tuple(settings["scopes"]))
self.ctx.state["oauth"] = Session(provider, token_path)
```

`Provider` requires `token_url` and `client_id`; `client_secret`, `scopes`, `device_url` and non-negative `skew` are optional. `skew` defaults to 60 seconds and causes refresh before the recorded expiry. `Session` loads `access_token`, `refresh_token` and `expires_at` from the JSON file when it exists. The file is created atomically when a token is applied.

## API and app state

The public async operations are `client_credentials(session)`, `device_login(session, notify=None, timeout=None)`, `token(session)`, `authorization(session)` and `invalidate(session)`. `token` returns a string; `authorization` returns `Bearer <token>`. `invalidate` marks the token expired for the next call.

The demo app stores its session in `ctx.state["oauth"]`, obtains credentials when no access token is loaded, then passes the authorization header to [HTTP calls](http_call.md):

```python
if not session.access:
  await session.client_credentials()
headers = {"Authorization": await session.authorization()}
result = await request("GET", api_url, headers=headers, timeout=8)
```

A 401 can be handled by invalidating the session so the next timer run refreshes it. The integration itself does not call an API on behalf of an app.

## Refresh, device flow and cancellation

Token and refresh operations are serialized by one `asyncio.Lock`; concurrent callers do not refresh the same session simultaneously. If a refresh token exists it is used. Otherwise a provider with a client secret uses client credentials; without one, refresh raises `OAuthError("no_token", ...)`.

Device login posts to `device_url`, calls `notify` with the provider's device-code information when supplied, and polls the token endpoint. `authorization_pending` waits for the provider interval; `slow_down` adds five seconds to that interval. The operation stops when the device expiry or optional timeout is reached. Cancellation propagates through the async HTTP calls and sleeps; the client is closed in `finally`.

There are no integration-level retry, reconnect or circuit-breaker policies. API-call retries, timeouts and breakers belong to [`http_call`](http_call.md).

## Validation and failures

Provider construction rejects an empty token URL or client ID and negative skew. Token storage must contain readable JSON; malformed storage raises `OAuthError` with code `invalid_storage`. Token responses must be JSON objects containing `access_token`; otherwise code `invalid_response` is raised. Provider error responses become codes from `error` (or `http_<status>`) and retain `error_description` when present. Request exceptions are normalized to code `request` unless an OAuth response supplies a more specific code.

The integration does not impose a response-size limit beyond the underlying Authlib/httpx client and does not log token values. Apps decide how OAuth errors are logged; `example_oauth2.py` warning-logs a truncated reason and invalidates on HTTP 401.

When `Session` gets `engine=`, it registers the health link `oauth2:<token host>` and marks it `ok` after a token request or refresh succeeds and `fail` when one fails. Without `engine` nothing is reported.

## Testing

`tests/integrations/test_oauth2.py` uses temporary token files and verifies persisted-token authorization, invalidation, malformed storage and provider validation. Provider HTTP behavior can be tested with an async fake client or local token endpoint; tests should inspect error codes and never print token contents.
