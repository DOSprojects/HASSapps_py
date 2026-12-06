"""Trigger and Home Assistant integration example.

Demonstrates event, state, timer, and delayed callbacks against a Home Assistant client.
"""

from typing import Any

# =============================================================================
# IMPORTS
# =============================================================================
from core import App, AppConfig, TrigAfter, TrigEvent, TrigEvery, TrigState

# =============================================================================
# GLOBALS
# =============================================================================
SENSOR_ID = "sensor.athome_circuit_0_current_flow_temperature"


# =============================================================================
# APP CLASS
# =============================================================================
class AppExample1(App):
  """Demonstrate named events, state changes, repeating timers, and delayed callbacks."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and application settings.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(log_file="/applog/example1.log", log_level="INFO")

  def initialize(self) -> None:
    """Register triggers and initialize per-application state and integrations."""
    self.add_handle("ping", TrigEvent("ping"), AppExample1.on_ping)
    self.add_handle("temp", TrigState("sensor.temp"), AppExample1.on_temp)
    self.add_handle("tick", TrigEvery(1, 30), AppExample1.on_tick)
    self.add_handle("once", TrigAfter(5), AppExample1.on_once)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def on_ping(self, data: dict[str, Any]) -> None:
    """Log the payload delivered by the named ``ping`` event.

    Args:
      data (dict[str, Any]): Event payload to log.
    """
    self.logger.info("ping %s", data)

  def on_temp(self, data: dict[str, Any]) -> None:
    """Log old and new values when the ``sensor.temp`` state trigger fires.

    Args:
      data (dict[str, Any]): State-change payload containing ``old`` and ``new``.
    """
    self.logger.info("temp %s %s", data.get("old"), data.get("new"))

  def on_tick(self, _: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Log each firing of the repeating tick timer.

    Args:
      _ (dict[str, Any]): Timer payload, unused by this callback.
    """
    self.logger.info("tick")

  def on_once(self, _: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Read and log the configured sensor when the one-shot delayed trigger fires.

    Args:
      _ (dict[str, Any]): Delayed-trigger payload, unused by this callback.
    """
    hass = self.ctx.state.get("hass")
    if hass is None:
      self.logger.warning("Home Assistant client not configured")
      return
    sensor = hass.get_state(SENSOR_ID)
    if sensor is None:
      self.logger.warning("sensor not found; entity_id=%s", SENSOR_ID)
      return
    self.logger.info(
      "sensor state; entity_id=%s state=%s attributes=%s",
      SENSOR_ID,
      sensor.get("state"),
      sensor.get("attributes"),
    )
