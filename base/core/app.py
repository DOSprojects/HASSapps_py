"""Application model of the runtime: configuration, context, trigger handles and the ``App`` base class.

Public API:

  - ``AppConfig``: frozen static configuration shared by every instance of one application type:

    - ``log_file``, ``log_level``, ``log_size``, ``log_generations``: the log of the app (``None`` sizes use the ``engine.logs`` defaults)
    - ``heartbeat_timeout``, ``lastrun_timeout``: seconds without heartbeat or callback run before the health supervisor restarts the app; 0 disables
    - ``settings``, ``commands``: app specific settings and commands
    - ``monitor_prefix``: prefix of the monitor entities of the app
  - ``AppContext``: mutable runtime data of one instance (``name``, ``engine``, ``config``, ``store``, ``active``, ``handles``, ``state``, ``logger``,
    ``app_lock``). The engine creates it.
  - ``TriggerHandle``: a registered trigger (``key``, ``trigger`` and the engine ``handle`` used to cancel it).
  - ``App``: base class of the applications. Subclasses override ``app_config``, ``initialize`` and ``terminate``:

    - ``initialize()``: called by the engine after the integrations started; register triggers and create state here
    - ``terminate()``: release resources; the engine cancels the triggers afterwards
    - ``add_handle(key, trigger, callback)``: register a trigger; an existing trigger with the same key is replaced and cancelled
    - ``delete_handle(key)``: cancel and remove one trigger; an unknown key is ignored
    - ``delete_all_handles()``: cancel every trigger of the app
    - ``heartbeat()``: tell the health supervisor that the app is alive
    - ``logger``: the logger of the app; a child of the engine logger (``main.log``) when the engine attached none
    - ``entities``: the ``Entities`` router for reading and writing entity states in any backend
    - ``hass``: the Home Assistant client from the app state for calls that only Home Assistant has (services, events); raises ``RuntimeError`` when that integration is not configured

Behavior:

  - Callbacks have the form ``callback(app, data)``, synchronous or asynchronous; the engine serializes them per app with ``AppContext.app_lock``.
  - ``AppContext.active`` is cleared when the app stops; running triggers end when it is cleared.
  - ``AppContext.state`` holds a copy of the started integrations, the ``entities`` router and the ``link`` function.
  - ``delete_all_handles`` attempts every trigger and raises the first error afterwards.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

# OWN MODULES
from .entities import Entities
from .project_store import ProjectStore
from .triggers import Callback, Trigger

if TYPE_CHECKING:
  from .engine import Engine
  from .health import LinkReporter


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
    engine (Engine): Engine that runs the app.
    config (AppConfig): Static configuration of the app type.
    store (ProjectStore): Resolved project configuration.
    active (bool): False once the app is stopping; running triggers end when it is cleared.
    handles (dict[str, Any]): Active trigger handles by key.
    state (dict[str, Any]): Per-app state; integrations are copied here at start.
    logger (logging.Logger | None): Logger of the app.
    app_lock (Any): Lock that serializes the callbacks of this app.
  """

  name: str
  engine: Engine
  config: AppConfig
  store: ProjectStore
  active: bool = True
  handles: dict[str, Any] = field(default_factory=dict)
  state: dict[str, Any] = field(default_factory=dict)
  logger: logging.Logger | None = None
  app_lock: Any = None

  @property
  def link(self) -> LinkReporter:
    """Return the reporter for the health of an external link of this app.

    Returns:
      LinkReporter: The engine link reporter.
    """
    return self.engine.link

  def fire_event(self, name: str, data: dict[str, Any] | None = None) -> None:
    """Queue a named event on the engine event bus.

    Args:
      name: Event name used to select matching listeners.
      data: Payload passed to callbacks.
    """
    self.engine.fire_event(name, data)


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
      context: Runtime context created by the engine.
    """
    self.ctx = context

  @property
  def logger(self) -> logging.Logger:
    """Return the logger of this app.

    Returns:
      logging.Logger: The logger attached by the engine, or, when none is attached, a child of the engine logger (``main.log``) named after the app.
    """
    return logging.getLogger(f"hassapps.engine.app.{self.ctx.name}") if self.ctx.logger is None else self.ctx.logger

  @property
  def entities(self) -> Entities:
    """Return the entity interface; the domain of the entity ID selects the backend.

    Returns:
      Entities: Reads, writes and typed readers over the entity states of every backend.
    """
    return self.ctx.state.get("entities") or Entities(self.ctx.state)

  @property
  def hass(self) -> Any:
    """Return the Home Assistant client for direct calls that only Home Assistant has, such as services and events.

    Returns:
      Any: The Home Assistant client.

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
    """Start the app; register triggers and create state here.

    The engine calls it after the integrations started.

    Returns:
      Any: None, or an awaitable when the override is a coroutine function.
    """
    return None

  def terminate(self) -> Any:
    """Stop the app; release resources here.

    The engine cancels the triggers afterwards.

    Returns:
      Any: None, or an awaitable when the override is a coroutine function.
    """
    return None

  def add_handle(self, key: str, trigger: Trigger, callback: Callback) -> TriggerHandle:
    """Register a trigger for this app; an existing trigger with the same key is replaced and cancelled.

    Args:
      key: Key to register the trigger under.
      trigger: Trigger definition.
      callback: Function to call as callback(app, data) when the trigger fires.

    Returns:
      TriggerHandle: The new handle.
    """
    context = self.ctx
    new_handle = TriggerHandle(key, trigger, context.engine.create_trigger(self, trigger, callback))
    old_handle = context.handles.get(key)
    context.handles[key] = new_handle
    if old_handle is not None:
      context.engine.cancel_trigger(self, old_handle.trigger, old_handle.handle)
    return new_handle

  def delete_handle(self, key: str) -> None:
    """Cancel and remove one trigger of this app; an unknown key is ignored.

    Args:
      key: Key the trigger was registered under.
    """
    context = self.ctx
    handle = context.handles.pop(key, None)
    if handle is not None:
      context.engine.cancel_trigger(self, handle.trigger, handle.handle)

  def delete_all_handles(self) -> None:
    """Cancel every trigger of this app. All triggers are attempted; the first error is raised afterwards.

    Raises:
      Exception: The first error raised while cancelling a trigger.
    """
    first_error: Exception | None = None
    for key in tuple(self.ctx.handles):
      try:
        self.delete_handle(key)
      except Exception as error:  # pylint: disable=broad-exception-caught
        if first_error is None:
          first_error = error
        else:
          self.logger.error("Cancelling trigger %s failed: %s: %s", key, type(error).__name__, error)
    if first_error is not None:
      raise first_error

  def heartbeat(self) -> None:
    """Tell the health supervisor that the app is alive."""
    self.ctx.engine.heartbeat(self)
