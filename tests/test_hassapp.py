"""HASSapps launcher tests.

Verify project configuration loading, integration startup, and clean engine shutdown with temporary projects and a smoke application.
"""

import asyncio
import logging
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import cast

from core import Engine, start_configured_integrations
from hassapp import build_store, run

APP = """
from core import App

class AppSmoke(App):
  def initialize(self) -> None:
    self.ctx.logger.info("smoke started")
"""


def write_project(root: Path) -> None:
  """Create a minimal temporary project with one smoke application and empty secrets."""
  config = root / "project" / "_config"
  config.mkdir(parents=True)
  (root / "project" / "apps").mkdir()
  (root / "project" / "apps" / "smoke.py").write_text(APP, encoding="utf-8")
  (config / "project.yaml").write_text(
    "engine:\n  app_dir: project/apps\n  integration_dir: project/integrations\n  module_dir: project/modules\nlogs:\n  log_dir: log\n",
    encoding="utf-8",
  )
  (config / "secrets.yaml").write_text("", encoding="utf-8")
  (config / "runtime.yaml").write_text("apps: [smoke.py]\n", encoding="utf-8")


class HassAppTests(unittest.IsolatedAsyncioTestCase):
  """Verify launcher lifecycle and integration configuration behavior."""

  async def test_runs_until_stop_and_shuts_down(self) -> None:
    """Verify the launcher runs until stopped, shuts down cleanly, and writes app logs."""
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      write_project(root)
      stop = asyncio.Event()
      task = asyncio.create_task(run(root, stop))
      await asyncio.sleep(0.2)
      self.assertFalse(task.done())
      stop.set()
      self.assertEqual(await asyncio.wait_for(task, 5), 0)
      self.assertIn("smoke started", (root / "log" / "appsmoke.log").read_text(encoding="utf-8"))

  def test_project_integration_is_loaded_and_started(self) -> None:
    """Verify configured project integrations load only their startup hooks."""
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      write_project(root)
      config = root / "project" / "_config" / "project.yaml"
      config.write_text(config.read_text(encoding="utf-8") + "integrations:\n  project: [custom, library]\n", encoding="utf-8")
      integrations = root / "project" / "integrations"
      integrations.mkdir()
      (integrations / "custom.py").write_text("def start_from_config(engine, store):\n  engine.integrations['custom'] = True\n", encoding="utf-8")
      (integrations / "library.py").write_text("VALUE = 1\n", encoding="utf-8")
      store = build_store(root)
      engine = SimpleNamespace(integrations={}, _logger=logging.getLogger("test"))
      start_configured_integrations(cast(Engine, engine), store)
      self.assertEqual(engine.integrations, {"custom": True})

  def test_missing_listed_integration_fails(self) -> None:
    """Verify a configured integration file that is absent raises an explicit import error."""
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      write_project(root)
      config = root / "project" / "_config" / "project.yaml"
      config.write_text(config.read_text(encoding="utf-8") + "integrations:\n  project: [nothere]\n", encoding="utf-8")
      with self.assertRaisesRegex(ImportError, "nothere"):
        start_configured_integrations(cast(Engine, SimpleNamespace(integrations={}, _logger=logging.getLogger("test"))), build_store(root))

  def test_missing_config_names_the_file(self) -> None:
    """Verify missing project configuration reports the missing project.yaml path."""
    with tempfile.TemporaryDirectory() as directory:
      with self.assertRaisesRegex(FileNotFoundError, "project.yaml"):
        build_store(Path(directory))

  def test_invalid_yaml_error_hides_source_text(self) -> None:
    """Verify a YAML syntax error names the file and line but never quotes the source line."""
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      write_project(root)
      (root / "project" / "_config" / "secrets.yaml").write_text("token: [unclosed-secret-value\n", encoding="utf-8")
      with self.assertRaises(ValueError) as caught:
        build_store(root)
      self.assertIn("secrets.yaml", str(caught.exception))
      self.assertNotIn("unclosed-secret-value", str(caught.exception))


if __name__ == "__main__":
  unittest.main()
