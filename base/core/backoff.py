"""Exponential reconnect backoff shared by the long-running integrations."""

from __future__ import annotations

import asyncio


class Backoff:
  """Exponential delay between reconnect attempts that resets after a stable run.

  Attributes:
    initial (float): First delay in seconds.
    maximum (float): Upper bound of the delay in seconds.
    stable (float): Run time in seconds after which the delay starts over.
    delay (float): Delay the next ``wait`` sleeps."""

  def __init__(self, initial: float, maximum: float, stable: float) -> None:
    """Create a backoff.

    Args:
      initial: First delay in seconds.
      maximum: Upper bound of the delay in seconds.
      stable: Run time in seconds after which the delay starts over.

    Raises:
      ValueError: When a value is negative or ``maximum`` is below ``initial``."""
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
      float: Delay in seconds."""
    if ran_for >= self.stable:
      self.delay = self.initial
    wait = self.delay
    self.delay = min(self.maximum, max(self.initial, wait * 2))
    return wait

  async def wait(self, ran_for: float) -> None:
    """Sleep for the next delay.

    Args:
      ran_for: Seconds the last attempt stayed up."""
    await asyncio.sleep(self.next_delay(ran_for))
