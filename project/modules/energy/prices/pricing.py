"""Pricing: the price of one kWh and the fixed cost per year, from a price document.

Public API:

  - ``version_at(versions, day)``: the version that applies on a day, None when there is none
  - ``relevant_versions(versions, day)``: the version in force on a day and every later one
  - ``price_document(attributes)``: the attributes of the price sensor when they hold a whole price document, else None
  - ``PriceSchedule(document)``: the electricity prices over time, with ``at(moment)`` for the ``Tariff`` of a moment
  - ``is_low(calendar, moment)``: True when the moment lies in a low tariff window of its weekday
  - ``electricity_import_price(version, low)``: the variable price to pay per kWh taken from the grid, in EUR
  - ``electricity_export_price(version, low)``: the price received per kWh fed into the grid, in EUR
  - ``gas_price(version)``: the variable price to pay per kWh of gas, in EUR
  - ``electricity_fixed_year(version, capacity_kw)``: the fixed cost per year of electricity, in EUR
  - ``gas_fixed_year(version)``: the fixed cost per year of gas, in EUR

Behavior:

  - The prices of a document are in euro cents per kWh, the fixed fields in EUR per year or month (see ``prices/schema.py``).
  - A contract with a day or night price (``import_day`` or ``import_night`` above 0) uses it: the night price in a low tariff window, the day price outside.
    Otherwise it uses the single price. Distribution follows the same rule.
  - The VAT is a percentage of the variable and the fixed cost together. The export price has no VAT.
  - ``one_time_discount`` is spread over the year, so it lowers the fixed cost per year.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

# OWN MODULES
from ..rule_1_calculators.current_tariff.schedule import DAY_NAMES, Tariff

# =============================================================================
# GLOBALS
# =============================================================================
CENT = 0.01
DOCUMENT_KEYS = ("electricity", "gas", "calendar", "usage")


# =============================================================================
# CLASSES
# =============================================================================
class PriceSchedule:
  """Give the electricity prices of any moment from a price document.

  It has the same ``at`` method as ``TariffSchedule``, so a rule that looks ahead can use either.

  Attributes:
    _versions: Internal. Electricity versions of the document.
    _calendar: Internal. Low tariff windows per weekday.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, document: Mapping[str, Any]) -> None:
    """Keep the parts of the document that give the electricity prices.

    Args:
      document: A price document, as returned by ``price_document``.
    """
    self._versions = document["electricity"]
    self._calendar = document["calendar"]

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def at(self, moment: datetime) -> Tariff | None:
    """Return the tariff in force at a moment.

    Args:
      moment: Local time.

    Returns:
      Tariff | None: The prices per kWh in EUR with the low flag, or None when no version applies.
    """
    version = version_at(self._versions, moment.strftime("%Y-%m-%d"))
    if version is None:
      return None
    low = is_low(self._calendar, moment)
    return Tariff("", low, electricity_import_price(version, low), electricity_export_price(version, low))


# =============================================================================
# FUNCTIONS
# =============================================================================
def price_document(attributes: Any) -> Mapping[str, Any] | None:
  """Return the attributes of the price sensor when they hold a whole price document.

  Args:
    attributes: The attributes of the price sensor, or anything else.

  Returns:
    Mapping[str, Any] | None: The attributes, or None when one of the electricity, gas, calendar or usage parts is missing.
  """
  if isinstance(attributes, dict) and all(key in attributes for key in DOCUMENT_KEYS):
    return attributes
  return None

def version_at(versions: Sequence[Mapping[str, Any]], day: str) -> Mapping[str, Any] | None:
  """Return the version that applies on a day.

  Args:
    versions: Versions of one energy type, each with a ``from`` date ``YYYY-MM-DD``.
    day: The day ``YYYY-MM-DD``.

  Returns:
    Mapping[str, Any] | None: The latest version that starts on or before the day, or None.
  """
  applying = [version for version in versions if version["from"] <= day]
  return max(applying, key=lambda version: version["from"]) if applying else None

