"""Rule: base class of every rule: calculators, arbitrators and actors.

Public API:

  - ``Rule``: the base class:

    - ``name``: the instance name of the rule
    - ``execute(tick, at, state)``: run the rule for one tick: note the tick and the run state, reset the stop state, then call ``_run``, awaiting it when it is a coroutine
    - ``on_event(data)``: handle the named event (see ``event``) or the new value of the state tag (see ``entity``) the rule listens to; a rule that sets one overrides this

Behavior:

  - A rule is a step: ``_run(self, state)``, sync or async, called through ``execute``, with ``ctx`` and ``logger`` as in ``App``.
  - It reads the latest results of its named inputs,
    writes its own result (also visible in ``state.data[quantity]``), and knows no other rule.
  - A phase rule must be quick and never wait on slow I/O.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import inspect
import logging
from collections.abc import Iterable
from typing import Any, ClassVar

# OWN MODULES
from core import AppContext
from core.utils import is_number
from modules.steps.steps_base import PipelineState, PipelineStop, StopType

from .model.config import RuleConfig
from .model.model import EnergyModel
from .result_store import ResultStore


# =============================================================================
# RULE BASE CLASS
# =============================================================================
class Rule:
  """Base class of a rule.

  Attributes:
    _SETTINGS: Setting keys the rule accepts; the base class rejects any other key.
    _DEFAULT_AGE_PERIODS: Number of producer periods before a result is stale.
    commands: True for an actor that commands a device; such an actor may read only the last arbitrator.
    event: Name of an event on the event bus that the rule listens to, None for none. The controller calls ``on_event`` with its payload.
        entity: State tag (for example ``mem.x``) that the rule subscribes to, None for none. The controller calls ``on_event`` with the new value.
    ctx: Context of the controller app (app state, event bus, project store).
    config: The configuration of this rule (role, name, inputs, ``provides``, schedule).
    name: Instance name of the rule (read-only property).
    _tick: For subclasses. Counter of the tick being run.
    _at: For subclasses. Timestamp of that tick.
    _settings: For subclasses. The settings of the rule, without the ones the base class handles.
    _model: For subclasses. The shared topology model.
    _logger: For subclasses. Logger of the controller app (read-only property).
    _store: Internal. The shared result store, used by ``_store_result`` and ``_read_input``.
    _max_age: Internal. Own limit in ticks for the age of an input result (setting ``max_age_ticks``), None for the default.
    _ttl: Internal. Age in ticks after which a result of this rule counts as missing.
    _pipeline: Internal. The run state of the tick, whose ``data`` mirrors the results put so far.

  Helpers for subclasses: ``_store_result``, ``_read_input``, ``_read_all_inputs``, ``_read_inputs_or_stop``, ``_required_name`` and ``_resolve_names``.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _SETTINGS: ClassVar[frozenset[str]] = frozenset()
  INPUT_ROLES: ClassVar[frozenset[str]] = frozenset({"measurements", "previous", "limit", "peak", "surplus", "guard", "plan", "profile", "forecast", "tariff"})
  ENTITY_ROLES: ClassVar[frozenset[str]] = frozenset({"mode", "policy"})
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
      ValueError: a setting is unknown or invalid.
    """
    settings = dict(config.settings)
    max_age = settings.pop("max_age_ticks", None)
    unknown = sorted(str(key) for key in settings if key not in self._SETTINGS)
    if unknown:
      raise ValueError(f"{config.role}.{config.name}.settings: unknown keys {', '.join(unknown)}")
    if max_age is not None and not is_number(max_age, integer=True, minimum=1):
      raise ValueError(f"{config.role}.{config.name}.settings.max_age_ticks: must be a whole number of at least 1")
    self.ctx, self.config, self._model, self._store = ctx, config, model, store
    self._settings = settings
    self._max_age = max_age
    period = config.n_ticks if config.n_ticks is not None else max(1, round((config.n_seconds or tick_seconds) / tick_seconds))
    self._ttl = period * self._DEFAULT_AGE_PERIODS
    self._tick = 0
    self._at = 0.0
    self._pipeline = PipelineState({}, trigger=config.name)
    self.event: str | None = None
    self.entity: str | None = None
    store.add_reporter(config.provides, self.snapshot)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @property
  def name(self) -> str:
    """Return the instance name of the rule.

    Returns:
      str: The configured instance name.
    """
    return self.config.name

  async def execute(self, tick: int, at: float, state: PipelineState) -> None:
    """Run the rule for one tick: note the tick and the run state, reset the stop state, then call ``_run``, awaiting it when it is a coroutine.

    Args:
      tick: Counter of the tick.
      at: Timestamp of the tick.
      state: Run state of the tick, shared with the other rules.

    Raises:
      PipelineStop: The rule stopped the tick; the sequencer handles it by its stop type.
    """
    self._tick, self._at, self._pipeline = tick, at, state
    state.stop, state.message, state.trigger = StopType.OK, "", self.name
    outcome = self._run(state)
    if inspect.isawaitable(outcome):
      await outcome

  def snapshot(self, level: str = "info") -> dict[str, Any] | None:
    """Return what the rule reports to ``result_log``: its latest result as stored. A rule overrides this to report more useful or less bulky data.

    Args:
      level: ``info`` for the normal report, ``debug`` for the report with internal data.

    Returns:
      dict[str, Any] | None: The report, or None when the rule has produced no result.
    """
    result = self._store.get(self.config.provides)
    return None if result is None else result.value

  def on_event(self, data: dict[str, Any]) -> None:
    """Handle the named event (see ``event``) or the new value of the state tag (see ``entity``) the rule listens to; a rule that sets one overrides this.

    Args:
      data: Event payload, or the new value of the tag.

    Raises:
      NotImplementedError: The rule does not override this method.
    """
    raise NotImplementedError(f"{self.name} has no on_event")

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # For subclasses: hooks to override and helpers to call
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @property
  def _logger(self) -> logging.Logger:
    """Logger of the controller app."""
    return logging.getLogger(self.ctx.name) if self.ctx.logger is None else self.ctx.logger

  def _raise_failures(self, outcomes: Iterable[Any]) -> None:
    """Log every failed outcome of a ``gather(..., return_exceptions=True)`` and raise the first.

    Args:
      outcomes: Results of the gathered calls.

    Raises:
      BaseException: The first failed outcome.
    """
    failed = [outcome for outcome in outcomes if isinstance(outcome, BaseException)]
    for outcome in failed[1:]:
      self._logger.error("%s: write failed: %r", self.name, outcome)
    if failed:
      raise failed[0]

  def _run(self, state: PipelineState) -> Any:
    """Run one tick as a step. The tick is ``self._tick`` at ``self._at``; ``state.data`` holds the results of the tick so far, by quantity. A rule overrides
    this, sync or async.

    Args:
      state: Run state of the tick, shared with the other rules.

    Returns:
      Any: Nothing, or an awaitable that ``execute`` awaits.

    Raises:
      NotImplementedError: The rule does not override it.
    """
    raise NotImplementedError(f"{self.name} has no _run")

  def _required_name(self, key: str, allow_empty: bool = False) -> str:
    """Return a setting that names an input, device, entity or file. The name has no default, so a typo cannot select another one silently.

    Args:
      key: Setting key.
      allow_empty: An empty text is a valid value; it switches the feature off.

    Returns:
      str: The configured name.

    Raises:
      ValueError: The setting is missing, not a text, or empty while ``allow_empty`` is False.
    """
    value = self._settings.get(key)
    if not isinstance(value, str) or not (value.strip() or allow_empty):
      raise ValueError(f"{self.config.role}.{self.name}.settings.{key}: is required, a name without a default")
    return value.strip()

  @staticmethod
  def setting_key(role: str) -> str:
    """Return the setting key of a role: an input role gets the suffix ``_input``, ``mode`` and ``policy`` get ``_entity``, any other role keeps its name.

    Args:
      role: Role of a name, for example ``limit`` or ``grid_device``.

    Returns:
      str: The setting key, for example ``limit_input``, ``mode_entity`` or ``grid_device``.
    """
    if role in Rule.INPUT_ROLES:
      return f"{role}_input"
    return f"{role}_entity" if role in Rule.ENTITY_ROLES else role

  @staticmethod
  def setting_keys(roles: Iterable[str]) -> frozenset[str]:
    """Return the setting keys of several roles, see ``setting_key``.

    Args:
      roles: Roles of names.

    Returns:
      frozenset[str]: The setting keys.
    """
    return frozenset(Rule.setting_key(role) for role in roles)

  def _resolve_names(self, roles: Iterable[str]) -> dict[str, str]:
    """Return the configured names by role. Only ``measurements`` has a default, the quantity of the snapshot.

    Args:
      roles: Roles of names that point at an input, device or entity; the setting of a role is ``setting_key(role)``.

    Returns:
      dict[str, str]: Name by role.

    Raises:
      ValueError: A role other than ``measurements`` is not configured.
    """
    return {role: str(self._settings.get(self.setting_key(role), role)) if role == "measurements" else self._required_name(self.setting_key(role)) for role in roles}

  def _read_input(self, quantity: str) -> dict[str, Any] | None:
    """Return the latest result of an input quantity, or None when it is missing or too old.

    Args:
      quantity: Name of an input quantity of this rule.

    Returns:
      The value of the result, or None.

    Raises:
      LookupError: ``quantity`` is not an input of this rule.
    """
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
      LookupError: A quantity is not an input of this rule.
    """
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
      value: The result; a plain dict whose shape the producer documents.
    """
    self._store.put(self.config.provides, value, self._tick, self._at, self._ttl)
    self._pipeline.data[self.config.provides] = value
