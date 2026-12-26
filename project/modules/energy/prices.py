"""Prices: energy price file: the contract prices of electricity and gas as dated versions, the low tariff calendar and the usage inputs.

Public API:

  - ``Storage``: a protocol for something that keeps one JSON value, for example ``modules.persist.Persist``:

    - ``load(default=None)``: the stored value, ``default`` when there is none
    - ``save(value)``: store the value and return whether it succeeded
  - ``empty_calendar()``, ``empty_usage()``, ``empty_document()``: a calendar without any low tariff window, usage inputs of zero, a document without versions.
  - ``PriceError``: a ``ValueError``; a price document failed validation.
  - ``validate_prices(document)``: validate a price document and list every problem.
  - ``normalize_prices(document)``: the document with its versions sorted by start date; the document must be valid.
  - ``convert_schema1(document)``: convert a schema 1 document to schema 2, or return anything else unchanged (validation then reports it).
  - ``PriceStore``: reads and writes the document through any ``Storage``:

    - ``load()``: the stored document, or an empty one when nothing is stored; a schema 1 file is converted
    - ``save(document)``: validate and store a document and return the stored form

Settings:

  - The document is plain JSON::

      {"schema": 2,
       "electricity": [{"from": "2026-01-01", "supplier": {...}, "network": {...}, "levies": {...}}],
       "gas": [{"from": "2026-01-01", "supplier": {...}, "network": {...}, "levies": {...}}],
       "calendar": {"mon": [{"start": "01:00", "end": "07:00"}, {"start": "22:00", "end": "24:00"}, ...], "sat": [{"start": "", "end": ""}, ...], ...},
       "usage": {"consumption_day": 0, ..., "inverter_kva": 0}}

  - One version holds the prices that apply from its ``from`` date (``YYYY-MM-DD``, normally the first of a month).
    Electricity and gas each have their own versions.
  - ``calendar``: per weekday, four low tariff windows; a window with empty ``start`` and ``end`` is not used.
  - ``usage``: undated meter readings, injection, capacity, gas volume and inverter size.
  - The VAT is a percentage on each dated version.

Behavior:

  - A month without a version uses the latest earlier one.
  - Prices are in euro cents per kWh unless the field name says otherwise
    (``_year`` is EUR per year, ``_month`` EUR per month, ``capacity_tariff`` EUR per kW per year).
  - A window stays within one day: ``end`` is after ``start`` and may be ``24:00``.
  - Nothing is saved unless the whole document is valid; a stored schema 1 file is converted when it is read.
  - The module reads nothing from Home Assistant.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

from typing import Any, Protocol

from core.utils import is_number
from core.utils_time import is_date_text

from .calculators.tariff.schedule import DAY_NAMES


# =============================================================================
# CLASSES
# =============================================================================
class Storage(Protocol):
  """Keeps one JSON value, for example ``modules.persist.Persist``."""

  def load(self, default: Any = None) -> Any:
    """Return the stored value, ``default`` when there is none.

    Args:
      default: Value returned when nothing is stored."""
    ...

  def save(self, value: Any) -> bool:
    """Store the value and return whether it succeeded.

    Args:
      value: Value to store."""
    ...


# =============================================================================
# GLOBALS
# =============================================================================
SCHEMA = 2
MAX_VERSIONS = 600
MAX_VALUE = 1_000_000.0
SECTIONS: dict[str, dict[str, tuple[str, ...]]] = {
  "electricity": {
    "supplier": (
      "one_time_discount", "fixed_fee_year", "import_single", "import_day", "import_night", "green_option", "export_single", "export_day", "export_night"
    ),
    "network": (
      "distribution_single", "distribution_day", "distribution_night", "transport", "meter_reading_year", "capacity_tariff_year"
    ),
    "levies": ("green_chp", "taxes", "energy_contribution", "energy_fund_month", "federal_excise", "vat"),
  },
  "gas": {
    "supplier": ("one_time_discount", "fixed_fee_year", "energy"),
    "network": ("transport", "distribution", "distribution_year", "meter_rental_year"),
    "levies": ("taxes", "energy_contribution", "federal_excise", "vat"),
  },
}
USAGE_KEYS = (
  "consumption_day", "consumption_night", "injection_day", "injection_night",
  "capacity_kw", "gas_m3", "gas_kwh_per_m3", "inverter_kva",
)
# The single rate usage is the sum of day and night, and the VAT moved into the dated versions; files saved with them still load.
RETIRED_USAGE_KEYS = ("consumption_single", "injection_single", "vat")
MAX_VAT = 100.0
DEFAULT_VAT = 6
VERSION_KEYS = {"from", *SECTIONS["electricity"]}
WINDOWS = 4


# =============================================================================
# FUNCTIONS
# =============================================================================
def empty_calendar() -> dict[str, list[dict[str, str]]]:
  """Return a calendar without any low tariff window."""
  return {day: [{"start": "", "end": ""} for _ in range(WINDOWS)] for day in DAY_NAMES}

def empty_usage() -> dict[str, float]:
  """Return usage inputs of zero."""
  return dict.fromkeys(USAGE_KEYS, 0)

def empty_document() -> dict[str, Any]:
  """Return a document without versions."""
  return {"schema": SCHEMA, "electricity": [], "gas": [], "calendar": empty_calendar(), "usage": empty_usage()}

# =============================================================================
# VALIDATION
# =============================================================================
class PriceError(ValueError):
  """A price document failed validation.

  Attributes:
    problems: Every problem found, one text each."""

  def __init__(self, problems: list[str]) -> None:
    """Keep the problems and summarize the first ones in the message.

    Args:
      problems: The problems to keep."""
    super().__init__("; ".join(problems[:5]))
    self.problems = problems

def _check_time(where: str, value: Any, problems: list[str], allow_midnight: bool = False) -> bool:
  """Append a problem unless the value is a time ``HH:MM``; ``24:00`` is accepted when ``allow_midnight``. Return whether it is valid.

  Args:
    where: Path of the value used in problem messages.
    value: Time value to check.
    problems: List to which problems are appended.
    allow_midnight: Whether ``24:00`` is accepted.

  Returns:
    Whether the time is valid."""
  if allow_midnight and value == "24:00":
    return True
  parts = value.split(":") if isinstance(value, str) else []
  if len(parts) != 2 or not all(part.isdigit() and len(part) == 2 for part in parts) or int(parts[0]) > 23 or int(parts[1]) > 59:
    problems.append(f"{where}: not a time HH:MM (got {value!r})")
    return False
  return True

def _check_calendar(raw: Any, problems: list[str]) -> None:
  """Check the low tariff calendar: every weekday has ``WINDOWS`` windows, each with a ``start`` and ``end`` that are both a time or both empty.

  Args:
    raw: The unvalidated value.
    problems: List to which problems are appended."""
  if not isinstance(raw, dict):
    problems.append("calendar: must be an object")
    return
  for key in sorted(set(raw) - set(DAY_NAMES)):
    problems.append(f"calendar.{key}: unknown day")
  for day in DAY_NAMES:
    windows = raw.get(day)
    if not isinstance(windows, list) or len(windows) != WINDOWS:
      problems.append(f"calendar.{day}: must be a list of {WINDOWS} windows")
      continue
    for index, window in enumerate(windows):
      where = f"calendar.{day}[{index}]"
      if not isinstance(window, dict):
        problems.append(f"{where}: must be an object")
        continue
      for key in sorted(set(window) - {"start", "end"}):
        problems.append(f"{where}.{key}: unknown field")
      start, end = window.get("start"), window.get("end")
      if start == "" and end == "":
        continue
      if start == "" or end == "":
        problems.append(f"{where}: start and end must both be filled or both be empty")
        continue
      valid_start = _check_time(f"{where}.start", start, problems)
      valid_end = _check_time(f"{where}.end", end, problems, allow_midnight=True)
      if valid_start and valid_end and str(end) <= str(start):
        problems.append(f"{where}: end must be after start")

def _check_version(where: str, raw: Any, sections: dict[str, tuple[str, ...]], problems: list[str]) -> str | None:
  """Check one version against the sections of its kind and return its ``from`` date text, None when that is invalid.

  Args:
    where: Path of the value used in problem messages.
    raw: The unvalidated version.
    sections: Section names and their required fields for the version kind.
    problems: List to which problems are appended.

  Returns:
    The ``from`` date, or None when invalid."""
  if not isinstance(raw, dict):
    problems.append(f"{where}: must be an object")
    return None
  for key in sorted(set(raw) - VERSION_KEYS):
    problems.append(f"{where}.{key}: unknown field")
  start = raw.get("from")
  if not is_date_text(start):
    problems.append(f"{where}.from: not a date YYYY-MM-DD")
    start = None
  for section, keys in sections.items():
    values = raw.get(section)
    if not isinstance(values, dict):
      problems.append(f"{where}.{section}: must be an object")
      continue
    for key in sorted(set(values) - set(keys)):
      problems.append(f"{where}.{section}.{key}: unknown field")
    for key in keys:
      if not is_number(values.get(key), minimum=0, maximum=MAX_VALUE):
        problems.append(f"{where}.{section}.{key}: must be a number from 0 to {MAX_VALUE:g}")
      elif key == "vat" and values[key] > MAX_VAT:
        problems.append(f"{where}.{section}.vat: must be a percentage from 0 to {MAX_VAT:g}, for example 6 (= 6%)")
  return start

def _check_versions(name: str, raw: Any, problems: list[str]) -> None:
  """Check the list of dated versions of ``electricity`` or ``gas``: a list, within the limit, without a date twice.

  Args:
    name: Name of the result.
    raw: The unvalidated value.
    problems: List to which problems are appended."""
  if not isinstance(raw, list):
    problems.append(f"{name}: must be a list")
    return
  if len(raw) > MAX_VERSIONS:
    problems.append(f"{name}: at most {MAX_VERSIONS}")
    return
  seen: set[str] = set()
  for index, item in enumerate(raw):
    start = _check_version(f"{name}[{index}]", item, SECTIONS[name], problems)
    if start is None:
      continue
    if start in seen:
      problems.append(f"{name}[{index}].from: {start} occurs twice")
    seen.add(start)

def _check_usage(raw: Any, problems: list[str]) -> None:
  """Check the usage inputs: every key is a number.

  Args:
    raw: The unvalidated value.
    problems: List to which problems are appended."""
  if not isinstance(raw, dict):
    problems.append("usage: must be an object")
    return
  for key in sorted(set(raw) - set(USAGE_KEYS)):
    problems.append(f"usage.{key}: unknown field")
  for key in USAGE_KEYS:
    if not is_number(raw.get(key), minimum=0, maximum=MAX_VALUE):
      problems.append(f"usage.{key}: must be a number from 0 to {MAX_VALUE:g}")

def validate_prices(document: Any) -> list[str]:
  """Validate a price document and list every problem.

  Args:
    document (Any): Parsed JSON of the price file.

  Returns:
    list[str]: Problems found; empty when the document is valid."""
  if not isinstance(document, dict):
    return ["document: must be an object"]
  problems: list[str] = []
  if document.get("schema") != SCHEMA:
    problems.append(f"schema: must be {SCHEMA}")
  for key in sorted(set(document) - {"schema", "electricity", "gas", "calendar", "usage"}):
    problems.append(f"{key}: unknown field")
  _check_calendar(document.get("calendar"), problems)
  _check_usage(document.get("usage"), problems)
  for name in SECTIONS:
    _check_versions(name, document.get(name), problems)
  return problems

def normalize_prices(document: dict[str, Any]) -> dict[str, Any]:
  """Return the document with its versions sorted by start date; the document must be valid.

  Args:
    document: The price document."""
  return {
    "schema": SCHEMA,
    "electricity": sorted(document["electricity"], key=lambda version: version["from"]),
    "gas": sorted(document["gas"], key=lambda version: version["from"]),
    "calendar": {day: [{"start": window["start"], "end": window["end"]} for window in document["calendar"][day]] for day in DAY_NAMES},
    "usage": {key: document["usage"][key] for key in USAGE_KEYS},
  }

# =============================================================================
# SCHEMA 1 CONVERSION
# =============================================================================
def _convert_version(old: dict[str, Any]) -> dict[str, Any]:
  """Convert one schema 1 version (EUR per kWh, capacity per month) to an electricity version (euro cents per kWh, capacity per year).

  Args:
    old: The schema 1 version.

  Returns:
    The electricity version."""
  supplier, network, levies = old["supplier"], old["network"], old["levies"]
  def cents(value: float) -> float:
    """Convert EUR to euro cents.

    Args:
      value: Amount in euro.

    Returns:
      The amount in euro cents."""
    return round(value * 100, 6)

  return {
    "from": old["from"],
    "supplier": {
      **dict.fromkeys(SECTIONS["electricity"]["supplier"], 0),
      "fixed_fee_year": supplier["fixed_year"],
      "import_day": cents(supplier["import_day"]),
      "import_night": cents(supplier["import_night"]),
      "export_single": cents(supplier["export"]),
    },
    "network": {
      **dict.fromkeys(SECTIONS["electricity"]["network"], 0),
      "distribution_day": cents(network["distribution_day"]),
      "distribution_night": cents(network["distribution_night"]),
      "transport": cents(network["transmission"]),
      "meter_reading_year": network["fixed_year"] + network.get("data_management_year", 0),
      "capacity_tariff_year": round(network["capacity_kw_month"] * 12, 6),
    },
    "levies": {
      **dict.fromkeys(SECTIONS["electricity"]["levies"], 0),
      "green_chp": cents(levies["green_certificates"] + levies["chp"]),
      "taxes": cents(levies.get("wallonia_connection", 0) + levies.get("brussels_public_service", 0)),
      "energy_contribution": cents(levies.get("federal_contribution", 0)),
      "energy_fund_month": round(levies.get("energy_fund", 0) / 12, 6),
      "federal_excise": cents(levies["excise"]),
      "vat": round(old["vat"] * 100, 6),
    },
  }

def convert_schema1(document: Any) -> Any:
  """Convert a schema 1 document to schema 2, or return anything else unchanged (validation then reports it).

  The old versions become electricity versions with their own VAT, and gas and the usage inputs start empty.
  Imbalance costs have no place in the new schema and are dropped; the single export price becomes ``export_single``.

  Args:
    document: The price document.

  Returns:
    The schema 2 document, or the unchanged value.

  Raises:
    PriceError: A schema 1 file could not be converted."""
  if not isinstance(document, dict) or document.get("schema") != 1:
    return document
  versions = document.get("versions")
  if not isinstance(versions, list) or not all(isinstance(item, dict) for item in versions):
    return document
  try:
    electricity = [_convert_version(item) for item in versions]
  except (KeyError, TypeError) as error:
    raise PriceError([f"schema 1 file could not be converted: {error!r}"]) from error
  return {**empty_document(), "electricity": electricity, "calendar": document.get("calendar")}

def _upgrade_stored(document: Any) -> Any:
  """Bring a document stored by an earlier build up to date.

  Weekdays with fewer than ``WINDOWS`` windows get unused windows, retired usage keys are dropped, and a version without VAT takes the
  document-wide ``usage.vat`` (or the default) that earlier builds kept.

  Args:
    document: The price document.

  Returns:
    The upgraded document."""
  if not isinstance(document, dict):
    return document
  usage = document.get("usage")
  if isinstance(usage, dict):
    old_vat = usage.get("vat") if is_number(usage.get("vat"), minimum=0, maximum=MAX_VALUE) else DEFAULT_VAT
    document = {**document, "usage": {key: value for key, value in usage.items() if key not in RETIRED_USAGE_KEYS}}
    for kind in ("electricity", "gas"):
      versions = document.get(kind)
      if isinstance(versions, list):
        document[kind] = [
          (
            {**item, "levies": {**item["levies"], "vat": item["levies"].get("vat", old_vat)}}
            if isinstance(item, dict) and isinstance(item.get("levies"), dict)
            else item
          )
          for item in versions
        ]
  calendar = document.get("calendar")
  if not isinstance(calendar, dict):
    return document
  padded = {
    day: windows + [{"start": "", "end": ""} for _ in range(WINDOWS - len(windows))]
    if isinstance(windows, list) else windows
    for day, windows in calendar.items()
  }
  return {**document, "calendar": padded}

# =============================================================================
# STORE
# =============================================================================
class PriceStore:
  """Read and write the price document through a ``Storage``; only valid documents are stored."""

  def __init__(self, storage: Storage) -> None:
    """Keep the storage; the file is created on the first save.

    Args:
      storage: Storage that keeps the document."""
    self._storage = storage

  def load(self) -> dict[str, Any]:
    """Return the stored document, or an empty one when nothing is stored. A schema 1 file is converted.

    Raises:
      PriceError: The stored document is invalid."""
    stored = self._storage.load(None)
    if stored is None:
      return empty_document()
    stored = _upgrade_stored(convert_schema1(stored))
    problems = validate_prices(stored)
    if problems:
      raise PriceError(problems)
    return normalize_prices(stored)

  def save(self, document: Any) -> dict[str, Any]:
    """Validate and store a document and return the stored form.

    Args:
      document: The price document to validate and store.

    Returns:
      The stored document.

    Raises:
      PriceError: The document is invalid; nothing is written.
      OSError: The storage could not write the document."""
    problems = validate_prices(document)
    if problems:
      raise PriceError(problems)
    stored = normalize_prices(document)
    if not self._storage.save(stored):
      raise OSError("price file not written")
    return stored
