"""Price schema: the shape of the energy price file and the check of a document.

Public API:

  - ``SCHEMA``: the schema number of the document, 2.
  - ``SECTIONS``: per kind (``electricity``, ``gas``) the sections of a version and the price fields of each section.
  - ``USAGE_KEYS``: the usage inputs.
  - ``WINDOWS``, ``MAX_VERSIONS``, ``MAX_VALUE``, ``MAX_VAT``, ``VERSION_KEYS``: the limits.
  - ``empty_calendar()``, ``empty_usage()``, ``empty_document()``: a calendar without any low tariff window, usage inputs of zero, a document without versions.
  - ``PriceError``: a ``ValueError``; a price document failed validation.
  - ``validate_prices(document)``: validate a price document and list every problem.
  - ``normalize_prices(document)``: the document with its versions sorted by start date; the document must be valid.

Settings:

  - The document is plain JSON::

      {"schema": 2,
       "electricity": [{"from": "2026-01-01", "supplier": {...}, "network": {...}, "levies": {...}}],
       "gas": [{"from": "2026-01-01", "supplier": {...}, "network": {...}, "levies": {...}}],
       "calendar": {"mon": [{"start": "01:00", "end": "07:00"}, {"start": "22:00", "end": "24:00"}, ...], "sat": [{"start": "", "end": ""}, ...], ...},
       "usage": {"consumption_day": 0, ..., "inverter_kva": 0}}

  - One version holds the prices that apply from its ``from`` date (``YYYY-MM-DD``, normally the first of a month).
    Electricity and gas each have their own versions.
  - ``calendar``: per weekday, ``WINDOWS`` low tariff windows; a window with empty ``start`` and ``end`` is not used.
  - ``usage``: undated meter readings, injection, the minimum billed capacity (``capacity_kw``, in kW), gas volume and inverter size.
  - The VAT is a percentage on each dated version.

Behavior:

  - Prices are in euro cents per kWh unless the field name says otherwise
    (``_year`` is EUR per year, ``_month`` EUR per month, ``capacity_tariff_year`` EUR per kW per year).
  - A month without a version uses the latest earlier one, so versions only need distinct ``from`` dates.
  - A low tariff window stays within one day: ``end`` is after ``start`` and may be ``24:00``.
  - Every problem is listed, not only the first; ``PriceError`` keeps them in ``problems``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any

# OWN MODULES
from core.utils import is_number
from core.utils_time import is_date_text

from ..rule_1_calculators.current_tariff.schedule import DAY_NAMES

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
MAX_VAT = 100.0
VERSION_KEYS = {"from", *SECTIONS["electricity"]}
WINDOWS = 4


# =============================================================================
# CLASSES
# =============================================================================
class PriceError(ValueError):
  """A price document failed validation.

  Attributes:
    problems: Every problem found, one text each.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, problems: list[str]) -> None:
    """Keep the problems and summarize the first ones in the message.

    Args:
      problems: The problems to keep.
    """
    super().__init__("; ".join(problems[:5]))
    self.problems = problems


# =============================================================================
# FUNCTIONS
# =============================================================================
def empty_calendar() -> dict[str, list[dict[str, str]]]:
  """Return a calendar without any low tariff window.

  Returns:
    dict[str, list[dict[str, str]]]: Empty windows per weekday.
  """
  return {day: [{"start": "", "end": ""} for _ in range(WINDOWS)] for day in DAY_NAMES}

def empty_usage() -> dict[str, float]:
  """Return usage inputs of zero.

  Returns:
    dict[str, float]: Zero per usage key.
  """
  return dict.fromkeys(USAGE_KEYS, 0)

def empty_document() -> dict[str, Any]:
  """Return a document without versions.

  Returns:
    dict[str, Any]: Price document with no versions, an empty calendar and zero usage.
  """
  return {"schema": SCHEMA, "electricity": [], "gas": [], "calendar": empty_calendar(), "usage": empty_usage()}

def validate_prices(document: Any) -> list[str]:
  """Validate a price document and list every problem.

  Args:
    document: Parsed JSON of the price file.

  Returns:
    list[str]: Problems found; empty when the document is valid.
  """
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
    document: The price document.

  Returns:
    dict[str, Any]: The document with sorted versions.
  """
  return {
    "schema": SCHEMA,
    "electricity": sorted(document["electricity"], key=lambda version: version["from"]),
    "gas": sorted(document["gas"], key=lambda version: version["from"]),
    "calendar": {day: [{"start": window["start"], "end": window["end"]} for window in document["calendar"][day]] for day in DAY_NAMES},
    "usage": {key: document["usage"][key] for key in USAGE_KEYS},
  }

def _check_time(where: str, value: Any, problems: list[str], allow_midnight: bool = False) -> bool:
  """Append a problem unless the value is a time ``HH:MM``; ``24:00`` is accepted when ``allow_midnight``. Return whether it is valid.

  Args:
    where: Path of the value used in problem messages.
    value: Time value to check.
    problems: List to which problems are appended.
    allow_midnight: Whether ``24:00`` is accepted.

  Returns:
    Whether the time is valid.
  """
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
    problems: List to which problems are appended.
  """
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
    The ``from`` date, or None when invalid.
  """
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
    problems: List to which problems are appended.
  """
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
    problems: List to which problems are appended.
  """
  if not isinstance(raw, dict):
    problems.append("usage: must be an object")
    return
  for key in sorted(set(raw) - set(USAGE_KEYS)):
    problems.append(f"usage.{key}: unknown field")
  for key in USAGE_KEYS:
    if not is_number(raw.get(key), minimum=0, maximum=MAX_VALUE):
      problems.append(f"usage.{key}: must be a number from 0 to {MAX_VALUE:g}")
