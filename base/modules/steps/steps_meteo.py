"""Steps meteo: meteorological processors.

``to_compass`` is a pipeline step that replaces ``PipelineState.data``. The other functions are plain calculations, meant for ``steps_base.apply_function``.

Public API:

  - ``compass_point(degrees)``: the 16-point compass label of a bearing, from ``N`` to ``NNW``
  - ``to_compass(state, value=None, *, stop_type=StopType.ERROR)``: replace a bearing in degrees with its compass label
  - ``dewpoint(temp, humidity)``: the dew point in degrees Celsius with the Magnus approximation, rounded to one decimal
  - ``windchill(temp, wind)``: the wind-chill temperature in degrees Celsius, rounded to one decimal

Behavior:

  - ``compass_point`` wraps any bearing around the compass, so 360 is ``N`` and -90 is ``W``.
  - ``to_compass`` raises ``PipelineStop`` when the input is not a finite number.
  - ``dewpoint`` raises ``ValueError`` when the humidity is not positive.
  - ``windchill`` is only valid up to 10 degrees Celsius, so above that, and below 8.1 km/h, it returns the air temperature.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from typing import Any

# OWN MODULES
from .steps_base import PipelineState, PipelineStop, StopType


# =============================================================================
# STEPS
# =============================================================================
def compass_point(degrees: float) -> str:
  """Convert a bearing to a 16-point compass label.

  Args:
    degrees: Bearing in degrees; any value is wrapped around the compass, so 360 is N and -90 is W.

  Returns:
    str: Label from N, NNE, NE, ... to NNW.
  """
  points = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
  return points[int(math.floor((degrees + 11.25) / 22.5)) % 16]


def to_compass(state: PipelineState, value: Any = None, *, stop_type: StopType = StopType.ERROR) -> None:
  """Convert a bearing in degrees to a 16-point compass label.

  Args:
    state: State whose data is read and replaced.
    value: Input used instead of state.data.
    stop_type: Stop type used when the input is not a finite number.

  Raises:
    PipelineStop: The input is not a finite number.
  """
  source = state.data if value is None else value
  if not isinstance(source, (int, float)) or not math.isfinite(source):
    raise PipelineStop(f"to_compass conversion failed, value={source!r}", stop_type)
  state.data = compass_point(source)


# =============================================================================
# TEMPERATURE
# =============================================================================
def dewpoint(temp: float, humidity: float) -> float:
  """Calculate the dew point with the Magnus approximation.

  Args:
    temp: Air temperature in degrees Celsius.
    humidity: Relative humidity in percent; must be positive.

  Returns:
    float: Dew point in degrees Celsius, rounded to one decimal.

  Raises:
    ValueError: The humidity is not positive.
  """
  if humidity <= 0:
    raise ValueError(f"Invalid humidity for dewpoint: {humidity}")
  alpha = 17.27 * temp / (237.7 + temp) + math.log(humidity / 100)
  return round(237.7 * alpha / (17.27 - alpha), 1)


def windchill(temp: float, wind: float) -> float:
  """Calculate the wind-chill temperature.

  The formula is only valid up to 10 degrees Celsius, so above that, and below 8.1 km/h, the air temperature is returned.

  Args:
    temp: Air temperature in degrees Celsius.
    wind: Wind speed in kilometres per hour.

  Returns:
    float: Wind-chill temperature in degrees Celsius, rounded to one decimal.
  """
  if wind < 8.1 or temp > 10:
    return round(temp, 1)
  speed = wind**0.16
  return round(13.12 + 0.6215 * temp - 11.37 * speed + 0.3965 * temp * speed, 1)
