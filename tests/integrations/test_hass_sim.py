"""Home Assistant simulator tests.

Verify simulated entity state, connection callbacks, validation errors, and randomized state generation without a live Home Assistant instance.
"""

import random
import unittest

from integrations.hass_sim import LibHassSim


class HassSimTests(unittest.TestCase):
  """Verify the deterministic Home Assistant simulator contract."""

  def test_state_and_change_callback(self) -> None:
    """Verify setting an entity records state and invokes the change callback with attributes."""
    changes: list[tuple[str, object, object, dict[str, object]]] = []
    simulator = LibHassSim(
      {"sensor.temp": "sensor"},
      rng=random.Random(1),
      on_change=lambda entity, old, new, attrs: changes.append((entity, old, new, attrs)),
    )
    simulator.set_state("sensor.temp", 21.5, attributes={"unit": "C"})
    state = simulator.get_state("sensor.temp")
    self.assertEqual(state["state"], 21.5)
    self.assertEqual(state["attributes"], {"unit": "C"})
    self.assertEqual(changes, [("sensor.temp", None, 21.5, {"unit": "C"})])

  def test_connection_blocks_requests_and_notifies(self) -> None:
    """Verify disconnected requests fail and connection transitions notify subscribers."""
    connections: list[bool] = []
    simulator = LibHassSim({"sensor.temp": "sensor"}, on_connection=connections.append)
    simulator.disconnect()
    with self.assertRaisesRegex(RuntimeError, "not connected"):
      simulator.get_state("sensor.temp")
    simulator.connect()
    self.assertEqual(connections, [False, True])

  def test_unknown_entity_is_explicit_error(self) -> None:
    """Verify querying an unconfigured entity raises a clear validation error."""
    simulator = LibHassSim({"sensor.temp": "sensor"})
    with self.assertRaisesRegex(ValueError, "not configured"):
      simulator.get_state("sensor.other")

  def test_randomize_returns_all_states(self) -> None:
    """Verify randomization returns state entries for every configured entity."""
    simulator = LibHassSim(
      {"sensor.temp": "sensor", "binary_sensor.motion": "binary_sensor"},
      rng=random.Random(2),
    )
    states = simulator.randomize()
    self.assertEqual(sorted(states), ["binary_sensor.motion", "sensor.temp"])


if __name__ == "__main__":
  unittest.main()
