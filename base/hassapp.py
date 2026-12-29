"""HASSapps: process entry point.

Loads the project configuration and secrets, starts the configured integrations and applications,
and runs the engine until SIGINT or SIGTERM requests a clean shutdown.

Use this module as the container entry point: ``python base/hassapp.py``.

Public API:

  - ``build_store(root)``: load ``project.yaml`` and ``secrets.yaml`` and resolve the secret references into a ``ProjectStore``
  - ``install_signal_handlers(stop)``: set the stop event on SIGINT and SIGTERM
  - ``arm_exit_watchdog(logger, delay)``: end the process with exit code 1 after ``delay`` seconds
  - ``run(root, stop=None, exit_on_hang=False)``: run the project until shutdown is requested; return the exit code
  - ``amain(root)``: install the signal handlers and run the project
  - ``main()``: run the project located above the base directory; return 1 when startup failed

Settings:

  - ``engine.worker_count``: size of the worker pool of the engine; default 8.
  - ``engine.supervisor.shutdown_timeout``: seconds the shutdown may take; default 8.0. With ``exit_on_hang`` the watchdog adds 5 s.

Behavior:

  - Integrations start before the apps, because apps copy the integrations into their state at start.
  - The exit code is 0 after a requested stop and 1 when the engine ended on its own or startup failed.
  - A blocked worker thread or executor keeps Python alive, so the watchdog ends the process when shutdown overruns.
  - On Windows the selector event loop is used, because aiomqtt (paho) needs ``add_reader`` and ``add_writer``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import threading
from pathlib import Path

# OWN MODULES
from core import (
  Engine,
  ProjectStore,
  close_integration_loggers,
  close_logger,
  load_configured_apps,
  load_yaml,
  setup_main_logger,
  start_configured_integrations,
)

# =============================================================================
# GLOBALS
# =============================================================================
CONFIG_DIR = Path("project") / "_config"


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================
def build_store(root: Path) -> ProjectStore:
  """Load project.yaml and secrets.yaml and resolve the secret references.

  Args:
    root (Path): Project root directory.

  Returns:
    ProjectStore: Resolved project configuration and absolute runtime paths.
  """
  config = load_yaml(root / CONFIG_DIR / "project.yaml")
  secrets = load_yaml(root / CONFIG_DIR / "secrets.yaml")
  return ProjectStore.from_config(root, config, secrets)


def install_signal_handlers(stop: asyncio.Event) -> None:
  """Set the stop event on SIGINT and SIGTERM.

  Args:
    stop (asyncio.Event): Event that requests shutdown.
  """
  loop = asyncio.get_running_loop()
  for signum in (signal.SIGINT, signal.SIGTERM):
    try:
      loop.add_signal_handler(signum, stop.set)
    except NotImplementedError:
      signal.signal(signum, lambda *_: loop.call_soon_threadsafe(stop.set))

def arm_exit_watchdog(logger: logging.Logger, delay: float) -> None:
  """End the process after ``delay`` seconds, because a blocked worker thread or executor keeps Python alive.

  Args:
    logger (logging.Logger): Logger that reports the forced exit.
    delay (float): Seconds to wait before the process exits with code 1.
  """

  def force_exit() -> None:
    """Log the overrun and end the process without waiting for the remaining threads."""
    logger.critical("Shutdown did not finish within %s s; exiting the process", delay)
    logging.shutdown()
    os._exit(1)

  timer = threading.Timer(delay, force_exit)
  timer.daemon = True
  timer.start()


# =============================================================================
# EXECUTION
# =============================================================================
async def run(root: Path, stop: asyncio.Event | None = None, exit_on_hang: bool = False) -> int:
  """Run the project until shutdown is requested and stop everything cleanly.

  Integrations start before the apps, because apps copy the integrations into their state at start.

  Args:
    root (Path): Project root directory.
    stop (asyncio.Event | None, optional): Event that requests shutdown.
    exit_on_hang (bool, optional): End the process with exit code 1 when shutdown takes more than 5 s longer than ``shutdown_timeout``.

  Returns:
    int: Process exit code, 0 after a requested stop and 1 when the engine ended on its own.
  """
  stop = stop or asyncio.Event()
  store = build_store(root)
  logger = setup_main_logger(store)
  engine = Engine(store, worker_count=int(store.config.get("engine", {}).get("worker_count", 8)))
  if str(store.module_dir) not in sys.path:
    sys.path.insert(0, str(store.module_dir))
  run_task: asyncio.Task[None] | None = None
  try:
    start_configured_integrations(engine, store)
    await load_configured_apps(engine, store.app_dir, store.runtime_path)
    run_task = asyncio.create_task(engine.run_engine())
    if engine.failed_apps:
      failed = ", ".join(Path(path).name for path in engine.failed_apps)
      logger.error("Engine started with %d apps, %d app files failed: %s", len(engine.apps), len(engine.failed_apps), failed)
    else:
      logger.info("Engine started with %d apps", len(engine.apps))
    stop_wait = asyncio.create_task(stop.wait())
    await asyncio.wait({run_task, stop_wait}, return_when=asyncio.FIRST_COMPLETED)
    stop_wait.cancel()
    if run_task.done() and not stop.is_set():
      run_task.result()
      logger.error("Engine stopped unexpectedly")
      return 1
    return 0
  finally:
    logger.info("Engine stopping")
    if exit_on_hang:
      supervisor = store.config.get("engine", {}).get("supervisor", {})
      arm_exit_watchdog(logger, float(supervisor.get("shutdown_timeout", 8.0)) + 5)
    await engine.stop_engine()
    if run_task is not None:
      await run_task
    close_logger(logger)
    close_integration_loggers()


async def amain(root: Path) -> int:
  """Install the signal handlers and run the project.

  Args:
    root (Path): Project root directory.

  Returns:
    int: Process exit code.
  """
  stop = asyncio.Event()
  install_signal_handlers(stop)
  return await run(root, stop, exit_on_hang=True)


def main() -> int:
  """Run the project located above the base directory.

  Returns:
    int: Process exit code, 1 when startup failed.
  """
  logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-5s %(name)s: %(message)s")
  root = Path(__file__).resolve().parents[1]
  try:
    # aiomqtt (paho) needs add_reader/add_writer, which the default Windows Proactor loop lacks.
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=loop_factory) as runner:
      return runner.run(amain(root))
  except (OSError, ValueError, KeyError, ImportError) as error:
    logging.getLogger("hassapps").error("Startup failed: %s: %s", type(error).__name__, error)
    return 1


# =============================================================================
# ENTRY POINT
# =============================================================================
if __name__ == "__main__":
  sys.exit(main())
