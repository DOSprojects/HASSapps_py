"""Home Assistant client tests.

Verify URL, entity, cache, service, and structured error behavior.
"""

import asyncio
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import websockets
from core import Engine, ProjectStore
from core.entities import Entities
from integrations.hass import HassError, HomeAssistantClient


class CachedStates:
  """Serve fixed states to the typed readers."""

  entity_domains = "*"

  def __init__(self, states: dict[str, dict[str, Any]]) -> None:
    self.states = states

  def get_state(self, entity_id: str) -> dict[str, Any] | None:
    return self.states.get(entity_id)


class StateReaderTests(unittest.TestCase):
  """Verify the typed readers of cached states."""

  def test_each_reader_converts_its_type_and_rejects_the_rest(self) -> None:
    """Verify numbers, whole numbers, switches, texts and times, and that unusable states give None."""
    readers = Entities({"hass": CachedStates({
      "sensor.f": {"state": " 2.5 "}, "sensor.i": {"state": "3.0"}, "sensor.nan": {"state": "nan"}, "sensor.on": {"state": "On"}, "sensor.off": {"state": "false"},
      "sensor.t": {"state": "2024-01-01T00:00:00Z"}, "sensor.naive": {"state": "2024-01-01T00:00:00"}, "sensor.gone": {"state": "unavailable"}, "sensor.text": {"state": "Boost"},
    })})
    self.assertEqual(readers.get_float("sensor.f"), 2.5)
    self.assertEqual(readers.get_int("sensor.i"), 3)
    self.assertIsNone(readers.get_int("sensor.f"))
    self.assertIsNone(readers.get_float("sensor.nan"))
    self.assertIsNone(readers.get_float("sensor.text"))
    self.assertIs(readers.get_bool("sensor.on"), True)
    self.assertIs(readers.get_bool("sensor.off"), False)
    self.assertIsNone(readers.get_bool("sensor.text"))
    self.assertEqual(readers.get_string("sensor.text", lower=True), "boost")
    self.assertEqual(readers.get_timestamp("sensor.t"), 1704067200.0)
    self.assertEqual(readers.get_timestamp("sensor.naive"), 1704067200.0)
    self.assertEqual(readers.get_time("sensor.t").utcoffset().total_seconds(), 0)  # type: ignore[union-attr]
    for name in ("sensor.gone", "sensor.unknown"):
      self.assertIsNone(readers.get_string(name))
      self.assertIsNone(readers.get_float(name))

  def test_max_age_is_measured_from_last_updated_and_now(self) -> None:
    """Verify an old state or one without last_updated is too old, measured against the given time."""
    readers = Entities({"hass": CachedStates({"sensor.a": {"state": "1", "last_updated": "2024-01-01T00:00:00+00:00"}, "sensor.b": {"state": "1"}})})
    start = 1704067200.0
    self.assertEqual(readers.get_float("sensor.a", max_age=60, now=start + 30), 1.0)
    self.assertIsNone(readers.get_float("sensor.a", max_age=60, now=start + 90))
    self.assertIsNone(readers.get_float("sensor.b", max_age=60, now=start))
    self.assertEqual(readers.get_float("sensor.b"), 1.0)


