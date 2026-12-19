"""Base class of every rule: calculators, arbitrators and actors.

A rule works like an app handler: ``on_tick(self, data)``, sync or async, with ``ctx``, ``logger`` and ``hass`` as in ``App``. It reads the latest
results of its named inputs, writes its own result, and knows no other rule. A phase rule must be quick and never wait on slow I/O."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import logging
from typing import Any, ClassVar

# OWN MODULES
from core import AppContext

from .config import RuleSpec
from .model import EnergyModel
from .store import ResultStore

# =============================================================================
# GLOBALS
# =============================================================================
# a result counts as missing when it is older than this many periods of its producer
DEFAULT_AGE_PERIODS = 2


# =============================================================================
# RULE BASE CLASS
# =============================================================================
class Rule:
  """Base class of a rule.

  Attributes:
    OPTIONS: Option keys the rule accepts; the base class rejects any other key.
    commands: True for an actor that commands a device; such an actor may read only the last arbitrator.
    event: Name of an event on the event bus that the rule listens to, None for none. The controller calls ``on_event`` with its payload.
    tick: Counter of the tick being run.
    at: Timestamp of that tick."""

  OPTIONS: ClassVar[frozenset[str]] = frozenset()
  commands: ClassVar[bool] = False

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, ctx: AppContext, spec: RuleSpec, model: EnergyModel, store: ResultStore, tick_seconds: float) -> None:
    """Create the rule.

    Args:
      ctx: Context of the controller app.
      spec: The configuration of this rule.
      model: The shared topology model.
      store: The shared result store.
      tick_seconds: Period of the base tick.

    Raises:
      ValueError: An option is unknown or invalid."""
    options = dict(spec.options)
    max_age = options.pop("max_age_ticks", None)
    unknown = sorted(str(key) for key in options if key not in self.OPTIONS)
    if unknown:
      raise ValueError(f"{spec.role}.{spec.name}.options: unknown keys {', '.join(unknown)}")
    if max_age is not None and (isinstance(max_age, bool) or not isinstance(max_age, int) or max_age < 1):
      raise ValueError(f"{spec.role}.{spec.name}.options.max_age_ticks: must be a whole number of at least 1")
    self.ctx, self.spec, self.model, self.store = ctx, spec, model, store
    self.options = options
    self.max_age = max_age
    self.period = spec.n_ticks if spec.n_ticks is not None else max(1, round((spec.every_seconds or tick_seconds) / tick_seconds))
    self.tick = 0
    self.at = 0.0
    self.event: str | None = None

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @property
  def name(self) -> str:
    """Instance name of the rule."""
    return self.spec.name

  @property
  def logger(self) -> logging.Logger:
    """Logger of the controller app."""
    return logging.getLogger(self.ctx.name) if self.ctx.logger is None else self.ctx.logger

  @property
  def hass(self) -> Any:
    """Home Assistant client of the controller app.

    Raises:
      RuntimeError: If the Home Assistant integration is not configured."""
    client = self.ctx.state.get("hass")
    if client is None:
      raise RuntimeError("Home Assistant integration is not configured")
    return client

  @property
  def state(self) -> dict[str, Any]:
    """Private state of this rule, kept in the app state under its own name."""
    return self.ctx.state.setdefault("rules", {}).setdefault(self.name, {})

  def begin(self, tick: int, at: float) -> None:
    """Note the tick that is about to run."""
    self.tick, self.at = tick, at

  def put(self, value: dict[str, Any]) -> None:
    """Store the result of this tick."""
    self.store.put(self.spec.provides, value, self.tick, self.at, self.period * DEFAULT_AGE_PERIODS)

  def read(self, quantity: str) -> dict[str, Any] | None:
    """Return the latest result of an input quantity, or None when it is missing or too old.

    Raises:
      LookupError: ``quantity`` is not an input of this rule."""
    if quantity not in self.spec.input:
      raise LookupError(f"{self.name}: {quantity} is not an input")
    result = self.store.get(quantity)
    if result is None or self.tick - result.tick > (self.max_age or result.ttl):
      return None
    return result.value

  def read_inputs(self) -> list[dict[str, Any]]:
    """Return the latest results of all inputs that are present and not too old."""
    return [value for name in self.spec.input if (value := self.read(name)) is not None]

  def on_tick(self, data: dict[str, Any]) -> Any:
    """Run one tick; ``data`` holds ``tick`` and ``at``. A rule overrides this, sync or async."""
    raise NotImplementedError(f"{self.name} has no on_tick")

  def on_event(self, data: dict[str, Any]) -> None:
    """Handle the named event the rule listens to (see ``event``); a rule that sets ``event`` overrides this."""
    raise NotImplementedError(f"{self.name} has no on_event")
