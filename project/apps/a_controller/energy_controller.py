"""Energy controller: run the energy rules on the base tick.

Application side of the energy library (``project/modules/energy``): owns the base tick, the Home Assistant client and the logging. The rules
are configured in ``energy_controller.yaml`` next to this file; the sequencer of the library runs them in phases on every tick.

Public API:

  - ``AppEnergyController``: builds the sequencer from the settings and runs it:

    - ``on_energy_tick(data)``: run one tick of the sequencer

Settings:

  - ``settings.tick_seconds``: seconds between two ticks (default 5).
  - ``topology``, ``entities``, ``calculators``, ``arbitrators``, ``actors``: the sections of the rules, empty by default and set in ``energy_controller.yaml``.

Events:

  - Listens to ``TrigEvery`` every ``tick_seconds`` seconds: the base tick.
  - Listens to every event that a rule subscribes to and hands the payload to that rule.
  - Listens to every state tag that a rule subscribes to and hands the new value (``data["new"]``) to that rule.

Behavior:

  - ``initialize`` parses the settings, builds the energy model and the sequencer, and validates the model; an invalid setting, topology or rule raises ``ValueError``.
  - The tick counter starts at 0 and increases on every tick; the sequencer receives it with the local time as integer timestamp.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

# OWN MODULES
from core import App, AppConfig, TrigEvent, TrigEvery, TrigState
from energy.model.config import Config
from energy.model.model import EnergyModel
from energy.registry import COMMANDING, REGISTRY
from energy.rule import Rule
from energy.sequencer import Sequencer


# =============================================================================
# APP CLASS
# =============================================================================
class AppEnergyController(App):
  """Run the energy rules on the base tick."""

  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and application settings.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(
      log_file="/applog/energy_controller.log",
      log_level="INFO",
      settings={
        "topology": {},
        "entities": {},
        "settings": {"tick_seconds": 5},  # the sections below are set in energy_controller.yaml next to this file
        "calculators": {},
        "arbitrators": {},
        "actors": {},
      },
    )

  def initialize(self) -> None:
    """Read the settings, build the rules and register the base tick.

    Raises:
      ValueError: The settings, the topology or a rule is invalid.
    """
    config = Config.parse(self.ctx.config.settings, {role: set(rules) for role, rules in REGISTRY.items()}, COMMANDING)
    model = EnergyModel(config.topology, config.settings)
    self.ctx.state["sequencer"] = Sequencer.build(config, REGISTRY, self.ctx, model, self.logger)
    model.validate()
    self.ctx.state["tick"] = 0
    # Register event callbacks for each rule that listens to an event.
    for event, rules in self.ctx.state["sequencer"].event_rules().items():
      self.add_handle(f"event_{event}", TrigEvent(event), self._event_callback(rules))
    for tag, rules in self.ctx.state["sequencer"].state_rules().items():
      self.add_handle(f"state_{tag}", TrigState(tag), self._state_callback(rules))
    # Register the base tick callback.
    self.add_handle("tick", TrigEvery(1, config.tick_seconds), AppEnergyController.on_energy_tick)

  @staticmethod
  def _event_callback(rules: list[Rule]) -> Callable[[Any, dict[str, Any]], Awaitable[None]]:
    """Return the callback that hands the payload of an event to the rules that listen to it."""

    async def callback(_: Any, data: dict[str, Any]) -> None:
      """Pass the event payload to every listening rule.

      Args:
        _: Unused.
        data: Event payload.
      """
      for rule in rules:
        rule.on_event(data)

    return callback

  @staticmethod
  def _state_callback(rules: list[Rule]) -> Callable[[Any, dict[str, Any]], Awaitable[None]]:
    """Return the callback that hands the new value of a state tag to the rules that subscribe to it."""

    async def callback(_: Any, data: dict[str, Any]) -> None:
      """Pass the new tag value to every subscribed rule.

      Args:
        _: Unused.
        data: State-change payload; its ``new`` key holds the new value.
      """
      for rule in rules:
        rule.on_event(data["new"])

    return callback

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def on_energy_tick(self, _: dict[str, Any]) -> None:
    """Run one tick of the sequencer.

    Args:
      _: Timer payload, unused.
    """
    tick: int = self.ctx.state["tick"]
    self.ctx.state["tick"] = tick + 1
    sequencer: Sequencer = self.ctx.state["sequencer"]
    await sequencer.run(tick, self.ctx.store.local_time.now_timestamp_int())
