"""Earth: the Earth and the orbital values the Sun and Moon calculations share.

Public API:

  - ``Earth``: a ``Planet``:

    - ``mean_anomaly()``: the mean anomaly of the Earth, equal to that of the Sun, in radians
    - ``eccentricity_factor()``: the correction factor for terms depending on the Sun's anomaly
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

# OWN MODULES
from .core import TWOPI, AstroTime
from .planet import Planet


# =============================================================================
# CLASSES
# =============================================================================
class Earth(Planet):
  """The Earth, with the orbital values the Sun and Moon calculations share.

  Attributes:
    time (AstroTime): Moment.
  """

  def __init__(self, time: AstroTime) -> None:
    """Create the Earth at a moment.

    Args:
      time (AstroTime): Moment.
    """
    super().__init__("earth", time)

  @property
  def mean_anomaly(self) -> float:
    """Mean anomaly of the Earth, equal to that of the Sun, in radians."""
    t = self.time
    return (6.2401 + 628.30196 * t.t - 0.00000268 * t.t_2 + t.t_3 / 427431.13) % TWOPI

  @property
  def eccentricity_factor(self) -> float:
    """Correction factor for terms depending on the Sun's anomaly."""
    t = self.time
    return 1.0 - 0.002516 * t.t - 0.0000074 * t.t_2