def relevant_versions(versions: Sequence[Mapping[str, Any]], day: str) -> list[Mapping[str, Any]]:
  """Return the version in force on a day and every later one, oldest first.

  Args:
    versions: Versions of one energy type, each with a ``from`` date ``YYYY-MM-DD``.
    day: The day ``YYYY-MM-DD``.

  Returns:
    list[Mapping[str, Any]]: The versions that can still apply from the day on; empty when there are none.
  """
  current = version_at(versions, day)
  coming = sorted((version for version in versions if version["from"] > day), key=lambda version: version["from"])
  return [current, *coming] if current is not None else coming

def is_low(calendar: Mapping[str, Sequence[Mapping[str, str]]], moment: datetime) -> bool:
  """Return whether the moment lies in a low tariff window of its weekday.

  Args:
    calendar: Low tariff windows per weekday name, each with a ``start`` and ``end`` ``HH:MM`` (``24:00`` allowed).
    moment: Local time to test.

  Returns:
    bool: True inside a window; an unused window (empty ``start`` and ``end``) never matches.
  """
  text = moment.strftime("%H:%M")
  return any(window["start"] != "" and window["start"] <= text < window["end"] for window in calendar.get(DAY_NAMES[moment.weekday()], ()))

def electricity_import_price(version: Mapping[str, Any], low: bool) -> float:
  """Return the variable price of one kWh taken from the grid.

  Args:
    version: The electricity version.
    low: Whether the moment is in a low tariff window.

  Returns:
    float: EUR per kWh, with VAT.
  """
  supplier, network, levies = version["supplier"], version["network"], version["levies"]
  energy = _rate(supplier, "import", low)
  distribution = _rate(network, "distribution", low)
  cents = energy + supplier["green_option"] + distribution + network["transport"] + levies["green_chp"] + levies["taxes"] + levies["energy_contribution"] + levies["federal_excise"]
  return cents * CENT * (1 + levies["vat"] / 100)

def electricity_export_price(version: Mapping[str, Any], low: bool) -> float:
  """Return the price received for one kWh fed into the grid.

  Args:
    version: The electricity version.
    low: Whether the moment is in a low tariff window.

  Returns:
    float: EUR per kWh, without VAT.
  """
  return _rate(version["supplier"], "export", low) * CENT

def gas_price(version: Mapping[str, Any]) -> float:
  """Return the variable price of one kWh of gas.

  Args:
    version: The gas version.

  Returns:
    float: EUR per kWh, with VAT.
  """
  supplier, network, levies = version["supplier"], version["network"], version["levies"]
  cents = supplier["energy"] + network["transport"] + network["distribution"] + levies["taxes"] + levies["energy_contribution"] + levies["federal_excise"]
  return cents * CENT * (1 + levies["vat"] / 100)

def electricity_fixed_year(version: Mapping[str, Any], capacity_kw: float) -> float:
  """Return the fixed cost per year of electricity.

  Args:
    version: The electricity version.
    capacity_kw: The minimum billed capacity in kW.

  Returns:
    float: EUR per year, with VAT and never below 0.
  """
  supplier, network, levies = version["supplier"], version["network"], version["levies"]
  year = (
    supplier["fixed_fee_year"] + network["meter_reading_year"] + network["capacity_tariff_year"] * capacity_kw
    + levies["energy_fund_month"] * 12 - supplier["one_time_discount"]
  )
  return max(0.0, year) * (1 + levies["vat"] / 100)

def gas_fixed_year(version: Mapping[str, Any]) -> float:
  """Return the fixed cost per year of gas.

  Args:
    version: The gas version.

  Returns:
    float: EUR per year, with VAT and never below 0.
  """
  supplier, network, levies = version["supplier"], version["network"], version["levies"]
  year = supplier["fixed_fee_year"] + network["distribution_year"] + network["meter_rental_year"] - supplier["one_time_discount"]
  return max(0.0, year) * (1 + levies["vat"] / 100)

def _rate(section: Mapping[str, Any], name: str, low: bool) -> float:
  """Return a price in cents per kWh: the day or night one for a two-rate contract, else the single one."""
  day, night = section[f"{name}_day"], section[f"{name}_night"]
  if day > 0 or night > 0:
    return float(night if low else day)
  return float(section[f"{name}_single"])
