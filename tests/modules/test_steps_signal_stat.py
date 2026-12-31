"""Signal, detect and statistic step tests.

Verify the merge, debounce, hysteresis limiter, peak and outlier detectors, and the period and rate statistics through their factory functions.
"""

import unittest
from collections.abc import Callable
from typing import Any

from modules.steps.steps_base import PipelineState, PipelineStop
from modules.steps.steps_detect import outlier_detect_m, outlier_detect_z, peak_detect_d
from modules.steps.steps_signal import digital_filter, merge_signals, time_limiter_hyst
from modules.steps.steps_stat import aggregate_simple, derivate, difference


def run(step: Callable[[PipelineState], None], values: list[Any]) -> list[Any]:
  """Feed each value through a step and collect the output data."""
  out = []
  for value in values:
    state = PipelineState(value)
    step(state)
    out.append(state.data)
  return out


class SignalTests(unittest.TestCase):
  """Verify the merge, debounce and hysteresis limiter steps."""

  def test_merge_signals_and_or_invert(self) -> None:
    """Verify AND needs every signal on, OR any signal, and a missing dict repeats the result."""
    both = merge_signals(init_value={"b": False})
    self.assertEqual(run(both, [{"a": True}, {"b": True}, None]), [False, True, True])
    either = merge_signals(init_value={"a": False}, do_or=True)
    self.assertEqual(run(either, [{"b": False}, {"b": True}]), [False, True])
    self.assertEqual(run(merge_signals(invert_out=True), [{"a": True}]), [False])

  def test_digital_filter_debounces_input(self) -> None:
    """Verify the output follows the input only after it held for the glitch time."""
    now = [100]
    step = digital_filter(t_wait2on=0, t_wait2off=0, t_glitch2on=2, t_glitch2off=2, clock=lambda: now[0])
    seen = []
    for timestamp, value in [(100, 1), (101, 0), (102, 1), (103, 1), (104, 1), (105, 0), (106, 0), (107, 0)]:
      now[0] = timestamp
      seen.append(run(step, [value])[0])
    self.assertEqual(seen, [False, False, False, False, True, True, True, False])

  def test_time_limiter_hyst_passes_on_change_or_interval(self) -> None:
    """Verify a small change is suppressed until it exceeds the hysteresis or the interval elapsed."""
    now = [1000]
    step = time_limiter_hyst(interval=100, hyst=5, fixed=False, clock=lambda: now[0])
    self.assertEqual(run(step, [1]), [1])
    now[0] = 1010
    with self.assertRaises(PipelineStop):
      run(step, [3])
    now[0] = 1020
    self.assertEqual(run(step, [9]), [9])
    now[0] = 1130
    self.assertEqual(run(step, [9]), [9])


class DetectTests(unittest.TestCase):
  """Verify the peak and outlier detectors."""

  def test_peak_detect_d_flags_turning_points(self) -> None:
    """Verify 1 marks a maximum and -1 a minimum."""
    step = peak_detect_d(v_size=1, d_size=1)
    self.assertEqual(run(step, [1, 2, 3, 2, 1, 3]), [0, 0, 0, 1, 0, -1])

  def test_outlier_detect_m_flags_value_above_mean(self) -> None:
    """Verify only a value far above the moving mean is flagged."""
    step = outlier_detect_m(size=3)
    self.assertEqual(run(step, [10, 10, 100]), [0, 0, 1])

  def test_outlier_detect_z_flags_both_directions(self) -> None:
    """Verify a spike gives 1 and a deep drop gives -1."""
    step = outlier_detect_z(size=5)
    self.assertEqual(run(step, [10, 10, 10, 20, 0]), [0, 0, 0, 1, -1])

  def test_detectors_reject_missing_input_and_bad_window(self) -> None:
    """Verify a missing input stops the pipeline and a window below one is refused."""
    with self.assertRaises(PipelineStop):
      run(outlier_detect_m(), [None])
    with self.assertRaises(ValueError):
      peak_detect_d(v_size=0)


class StatTests(unittest.TestCase):
  """Verify the period aggregate, difference and derivative steps."""

  def test_aggregate_simple_resets_each_period(self) -> None:
    """Verify total, minimum and maximum restart when a new period begins."""
    now = [100]
    step = aggregate_simple(interval=10, clock=lambda: now[0])
    self.assertEqual(run(step, [2]), [(2.0, 2.0, 2.0)])
    now[0] = 105
    self.assertEqual(run(step, [5]), [(7.0, 2.0, 5.0)])
    now[0] = 110
    self.assertEqual(run(step, [1]), [(1.0, 1.0, 1.0)])

  def test_aggregate_simple_flow_divides_by_elapsed_seconds(self) -> None:
    """Verify a rate input is divided by the seconds since the previous input."""
    now = [10]
    step = aggregate_simple(flow=True, interval=100, clock=lambda: now[0])
    run(step, [20])
    now[0] = 14
    self.assertEqual(run(step, [8]), [(4.0, 8.0, 20.0)])

  def test_difference_reports_change_of_rolling_average(self) -> None:
    """Verify the output is the change of the average over the window."""
    self.assertEqual(run(difference(size=2), [4, 6, 10]), [2, 3, 3])

  def test_derivate_divides_by_elapsed_seconds(self) -> None:
    """Verify the change is divided by the seconds since the previous input."""
    now = [100]
    step = derivate(size=1, clock=lambda: now[0])
    self.assertAlmostEqual(run(step, [5])[0], 0.05)
    now[0] = 110
    self.assertAlmostEqual(run(step, [15])[0], 1.0)

  def test_difference_rejects_missing_input(self) -> None:
    """Verify a missing input stops the pipeline."""
    with self.assertRaises(PipelineStop):
      run(difference(), [None])


if __name__ == "__main__":
  unittest.main()
