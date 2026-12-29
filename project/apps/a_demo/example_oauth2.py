"""Example OAuth2: demo app against the public Duende IdentityServer demo.

Gets a token with the ``client_credentials`` grant through the ``oauth2`` integration and calls the protected ``/api/test`` endpoint on a timer.
A ``401`` invalidates the token so the next call refreshes it. The demo client (``m2m`` / ``secret``, scope ``api``) is public, so nothing secret
is stored; the tokens are kept in ``project/_config/tokens/duende_demo.json``.

Needs ``oauth2`` in the integrations of ``project.yaml``. The oauth2 integration is imported when the app initializes, so importing this module
does not need its cryptography dependencies.

Public API:

  - ``AppExampleOAuth2``: polls a protected API with a Bearer token:

    - ``on_poll(data)``: call the API and log the number of claims

Settings:

  - ``provider``: ``token_url`` (default the Duende demo token endpoint), ``client_id`` (``m2m``), ``client_secret`` (``secret``) and ``scopes`` (``["api"]``).
  - ``api``: the URL to call (default ``https://demo.duendesoftware.com/api/test``).
  - ``timeout``: request timeout in seconds (default 8).
  - ``poll.offset`` and ``poll.interval``: the offset and the interval in seconds of the poll timer (defaults 2 and 300).

Behavior:

  - The session is kept in ``ctx.state["oauth"]``; the first poll fetches a token when none is held.
  - A ``401`` invalidates the token. Any failure (OAuth, HTTP, OS or value error) is logged as a warning, and the next timer run tries again.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any

# THIRD PARTY
import httpx
from core import App, AppConfig, TrigEvery
from integrations.http_call import request

# =============================================================================
# APP CLASS
# =============================================================================


class AppExampleOAuth2(App):
  """Poll a protected API with a Bearer token."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and application settings.

    Returns:
      AppConfig: Configuration with the OAuth provider, the API URL, the poll timer in seconds and the request timeout.
    """
    return AppConfig(
      log_file="/applog/oauth2_demo.log",
      log_level="INFO",
      settings={
        "provider": {"token_url": "https://demo.duendesoftware.com/connect/token", "client_id": "m2m", "client_secret": "secret", "scopes": ["api"]},
        "api": "https://demo.duendesoftware.com/api/test",
        "timeout": 8,
        "poll": {"offset": 2, "interval": 300},
      },
    )

  def initialize(self) -> None:
    """Create the OAuth session, keep it in `ctx.state["oauth"]` and register the poll timer."""
    from integrations.oauth2 import Provider, Session

    settings = self.ctx.config.settings
    provider = Provider(**{**settings["provider"], "scopes": tuple(settings["provider"]["scopes"])})
    path = self.ctx.engine.store.project_root / "project" / "_config" / "tokens" / "duende_demo.json"
    self.ctx.state["oauth"] = Session(provider, path, engine=self.ctx.engine)
    self.add_handle("poll", TrigEvery(settings["poll"]["offset"], settings["poll"]["interval"]), AppExampleOAuth2.on_poll)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def on_poll(self, _: dict[str, Any]) -> None:
    """Call the API with a Bearer token and log the number of claims.

    A `401` invalidates the token; any failure is logged and the next timer run tries again.

    Args:
      _ (dict[str, Any]): Timer payload, unused.
    """
    from integrations.oauth2 import OAuthError

    session = self.ctx.state["oauth"]
    settings = self.ctx.config.settings
    try:
      if not session.access:
        await session.client_credentials()
      authorization = await session.authorization()
      result = await request("GET", settings["api"], headers={"Authorization": authorization}, timeout=settings["timeout"])
      self.logger.info("OAuth2 demo call ok; claims=%d", len(result.data))
    except httpx.HTTPStatusError as error:
      if error.response.status_code == 401:
        await session.invalidate()
      self.logger.warning("OAuth2 demo call failed; reason=%s", str(error)[:300])
    except (OAuthError, httpx.HTTPError, OSError, ValueError, TypeError) as error:
      self.logger.warning("OAuth2 demo call failed; reason=%s", str(error)[:300])
