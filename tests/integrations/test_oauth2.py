"""OAuth2 integration tests.

Verify persisted token loading, authorization headers, invalid-token errors, and provider validation using temporary token files.
"""

import tempfile
import unittest
from pathlib import Path

from integrations.oauth2 import OAuthError, Provider, Session


class OAuthTests(unittest.IsolatedAsyncioTestCase):
  """Verify OAuth2 sessions load, authorize, invalidate, and validate providers."""

  async def test_loads_persisted_tokens_and_authorizes(self) -> None:
    """Verify persisted access tokens authorize requests and invalidate to an expired state."""
    root = Path(tempfile.mkdtemp())
    path = root / "tokens.json"
    path.write_text('{"access_token":"access","refresh_token":"refresh","expires_at":9999999999}', encoding="utf-8")
    session = Session(Provider("https://provider/token", "client"), path)
    self.assertEqual(await session.token(), "access")
    self.assertEqual(await session.authorization(), "Bearer access")
    await session.invalidate()
    self.assertEqual(session.expires_at, 0)

  def test_invalid_token_file_is_explicit(self) -> None:
    """Verify malformed persisted token JSON raises OAuthError during session creation."""
    root = Path(tempfile.mkdtemp())
    path = root / "tokens.json"
    path.write_text("{", encoding="utf-8")
    with self.assertRaises(OAuthError):
      Session(Provider("https://provider/token", "client"), path)

  def test_provider_validation(self) -> None:
    """Verify a provider without a token URL is rejected during session creation."""
    with self.assertRaises(ValueError):
      Session(Provider("", "client"), "tokens.json")


if __name__ == "__main__":
  unittest.main()
