"""Utils: general helpers shared by the core and its integrations.

Public API:

  - Parsers:

    - ``parse_float(text)``: the finite number in a text, or None
    - ``parse_int(text)``: the whole number in a text, or None; ``3`` and ``3.0`` give 3, ``3.5`` gives None
    - ``parse_bool(text)``: True for ``on``, ``true`` and ``1``, False for ``off``, ``false`` and ``0``, otherwise None
    - ``size_bytes(size)``: a size in bytes from a byte count or a text such as ``5MB``
    - ``TRUE_TEXT``, ``FALSE_TEXT``: the texts that ``parse_bool`` reads as True and False
  - Validation:

    - ``is_number(value, ...)``: whether a value is a finite number that is not a bool, optionally whole and within bounds
    - ``is_string_list(value)``: whether a value is a list that contains only strings
  - Math: ``clamp(value, low, high)`` limits a value to a range; ``sind``, ``cosd`` and ``tand`` take an angle in degrees.
  - Text:

    - ``shorten(text, length=200)``: the text on one line, cut to ``length`` characters with ``...``
    - ``log_value(value)``: a value for a ``key=value`` log field; quoted only when it contains a space, ``=``, a quote or is empty
  - Commands: ``split_command(value)`` splits the text ``name:value`` of a command entity; None for an empty, ``unknown`` or ``unavailable`` state,
    ``ValueError`` when it is not ``name:value``.

Behavior:

  - ``parse_float``, ``parse_int`` and ``parse_bool`` return None instead of raising when the text does not match; ``nan`` and ``inf`` are not numbers.
  - ``parse_bool`` ignores case and surrounding spaces.
  - ``size_bytes`` raises ``ValueError`` for a negative size or an unsupported text.
  - ``is_number`` is for validating configuration: ``True`` and ``False`` are not numbers, and ``nan`` and ``inf`` are not finite.
  - Time helpers are in ``core.utils_time``.
"""
# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from typing import Any, Literal, TypeGuard, overload

# =============================================================================
# GLOBALS
# =============================================================================
TRUE_TEXT = ("on", "true", "1")
FALSE_TEXT = ("off", "false", "0")


# =============================================================================
# PARSERS
# =============================================================================
def parse_float(text: str) -> float | None:
  """Return the finite number in a text, or None.

  Args:
    text: Text to parse.

  Returns:
    float | None: The number, or None when the text is not a finite number.
  """
  try:
    value = float(text)
  except ValueError:
    return None
  return value if math.isfinite(value) else None


def parse_int(text: str) -> int | None:
  """Return the whole number in a text, or None: ``3`` and ``3.0`` give 3, ``3.5`` gives None.

  Args:
    text: Text to parse.

  Returns:
    int | None: The whole number, or None.
  """
  value = parse_float(text)
  return int(value) if value is not None and value.is_integer() else None


def parse_bool(text: str) -> bool | None:
  """Return True for ``on``, ``true`` or ``1`` and False for ``off``, ``false`` or ``0`` (any case), otherwise None.

  Args:
    text: Text to parse; surrounding whitespace is ignored.

  Returns:
    bool | None: The boolean, or None when the text is neither.
  """
  text = text.strip().lower()
  return True if text in TRUE_TEXT else False if text in FALSE_TEXT else None

def size_bytes(size: Any) -> int:
  """Return a size in bytes from a byte count or a text ending in ``MB``.

  Args:
    size: Non-negative byte count, or a text such as ``5MB`` (1 MB is 1,048,576 bytes).

  Returns:
    int: The size in bytes.

  Raises:
    ValueError: The size is negative or has an unsupported format.
  """
  if isinstance(size, int):
    if size < 0:
      raise ValueError("Size must not be negative")
    return size
  text = str(size)
  if text.endswith("MB"):
    return round(float(text[:-2]) * 1_048_576)
  raise ValueError(f"Invalid size '{size}'")


