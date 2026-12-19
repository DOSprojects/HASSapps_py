"""
Application model of the runtime.

Holds the static configuration of an application type (`AppConfig`), the mutable runtime data of one instance (`AppContext`),
the trigger handle registry and the `App` base class that project applications subclass.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
import logging
from dataclasses import dataclass, field
from typing import Any

# OWN MODULES
from .project_store import ProjectStore
from .triggers import Callback, Trigger


# =============================================================================
# DATA CLASSES
# =============================================================================
@dataclass(frozen=True)
class AppConfig:
  """Static configuration shared by every instance of one application type.

  Attributes:
    log_file (str): Log file of the app; empty uses the main log.
    log_level (str): Log level name of the app logger.
    log_size (int | None): Maximum log file size in bytes; None uses the engine.logs default.
    log_generations (int | None): Number of rotated log files; None uses the engine.logs default.
    heartbeat_timeout (float): Seconds without heartbeat before the health supervisor acts; 0 disables the check.
    lastrun_timeout (float): Seconds without a callback run before the health supervisor acts; 0 disables the check.
    settings (dict[str, Any]): App specific settings.
    commands (dict[str, Any]): App specific commands.
    monitor_prefix (str): Prefix of the monitor entities of the app.
  """

  log_file: str = ""
  log_level: str = "INFO"
  log_size: int | None = None
  log_generations: int | None = None
  heartbeat_timeout: float = 0.0
  lastrun_timeout: float = 0.0
  settings: dict[str, Any] = field(default_factory=dict)
  commands: dict[str, Any] = field(default_factory=dict)
  monitor_prefix: str = ""


@dataclass
class AppContext:
  """Mutable runtime data owned by one application instance.

  Attributes:
    name (str): Name of the app.
    engine (Any): Engine that runs the app.
    config (AppConfig): Static configuration of the app type.
    store (ProjectStore): Resolved project configuration.
    active (bool): False once the app is stopping; running triggers end when it is cleared.
    handles (dict[str, Any]): Active trigger handles by key.
    state (dict[str, Any]): Per-app state; integrations are copied here at start.
    logger (logging.Logger | None): Logger of the app.
    app_lock (Any): Lock that serializes the callbacks of this app.
  """

  name: str
  engine: Any
  config: AppConfig
  store: ProjectStore
  active: bool = True
  handles: dict[str, Any] = field(default_factory=dict)
  state: dict[str, Any] = field(default_factory=dict)
  logger: logging.Logger | None = None
  app_lock: Any = None


@dataclass
class TriggerHandle:
  """One registered trigger of an app.

  Attributes:
    key (str): Key the app registered the trigger under.
    trigger (Trigger): Trigger definition.
    handle (Any): Engine object that runs the trigger, used to cancel it.
  """

  key: str
  trigger: Trigger
  handle: Any


# =============================================================================
# HANDLE FUNCTIONS
# =============================================================================
def add_handle(app: Any, key: str, trigger: Trigger, callback: Callback) -> TriggerHandle:
  """Register a trigger for an app; an existing trigger with the same key is replaced and cancelled.

  Args:
    app (Any): App that owns the trigger.
    key (str): Key to register the trigger under.
    trigger (Trigger): Trigger definition.
    callback (Callback): Function to call as callback(app, data) when the trigger fires.

  Returns:
    TriggerHandle: The new handle.
  """
  context = app.ctx
  new_handle = TriggerHandle(key, trigger, context.engine._create_trigger(app, trigger, callback))
  old_handle = context.handles.get(key)
  context.handles[key] = new_handle
  if old_handle is not None:
    context.engine._cancel_trigger(app, old_handle.trigger, old_handle.handle)
  return new_handle


def delete_handle(app: Any, key: str) -> None:
  """Cancel and remove one trigger of an app; an unknown key is ignored.

  Args:
    app (Any): App that owns the trigger.
    key (str): Key the trigger was registered under.
  """
  context = app.ctx
  handle = context.handles.pop(key, None)
  if handle is not None:
    context.engine._cancel_trigger(app, handle.trigger, handle.handle)


def delete_all_handles(app: Any) -> None:
  """Cancel every trigger of an app. All triggers are attempted; the first error is raised afterwards.

  Args:
    app (Any): App that owns the triggers.

  Raises:
    Exception: The first error raised while cancelling a trigger.
  """
  context = app.ctx
  first_error: Exception | None = None
  for key in tuple(context.handles):
    try:
      delete_handle(app, key)
    except Exception as error:  # pylint: disable=broad-exception-caught
      first_error = first_error or error
  if first_error is not None:
    raise first_error


# =============================================================================
# APP BASE CLASS
# =============================================================================
class App:
  """Base class of every application managed by the runtime.

  Subclasses override `app_config`, `initialize` and `terminate`, and register triggers with `add_handle`.
  Callbacks have the form `callback(app, data)`.
  """

  def __init__(self, context: AppContext) -> None:
    """Create the app.

    Args:
      context (AppContext): Runtime context created by the engine.
    """
    self.ctx = context

  @property
  def logger(self) -> logging.Logger:
    """Logger of this app; falls back to a plain named logger when the engine has not attached one."""
    return logging.getLogger(self.ctx.name) if self.ctx.logger is None else self.ctx.logger

  @property
  def hass(self) -> Any:
    """Home Assistant client for direct calls that have no pipeline step.

    Raises:
      RuntimeError: If the Home Assistant integration is not configured.
    """
    client = self.ctx.state.get("hass")
    if client is None:
      raise RuntimeError("Home Assistant integration is not configured")
    return client

  @classmethod
  def app_config(cls) -> AppConfig:
    """Return the static configuration of this app type.

    Returns:
      AppConfig: The default configuration unless overridden.
    """
    return AppConfig()

  def initialize(self) -> Any:
    """Start the app; register triggers and create state here. Called by the engine after the integrations started."""
    return None

  def terminate(self) -> Any:
    """Stop the app; release resources here. Triggers are cancelled by the engine afterwards."""
    return None

  def add_handle(self, key: str, trigger: Trigger, callback: Callback) -> Any:
    """Register a trigger for this app, replacing one with the same key.

    Args:
      key (str): Key to register the trigger under.
      trigger (Trigger): Trigger definition.
      callback (Callback): Function to call as callback(app, data) when the trigger fires.

    Returns:
      Any: The new trigger handle.
    """
    return add_handle(self, key, trigger, callback)

  def delete_handle(self, key: str) -> None:
    """Cancel one trigger of this app.

    Args:
      key (str): Key the trigger was registered under.
    """
    delete_handle(self, key)

  def delete_all_handles(self) -> None:
    """Cancel every trigger of this app."""
    delete_all_handles(self)

  def heartbeat(self) -> None:
    """Tell the health supervisor that the app is alive."""
    self.ctx.engine.heartbeat(self)
