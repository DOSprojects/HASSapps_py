"""Tests for the shared reconnect backoff."""

import unittest

from core.backoff import Backoff


class BackoffTests(unittest.TestCase):
  """Verify delay growth, the cap and the reset after a stable run."""

  def test_doubles_up_to_the_maximum_and_resets_after_a_stable_run(self) -> None:
    """Verify the delay sequence, including the reset."""
    backoff = Backoff(5, 20, 30)
    self.assertEqual([backoff.next_delay(0) for _ in range(4)], [5, 10, 20, 20])
    self.assertEqual(backoff.next_delay(31), 5)
    self.assertEqual(backoff.next_delay(1), 10)

  def test_zero_initial_delay_stays_zero(self) -> None:
    """Verify an initial delay of zero never sleeps."""
    backoff = Backoff(0, 0, 30)
    self.assertEqual([backoff.next_delay(0) for _ in range(3)], [0, 0, 0])

  def test_rejects_unordered_values(self) -> None:
    """Verify invalid values raise ValueError."""
    with self.assertRaises(ValueError):
      Backoff(10, 5, 30)


if __name__ == "__main__":
  unittest.main()
