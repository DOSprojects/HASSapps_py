"""Pipeline processor tests.

Verify pipeline state conversion, buffering, regex, tolerance, statistics, and timestamp processors directly.
"""

import unittest

from modules.steps.steps_base import PipelineState, PipelineStop, StopType, section
from modules.steps.steps_buffer import dict_get, init_buffer, read_uint32
from modules.steps.steps_conversion import float_o_scale, timestr_to_tstamp, to_bool, tstamp_to_timestr
from modules.steps.steps_regex import custom_re, int_re
from modules.steps.steps_signal import time_limiter
from modules.steps.steps_stat import aggregate_run, rolling_average, totalise
from modules.steps.steps_tolerance import in_tolerance


class ProcTests(unittest.TestCase):
  """Verify pipeline processors transform state and signal stop conditions."""

  def test_section_isolates_pipeline_stop(self) -> None:
    """Verify section preserves successful boolean conversion and an OK stop state."""
    state = PipelineState.from_data("on")
    with section(state):
      to_bool(state)
    self.assertEqual(state.data, True)
    self.assertEqual(state.stop, StopType.OK)

  def test_dict_and_buffer_processors(self) -> None:
    """Verify dictionary extraction and buffering decode a big-endian uint32 value."""
    state = PipelineState.from_data({"value": bytes.fromhex("12345678")})
    dict_get(state, key="value")
    init_buffer(state)
    read_uint32(state)
    self.assertEqual(state.data, 0x12345678)

  def test_scaled_conversion(self) -> None:
    """Verify offset and scale conversion produces the configured rounded value."""
    state = PipelineState.from_data(10)
    float_o_scale(state, offset1=-2, scale=0.5, offset2=1, digits=1)
    self.assertEqual(state.data, 5.0)

  def test_regex_and_tolerance_stop_conditions(self) -> None:
    """Verify regex extraction converts digits and tolerance stops then confirms values."""
    state = PipelineState.from_data("value=42")
    int_re(state, pattern=r"value=(\d+)", value=state.data)
    self.assertEqual(state.data, 42)
    gate = in_tolerance(1)
    state = PipelineState.from_data(10)
    with self.assertRaises(PipelineStop):
      gate(state)
    state = PipelineState.from_data(10.5)
    gate(state)
    self.assertTrue(gate.confirmed)

  def test_stat_processors(self) -> None:
    """Verify total, rolling average, aggregate, and time-limit processor results."""
    total = totalise(maxvalue=10)
    state = PipelineState.from_data(7)
    total(state)
    state.data = 5
    total(state)
    self.assertEqual(state.data, 2)
    average = rolling_average(size=2, digits=1)
    state.data = 2
    average(state)
    state.data = 4
    average(state)
    self.assertEqual(state.data, 3.0)
    aggregate = aggregate_run(size=2)
    state.data = 2
    aggregate(state)
    state.data = 5
    aggregate(state)
    self.assertEqual(state.data, (7.0, 2.0, 5.0))
    limiter = time_limiter(interval=60, clock=lambda: 100)
    state.data = 1
    limiter(state)
    with self.assertRaises(PipelineStop):
      limiter(state)

  def test_latest_api_compatibility(self) -> None:
    """Verify custom regex processing returns parsed named groups as a tuple."""
    state = PipelineState.from_data("A=12")
    init_buffer(state)
    custom_re(state, pattern=r"([A-Z])=(\d+)", groups=2, parse=lambda name, number: (name, int(number)))
    self.assertEqual(state.data, ("A", 12))

  def test_timestamp_offsets(self) -> None:
    """Verify timestamp conversion applies the one-hour offset in both directions."""
    state = PipelineState.from_data("240101010000")
    timestr_to_tstamp(state, pattern="%y%m%d%H%M%S", offset=3600)
    self.assertEqual(state.data, 1704067200.0)
    tstamp_to_timestr(state, offset=3600)
    self.assertTrue(state.data.startswith("2024-01-01T01:00:00.000+01:00"))


if __name__ == "__main__":
  unittest.main()