class HomeAssistantClientTests(unittest.TestCase):
  """Verify Home Assistant client validation, cached state access, and structured errors."""

  def test_validates_url_and_entity_ids(self) -> None:
    """Verify invalid server URLs and entity identifiers are rejected before use."""
    engine = Engine(ProjectStore.default(tempfile.mkdtemp()))
    with self.assertRaises(ValueError):
      HomeAssistantClient(engine, "localhost:8123", "secret")
    client = HomeAssistantClient(engine, "http://localhost:8123", "secret")
    with self.assertRaises(ValueError):
      client.set_state("invalid", "on")

  def test_state_cache_and_service_validation(self) -> None:
    """Verify cached entity state is returned and cached entities are recognized as existing."""
    engine = Engine(ProjectStore.default(tempfile.mkdtemp()))
    client = HomeAssistantClient(engine, "http://localhost:8123", "secret")
    client._states["sensor.temp"] = {"entity_id": "sensor.temp", "state": "20", "attributes": {}}
    state = client.get_state("sensor.temp")
    assert state is not None
    self.assertEqual(state["state"], "20")
    self.assertTrue(client.entity_exists("sensor.temp"))

  def test_monitor_sensor_publishes_health_only_when_connected(self) -> None:
    """Verify the health hook writes apps, links and failed apps to the monitor sensor, and stays silent while disconnected."""
    engine = Engine(ProjectStore.default(tempfile.mkdtemp()))
    client = HomeAssistantClient(engine, "http://localhost:8123", "secret", monitor_sensor="binary_sensor.hassapps_py_status")
    written: list[tuple[str, Any, dict[str, Any]]] = []
    client.set_state = lambda entity, state, *, attributes=None, replace=False: written.append((entity, state, attributes))  # type: ignore[method-assign]
    engine.failed_apps["pws.py"] = "ValueError: boom"
    engine.link.expect("energy:cost", group="energy")
    engine.link.fail("energy:cost", "boom")
    snapshot = engine.health_snapshot(live=True)
    client._publish_monitor(engine, snapshot)
    self.assertEqual(written, [])
    client.connected = True
    client._publish_monitor(engine, snapshot)
    entity, state, attributes = written[0]
    self.assertEqual((entity, state), ("binary_sensor.hassapps_py_status", "on"))
    self.assertEqual(attributes["failed_apps"], [{"file": "pws.py", "error": "ValueError: boom"}])
    self.assertEqual(attributes["links_down"], 1)
    self.assertEqual(attributes["energy_down"], 1)
    self.assertEqual([row["name"] for row in attributes["energy"]], ["energy:cost"])
    self.assertNotIn("energy:cost", [row["name"] for row in attributes["links"]])
    with self.assertRaises(ValueError):
      HomeAssistantClient(engine, "http://localhost:8123", "secret", monitor_sensor="invalid")

  def test_watch_links_report_entity_state(self) -> None:
    """Verify the watch hook maps a missing entity, a wrong state, a stale update and a good state to link health."""
    engine = Engine(ProjectStore.default(tempfile.mkdtemp()))
    watch = [{"name": "rflink", "entity": "binary_sensor.rflink_gateway", "up": ["on"], "expect_every": 60.0}]
    client = HomeAssistantClient(engine, "http://localhost:8123", "secret", watch=watch)

    def status() -> tuple[str, str]:
      row = next(row for row in engine.link.snapshot() if row["name"] == "rflink")
      return row["status"], row["message"]

    client._check_watch(engine, {})
    self.assertEqual(status()[0], "unavailable")
    client.connected = True
    client._check_watch(engine, {})
    self.assertEqual(status(), ("fail", "entity binary_sensor.rflink_gateway not found"))
    client._states["binary_sensor.rflink_gateway"] = {"state": "off"}
    client._check_watch(engine, {})
    self.assertEqual(status(), ("fail", "state is off"))
    client._states["binary_sensor.rflink_gateway"] = {"state": "on", "last_updated": "2000-01-01T00:00:00+00:00"}
    client._check_watch(engine, {})
    self.assertEqual(status()[0], "fail")
    client._states["binary_sensor.rflink_gateway"] = {"state": "on"}
    client._check_watch(engine, {})
    self.assertEqual(status()[0], "ok")

  def test_hass_error_contains_code_and_message(self) -> None:
    """Verify HassError preserves its code and includes its message when formatted."""
    error = HassError("timeout", "request expired")
    self.assertEqual(error.code, "timeout")
    self.assertIn("request expired", str(error))


