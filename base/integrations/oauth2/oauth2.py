"""OAuth2: token sessions backed by Authlib.

Sessions persist access and refresh tokens, refresh them under a lock, and support client-credentials and device authorization flows.

Public API:

  - ``OAuthError``: a provider or token-flow failure with a stable machine-readable code.
  - ``Provider``: the OAuth2 provider and client configuration.
  - ``Session``: one provider token set with persistence and serialized refresh operations.

    - ``client_credentials()``: obtain and persist a token with the client-credentials grant
    - ``device_login(notify=None, timeout=None)``: complete device authorization and persist its token
    - ``token()``: a valid access token, refreshed when needed
    - ``authorization()``: a Bearer authorization header for the current token
    - ``invalidate()``: mark the current token expired for the next request
  - ``client_credentials(session)``, ``device_login(session, notify=None, timeout=None)``, ``token(session)``, ``authorization(session)`` and
    ``invalidate(session)``: the same operations as functions of a session.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

# THIRD PARTY
from authlib.integrations.httpx_client import AsyncOAuth2Client

# OWN MODULES
from core.utils_time import now_monotonic

if TYPE_CHECKING:
  from core import Engine

# =============================================================================
# TYPES AND LOGICAL SECTIONS
# =============================================================================


class OAuthError(RuntimeError):
  """OAuth provider or token-flow failure with a stable machine-readable code."""

  def __init__(self, code: str, message: str) -> None:
    """Initialize and validate this integration object.

    Args:
      code: Stable OAuth failure category.
      message: Human-readable OAuth failure detail.
    """
    super().__init__(f"OAuthError({code}): {message}")
    self.code = code
    self.message = message


@dataclass(frozen=True)
class Provider:
  """OAuth2 provider and client configuration.

  Attributes:
    token_url (str): Token endpoint URL.
    client_id (str): OAuth client identifier.
    client_secret (str): Optional client secret.
    scopes (tuple[str, ...]): Requested scopes.
    device_url (str): Device authorization endpoint.
    skew (float): Refresh margin in seconds.
  """

  token_url: str
  client_id: str
  client_secret: str = ""
  scopes: tuple[str, ...] = ()
  device_url: str = ""
  skew: float = 60.0


class Session:
  """One provider token set with persistence and serialized refresh operations."""

  def __init__(self, provider: Provider, path: str | Path, *, engine: Engine | None = None) -> None:
    """Initialize and validate this integration object.

    Args:
      provider: OAuth provider configuration.
      path: Persistent token file path.
      engine: Engine that receives the health of the link `oauth2:<token host>`; no reporting when omitted.

    Raises:
      ValueError: The provider lacks ``token_url`` or ``client_id``, or ``skew`` is negative.
      OAuthError: The persisted token file cannot be read.
    """
    if not provider.token_url or not provider.client_id or provider.skew < 0:
      raise ValueError("OAuth provider requires token_url, client_id, and non-negative skew")
    self.provider = provider
    self.path = Path(path)
    self.access = ""
    self.refresh = ""
    self.expires_at = 0.0
    self._engine = engine
    self._link = f"oauth2:{urlparse(provider.token_url).netloc or provider.token_url}"
    self._lock = asyncio.Lock()
    self._load()
    if engine is not None:
      engine.link.expect(self._link)

  async def client_credentials(self) -> None:
    """Obtain and persist a token using the client-credentials grant."""
    async with self._lock:
      client = self._client()
      try:
        token = await client.fetch_token(
          self.provider.token_url,
          grant_type="client_credentials",
          scope=" ".join(self.provider.scopes) or None,
        )
      except Exception as error:  # pylint: disable=broad-exception-caught
        self._report("fail", str(error))
        raise _oauth_error(error) from error
      await self._apply(token)
      self._report("ok")
      await client.aclose()  # pyright: ignore[reportAttributeAccessIssue]

  async def device_login(
    self,
    notify: Callable[[dict[str, Any]], Any] | None = None,
    timeout: float | None = None,  # noqa: ASYNC109
  ) -> None:
    """Complete device authorization and persist its token.

    Args:
      notify: Optional callback receiving device-code information.
      timeout: Operation timeout in seconds.

    Raises:
      OAuthError: The provider has no ``device_url``, the endpoint answers with an error, or no login completes before the device code expires or ``timeout`` passes.
    """
    if not self.provider.device_url:
      raise OAuthError("config", "The provider has no device_url")
    started = now_monotonic()
    client = self._client()
    try:
      response = await client.post(self.provider.device_url, data=self._form())  # pyright: ignore[reportAttributeAccessIssue]
      data = _response_data(response)
      if response.status_code >= 300:
        raise _error_from_data(response.status_code, data)
      info = {
        "user_code": str(data["user_code"]),
        "verification_uri": str(data.get("verification_uri", data.get("verification_url", ""))),
        "verification_uri_complete": str(data.get("verification_uri_complete", "")),
        "expires_in": float(data.get("expires_in", 600)),
      }
      if notify is not None:
        result = notify(info)
        if isinstance(result, Awaitable):
          await result
      interval = float(data.get("interval", 5))
      while now_monotonic() - started < info["expires_in"] and (timeout is None or now_monotonic() - started < timeout):
        await asyncio.sleep(interval)
        response = await client.post(  # pyright: ignore[reportAttributeAccessIssue]
          self.provider.token_url,
          data=self._form(
            grant_type="urn:ietf:params:oauth:grant-type:device_code",
            device_code=str(data["device_code"]),
          ),
        )
        token_data = _response_data(response)
        if response.status_code < 300:
          async with self._lock:
            await self._apply(token_data)
          self._report("ok")
          return
        error = _error_from_data(response.status_code, token_data)
        if error.code == "authorization_pending":
          continue
        if error.code == "slow_down":
          interval += 5
          continue
        raise error
    except Exception as error:  # pylint: disable=broad-exception-caught
      self._report("fail", str(error))
      raise
    finally:
      await client.aclose()  # pyright: ignore[reportAttributeAccessIssue]
    self._report("fail", "No login before the device code expired")
    raise OAuthError("timeout", "No login before the device code expired")

  async def token(self) -> str:
    """Return a valid access token, refreshing it when needed.

    Returns:
      str: The access token.

    Raises:
      OAuthError: No token is available or the refresh failed.
    """
    async with self._lock:
      if not self.access or self.expires_at - time.time() <= self.provider.skew:
        await self._refresh()
      if not self.access:
        raise OAuthError("no_token", "No access token available")
      return self.access

  async def authorization(self) -> str:
    """Build a Bearer authorization header for the current token.

    Returns:
      str: ``Bearer`` followed by the access token.
    """
    return f"Bearer {await self.token()}"

  async def invalidate(self) -> None:
    """Mark the current token expired for the next request."""
    async with self._lock:
      self.expires_at = 0.0

  def _client(self) -> AsyncOAuth2Client:
    """Create an Authlib asynchronous OAuth client from provider settings."""
    return AsyncOAuth2Client(
      client_id=self.provider.client_id,
      client_secret=self.provider.client_secret or None,
      scope=" ".join(self.provider.scopes) or None,
    )

  async def _refresh(self) -> None:
    """Refresh the persisted token or use client credentials."""
    client = self._client()
    try:
      if self.refresh:
        token = await client.refresh_token(self.provider.token_url, refresh_token=self.refresh)
      else:
        if not self.provider.client_secret:
          raise OAuthError("no_token", "No refresh token; log in first")
        token = await client.fetch_token(self.provider.token_url, grant_type="client_credentials")
      await self._apply(token)
      self._report("ok")
    except OAuthError as error:
      self._report("fail", str(error))
      raise
    except Exception as error:  # pylint: disable=broad-exception-caught
      self._report("fail", str(error))
      raise _oauth_error(error) from error
    finally:
      await client.aclose()  # pyright: ignore[reportAttributeAccessIssue]

  def _report(self, event: str, message: str = "") -> None:
    """Report `ok` or `fail` of a token request for the health link."""
    if self._engine is not None:
      self._engine.link.event(self._link, event, message[:300])

  async def _apply(self, data: dict[str, Any]) -> None:
    """Validate, persist, and activate a token response.

    Args:
      data: Parsed response or payload data.

    Raises:
      OAuthError: The response has no ``access_token``.
    """
    if not data.get("access_token"):
      raise OAuthError("invalid_response", "The token response has no access_token")
    self.access = str(data["access_token"])
    if data.get("refresh_token"):
      self.refresh = str(data["refresh_token"])
    self.expires_at = time.time() + float(data.get("expires_in", 3600))
    self.path.parent.mkdir(parents=True, exist_ok=True)
    temporary = self.path.with_name(self.path.name + ".tmp")
    temporary.write_text(
      json.dumps({"access_token": self.access, "refresh_token": self.refresh, "expires_at": self.expires_at}),
      encoding="utf-8",
    )
    os.replace(temporary, self.path)

  def _load(self) -> None:
    """Load persisted token fields when the session file exists."""
    if not self.path.is_file():
      return
    try:
      saved = json.loads(self.path.read_text(encoding="utf-8"))
      self.access = str(saved.get("access_token", ""))
      self.refresh = str(saved.get("refresh_token", ""))
      self.expires_at = float(saved.get("expires_at", 0.0))
    except (OSError, ValueError, TypeError) as error:
      raise OAuthError("invalid_storage", f"Cannot read token file {self.path}") from error

  def _form(self, **extra: str) -> dict[str, str]:
    """Build shared OAuth form fields."""
    form = {"client_id": self.provider.client_id, **extra}
    if self.provider.client_secret:
      form["client_secret"] = self.provider.client_secret
    if self.provider.scopes:
      form["scope"] = " ".join(self.provider.scopes)
    return form


def _response_data(response: Any) -> dict[str, Any]:
  """Decode and validate a token endpoint JSON response.

  Args:
    response: HTTP response exposing JSON data.

  Returns:
    dict[str, Any]: The decoded JSON object.

  Raises:
    OAuthError: The body is not a JSON object.
  """
  try:
    data = response.json()
  except ValueError as error:
    raise OAuthError("invalid_response", "The token endpoint did not return JSON") from error
  if not isinstance(data, dict):
    raise OAuthError("invalid_response", "The token endpoint did not return an object")
  return data


def _error_from_data(status: int, data: dict[str, Any]) -> OAuthError:
  """Convert an OAuth error response into an OAuthError.

  Args:
    status: HTTP status code.
    data: Parsed response or payload data.

  Returns:
    OAuthError: The error with the code and description of the response.
  """
  return OAuthError(str(data.get("error", f"http_{status}")), str(data.get("error_description", data)))


def _oauth_error(error: Exception) -> OAuthError:
  """Normalize an arbitrary OAuth client exception.

  Args:
    error: Exception raised by the OAuth client.

  Returns:
    OAuthError: The error of the response when it has one, otherwise a ``request`` error.
  """
  response = getattr(error, "response", None)
  if response is not None:
    try:
      data = _response_data(response)
      return _error_from_data(response.status_code, data)
    except OAuthError:
      pass
  return OAuthError("request", str(error))


async def client_credentials(session: Session) -> None:
  """Obtain and persist a token using the client-credentials grant.

  Args:
    session: OAuth session to update or query.
  """
  await session.client_credentials()


async def device_login(
  session: Session,
  notify: Callable[[dict[str, Any]], Any] | None = None,
  timeout: float | None = None,  # noqa: ASYNC109
) -> None:
  """Complete device authorization and persist its token.

  Args:
    session: OAuth session to update or query.
    notify: Optional callback receiving device-code information.
    timeout: Operation timeout in seconds.
  """
  await session.device_login(notify=notify, timeout=timeout)


async def token(session: Session) -> str:
  """Return a valid access token, refreshing it when needed.

  Args:
    session: OAuth session to update or query.

  Returns:
    str: The access token.
  """
  return await session.token()


async def authorization(session: Session) -> str:
  """Build a Bearer authorization header for the current token.

  Args:
    session: OAuth session to update or query.

  Returns:
    str: ``Bearer`` followed by the access token.
  """
  return await session.authorization()


async def invalidate(session: Session) -> None:
  """Mark the current token expired for the next request.

  Args:
    session: OAuth session to update or query.
  """
  await session.invalidate()


# =============================================================================
# GLOBALS
# =============================================================================
