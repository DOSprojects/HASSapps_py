"""Example 2: Home Assistant simulation example.

Drives a simulated sensor and publishes state and ping events.

Public API:

  - ``AppExample2``: owns a ``LibHassSim`` with ``sensor.temp``:

    - ``on_sensor(data)``: randomize the simulated temperature and fire a ``ping`` event

Settings:

  - None: the application has no ``settings`` of its own.

Events:

  - ``state_changed``, fired on every change of the simulation: the payload keys are ``entity``, ``old``, ``new`` and ``attrs``.
  - ``ping``, fired by every timer run: the payload key is ``state``, the state of ``sensor.temp``.

Behavior:

  - The timer is ``TrigEvery(3, 3)``.
  - The simulation is kept in ``ctx.state["hass"]``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

# OWN MODULES
from core import App, AppConfig, TrigEvery
from integrations.hass_sim import LibHassSim


# =============================================================================
# GLOBALS
# =============================================================================
# =============================================================================
# APP CLASS
# =============================================================================
class AppExample2(App):
  """Drive a simulated sensor and publish state and ping events."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and application settings.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(log_file="/applog/example2.log", log_level="INFO")

  def initialize(self) -> None:
    """Register triggers and initialize per-application state and integrations."""
    self.ctx.state["hass"] = LibHassSim(
      {"sensor.temp": "sensor"},
      on_change=lambda entity, old, new, attrs: self.ctx.fire_event(
        "state_changed",
        {"entity": entity, "old": old, "new": new, "attrs": attrs},
      ),
    )
    self.add_handle("sensor", TrigEvery(3, 3), AppExample2.on_sensor)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def on_sensor(self, _: dict[str, object]) -> None:  # pylint: disable=unused-argument
    """Randomize the simulated temperature and publish a ``ping`` event.

    Args:
      _ (dict[str, object]): Timer payload, unused by this callback.
    """
    hass: LibHassSim = self.ctx.state["hass"]
    hass.randomize()
    state = hass.get_state("sensor.temp")
    self.logger.info("sensor.temp %s", state)
    self.ctx.fire_event("ping", {"state": state})
