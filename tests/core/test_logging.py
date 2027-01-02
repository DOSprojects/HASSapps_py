"""Project logging tests.

Verify application and main logger paths, formatting, and configured rotating-file generations using temporary project directories.
"""

import logging
import tempfile
import unittest
from pathlib import Path

from core import App, AppConfig, Engine, ProjectStore, build_app_logger, close_integration_loggers, close_logger, integration_logger, setup_main_logger
from core.engine import AppEntry
from core.engine_services.file_loader import parse_apps
from core.log_setup import apply_log_levels, read_log_levels
from modules.steps.steps_base import PipelineState, PipelineStop, StopType, section


class LoggingTests(unittest.TestCase):
  """Verify project-scoped logging and file rotation behavior."""

  def test_app_logger_writes_under_project_log_directory(self) -> None:
    """Verify an app logger writes formatted records under the configured project log directory."""
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      store = ProjectStore.from_config(
        root,
        {
          "engine": {"app_dir": "apps", "integration_dir": "integrations", "module_dir": "modules", "logs": {"log_dir": "logs"}},
        },
        {},
      )
      logger = build_app_logger(store, AppConfig(log_file="/app.log", log_level="INFO"), "demo")
      logger.info("hello")
      close_logger(logger)
      log_file = root / "logs" / "app.log"
      self.assertTrue(log_file.is_file())
      self.assertIn("INFO  demo: hello", log_file.read_text(encoding="utf-8"))

  def test_rotation_keeps_configured_generation(self) -> None:
    """Verify app log rotation retains the configured numbered generation."""
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      store = ProjectStore.default(root)
      logger = build_app_logger(
        store,
        AppConfig(log_file="rotate.log", log_size=20, log_generations=1),
        "rotate",
      )
      for index in range(5):
        logger.info("message %s", index)
      close_logger(logger)
      self.assertTrue((root / "log" / "rotate.log").is_file())
      self.assertTrue((root / "log" / "rotate.log.1").is_file())

  def test_main_logger_uses_project_settings(self) -> None:
    """Verify the main logger uses the configured directory and runtime log filename."""
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      store = ProjectStore.from_config(
        root,
        {
          "engine": {
            "app_dir": "apps",
            "integration_dir": "integrations",
            "module_dir": "modules",
            "logs": {"log_dir": "logs", "log_main": "runtime.log", "external_libraries": {"pymodbus": {"integration": "modbus"}}},
          },
        },
        {},
      )
      logger = setup_main_logger(store)
      try:
        logger.warning("main warning")
        logging.getLogger("pymodbus").error("modbus fault")
        engine_log = (root / "logs" / "runtime.log").read_text(encoding="utf-8")
        modbus_log = root / "logs" / "integrations" / "modbus.log"
        self.assertTrue(modbus_log.is_file())
        self.assertIn("modbus fault", modbus_log.read_text(encoding="utf-8"))
        self.assertNotIn("modbus fault", engine_log)
        integration_logger(store, "mqtt").warning("mqtt fault")
        close_integration_loggers()
        mqtt_log = (root / "logs" / "integrations" / "mqtt.log").read_text(encoding="utf-8")
        self.assertIn("mqtt fault", mqtt_log)
        self.assertNotIn("mqtt fault", modbus_log.read_text(encoding="utf-8"))
      finally:
        close_logger(logger)
        close_integration_loggers()
      self.assertIn("main warning", (root / "logs" / "runtime.log").read_text(encoding="utf-8"))

  def test_main_logger_configures_library_levels(self) -> None:
    """Verify noisy third-party logger levels are controlled by project settings."""
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      store = ProjectStore.from_config(
        root,
        {
          "engine": {
            "app_dir": "apps",
            "integration_dir": "integrations",
            "module_dir": "modules",
            "logs": {"external_libraries": {"httpx": {"level": "ERROR"}, "pymodbus": {"level": "DEBUG"}, "httpcore": {}}},
          },
        },
        {},
      )
      previous_levels = {
        name: logging.getLogger(name).level
        for name in ("httpx", "httpcore", "pymodbus")
      }
      logger = setup_main_logger(store)
      try:
        self.assertEqual(logging.getLogger("httpx").level, logging.ERROR)
        self.assertEqual(logging.getLogger("httpcore").level, logging.WARNING)
        self.assertEqual(logging.getLogger("pymodbus").level, logging.DEBUG)
      finally:
        close_logger(logger)
        close_integration_loggers()
        for name, level in previous_levels.items():
          logging.getLogger(name).setLevel(level)


  def test_live_log_levels_override_and_revert(self) -> None:
    """Verify the runtime.yaml log_levels section overrides project.yaml levels and apply_log_levels changes existing loggers."""
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      store = ProjectStore.from_config(
        root,
        {"engine": {"app_dir": "apps", "integration_dir": "integrations", "module_dir": "modules", "logs": {"log_level": "INFO"}}},
        {},
      )
      logger = setup_main_logger(store)
      try:
        apply_log_levels(read_log_levels(store, {"engine": "DEBUG", "libraries": {"pymodbus": "DEBUG"}}))
        self.assertEqual(logger.level, logging.DEBUG)
        self.assertEqual(logging.getLogger("hassapps.engine.runtime").level, logging.INFO)
        apply_log_levels(read_log_levels(store, {"runtime": "DEBUG"}))
        self.assertEqual(logging.getLogger("hassapps.engine.runtime").level, logging.DEBUG)
        logger.setLevel(logging.INFO)
        logging.getLogger("hassapps.engine.runtime").debug("trace line")
        for handler in logging.getLogger("hassapps.engine.runtime").handlers:
          handler.flush()
        self.assertIn("trace line", (Path(directory) / "log" / "runtime.log").read_text(encoding="utf-8"))
        self.assertFalse((Path(directory) / "log" / "main.log").exists() and "trace line" in (Path(directory) / "log" / "main.log").read_text(encoding="utf-8"))
        apply_log_levels(read_log_levels(store, {"engine": "DEBUG", "libraries": {"pymodbus": "DEBUG"}}))
        self.assertEqual(logging.getLogger("pymodbus").level, logging.DEBUG)
        with self.assertRaises(ValueError):
          read_log_levels(store, {"engine": "LOUD"})
        apply_log_levels(read_log_levels(store, {}))
        self.assertEqual(logger.level, logging.INFO)
        self.assertEqual(logging.getLogger("pymodbus").level, logging.WARNING)
        apply_log_levels(read_log_levels(store, {"integrations": {"default": "WARNING", "mqtt": "DEBUG"}}))
        self.assertEqual(integration_logger(store, "mqtt").level, logging.DEBUG)
        self.assertEqual(integration_logger(store, "hass").level, logging.WARNING)
        apply_log_levels(read_log_levels(store, {"integrations": "ERROR"}))
        self.assertEqual(integration_logger(store, "mqtt").level, logging.ERROR)
      finally:
        close_logger(logger)
        close_integration_loggers()
        logging.getLogger("pymodbus").setLevel(logging.NOTSET)

  def test_parse_apps_reads_per_file_levels(self) -> None:
    """Verify apps entries may be a path or a mapping with a log level that the engine applies to the app of that file."""
    root = Path(tempfile.gettempdir())
    files, levels = parse_apps({"apps": ["a.py", {"file": "b.py", "log_level": "DEBUG"}]}, root)
    self.assertEqual(files, ["a.py", "b.py"])
    self.assertEqual(levels, {(root / "b.py").resolve(): "DEBUG"})
    with self.assertRaises(ValueError):
      parse_apps({"apps": [{"file": "b.py", "log_level": "LOUD"}]}, root)
    with self.assertRaises(ValueError):
      parse_apps({"apps": [5]}, root)
    engine = Engine(ProjectStore.default(root))
    engine.app_levels = levels
    entry = AppEntry(App, AppConfig(log_level="INFO"))
    entry.file = root / "b.py"
    self.assertEqual(engine.runtime.app_level(entry), "DEBUG")
    entry.file = root / "a.py"
    self.assertEqual(engine.runtime.app_level(entry), "INFO")

  def test_silent_outcome_is_logged_at_debug_only(self) -> None:
    """Verify a SILENT stop of a logging section shows up as a DEBUG line and never as a state log."""
    state = PipelineState(None)
    state.trigger = "t"
    log = logging.getLogger("test.silent")
    with self.assertLogs(log, level="DEBUG") as captured, section(state, log=True, logger=log):
      raise PipelineStop("within interval", StopType.SILENT)
    self.assertEqual(captured.records[0].levelno, logging.DEBUG)
    self.assertNotIn("logs", state.state)


if __name__ == "__main__":
  unittest.main()