class HomeAssistantWebSocketTests(unittest.IsolatedAsyncioTestCase):
  """Verify the client handshake and commands against an in-process fake Home Assistant server."""

  async def test_monitor_command_runs_and_clears_helper(self) -> None:
    """Verify a value written to the monitor helper runs as a health command and the helper is then cleared."""
    engine = Engine(ProjectStore.default(tempfile.mkdtemp()))
    client = HomeAssistantClient(engine, "http://localhost:8123", "secret", monitor_command="input_text.hassapps_py_cmd")
    commands: list[str] = []
    cleared: list[tuple[str, dict[str, Any]]] = []

    async def health_command(text: str) -> None:
      commands.append(text)

    async def call_service(service: str, **data: Any) -> None:
      cleared.append((service, data))

    engine.health_command = health_command  # type: ignore[method-assign]
    client.call_service = call_service  # type: ignore[method-assign]
    new_state = {"entity_id": "input_text.hassapps_py_cmd", "state": "app1:restart", "attributes": {}}
    await client._on_event({"event_type": "state_changed", "data": {"entity_id": "input_text.hassapps_py_cmd", "old_state": None, "new_state": new_state}})
    await asyncio.gather(*client._tasks)
    self.assertEqual(commands, ["app1:restart"])
    self.assertEqual(cleared, [("input_text/set_value", {"entity_id": "input_text.hassapps_py_cmd", "value": ""})])

  async def test_services_proxy_calls_service_by_attribute(self) -> None:
    """Verify ``client.services.<domain>.<service>(**data)`` calls ``<domain>/<service>``."""
    client = HomeAssistantClient(Engine(ProjectStore.default(tempfile.mkdtemp())), "http://localhost:8123", "secret")
    calls: list[tuple[str, dict[str, Any]]] = []

    async def call_service(service: str, **data: Any) -> None:
      calls.append((service, data))

    client.call_service = call_service  # type: ignore[method-assign]
    await client.services.rflink.send_command(device_id="x", command="on")
    self.assertEqual(calls, [("rflink/send_command", {"device_id": "x", "command": "on"})])

  async def test_connects_and_calls_service_against_fake_server(self) -> None:
    """Verify the handshake completes, states and service definitions are cached, a service call and a raw command receive their result."""
    calls: list[dict[str, Any]] = []

    async def handler(socket: Any) -> None:
      await socket.send(json.dumps({"type": "auth_required"}))
      await socket.recv()
      await socket.send(json.dumps({"type": "auth_ok"}))
      async for raw in socket:
        message = json.loads(raw)
        results: dict[str, Any] = {
          "get_states": [{"entity_id": "sensor.temp", "state": "20", "attributes": {}}],
          "get_config": {},
          "get_services": {"light": {"turn_on": {}}},
          "config/area_registry/list": [{"area_id": "kitchen"}],
        }
        if message["type"] == "call_service":
          calls.append(message)
        await socket.send(json.dumps({"id": message["id"], "type": "result", "success": True, "result": results.get(message["type"])}))

    async with websockets.serve(handler, "127.0.0.1", 0) as server:
      port = server.sockets[0].getsockname()[1]
      engine = Engine(ProjectStore.default(tempfile.mkdtemp()))
      client = HomeAssistantClient(engine, f"http://127.0.0.1:{port}", "secret", timeout=2.0)
      client.start()
      try:
        async with asyncio.timeout(5):
          while not client.is_connected():  # noqa: ASYNC110
            await asyncio.sleep(0.02)
        self.assertTrue(client.entity_exists("sensor.temp"))
        self.assertEqual(client.service_defs(), {"light": {"turn_on": {}}})
        client.service_defs()["light"]["turn_on"]["changed"] = True
        self.assertEqual(client.service_defs(), {"light": {"turn_on": {}}})
        self.assertEqual(await client.call_ws({"type": "config/area_registry/list"}), [{"area_id": "kitchen"}])
        await client.call_service("input_text/set_value", entity_id="input_text.x", value="a")
      finally:
        await client.stop()
    self.assertEqual(calls[0]["domain"], "input_text")
    self.assertFalse(client.is_connected())


