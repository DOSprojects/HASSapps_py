"""Home Assistant entity and service API example.

Exercises periodic reads, state writes, state-change logging, and service calls against Home Assistant.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import asyncio
import random
from datetime import datetime
from typing import Any

from core import App, AppConfig, TrigEvery, TrigState

# =============================================================================
# GLOBALS
# =============================================================================
REAL_SENSOR = "sensor.electricity_maps_elektriciteitsnet_percentage_fossiele_brandstoffen"
TEST_SENSOR = "sensor.jl_sensor"
TEST_BINARY_SENSOR = "binary_sensor.jl_binary_sensor"
TEST_TEXT = "input_text.jl_text"
TEST_NUMBER = "input_number.jl_number"
TEST_TIME = "input_datetime.jl_time"


# =============================================================================
# APP CLASS
# =============================================================================
class AppExampleHass(App):
  """Exercise Home Assistant state reads, writes, and service calls."""

  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and application settings.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(log_file="/applog/example_hass.log", log_level="INFO")

  def initialize(self) -> None:
    """Register triggers and initialize per-application state and integrations."""
    self.add_handle("realsensor", TrigEvery(1, 60), on_realsensor)
    self.add_handle("realsensor_change", TrigState(REAL_SENSOR), on_realsensor_change)
    self.add_handle("testsensor", TrigEvery(2, 360), on_testsensor)
    self.add_handle("testbinary", TrigEvery(2, 360), on_testbinary)
    self.add_handle("testtext", TrigEvery(2, 360), on_testtext)
    self.add_handle("testnumber", TrigEvery(2, 360), on_testnumber)
    self.add_handle("testtime", TrigEvery(2, 360), on_testtime)


# =============================================================================
# CALLBACKS
# =============================================================================
def on_realsensor(app: AppExampleHass, _: dict[str, Any]) -> None:
  """Read and log the real sensor on its periodic timer.

  Args:
    app (AppExampleHass): Application receiving the timer callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  _log_state(app, REAL_SENSOR)


def on_realsensor_change(app: AppExampleHass, data: dict[str, Any]) -> None:
  """Log old and new values when the real sensor changes.

  Args:
    app (AppExampleHass): Application receiving the state-change callback.
    data (dict[str, Any]): Payload containing the changed entity and old and new values.
  """
  app.logger.info("HASS entity changed; entity_id=%s old=%s new=%s", data.get("entity"), data.get("old"), data.get("new"))


async def on_testsensor(app: AppExampleHass, _: dict[str, Any]) -> None:
  """Publish a random numeric value to the test sensor.

  Args:
    app (AppExampleHass): Application receiving the timer callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  await _set_state(app, TEST_SENSOR, str(round(random.random() * 100, 2)), {"source": "example_hass"})


async def on_testbinary(app: AppExampleHass, _: dict[str, Any]) -> None:
  """Publish a random on/off value to the test binary sensor.

  Args:
    app (AppExampleHass): Application receiving the timer callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  await _set_state(app, TEST_BINARY_SENSOR, random.choice(["on", "off"]))


async def on_testtext(app: AppExampleHass, _: dict[str, Any]) -> None:
  """Set a random text value through the input-text service.

  Args:
    app (AppExampleHass): Application receiving the timer callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  await _call_service(app, "input_text/set_value", entity_id=TEST_TEXT, value=f"py-{random.randint(1000, 9999)}")


async def on_testnumber(app: AppExampleHass, _: dict[str, Any]) -> None:
  """Set a random numeric value through the input-number service.

  Args:
    app (AppExampleHass): Application receiving the timer callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  await _call_service(app, "input_number/set_value", entity_id=TEST_NUMBER, value=round(random.random() * 100, 1))


async def on_testtime(app: AppExampleHass, _: dict[str, Any]) -> None:
  """Set the current local time through the input-datetime service.

  Args:
    app (AppExampleHass): Application receiving the timer callback.
    data (dict[str, Any]): Timer payload, unused by this callback.
  """
  await _call_service(app, "input_datetime/set_datetime", entity_id=TEST_TIME, datetime=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))


# =============================================================================
# HELPERS
# =============================================================================
def _log_state(app: AppExampleHass, entity_id: str) -> None:
  """Read and log one Home Assistant entity.

  Args:
    app (AppExampleHass): Application whose client is used.
    entity_id (str): Entity identifier to read.
  """
  state = _read_state(app, entity_id)
  if state is not None:
    app.logger.info("HASS entity state; entity_id=%s state=%s attributes=%s", entity_id, state.get("state"), state.get("attributes"))


def _read_state(app: AppExampleHass, entity_id: str) -> dict[str, Any] | None:
  """Read one Home Assistant entity state.

  Args:
    app (AppExampleHass): Application whose client is used.
    entity_id (str): Entity identifier to read.

  Returns:
    dict[str, Any] | None: State mapping, or None when not found.
  """
  state = _hass(app).get_state(entity_id)
  if state is None:
    app.logger.warning("HASS entity not found; entity_id=%s", entity_id)
  return state


async def _set_state(app: AppExampleHass, entity_id: str, value: Any, attrs: dict[str, Any] | None = None) -> None:
  """Write an entity state without blocking the event loop, then log it.

  Args:
    app (AppExampleHass): Application whose client is used.
    entity_id (str): Entity identifier to update.
    value (Any): New state value.
    attrs (dict[str, Any] | None): Optional attributes to write.
  """
  await asyncio.to_thread(_hass(app).set_state, entity_id, value, attributes=attrs)
  _log_state(app, entity_id)


async def _call_service(app: AppExampleHass, service: str, **data: Any) -> None:
  """Call a Home Assistant service and log its target entity.

  Args:
    app (AppExampleHass): Application whose client is used.
    service (str): Service name to call.
    **data (Any): Service fields, including ``entity_id``.
  """
  await _hass(app).call_service(service, **data)
  _log_state(app, str(data["entity_id"]))


def _hass(app: AppExampleHass) -> Any:
  """Return the configured Home Assistant client.

  Args:
  app (App): Application whose state contains the client.

  Returns:
  Any: Configured Home Assistant client.

  Raises:
  RuntimeError: If Home Assistant is not configured.
  """
  hass = app.ctx.state.get("hass")
  if hass is None:
    raise RuntimeError("Home Assistant integration is not configured")
  return hass
