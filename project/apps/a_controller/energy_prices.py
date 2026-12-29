"""Energy prices: keep the energy price file and make it editable from Home Assistant.

The file holds the electricity and gas contract prices per dated version, the low tariff calendar and the usage inputs.
The editor panel fires the save event, this app validates the document, writes the file and answers with a result event. The current
prices are published on ``sensor.ems_prices`` so the panel can load them without a second channel.

Public API:

  - ``AppEnergyPrices``: validates, stores and publishes the prices:

    - ``on_prices_save(data)``: validate and store the document of a save event, publish it and fire the result event
    - ``on_prices_publish(data)``: publish the stored prices, or the reason they cannot be read

Settings:

  - ``prices_file``: the price file, relative to the project root and kept inside it (default ``db_persistent/energy_prices.json``).
  - ``save_event``: the event that carries a document to save (default ``energy_prices_save``).
  - ``result_event``: the event that answers a save (default ``energy_prices_result``).
  - ``publish_interval``: seconds between two publications (default 600).
  - ``commands.prices``: the entity that holds the prices (``sensor.ems_prices``).

Events:

  - ``energy_prices_save`` (the ``save_event`` setting), listened to: the payload keys are ``electricity``, ``gas``, ``calendar``, ``usage``, optionally ``schema``, and ``request_id``.
  - ``energy_prices_result`` (the ``result_event`` setting), fired after every save: the payload keys are ``request_id``, ``ok`` and ``errors``.
  - ``plugin_started``, listened to: the prices are published again.
  - ``sensor.ems_prices``, written: the state is the number of electricity and gas versions, or ``invalid`` when the stored file is invalid.
    The attributes are ``icon``, ``schema``, ``electricity``, ``gas``, ``calendar`` and ``usage``, or ``icon`` and ``errors`` when invalid.

Behavior:

  - Home Assistant forgets states written through the REST API when it restarts, so the prices are published on every (re)connect and periodically.
  - A ``request_id`` that is not a string or longer than 64 characters is replaced by an empty string in the result.
  - A rejected document or a file that cannot be written is logged and answered with ``ok`` false and the problems in ``errors``; the file is read and written in a worker thread.
  - An empty ``prices_file`` or one that escapes the project root raises ``ValueError`` at start.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

# OWN MODULES
from core import App, AppConfig, TrigEvent, TrigEvery
from energy.prices.price_store import PriceStore
from energy.prices.schema import SCHEMA, PriceError
from modules.persist import Persist

# =============================================================================
# GLOBALS
# =============================================================================
MAX_REQUEST_ID = 64
DOCUMENT_KEYS = ("electricity", "gas", "calendar", "usage")


# =============================================================================
# APP CLASS
# =============================================================================
class AppEnergyPrices(App):
  """Validate and store the energy prices sent by the Home Assistant panel, and publish them."""

  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and application settings.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(
      log_file="/applog/energy_prices.log",
      log_level="INFO",
      commands={"prices": "sensor.ems_prices"},
      settings={
        "prices_file": "db_persistent/energy_prices.json",
        "save_event": "energy_prices_save",
        "result_event": "energy_prices_result",
        "publish_interval": 600,
      },
    )

  def initialize(self) -> None:
    """Open the price file and register the save event and the publish triggers."""
    settings = self.ctx.config.settings
    self.ctx.state["store"] = PriceStore(self._open_persist())
    self.add_handle("save", TrigEvent(settings["save_event"]), AppEnergyPrices.on_prices_save)
    # Home Assistant forgets states written through the REST API when it restarts, so publish on every (re)connect and periodically.
    self.add_handle("connected", TrigEvent("plugin_started"), AppEnergyPrices.on_prices_publish)
    self.add_handle("publish", TrigEvery(2, settings["publish_interval"]), AppEnergyPrices.on_prices_publish)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def on_prices_save(self, data: dict[str, Any]) -> None:
    """Validate and store the prices of a save event, publish them and answer with a result event.

    Args:
      data (dict[str, Any]): Event payload: ``electricity``, ``gas``, ``calendar`` and ``usage`` (and optionally ``schema``) of the price document and a ``request_id`` echoed in the result.
    """
    request_id = data.get("request_id")
    if not isinstance(request_id, str) or len(request_id) > MAX_REQUEST_ID:
      request_id = ""
    store: PriceStore = self.ctx.state["store"]
    document = {"schema": data.get("schema", SCHEMA), **{key: data.get(key) for key in DOCUMENT_KEYS}}
    try:
      stored = await asyncio.to_thread(store.save, document)
    except PriceError as error:
      self.logger.warning("Prices rejected; problems=%d first=%s", len(error.problems), error.problems[0])
      await self._answer(request_id, error.problems)
      return
    except OSError as error:
      self.logger.error("Prices not written; reason=%r", error)
      await self._answer(request_id, ["the price file could not be written"])
      return
    self.logger.info("Prices saved; electricity=%d gas=%d", len(stored["electricity"]), len(stored["gas"]))
    await self._publish(stored)
    await self._answer(request_id, [])

  async def on_prices_publish(self, _: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Publish the stored prices, or the reason they cannot be read.

    Args:
      _ (dict[str, Any]): Trigger payload, not used.
    """
    store: PriceStore = self.ctx.state["store"]
    try:
      document = await asyncio.to_thread(store.load)
    except PriceError as error:
      self.logger.error("Stored prices invalid; problems=%d first=%s", len(error.problems), error.problems[0])
      await self.entities.set_state(self.ctx.config.commands["prices"], "invalid", attributes={"icon": "mdi:cash-multiple", "errors": error.problems}, replace=True)
      return
    await self._publish(document)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _open_persist(self) -> Persist:
    """Open the price file named by the setting, kept inside the project root.

    Returns:
      Persist: The file helper.

    Raises:
      ValueError: The path is empty or escapes the project root."""
    name = self.ctx.config.settings["prices_file"]
    if not name:
      raise ValueError("prices_file must not be empty")
    root = Path(self.ctx.store.project_root).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root):
      raise ValueError(f"prices_file {name} escapes the project root")
    return Persist(path, logger=self.logger)

  async def _publish(self, document: dict[str, Any]) -> None:
    """Publish the price document on the prices sensor; the state is the number of versions."""
    attributes = {"icon": "mdi:cash-multiple", "schema": SCHEMA, **{key: document[key] for key in DOCUMENT_KEYS}}
    count = len(document["electricity"]) + len(document["gas"])
    await self.entities.set_state(self.ctx.config.commands["prices"], count, attributes=attributes, replace=True)

  async def _answer(self, request_id: str, problems: list[str]) -> None:
    """Fire the result event; ``ok`` is true when there are no problems."""
    await self.hass.fire_event(self.ctx.config.settings["result_event"], request_id=request_id, ok=not problems, errors=problems)
