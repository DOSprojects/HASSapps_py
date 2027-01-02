"""Calculator ``read_prices``: the prices in force, read from the price sensor of the ``energy_prices`` app.

It provides the quantity ``prices``. The rules that need a price read this result and never the sensor.

Public API:

  - ``ReadPrices``: the ``Rule`` that reads the prices. Its result is:

    ::

      {
        "electricity": [version, ...],
        "gas": [version, ...],
        "calendar": {weekday: [window, ...]},
        "usage": {"capacity_kw": ..., "gas_kwh_per_m3": ...},
      }

    - ``electricity``, ``gas``: the version in force today, then the versions that start later, oldest first.
      Older versions are left out, so a rule that looks ahead still finds the version of a later day.
    - ``calendar``: the low tariff windows per weekday.
    - ``usage``: the capacity and the gas conversion of the price document.
    - There is no result while the sensor has no complete price document or no electricity version applies today;
      a rule that reads the result then treats the prices as unknown.

Settings:

  - ``prices_entity``: the price sensor (required).

Behavior:

  - It has no inputs.
  - The result is built again only when the sensor changes or the day changes.
    Every other tick it stores the same result again, so it stays current.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any, ClassVar

# OWN MODULES
from core import AppContext
from core.entities import Entities

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...prices.pricing import price_document, relevant_versions
from ...result_store import ResultStore
from ...rule import PipelineState, Rule


# =============================================================================
# READ PRICES CALCULATOR CLASS
# =============================================================================
class ReadPrices(Rule):
  """Read the price sensor and keep the prices that are in force.

  Attributes:
    _SETTINGS: ClassVar. Supported setting names.
    _entity: Internal. The price sensor.
    _key: Internal. Day and update time of the sensor that the stored result was built from.
    _prices: Internal. The stored result, None when there is none.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"prices_entity"})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule and validate its setting.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: ``prices_entity`` is not a non-empty text.
    """
    super().__init__(config, tick_seconds, model, ctx, store)
    self._entity = self._required_name("prices_entity")
    self._key: tuple[str, Any] | None = None
    self._prices: dict[str, Any] | None = None

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Execution of the rule
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _run(self, state: PipelineState) -> None:
    """Store the prices in force, built again when the sensor or the day changed.

    Args:
      state: Run state of the current pipeline tick.
    """
    record = Entities(self.ctx.state).get_state(self._entity)
    day = self.ctx.store.local_time.timestamp_to_datetime(self._at).strftime("%Y-%m-%d")
    updated = record.get("last_updated") if record else None
    if updated is None or self._key != (day, updated):
      self._prices = None
      document = price_document(record.get("attributes") if record else None)
      if document is not None:
        electricity = relevant_versions(document["electricity"], day)
        gas = relevant_versions(document["gas"], day)  # optional: an empty list is fine, only ``bill`` uses gas
        # Electricity needs a version in force today; otherwise there are no prices.
        if electricity and electricity[0]["from"] <= day:
          self._prices = {
            "electricity": electricity,
            "gas": gas,
            "calendar": document["calendar"],
            "usage": document["usage"],
          }
      self._key = (day, updated)
    if self._prices is not None:
      self._store_result(self._prices)
