"""Tests for the Docker API client of the server stats app, against a local HTTP server."""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

_path = Path(__file__).parents[1] / "project" / "apps" / "a_nosort" / "server_stats.py"
_spec = spec_from_file_location("server_stats_docker", _path)
assert _spec and _spec.loader
server_stats = module_from_spec(_spec)
_spec.loader.exec_module(server_stats)


class _Handler(BaseHTTPRequestHandler):
  """Answer the Docker API paths used by the tests."""

  def do_GET(self) -> None:  # noqa: N802
    """Return a JSON list, an error status, or an oversized body."""
    if self.path == "/missing":
      self.send_response(404)
      self.send_header("Content-Length", "0")
      self.end_headers()
      return
    body = json.dumps([{"Id": "abc"}]).encode() if self.path == "/containers/json?all=1" else b"x" * 2048
    self.send_response(200)
    self.send_header("Content-Length", str(len(body)))
    self.end_headers()
    self.wfile.write(body)

  def log_message(self, format: str, *args: object) -> None:
    """Silence request logging."""


class DockerGetTests(unittest.TestCase):
  """Verify decoding, status errors, the size cap and URL validation."""

  def setUp(self) -> None:
    """Start the fake Docker API."""
    self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=self.server.serve_forever, daemon=True).start()
    self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

  def tearDown(self) -> None:
    """Stop the fake Docker API."""
    self.server.shutdown()
    self.server.server_close()

  def test_decodes_json(self) -> None:
    """Verify a 200 JSON answer is decoded."""
    self.assertEqual(server_stats.AppServerStats.docker_get(self.url, "/containers/json?all=1"), [{"Id": "abc"}])

  def test_error_status_and_size_cap_raise_value_error(self) -> None:
    """Verify a non-200 status and an oversized answer raise ValueError."""
    with self.assertRaises(ValueError):
      server_stats.AppServerStats.docker_get(self.url, "/missing")
    original = server_stats.MAX_RESPONSE
    server_stats.MAX_RESPONSE = 100
    try:
      with self.assertRaises(ValueError):
        server_stats.AppServerStats.docker_get(self.url, "/big")
    finally:
      server_stats.MAX_RESPONSE = original

  def test_unreachable_host_raises_os_error_and_bad_scheme_value_error(self) -> None:
    """Verify a refused connection raises OSError and an unknown scheme raises ValueError."""
    self.server.shutdown()
    with self.assertRaises(OSError):
      server_stats.AppServerStats.docker_get(self.url, "/containers/json")
    with self.assertRaises(ValueError):
      server_stats.AppServerStats.docker_get("ftp://x", "/")


if __name__ == "__main__":
  unittest.main()
