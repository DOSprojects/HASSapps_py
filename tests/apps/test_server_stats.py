"""Server statistics application tests.

Verify host metric parsing, Docker row calculation and sensor publishing with a fake Docker client and a fake ``/proc`` directory.
"""

import logging
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any


def _load() -> Any:
  """Load the server statistics module from the project apps directory.

  Returns:
    Any: Loaded module.
  """
  path = Path(__file__).parents[2] / "project" / "apps" / "a_nosort" / "server_stats.py"
  spec = spec_from_file_location("server_stats_app", path)
  assert spec and spec.loader
  module = module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


stats_app = _load()
STARTED = (datetime.now(UTC) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%S.000000000Z")


class FakeHass:
  """Record Home Assistant states and attributes."""
  entity_domains = "*"

  def __init__(self) -> None:
    self.states: dict[str, Any] = {}
    self.attrs: dict[str, dict[str, Any]] = {}

  def set_state(self, entity: str, value: Any, *, attributes: dict[str, Any] | None = None, replace: bool = False) -> None:
    """Record one entity.

    Args:
      entity (str): Entity ID.
      value (Any): State value.
      attributes (dict[str, Any] | None): Attributes.
      replace (bool): Ignored.
    """
    self.states[entity] = value
    self.attrs[entity] = attributes or {}

  def get_state(self, entity: str) -> dict[str, Any] | None:
    """Return the recorded state.

    Args:
      entity (str): Entity ID.

    Returns:
      dict[str, Any] | None: State mapping, or None when unknown.
    """
    return {"state": self.states[entity]} if entity in self.states else None


class FakeDocker:
  """Answer Docker API requests with canned documents; the CPU counters increase on each stats request."""

  def __init__(self) -> None:
    self.down = False
    self.runs = 0

  def __call__(self, url: str, path: str) -> Any:
    """Return the document for a request path.

    Args:
      url (str): Docker URL, not used.
      path (str): Request path.

    Returns:
      Any: Canned JSON document.

    Raises:
      OSError: The fake Docker is down.
    """
    if self.down:
      raise OSError("docker down")
    if path == "/containers/json?all=1":
      return [
        {"Id": "a1", "Names": ["/web"], "State": "running"},
        {"Id": "b2", "Names": ["/old"], "State": "exited"},
        {"Id": "c3", "Names": ["/bad"], "State": "running"},
      ]
    if path == "/containers/a1/json":
      return {"RestartCount": 2, "State": {"StartedAt": STARTED, "Health": {"Status": "healthy"}}}
    if path == "/containers/b2/json":
      return {"RestartCount": 0, "State": {}}
    if path == "/containers/c3/json":
      raise OSError("inspect failed")
    if path.startswith("/containers/a1/stats"):
      self.runs += 1
      return {
        "cpu_stats": {"cpu_usage": {"total_usage": 100 * self.runs}, "system_cpu_usage": 1000 * self.runs, "online_cpus": 2},
        "memory_stats": {"usage": 104857600, "limit": 1048576000},
        "networks": {"eth0": {        "rx_bytes": 921600 * self.runs, "tx_bytes": 92160 * self.runs}},
                "blkio_stats": {"io_service_bytes_recursive": [{"op": "Read", "value": 460800 * self.runs}, {"op": "Write", "value": 9 * self.runs}]},
      }
    raise AssertionError(path)


def _app(proc: str, docker: FakeDocker) -> tuple[Any, FakeHass]:
  """Create a fake application.

  Args:
    proc (str): Fake ``/proc`` directory.
    docker (FakeDocker): Fake Docker client.

  Returns:
    tuple[Any, FakeHass]: The application and its Home Assistant client.
  """
  hass = FakeHass()
  settings = {**stats_app.AppServerStats.app_config().settings, "interval_stats": 900, "log_every": 2}
  config = type("Config", (), {"settings": settings})()
  state = {"hass": hass, "docker_get": docker, "proc_root": proc, "cpu_prev": {}, "io_prev": {}, "log_run": 0}
  ctx = type("Ctx", (), {"state": state, "config": config, "logger": logging.getLogger("test_server_stats")})()
  app = stats_app.AppServerStats.__new__(stats_app.AppServerStats)
  app.ctx = ctx
  return app, hass


class ServerStatsTests(unittest.TestCase):
  """Verify host metrics, Docker rows and publishing."""

  def setUp(self) -> None:
    self._tmp = tempfile.TemporaryDirectory()
    self.proc = Path(self._tmp.name)
    (self.proc / "meminfo").write_text("MemTotal: 2097152 kB\nMemAvailable: 1048576 kB\nMemFree: 524288 kB\nSwapFree: 0 kB\nSwapTotal: 0 kB\nOther: 1 kB\n")
    (self.proc / "uptime").write_text("172800.55 100.0\n")
    (self.proc / "loadavg").write_text("0.512 0.25 0.1 1/100 123\n")
    logging.disable(logging.CRITICAL)

  def tearDown(self) -> None:
    self._tmp.cleanup()
    logging.disable(logging.NOTSET)

  def test_host_metrics(self) -> None:
    """Verify memory in MB, uptime in days and the load averages."""
    app, _ = _app(str(self.proc), FakeDocker())
    host = stats_app.AppServerStats._host_metrics(app)
    self.assertEqual(host["mem"]["mem_total"], 2048.0)
    self.assertEqual(host["mem"]["mem_used"], 1024.0)
    self.assertEqual(host["uptime"]["uptime"], 2.0)
    self.assertEqual(host["cpu"], {"load1": 0.51, "load5": 0.25, "load15": 0.1})

  def test_stats_publish_rows_and_deltas(self) -> None:
    """Verify rows, icons, CPU and I/O deltas on the second run, and that a failing container is skipped."""
    docker = FakeDocker()
    app, hass = _app(str(self.proc), docker)
    stats_app.AppServerStats.on_stats(app, {})
    self.assertEqual(hass.states["sensor.server_stats"], 1)
    rows = hass.attrs["sensor.server_stats"]["containers_rows"]
    self.assertEqual([row["name"] for row in rows], ["web", "old"])
    self.assertEqual((rows[0]["status"], rows[0]["health"], rows[1]["health"]), ("▶", "✔", "-"))
    self.assertEqual((rows[0]["restarts"], rows[0]["cpu"], rows[0]["mem"], rows[0]["mem_pct"]), (2, 0.0, 100.0, 10.0))
    self.assertAlmostEqual(rows[0]["uptime"], 2.0, delta=0.1)
    self.assertEqual(hass.states["sensor.server_cpu_load"], 0.1)
    self.assertEqual(hass.attrs["sensor.server_cpu_load"], {"load1": 0.51, "load5": 0.25})
    self.assertEqual(hass.attrs["sensor.server_stats"]["host_mem_used"], 1024.0)
    stats_app.AppServerStats.on_stats(app, {})
    row = hass.attrs["sensor.server_stats"]["containers_rows"][0]
    self.assertEqual((row["cpu"], row["net_rx"], row["net_tx"], row["blk_r"], row["blk_w"]), (20.0, 1.0, 0.1, 0.5, 0.0))

  def test_docker_failure_publishes_host_only(self) -> None:
    """Verify an unavailable Docker API still publishes zero containers and the host values."""
    docker = FakeDocker()
    docker.down = True
    app, hass = _app(str(self.proc), docker)
    stats_app.AppServerStats.on_stats(app, {})
    self.assertEqual(hass.states["sensor.server_stats"], 0)
    self.assertEqual(hass.attrs["sensor.server_stats"]["host_load1"], 0.51)

  def test_missing_proc_is_logged_not_raised(self) -> None:
    """Verify a missing ``/proc`` directory publishes nothing instead of failing the callback."""
    app, hass = _app(str(self.proc / "nope"), FakeDocker())
    stats_app.AppServerStats.on_cpu_load(app, {})
    stats_app.AppServerStats.on_stats(app, {})
    self.assertEqual(hass.states, {})


if __name__ == "__main__":
  unittest.main()
