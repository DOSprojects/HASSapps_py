"""Project logging tests.

Verify application and main logger paths, formatting, and configured rotating-file generations using temporary project directories.
"""

import logging
import tempfile
import threading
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
        close_logger(logging.getLogger("hassapps.engine.runtime"))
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
            "logs": {"external_libraries": {"httpx": {}, "pymodbus": {}, "httpcore": {}}},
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
        self.assertEqual(logging.getLogger("httpx").level, logging.WARNING)
        apply_log_levels(read_log_levels(store, {"libraries": {"httpx": "ERROR", "pymodbus": "DEBUG"}}))
        self.assertEqual(logging.getLogger("httpx").level, logging.ERROR)
        self.assertEqual(logging.getLogger("httpcore").level, logging.WARNING)
        self.assertEqual(logging.getLogger("pymodbus").level, logging.DEBUG)
      finally:
        close_logger(logger)
        close_logger(logging.getLogger("hassapps.engine.runtime"))
        close_integration_loggers()
        for name, level in previous_levels.items():
          logging.getLogger(name).setLevel(level)

  def test_removed_project_level_keys_and_bad_levels_are_rejected(self) -> None:
    """Verify project.yaml level keys, numeric levels and unknown log_levels keys raise instead of being ignored."""
    with tempfile.TemporaryDirectory() as directory:
      base = {"app_dir": "apps", "integration_dir": "integrations", "module_dir": "modules"}
      for logs in ({"log_level": "INFO"}, {"log_runtime_level": "DEBUG"}, {"external_libraries": {"httpx": {"level": "ERROR"}}}):
        store = ProjectStore.from_config(Path(directory), {"engine": {**base, "logs": logs}}, {})
        with self.subTest(logs=logs), self.assertRaises(ValueError):
          read_log_levels(store)
      store = ProjectStore.from_config(Path(directory), {"engine": {**base, "logs": {}}}, {})
      with self.assertRaisesRegex(ValueError, "Unknown log level '10'"):
        read_log_levels(store, {"engine": 10})
      with self.assertRaises(ValueError):
        read_log_levels(store, {"enginee": "INFO"})

  def test_integration_logger_is_created_once_across_threads(self) -> None:
    """Verify several threads asking for one integration logger get the same logger with one handler."""
    with tempfile.TemporaryDirectory() as directory:
      store = ProjectStore.default(Path(directory))
      loggers: list[logging.Logger] = []
      threads = [threading.Thread(target=lambda: loggers.append(integration_logger(store, "race"))) for _ in range(8)]
      try:
        for thread in threads:
          thread.start()
        for thread in threads:
          thread.join()
        self.assertEqual(len({id(item) for item in loggers}), 1)
        self.assertEqual(len(loggers[0].handlers), 1)
      finally:
        close_integration_loggers()


  def test_live_log_levels_override_and_revert(self) -> None:
    """Verify the runtime.yaml log_levels section overrides project.yaml levels and apply_log_levels changes existing loggers."""
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      store = ProjectStore.from_config(
        root,
        {"engine": {"app_dir": "apps", "integration_dir": "integrations", "module_dir": "modules", "logs": {}}},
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
        close_logger(logging.getLogger("hassapps.engine.runtime"))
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

  def test_quiet_error_stop_keeps_its_type_but_is_only_a_debug_line(self) -> None:
    """Verify a quiet ERROR stop is recorded as ERROR for the counters, logged at DEBUG and not added to the state logs."""
    state = PipelineState(None)
    state.trigger = "t"
    log = logging.getLogger("test.quiet")
    with self.assertLogs(log, level="DEBUG") as captured, section(state, log=True, logger=log):
      raise PipelineStop("again", StopType.ERROR, quiet=True)
    self.assertEqual(state.stop, StopType.ERROR)
    self.assertEqual(captured.records[0].levelno, logging.DEBUG)
    self.assertNotIn("logs", state.state)


if __name__ == "__main__":
  unittest.main()
