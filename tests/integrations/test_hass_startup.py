"""Home Assistant startup tests.

Verify resolved YAML configuration starts the client integration and enforces required connection settings using temporary project stores.
"""

import tempfile
import unittest
from pathlib import Path

from core import Engine, ProjectStore
from integrations.hass import start_from_config


class HassStartupTests(unittest.IsolatedAsyncioTestCase):
  """Verify Home Assistant integration startup validation and client registration."""

  async def test_starts_from_resolved_yaml_shape_and_injects_client(self) -> None:
    """Verify resolved Home Assistant settings register the created client on the engine."""
    root = Path(tempfile.mkdtemp())
    store = ProjectStore.from_config(
      root,
      {
        "engine": {"app_dir": "apps", "integration_dir": "integrations", "module_dir": "modules"},
        "integrations": {
          "hass": {
            "url": "http://homeassistant",
            "port": 8123,
            "token": "not-logged",
            "retry": 0.1,
          },
        },
      },
      {},
    )
    engine = Engine(store)
    client = start_from_config(engine, store)
    self.assertIs(engine.integrations["hass"], client)
    await engine.stop_engine()

  async def test_requires_url_and_token(self) -> None:
    """Verify Home Assistant startup rejects configuration without a token."""
    root = Path(tempfile.mkdtemp())
    store = ProjectStore.from_config(
      root,
      {
        "engine": {"app_dir": "apps", "integration_dir": "integrations", "module_dir": "modules"},
        "integrations": {"hass": {"url": "http://homeassistant"}},
      },
      {},
    )
    with self.assertRaisesRegex(ValueError, "token"):
      start_from_config(Engine(store), store)


if __name__ == "__main__":
  unittest.main()
