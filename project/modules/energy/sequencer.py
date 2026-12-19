"""Sequencer: build the rules from the settings and run them in phases on every base tick."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import inspect
import logging
from collections.abc import Mapping, Sequence

# OWN MODULES
from core import AppContext

from .config import Config
from .model import EnergyModel
from .rule import Rule
from .store import ResultStore


# =============================================================================
# RULE SPECIFICATION CLASS
# =============================================================================
class Sequencer:
  """Run calculators, then arbitrators, then actors on every tick.

  Attributes:
    failures: Number of failed runs per rule name."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, rules: Sequence[Rule], logger: logging.Logger) -> None:
    """Create the sequencer; ``rules`` are in running order."""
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

    Raises:
      ValueError: Lists every rule that could not be built."""
    store = ResultStore()
    problems: list[str] = []
    rules: list[Rule] = []
    for spec in config.rules:
      rule_class = registry[spec.role][spec.use]
      try:
        rules.append(rule_class(ctx, spec, model, store, config.tick_seconds))
      except ValueError as error:
        problems.append(str(error))
    problems.extend(cls._commanding_problems(config, registry))
    if problems:
      raise ValueError("Invalid energy rules: " + "; ".join(problems))
    return cls(rules, logger)

  def event_rules(self) -> dict[str, list[Rule]]:
    """Return the rules that listen to each named event."""
    events: dict[str, list[Rule]] = {}
    for rule in self.rules:
      if rule.event is not None:
        events.setdefault(rule.event, []).append(rule)
    return events

  async def run(self, tick: int, at: float) -> None:
    """Run one tick: every tick-driven rule whose ``n_ticks`` divides the counter, in running order.

    A failing rule is logged and counted; the tick goes on and the rule keeps its previous result."""
    for rule in self.rules:
      every = rule.spec.n_ticks
      if every is None or tick % every:
        continue
      rule.begin(tick, at)
      try:
        outcome = rule.on_tick({"tick": tick, "at": at})
        if inspect.isawaitable(outcome):
          await outcome
      except Exception:
        self.failures[rule.name] = self.failures.get(rule.name, 0) + 1
        self.logger.exception("%s failed in tick %d", rule.name, tick)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Private methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @staticmethod
  def _commanding_problems(config: Config, registry: Mapping[str, Mapping[str, type[Rule]]]) -> list[str]:
    """Return the commanding actors that do not read only the last arbitrator, so no command bypasses the safeguard."""
    arbitrators = {spec.provides for spec in config.section("arbitrators")}
    read_by_arbitrators = {item for spec in config.section("arbitrators") for item in spec.input}
    problems: list[str] = []
    for spec in config.section("actors"):
      if not registry["actors"][spec.use].commands:
        continue
      for item in spec.input:
        if item not in arbitrators:
          problems.append(f"actors.{spec.name}.input: {item} is not an arbitrator, a commanding actor reads only the last one")
        elif item in read_by_arbitrators:
          problems.append(f"actors.{spec.name}.input: {item} is not the last arbitrator")
    return problems
