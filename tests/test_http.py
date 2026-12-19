"""HTTP integration tests.

Verify JSON endpoint event publication, unknown-route rejection, and HTTP method and response decoding using a local listener and standard-library clients.
"""

import asyncio
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
from core import Engine, ProjectStore
from integrations.http_call import fetch_http, http_call, request, start_from_config
from integrations.http_call.http_call import _decode
from integrations.http_listen import HttpListenServer
from modules.steps.steps_base import PipelineState, PipelineStop, StopType


class HttpTests(unittest.IsolatedAsyncioTestCase):
  """Verify HTTP listener behavior and outbound request decoding validation."""

  async def test_listener_publishes_json_endpoint_event(self) -> None:
    """Verify a JSON POST receives HTTP 200 and publishes the endpoint event payload."""
    engine = Engine(ProjectStore.default(Path(tempfile.mkdtemp())))
    server = HttpListenServer(engine, "127.0.0.1", 0)
    server.add_endpoint("test", path="test")
    await server._bind()
    port = server.bound_port
    request_url = f"http://127.0.0.1:{port}/test"
    payload = json.dumps({"value": 4}).encode()
    req = urllib.request.Request(request_url, data=payload, method="POST", headers={"Content-Type": "application/json"})

    def send() -> int:
      """Send the JSON request and return its HTTP status."""
      with urllib.request.urlopen(req) as response:
        return response.status

    self.assertEqual(await asyncio.to_thread(send), 200)
    event = await asyncio.wait_for(engine._events.get(), 1)
    assert event is not None
    self.assertEqual(event.name, "http_test")
    self.assertEqual(event.data["value"], 4)
    await server.stop()

  async def test_listener_rejects_unknown_route(self) -> None:
    """Verify a POST to an unregistered listener route returns an HTTP error."""
    engine = Engine(ProjectStore.default(Path(tempfile.mkdtemp())))
    server = HttpListenServer(engine, "127.0.0.1", 0)
    await server._bind()
    port = server.bound_port
    req = urllib.request.Request(f"http://127.0.0.1:{port}/missing", data=b"x", method="POST")

    def send() -> None:
      """Send the unknown-route request and propagate its HTTP error."""
      try:
        with urllib.request.urlopen(req):
          pass
      except urllib.error.HTTPError as error:
        error.close()
        raise

    with self.assertRaises(urllib.error.HTTPError):
      await asyncio.to_thread(send)
    await server.stop()

  async def test_listener_enforces_token_and_body_limit(self) -> None:
    """Verify a wrong token gets 401, a body above max_body gets 413, and a correct request is accepted."""
    engine = Engine(ProjectStore.default(Path(tempfile.mkdtemp())))
    server = HttpListenServer(engine, "127.0.0.1", 0, max_body=100)
    server.add_endpoint("secure", path="secure", token="abc")
    await server._bind()
    url = f"http://127.0.0.1:{server.bound_port}/secure"
    async with httpx.AsyncClient() as client:
      bad = await client.post(url, params={"token": "x"}, json={"v": 1})
      big = await client.post(url, params={"token": "abc"}, json={"v": "x" * 500})
      good = await client.post(url, params={"token": "abc"}, json={"v": 1})
    self.assertEqual((bad.status_code, big.status_code, good.status_code), (401, 413, 200))
    await server.stop()

  async def test_http_call_decodes_json_and_rejects_bad_method(self) -> None:
    """Verify JSON response decoding succeeds and unsupported TRACE requests are rejected."""
    self.assertEqual(_decode('{"value": 4}'), ({"value": 4}, True))
    with self.assertRaises(ValueError):
      await request("TRACE", "http://127.0.0.1")

  async def test_fetch_http_step_sets_state_and_stops_on_failure(self) -> None:
    """Verify fetch_http stores a decoded response, rejects unaccepted payloads, and stops on request errors."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _JsonHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
      url = f"http://127.0.0.1:{server.server_address[1]}/"
      state = PipelineState(None)
      await fetch_http(url=url, state=state, timeout=2)
      self.assertEqual(state.data, {"value": 4})
      self.assertEqual(state.buffer, {"value": 4})
      self.assertTrue(state.state["is_json"])
      with self.assertRaises(PipelineStop) as rejected:
        await fetch_http(url=url, state=state, timeout=2, accept=lambda payload: False, stop_type=StopType.SOFT)
      self.assertEqual(rejected.exception.stop_type, StopType.SOFT)
    finally:
      server.shutdown()
      server.server_close()
    with self.assertRaises(PipelineStop) as failed:
      await fetch_http(url=url, state=state, timeout=1, fail_after=0)
    self.assertIn("HTTP request failed", failed.exception.message)

  async def test_request_retries_transient_get_and_limits_size(self) -> None:
    """Verify a GET is retried after a 503, a 404 is not retried, and an oversized body is rejected."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FlakyHandler)
    _FlakyHandler.hits = 0
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
      base = f"http://127.0.0.1:{server.server_address[1]}"
      attempts: list[int] = []
      result = await request("GET", base + "/flaky", retries=2, retry_delay=0.01, attempts=attempts)
      self.assertEqual((result.data, attempts), ({"value": 4}, [2]))
      with self.assertRaises(httpx.HTTPStatusError):
        await request("GET", base + "/missing", retries=2, retry_delay=0.01)
      with self.assertRaisesRegex(ValueError, "larger"):
        await request("GET", base + "/ok", max_bytes=5)
      engine_paths = {"app_dir": "apps", "integration_dir": "integrations", "module_dir": "modules"}
      config = {"engine": engine_paths, "integrations": {"http_call": {"max_response_bytes": 5}}}
      store = ProjectStore.from_config(Path(tempfile.mkdtemp()), config, {})
      start_from_config(Engine(store), store)
      with self.assertRaisesRegex(ValueError, "larger"):
        await request("GET", base + "/ok")
    finally:
      http_call._max_response_bytes = http_call.MAX_RESPONSE_BYTES
      server.shutdown()
      server.server_close()


class _FlakyHandler(BaseHTTPRequestHandler):
  """Answer 503 on the first call of /flaky, 404 for /missing, and JSON otherwise."""

  hits = 0

  def do_GET(self) -> None:  # noqa: N802
    """Send the planned response."""
    body = b'{"value": 4}'
    status = 200
    if self.path == "/missing":
      status = 404
    elif self.path == "/flaky":
      type(self).hits += 1
      status = 503 if type(self).hits == 1 else 200
    self.send_response(status)
    self.send_header("Content-Length", str(len(body)))
    self.end_headers()
    self.wfile.write(body)

  def log_message(self, format: str, *args: object) -> None:
    """Silence request logging."""


class _JsonHandler(BaseHTTPRequestHandler):
  """Answer every GET with a small JSON document."""

  def do_GET(self) -> None:  # noqa: N802
    """Send the JSON response."""
    body = b'{"value": 4}'
    self.send_response(200)
    self.send_header("Content-Length", str(len(body)))
    self.end_headers()
    self.wfile.write(body)

  def log_message(self, format: str, *args: object) -> None:
    """Silence request logging."""


if __name__ == "__main__":
  unittest.main()
