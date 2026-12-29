"""Example Hass: Home Assistant entity and service API example.

Exercises periodic reads, state writes, state-change logging, and service calls against Home Assistant.

Public API:

  - ``AppExampleHass``: one callback per kind of access:

    - ``on_realsensor(data)``: read and log the real sensor
    - ``on_realsensor_change(data)``: log the old and new value when the real sensor changes
    - ``on_testsensor(data)``: write a random number to the test sensor
    - ``on_testbinary(data)``: write a random ``on`` or ``off`` to the test binary sensor
    - ``on_testtext(data)``: set a random text through the ``input_text/set_value`` service
    - ``on_testnumber(data)``: set a random number through the ``input_number/set_value`` service
    - ``on_testtime(data)``: set the local time through the ``input_datetime/set_datetime`` service

Settings:

  - None: the application has no ``settings`` of its own; the entities are constants of the module.

Events:

  - ``sensor.electricity_maps_elektriciteitsnet_percentage_fossiele_brandstoffen``, read and listened to: the payload keys used are ``entity``, ``old`` and ``new``.
  - ``sensor.jl_sensor`` (with the attribute ``source``) and ``binary_sensor.jl_binary_sensor``, written.
  - ``input_text.jl_text``, ``input_number.jl_number`` and ``input_datetime.jl_time``, set through services.

Behavior:

  - The real sensor is read every 60 seconds (``TrigEvery(1, 60)``); the test entities are updated every 360 seconds with offset 2.
  - A state write runs in a worker thread so the event loop is not blocked, and the entity is logged afterwards.
  - A missing entity is logged as a warning.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import random
from typing import Any

# OWN MODULES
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

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and application settings.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(log_file="/applog/example_hass.log", log_level="INFO")

  def initialize(self) -> None:
    """Register triggers and initialize per-application state and integrations."""
    self.add_handle("realsensor", TrigEvery(1, 60), AppExampleHass.on_realsensor)
    self.add_handle("realsensor_change", TrigState(REAL_SENSOR), AppExampleHass.on_realsensor_change)
    self.add_handle("testsensor", TrigEvery(2, 360), AppExampleHass.on_testsensor)
    self.add_handle("testbinary", TrigEvery(2, 360), AppExampleHass.on_testbinary)
    self.add_handle("testtext", TrigEvery(2, 360), AppExampleHass.on_testtext)
    self.add_handle("testnumber", TrigEvery(2, 360), AppExampleHass.on_testnumber)
    self.add_handle("testtime", TrigEvery(2, 360), AppExampleHass.on_testtime)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def on_realsensor(self, _: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Read and log the real sensor on its periodic timer.

    Args:
      _ (dict[str, Any]): Timer payload, unused by this callback.
    """
    self._log_state(REAL_SENSOR)

  def on_realsensor_change(self, data: dict[str, Any]) -> None:
    """Log old and new values when the real sensor changes.

    Args:
      data (dict[str, Any]): Payload containing the changed entity and old and new values.
    """
    self.logger.info("HASS entity changed; entity_id=%s old=%s new=%s", data.get("entity"), data.get("old"), data.get("new"))

  async def on_testsensor(self, _: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Publish a random numeric value to the test sensor.

    Args:
      _ (dict[str, Any]): Timer payload, unused by this callback.
    """
    await self._set_state(TEST_SENSOR, str(round(random.random() * 100, 2)), {"source": "example_hass"})

  async def on_testbinary(self, _: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Publish a random on/off value to the test binary sensor.

    Args:
      _ (dict[str, Any]): Timer payload, unused by this callback.
    """
    await self._set_state(TEST_BINARY_SENSOR, random.choice(["on", "off"]))

  async def on_testtext(self, _: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Set a random text value through the input-text service.

    Args:
      _ (dict[str, Any]): Timer payload, unused by this callback.
    """
    await self._call_service("input_text/set_value", entity_id=TEST_TEXT, value=f"py-{random.randint(1000, 9999)}")

  async def on_testnumber(self, _: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Set a random numeric value through the input-number service.

    Args:
      _ (dict[str, Any]): Timer payload, unused by this callback.
    """
    await self._call_service("input_number/set_value", entity_id=TEST_NUMBER, value=round(random.random() * 100, 1))

  async def on_testtime(self, _: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Set the current local time through the input-datetime service.

    Args:
      _ (dict[str, Any]): Timer payload, unused by this callback.
    """
    await self._call_service("input_datetime/set_datetime", entity_id=TEST_TIME, datetime=self.ctx.store.local_time.now().strftime("%Y-%m-%d %H:%M:%S"))

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _log_state(self, entity_id: str) -> None:
    """Read and log one Home Assistant entity.

    Args:
      entity_id (str): Entity identifier to read.
    """
    state = self._read_state(entity_id)
    if state is not None:
      self.logger.info("HASS entity state; entity_id=%s state=%s attributes=%s", entity_id, state.get("state"), state.get("attributes"))

  def _read_state(self, entity_id: str) -> dict[str, Any] | None:
    """Read one Home Assistant entity state.

    Args:
      entity_id (str): Entity identifier to read.

    Returns:
      dict[str, Any] | None: State mapping, or None when not found.
    """
    state = self.entities.get_state(entity_id)
    if state is None:
      self.logger.warning("HASS entity not found; entity_id=%s", entity_id)
    return state

  async def _set_state(self, entity_id: str, value: Any, attrs: dict[str, Any] | None = None) -> None:
    """Write an entity state without blocking the event loop, then log it.

    Args:
      entity_id (str): Entity identifier to update.
      value (Any): New state value.
      attrs (dict[str, Any] | None): Optional attributes to write.
    """
    await asyncio.to_thread(self.entities.set_state, entity_id, value, attributes=attrs)
    self._log_state(entity_id)

  async def _call_service(self, service: str, **data: Any) -> None:
    """Call a Home Assistant service and log its target entity.

    Args:
      service (str): Service name to call.
      **data (Any): Service fields, including ``entity_id``.
    """
    await self.hass.call_service(service, **data)
    self._log_state(str(data["entity_id"]))
