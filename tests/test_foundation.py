"""Foundation configuration tests.

Verify app state isolation, project paths, and nested secret resolution.
"""

import tempfile
import unittest
from pathlib import Path

from core import AppConfig, AppContext, ProjectStore, SecretError


class FoundationTests(unittest.TestCase):
  """Verify foundational configuration, context isolation, path resolution, and secret errors."""

  def test_app_config_has_independent_mutable_defaults(self) -> None:
    """Verify separate AppConfig instances do not share their mutable settings."""
    first = AppConfig()
    second = AppConfig()
    first.settings["value"] = 1
    self.assertNotIn("value", second.settings)

  def test_context_has_independent_state_and_handles(self) -> None:
    """Verify separate app contexts do not share state or registered handles."""
    store = ProjectStore.default(".")
    first = AppContext("first", None, AppConfig(), store)
    second = AppContext("second", None, AppConfig(), store)
    first.state["value"] = 1
    first.handles["timer"] = object()
    self.assertEqual(second.state, {})
    self.assertEqual(second.handles, {})

  def test_store_resolves_nested_secrets_and_paths(self) -> None:
    """Verify project configuration resolves nested secrets and relative runtime directories."""
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      config = {
        "engine": {
          "app_dir": "project/apps",
          "integration_dir": "project/integrations",
          "module_dir": "project/modules",
        },
        "location": {"time_zone": "UTC"},
        "nested": {"token": {"secret": "token"}},
      }
      store = ProjectStore.from_config(root, config, {"token": "value"})
      self.assertEqual(store.config["nested"]["token"], "value")
      self.assertEqual(store.app_dir, (root / "project/apps").resolve())
      self.assertEqual(store.get_secret("token"), "value")

  def test_unknown_secret_raises(self) -> None:
    """Verify referencing an absent secret raises an explicit missing-secret error."""
    with self.assertRaisesRegex(SecretError, "missing"):
      ProjectStore.from_config(".", {"value": {"secret": "missing"}}, {})


if __name__ == "__main__":
  unittest.main()
