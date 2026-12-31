"""Backoff: exponential reconnect delay shared by the long-running integrations.

Public API:

  - ``Backoff(initial, maximum, stable)``: the delay sequence of one connection:

    - ``initial``: first delay in seconds
    - ``maximum``: upper bound of the delay in seconds
    - ``stable``: run time in seconds after which the delay starts over
    - ``delay``: the delay the next wait sleeps
  - ``Backoff.next_delay(ran_for)``: return the delay to sleep and advance the sequence.
  - ``Backoff.wait(ran_for)``: coroutine that sleeps for the next delay with ``asyncio.sleep``.

Behavior:

  - ``ran_for`` is the number of seconds the last attempt stayed up. At or above ``stable`` the delay is reset to ``initial``.
  - Each delay doubles the previous one, bounded by ``maximum``.
  - The constructor raises ``ValueError`` when a value is negative or ``maximum`` is below ``initial``.
  - ``wait`` is cancelled like any ``asyncio.sleep``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio


# =============================================================================
# BACKOFF CLASS
# =============================================================================
class Backoff:
  """Exponential delay between reconnect attempts that resets after a stable run.

  Attributes:
    initial (float): First delay in seconds.
    maximum (float): Upper bound of the delay in seconds.
    stable (float): Run time in seconds after which the delay starts over.
    delay (float): Delay the next ``wait`` sleeps.
  """

  def __init__(self, initial: float, maximum: float, stable: float) -> None:
    """Create a backoff.

    Args:
      initial: First delay in seconds.
      maximum: Upper bound of the delay in seconds.
      stable: Run time in seconds after which the delay starts over.

    Raises:
      ValueError: When a value is negative or ``maximum`` is below ``initial``.
    """
    if initial < 0 or maximum < initial or stable < 0:
      raise ValueError("backoff values must be non-negative and ordered")
    self.initial = initial
    self.maximum = maximum
    self.stable = stable
    self.delay = initial

  def next_delay(self, ran_for: float) -> float:
    """Return the delay to sleep and advance the sequence.

    Args:
      ran_for: Seconds the last attempt stayed up.

    Returns:
      float: Delay in seconds.
    """
    if ran_for >= self.stable:
      self.delay = self.initial
    wait = self.delay
    self.delay = min(self.maximum, max(self.initial, wait * 2))
    return wait

  async def wait(self, ran_for: float) -> None:
    """Sleep for the next delay.

    Args:
      ran_for: Seconds the last attempt stayed up.
    """
    await asyncio.sleep(self.next_delay(ran_for))
