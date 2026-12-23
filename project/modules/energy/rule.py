"""Base class of every rule: calculators, arbitrators and actors.

A rule is a step: ``_run(self, state)``, sync or async, called through ``execute``, with ``ctx`` and ``logger`` as in ``App``. It reads the latest
results of its named inputs,
writes its own result (also visible in ``state.data[quantity]``), and knows no other rule. A phase rule must be quick and never wait on slow I/O."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import inspect
import logging
from typing import Any, ClassVar

# OWN MODULES
from core import AppContext
from modules.steps.steps_base import PipelineState, PipelineStop, StopType

from .config import RuleConfig
from .model import EnergyModel
from .store import ResultStore


# =============================================================================
# RULE BASE CLASS
# =============================================================================
class Rule:
  """Base class of a rule.

  Attributes:
    _OPTIONS: Option keys the rule accepts; the base class rejects any other key.
    _DEFAULT_AGE_PERIODS: Number of producer periods before a result is stale.
    commands: True for an actor that commands a device; such an actor may read only the last arbitrator.
    event: Name of an event on the event bus that the rule listens to, None for none. The controller calls ``on_event`` with its payload.
    ctx: Context of the controller app (app state, event bus, project store).
    config: The configuration of this rule (role, name, inputs, ``provides``, schedule).
    name: Instance name of the rule (read-only property).
    _tick: For subclasses. Counter of the tick being run.
    _at: For subclasses. Timestamp of that tick.
    _options: For subclasses. The options of the rule, without the ones the base class handles.
    _model: For subclasses. The shared topology model.
    _logger: For subclasses. Logger of the controller app (read-only property).
    _store: Internal. The shared result store, used by ``_store_result`` and ``_read_input``.
    _max_age: Internal. Own limit in ticks for the age of an input result (option ``max_age_ticks``), None for the default.
    _ttl: Internal. Age in ticks after which a result of this rule counts as missing.
    _pipeline: Internal. The run state of the tick, whose ``data`` mirrors the results put so far.

  Helpers for subclasses: ``_store_result``, ``_read_input``, ``_read_all_inputs`` and ``_read_inputs_or_stop``."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _OPTIONS: ClassVar[frozenset[str]] = frozenset()
  _DEFAULT_AGE_PERIODS: ClassVar[int] = 2
  commands: ClassVar[bool] = False

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: An option is unknown or invalid."""
    options = dict(config.options)
    max_age = options.pop("max_age_ticks", None)
    unknown = sorted(str(key) for key in options if key not in self._OPTIONS)
    if unknown:
      raise ValueError(f"{config.role}.{config.name}.options: unknown keys {', '.join(unknown)}")
    if max_age is not None and (isinstance(max_age, bool) or not isinstance(max_age, int) or max_age < 1):
      raise ValueError(f"{config.role}.{config.name}.options.max_age_ticks: must be a whole number of at least 1")
    self.ctx, self.config, self._model, self._store = ctx, config, model, store
    self._options = options
    self._max_age = max_age
    period = config.n_ticks if config.n_ticks is not None else max(1, round((config.every_seconds or tick_seconds) / tick_seconds))
    self._ttl = period * self._DEFAULT_AGE_PERIODS
    self._tick = 0
    self._at = 0.0
    self._pipeline = PipelineState({}, trigger=config.name)
    self.event: str | None = None

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @property
  def name(self) -> str:
    """Instance name of the rule."""
    return self.config.name

  async def execute(self, tick: int, at: float, state: PipelineState) -> None:
    """Run the rule for one tick: note the tick and the run state, reset the stop state, then call ``_run``, awaiting it when it is a coroutine.

    Args:
      tick: Counter of the tick.
      at: Timestamp of the tick.
      state: Run state of the tick, shared with the other rules.

    Raises:
      PipelineStop: The rule stopped the tick; the sequencer handles it by its stop type."""
    self._tick, self._at, self._pipeline = tick, at, state
    state.stop, state.message, state.trigger = StopType.OK, "", self.name
    outcome = self._run(state)
    if inspect.isawaitable(outcome):
      await outcome

  def on_event(self, data: dict[str, Any]) -> None:
    """Handle the named event the rule listens to (see ``event``); a rule that sets ``event`` overrides this.

    Args:
      data: Event payload.

    Raises:
      NotImplementedError: The rule does not override this method."""
    raise NotImplementedError(f"{self.name} has no on_event")

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # For subclasses: hooks to override and helpers to call
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @property
  def _logger(self) -> logging.Logger:
    """Logger of the controller app."""
    return logging.getLogger(self.ctx.name) if self.ctx.logger is None else self.ctx.logger

  def _run(self, state: PipelineState) -> Any:
    """Run one tick as a step. The tick is ``self._tick`` at ``self._at``; ``state.data`` holds the results of the tick so far, by quantity. A rule overrides
    this, sync or async.

    Args:
      state: Run state of the tick, shared with the other rules.

    Raises:
      NotImplementedError: The rule does not override it."""
    raise NotImplementedError(f"{self.name} has no _run")

  def _read_input(self, quantity: str) -> dict[str, Any] | None:
    """Return the latest result of an input quantity, or None when it is missing or too old.

    Args:
      quantity: Name of an input quantity of this rule.

    Returns:
      The value of the result, or None.

    Raises:
      LookupError: ``quantity`` is not an input of this rule."""
    if quantity not in self.config.input:
      raise LookupError(f"{self.name}: {quantity} is not an input")
    result = self._store.get(quantity)
    if result is None or self._tick - result.tick > (self._max_age or result.ttl):
      return None
    return result.value

  def _read_inputs_or_stop(self, *quantities: str) -> list[dict[str, Any]]:
    """Return the latest results of the input quantities, or stop silently when one is missing or too old.

    Args:
      *quantities: Names of input quantities of this rule.

    Returns:
      The values, in the order of the quantities.

    Raises:
      PipelineStop: A quantity has no current result; the type is ``SILENT``, so the tick goes on and the rule keeps its previous result.
      LookupError: A quantity is not an input of this rule."""
    values = [self._read_input(quantity) for quantity in quantities]
    missing = [quantity for quantity, value in zip(quantities, values, strict=True) if value is None]
    if missing:
      raise PipelineStop(f"no current result of {', '.join(missing)}", StopType.SILENT)
    return [value for value in values if value is not None]

  def _read_all_inputs(self) -> list[dict[str, Any]]:
    """Return the latest results of all inputs that are present and not too old."""
    return [value for name in self.config.input if (value := self._read_input(name)) is not None]

  def _store_result(self, value: dict[str, Any]) -> None:
    """Store the result of this tick, and show it in the ``data`` of the tick's run state.

    Args:
      value: The result; a plain dict whose shape the producer documents."""
    self._store.put(self.config.provides, value, self._tick, self._at, self._ttl)
    self._pipeline.data[self.config.provides] = value