class HomeAssistantRestTests(unittest.IsolatedAsyncioTestCase):
  """Verify the REST calls against a local fake Home Assistant HTTP server, from the event loop and from a worker thread."""

  def setUp(self) -> None:
    """Start the fake REST server."""
    self.posts: list[dict[str, Any]] = []
    posts = self.posts

    class Handler(BaseHTTPRequestHandler):
      """Record state writes and echo them as Home Assistant does."""

      def do_POST(self) -> None:  # noqa: N802
        """Answer a state write."""
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        entity = self.path.rsplit("/", 1)[1]
        status = 500 if entity == "sensor.broken" else 200
        posts.append({"entity": entity, "auth": self.headers["Authorization"], **body})
        reply = json.dumps({"entity_id": entity, **body}).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

      def log_message(self, format: str, *args: object) -> None:
        """Silence request logging."""

    self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=self.server.serve_forever, daemon=True).start()

  def tearDown(self) -> None:
    """Stop the fake REST server."""
    self.server.shutdown()
    self.server.server_close()

  def _client(self, **options: Any) -> HomeAssistantClient:
    """Create a client for the fake server that uses the running loop without a WebSocket."""
    engine = Engine(ProjectStore.default(tempfile.mkdtemp()))
    client = HomeAssistantClient(engine, f"http://127.0.0.1:{self.server.server_address[1]}", "secret", timeout=2.0, **options)
    client._loop = asyncio.get_running_loop()
    return client

  async def test_loop_call_returns_task_and_writes_in_order_with_merged_attributes(self) -> None:
    """Verify writes from the event loop are sent in call order, merge attributes and update the cache."""
    client = self._client()
    first = client.set_state("sensor.a", 1, attributes={"x": 1})
    second = client.set_state("sensor.a", 2, attributes={"y": 2})
    self.assertIsInstance(first, asyncio.Task)
    await asyncio.gather(first, second)
    self.assertEqual([post["state"] for post in self.posts], ["1", "2"])
    self.assertEqual(self.posts[1]["attributes"], {"x": 1, "y": 2})
    self.assertEqual(self.posts[0]["auth"], "Bearer secret")
    cached = client.get_state("sensor.a")
    assert cached is not None
    self.assertEqual(cached["state"], "2")
    await client.stop()

  async def test_write_keeps_the_static_attributes_seen_in_home_assistant(self) -> None:
    """Verify a write sends the unit and classes again, also when the cache lost them or the write replaces."""
    client = self._client()
    package = {"entity_id": "sensor.s", "state": "1", "attributes": {"unit_of_measurement": "kW", "state_class": "measurement"}}
    await client._on_event({"event_type": "state_changed", "data": {"entity_id": "sensor.s", "old_state": None, "new_state": package}})
    # The cache now holds an answer without them, as after our own earlier write.
    client._states["sensor.s"] = {"entity_id": "sensor.s", "state": "2", "attributes": {}}
    await client.set_state("sensor.s", 3, attributes={"x": 1})
    await client.set_state("sensor.s", 4, replace=True)
    self.assertEqual(self.posts[0]["attributes"], {"unit_of_measurement": "kW", "state_class": "measurement", "x": 1})
    self.assertEqual(self.posts[1]["attributes"], {"unit_of_measurement": "kW", "state_class": "measurement"})
    await client.stop()

  async def test_worker_thread_call_blocks_for_the_result(self) -> None:
    """Verify a call from a worker thread returns the Home Assistant answer and raises HassError on a failure."""
    client = self._client()
    result = await asyncio.to_thread(client.set_state, "sensor.b", 5)
    self.assertEqual(result["state"], "5")
    with self.assertRaises(HassError) as failed:
      await asyncio.to_thread(client.set_state, "sensor.broken", 1)
    self.assertEqual(failed.exception.code, "500")
    await client.stop()

  async def test_unawaited_failure_is_logged_and_queue_is_bounded(self) -> None:
    """Verify a failed task that nobody awaits is logged, and requests beyond max_pending are refused."""
    client = self._client(max_pending=2)
    with self.assertLogs("hassapps.hass", "WARNING") as logs:
      client.set_state("sensor.broken", 1)
      client.set_state("sensor.c", 1)
      with self.assertRaises(HassError) as refused:
        client.set_state("sensor.d", 1)
      self.assertEqual(refused.exception.code, "queue_full")
      await asyncio.sleep(0.5)
    self.assertTrue(any("request failed" in line for line in logs.output))
    await client.stop()

  async def test_unstarted_client_refuses_requests(self) -> None:
    """Verify a request before start raises HassError instead of hanging."""
    engine = Engine(ProjectStore.default(tempfile.mkdtemp()))
    client = HomeAssistantClient(engine, "http://localhost:8123", "secret")
    with self.assertRaises(HassError):
      client.set_state("sensor.x", 1)


if __name__ == "__main__":
  unittest.main()
