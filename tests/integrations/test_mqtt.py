"""MQTT integration tests.

Verify topic filtering, payload acceptance, interval gating, and configuration validation with an in-memory engine.
"""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from core import Engine, ProjectStore
from integrations.mqtt import MqttClient, write_data
from modules.steps.steps_base import PipelineState, PipelineStop, StopType


class MqttTests(unittest.IsolatedAsyncioTestCase):
  """Verify MQTT messages become named engine events under topic rules."""

  async def test_message_becomes_engine_event(self) -> None:
    """Verify a matching MQTT payload is published as a mqtt_meter event."""
    engine = Engine(ProjectStore.default(Path(tempfile.mkdtemp())))
    client = MqttClient(engine, "localhost")
    client.add_topic("meter", topic="home/+/power")
    await client._on_message("home/kitchen/power", b"42")
    event = await asyncio.wait_for(engine._events.get(), 1)
    assert event is not None
    self.assertEqual(event.name, "mqtt_meter")
    self.assertEqual(event.data["payload"], "42")

  async def test_stop_cancels_blocked_receive_loop(self) -> None:
    """Verify stop returns promptly when the receive loop never ends by itself."""
    engine = Engine(ProjectStore.default(Path(tempfile.mkdtemp())))
    client = MqttClient(engine, "localhost")
    client.running = True
    client._task = asyncio.create_task(asyncio.sleep(3600))
    await asyncio.wait_for(client.stop(), 1)
    self.assertIsNone(client._task)

  async def test_accept_and_min_interval_gate(self) -> None:
    """Verify rejected payloads and interval repeats do not create extra events."""
    engine = Engine(ProjectStore.default(Path(tempfile.mkdtemp())))
    client = MqttClient(engine, "localhost")
    client.add_topic("meter", topic="home/#", min_interval=10, accept=lambda topic, payload: payload == b"ok")
    await client._on_message("home/power", b"bad")
    await client._on_message("home/power", b"ok")
    await client._on_message("home/power", b"ok")
    event = await asyncio.wait_for(engine._events.get(), 1)
    assert event is not None
    self.assertEqual(event.data["payload"], "ok")
    self.assertTrue(engine._events.empty())

  async def test_write_data_step_publishes_and_stops_on_failure(self) -> None:
    """Verify write_data publishes numbers as text and stops the pipeline for bad data or a disconnected client."""
    published: list[tuple[str, object, int, bool]] = []

    class FakeBroker:
      """Record publishes."""

      async def publish(self, topic: str, payload: object, *, qos: int, retain: bool) -> None:
        """Record one publish."""
        published.append((topic, payload, qos, retain))

    engine = Engine(ProjectStore.default(Path(tempfile.mkdtemp())))
    client = MqttClient(engine, "localhost")
    state = PipelineState(21.5)
    with self.assertRaises(PipelineStop) as offline:
      await write_data(client=client, topic="home/t", state=state, timeout=1)
    self.assertIn("not connected", offline.exception.message)
    client.connected = True
    client._client = FakeBroker()
    await write_data(client=client, topic="home/t", state=state, qos=1, retain=True, timeout=1)
    self.assertEqual(published, [("home/t", "21.5", 1, True)])
    with self.assertRaises(PipelineStop):
      await write_data(client=client, topic="home/+", state=state, timeout=1)
    with self.assertRaises(PipelineStop) as invalid:
      await write_data(client=client, topic="home/t", state=PipelineState({"a": 1}), timeout=1, stop_type=StopType.SOFT)
    self.assertEqual(invalid.exception.stop_type, StopType.SOFT)

  async def test_failed_subscribe_is_logged(self) -> None:
    """Verify a subscribe that fails in the background is logged and not lost."""

    class BrokenBroker:
      """Fail every subscribe."""

      async def subscribe(self, topic: str) -> None:
        """Raise like a dropped connection."""
        raise ConnectionError("gone")

    engine = Engine(ProjectStore.default(Path(tempfile.mkdtemp())))
    logged: list[str] = []
    engine.integration_logger = lambda name: SimpleNamespace(error=lambda message, *args: logged.append(message % args))  # type: ignore[method-assign,assignment,return-value]
    client = MqttClient(engine, "localhost")
    client.connected = True
    client._client = BrokenBroker()
    client.add_topic("meter", topic="home/x")
    await asyncio.gather(*client._calls, return_exceptions=True)
    await asyncio.sleep(0)
    self.assertEqual(logged, ["MQTT subscribe home/x for meter failed: gone"])

  def test_invalid_configuration(self) -> None:
    """Verify an MQTT client rejects an empty broker host."""
    engine = Engine(ProjectStore.default(tempfile.mkdtemp()))
    with self.assertRaises(ValueError):
      MqttClient(engine, "", 1883)


if __name__ == "__main__":
  unittest.main()
