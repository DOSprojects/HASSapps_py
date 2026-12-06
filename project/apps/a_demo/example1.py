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

  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and application settings.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(log_file="/applog/example1.log", log_level="INFO")

  def initialize(self) -> None:
    """Register triggers and initialize per-application state and integrations."""
    self.add_handle("ping", TrigEvent("ping"), on_ping)
    self.add_handle("temp", TrigState("sensor.temp"), on_temp)
    self.add_handle("tick", TrigEvery(1, 30), on_tick)
    self.add_handle("once", TrigAfter(5), on_once)


# =============================================================================
# CALLBACKS
# =============================================================================
def on_ping(app: AppExample1, data: dict[str, Any]) -> None:
  """Log the payload delivered by the named ``ping`` event.

  Args:
    app (AppExample1): Application receiving the event callback.
    data (dict[str, Any]): Event payload to log.
  """
  app.logger.info("ping %s", data)


def on_temp(app: AppExample1, data: dict[str, Any]) -> None:
  """Log old and new values when the ``sensor.temp`` state trigger fires.

  Args:
    app (AppExample1): Application receiving the state-change callback.
    data (dict[str, Any]): State-change payload containing ``old`` and ``new``.
  """
  app.logger.info("temp %s %s", data.get("old"), data.get("new"))


def on_tick(app: AppExample1, data: dict[str, Any]) -> None:
  """Log each firing of the repeating tick timer.

  Args:
    app (AppExample1): Application receiving the timer callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  app.logger.info("tick")


def on_once(app: AppExample1, data: dict[str, Any]) -> None:
  """Read and log the configured sensor when the one-shot delayed trigger fires.

  Args:
    app (AppExample1): Application receiving the delayed callback.
    data (dict[str, Any]): Delayed-trigger payload, unused by this callback.
  """
  hass = app.ctx.state.get("hass")
  if hass is None:
    app.logger.warning("Home Assistant client not configured")
    return
  sensor = hass.get_state(SENSOR_ID)
  if sensor is None:
    app.logger.warning("sensor not found; entity_id=%s", SENSOR_ID)
    return
  app.logger.info(
    "sensor state; entity_id=%s state=%s attributes=%s",
    SENSOR_ID,
    sensor.get("state"),
    sensor.get("attributes"),
  )
