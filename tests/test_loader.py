"""Application loader tests.

Verify app module discovery, YAML-configured loading, startup, and explicit missing-file errors with temporary app modules.
"""

import tempfile
import unittest
from pathlib import Path

from core import Engine, ProjectStore, load_app_files, load_configured_apps


class LoaderTests(unittest.IsolatedAsyncioTestCase):
  """Verify dynamic application discovery and configured loading."""

  async def test_load_apps_discovers_and_starts_app_class(self) -> None:
    """Verify loading a module discovers its App subclass and starts one registered app."""
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      app_file = root / "loaded.py"
      app_file.write_text(
        "from core import App\nclass AppLoaded(App):\n  pass\n",
        encoding="utf-8",
      )
      engine = Engine(ProjectStore.default(root))
      loaded = await load_app_files(engine, root, ["loaded.py"])
      self.assertEqual(len(loaded), 1)
      self.assertIn("AppLoaded", engine.apps)
      await engine.stop_engine()

  async def test_load_configured_apps_reads_yaml(self) -> None:
    """Verify the apps YAML list selects and starts the configured application class."""
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      (root / "loaded.py").write_text(
        "from core import App\nclass AppConfigured(App):\n  pass\n",
        encoding="utf-8",
      )
      config = root / "apps.yaml"
      config.write_text("apps: [loaded.py]\n", encoding="utf-8")
      engine = Engine(ProjectStore.default(root))
      loaded = await load_configured_apps(engine, root, config)
      self.assertEqual([type(app).__name__ for app in loaded], ["AppConfigured"])
      await engine.stop_engine()

  async def test_broken_app_file_is_skipped_and_recorded(self) -> None:
    """Verify a missing, broken or failing app file is logged and recorded while the good app still loads."""
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      (root / "good.py").write_text("from core import App\nclass AppGood(App):\n  pass\n", encoding="utf-8")
      (root / "syntax.py").write_text("def broken(:\n", encoding="utf-8")
      (root / "init.py").write_text(
        "from core import App\nclass AppInit(App):\n  def initialize(self):\n    raise RuntimeError('boom')\n",
        encoding="utf-8",
      )
      engine = Engine(ProjectStore.default(root))
      with self.assertLogs("hassapps.engine", level="ERROR"):
        loaded = await load_app_files(engine, root, ["missing.py", "syntax.py", "init.py", "good.py"])
      self.assertEqual([type(app).__name__ for app in loaded], ["AppGood"])
      self.assertEqual(list(engine.apps), ["AppGood"])
      self.assertEqual({Path(path).name for path in engine.failed_apps}, {"missing.py", "syntax.py", "init.py"})
      failed = engine.health_snapshot()["failed_apps"]
      self.assertEqual({Path(row["file"]).name for row in failed}, {"missing.py", "syntax.py", "init.py"})
      await engine.stop_engine()


if __name__ == "__main__":
  unittest.main()
