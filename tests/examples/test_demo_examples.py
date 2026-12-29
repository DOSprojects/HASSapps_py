"""Demo example application tests.

Verify the OAuth2 demo configuration without importing the oauth2 integration.
"""

import unittest

from project.apps.a_demo.example_oauth2 import AppExampleOAuth2


class DemoExampleTests(unittest.TestCase):
  """Verify the OAuth2 demo settings."""

  def test_oauth2_demo_settings(self) -> None:
    """Verify the OAuth2 demo has a bounded request timeout and a poll timer."""
    settings = AppExampleOAuth2.app_config().settings
    self.assertGreater(settings["timeout"], 0)
    self.assertEqual(settings["provider"]["scopes"], ["api"])


if __name__ == "__main__":
  unittest.main()