# =============================================================================
# VALIDATION
# =============================================================================
@overload
def is_number(value: Any, *, integer: Literal[True], minimum: float | None = None, maximum: float | None = None, above: float | None = None) -> TypeGuard[int]: ...
@overload
def is_number(value: Any, *, integer: Literal[False] = False, minimum: float | None = None, maximum: float | None = None, above: float | None = None) -> TypeGuard[int | float]: ...
def is_number(value: Any, *, integer: bool = False, minimum: float | None = None, maximum: float | None = None, above: float | None = None) -> bool:
  """Return whether a value is a finite number that is not a bool, optionally whole and within bounds.

  Args:
    value: Value to test.
    integer: Accept only an int, not a float.
    minimum: Smallest accepted value, inclusive.
    maximum: Largest accepted value, inclusive.
    above: The value must be strictly greater than this.

  Returns:
    bool: True when the value qualifies; type checkers then treat it as ``int | float``.
  """
  if isinstance(value, bool) or not isinstance(value, int if integer else (int, float)):
    return False
  if isinstance(value, float) and not math.isfinite(value):
    return False
  return (minimum is None or value >= minimum) and (maximum is None or value <= maximum) and (above is None or value > above)


def is_string_list(value: Any) -> bool:
  """Return whether a value is a list that contains only strings.

  Args:
    value: Value to test.

  Returns:
    bool: True when the value is a list of strings.
  """
  return isinstance(value, list) and all(isinstance(item, str) for item in value)


# =============================================================================
# MATH
# =============================================================================
def clamp(value: float, low: float, high: float) -> float:
  """Return the value limited to the range ``low..high``.

  Args:
    value: Value to limit.
    low: Lower bound.
    high: Upper bound.

  Returns:
    float: The limited value.
  """
  return max(low, min(high, value))

def sind(degrees: float) -> float:
  """Return the sine of an angle in degrees.

  Args:
    degrees: Angle in degrees.

  Returns:
    float: The sine.
  """
  return math.sin(math.radians(degrees))


def cosd(degrees: float) -> float:
  """Return the cosine of an angle in degrees.

  Args:
    degrees: Angle in degrees.

  Returns:
    float: The cosine.
  """
  return math.cos(math.radians(degrees))


def tand(degrees: float) -> float:
  """Return the tangent of an angle in degrees.

  Args:
    degrees: Angle in degrees.

  Returns:
    float: The tangent.
  """
  return math.tan(math.radians(degrees))


# =============================================================================
# TEXT
# =============================================================================
def shorten(text: str, length: int = 200) -> str:
  """Return the text on one line, cut to ``length`` characters with ``...``.

  Args:
    text: Text to shorten; whitespace runs collapse to one space.
    length: Longest result before ``...`` is appended.

  Returns:
    str: The one-line text.
  """
  text = " ".join(text.split())
  return text if len(text) <= length else f"{text[:length]}..."


def log_value(value: Any) -> str:
  """Return a value for a ``key=value`` log field, in double quotes when it has a space, ``=``, a quote or no text.

  Args:
    value: Value to write; it is converted with ``str``.

  Returns:
    str: The bare text, or a quoted text with ``\\`` and ``"`` escaped and line breaks written as ``\\n``.
  """
  text = str(value)
  if text and not any(char in text for char in ' ="\\\r\n\t'):
    return text
  escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", "\\n").replace("\t", " ")
  return f'"{escaped}"'


# =============================================================================
# COMMANDS
# =============================================================================
def split_command(value: Any) -> tuple[str, str] | None:
  """Split the text of a command entity ``name:value`` into its name and value.

  Args:
    value: New state of the command entity.

  Returns:
    tuple[str, str] | None: The name and the value, or None for an empty, ``unknown`` or ``unavailable`` state, which is no command.

  Raises:
    ValueError: The state is not a text ``name:value``.
  """
  if value is None or (isinstance(value, str) and value.strip().lower() in ("", "unknown", "unavailable")):
    return None
  if not isinstance(value, str) or ":" not in value:
    raise ValueError(f"command is not 'name:value': {value!r}")
  name, text = value.split(":", 1)
  return name.strip(), text
