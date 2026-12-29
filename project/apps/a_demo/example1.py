"""Example 1: trigger and Home Assistant integration example.

Demonstrates event, state, timer, and delayed callbacks against a Home Assistant client.

Public API:

  - ``AppExample1``: registers four triggers and logs what they deliver:

    - ``on_ping(data)``: log the payload of the ``ping`` event
    - ``on_temp(data)``: log the old and new value of ``sensor.temp``
    - ``on_tick(data)``: log each firing of the repeating timer
    - ``on_once(data)``: read and log ``sensor.athome_circuit_0_current_flow_temperature``

Settings:

  - None: the application has no ``settings`` of its own; the sensor to read is the constant ``SENSOR_ID``.

Events:

  - ``ping``, listened to: the payload is logged as it is.
  - ``sensor.temp``, listened to: the payload keys used are ``old`` and ``new``.

Behavior:

  - The repeating timer is ``TrigEvery(1, 30)`` and the one-shot delayed trigger is ``TrigAfter(5)``.
  - ``on_once`` logs a warning, and stops, when no Home Assistant client is configured or the sensor is unknown.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any

# OWN MODULES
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
    try:
      sensor = self.entities.get_state(SENSOR_ID)
    except RuntimeError:
      self.logger.warning("Home Assistant client not configured")
      return
    if sensor is None:
      self.logger.warning("sensor not found; entity_id=%s", SENSOR_ID)
      return
    self.logger.info(
      "sensor state; entity_id=%s state=%s attributes=%s",
      SENSOR_ID,
      sensor.get("state"),
      sensor.get("attributes"),
    )
