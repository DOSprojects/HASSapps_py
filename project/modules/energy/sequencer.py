"""Sequencer: build the rules from the settings and run them in phases on every base tick.

Public API:

  - ``Sequencer``:

    - ``build(config, registry, ctx, model, logger)``: build every enabled rule of the settings
    - ``event_rules()``: the rules that listen to each named event; used to register event callbacks in the controller app during initialization
    - ``state_rules()``: the rules that subscribe to each state tag, for the state handles of the controller app
    - ``run(tick, at)``: run one tick: every tick-driven rule whose ``n_ticks`` divides the counter, in running order
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence

# OWN MODULES
from core import AppContext
from modules.steps.steps_base import PipelineState, PipelineStop, StopType

from .model.config import Config
from .model.model import EnergyModel
from .result_store import ResultStore
from .rule import Rule


# =============================================================================
# SEQUENCER CLASS
# =============================================================================
class Sequencer:
  """Run calculators, then arbitrators, then actors on every tick.

  Attributes:
    rules: The enabled rules in running order.
    logger: Logger of the controller app.
    failures: Number of failed runs per rule name.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, rules: Sequence[Rule], logger: logging.Logger) -> None:
    """Create the sequencer.

    Args:
      rules: The rules in running order.
      logger: Logger of the controller app.
    """
    self.rules = tuple(rules)
    self.logger = logger
    self.failures: dict[str, int] = {}

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @classmethod
  def build(cls, config: Config, registry: Mapping[str, Mapping[str, type[Rule]]], ctx: AppContext, model: EnergyModel, logger: logging.Logger) -> Sequencer:
    """Build every enabled rule of the settings.

    Args:
      config: Validated settings.
      registry: Rule classes per section and name.
      ctx: Context of the controller app.
      model: The shared topology model.
      logger: Logger of the controller app.

    Returns:
      The sequencer with all rules built.

    Raises:
      ValueError: Lists every rule that could not be built.
    """
    ctx.state["results"] = ResultStore()
    problems: list[str] = []
    rules: list[Rule] = []
    for rule_config in config.rules:
      rule_class = registry[rule_config.role][rule_config.rule]
      try:
        rules.append(rule_class(rule_config, config.tick_seconds, model, ctx, ctx.state["results"]))
      except ValueError as error:
        problems.append(str(error))
    if problems:
      raise ValueError("Invalid energy rules: " + "; ".join(problems))
    return cls(rules, logger)

  def event_rules(self) -> dict[str, list[Rule]]:
    """Return the rules that listen to each named event. This is used to register event callbacks in the controller app during initialization.

    Returns:
      The rules per event name, in running order.
    """
    events: dict[str, list[Rule]] = {}
    for rule in self.rules:
      if rule.event is not None:
        events.setdefault(rule.event, []).append(rule)
    return events

  def state_rules(self) -> dict[str, list[Rule]]:
    """Return the rules that subscribe to each state tag, for the state handles of the controller app.

    Returns:
      The rules per tag, in running order.
    """
    tags: dict[str, list[Rule]] = {}
    for rule in self.rules:
      if rule.entity is not None:
        tags.setdefault(rule.entity, []).append(rule)
    return tags

  async def run(self, tick: int, at: float) -> None:
    """Run one tick: every tick-driven rule whose ``n_ticks`` divides the counter, in running order.

    A failing rule is logged and counted; the tick goes on and the rule keeps its previous result. One ``PipelineState`` serves the whole tick: every rule is
    called with it as a step, and its ``data`` collects the results by quantity. A rule that raises ``PipelineStop`` is handled by its stop type.

    Args:
      tick: Counter of the tick.
      at: Timestamp of the tick.
    """
    state = PipelineState({}, logger=self.logger, context=self.rules[0].ctx.state if self.rules else {})
    for rule in self.rules:
      every = rule.config.n_ticks
      if every is None or tick % every:
        continue
      try:
        await rule.execute(tick, at, state)
      except PipelineStop as stop:
        if stop.stop_type == StopType.ERROR:
          self.failures[rule.name] = self.failures.get(rule.name, 0) + 1
          self.logger.error("%s stopped in tick %d: %s", rule.name, tick, stop.message)
        elif stop.stop_type == StopType.SOFT:
          self.logger.info("%s stopped in tick %d: %s", rule.name, tick, stop.message)
        elif stop.stop_type == StopType.SILENT:
          self.logger.debug("%s stopped in tick %d: %s", rule.name, tick, stop.message)
      except Exception:
        self.failures[rule.name] = self.failures.get(rule.name, 0) + 1
        self.logger.exception("%s failed in tick %d", rule.name, tick)
