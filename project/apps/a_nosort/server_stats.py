"""Server stats: Docker and host statistics application.

Reads host memory, uptime, load and selected physical disks from ``/proc``, then queries the Docker Engine API for container status, health,
restart count, CPU, memory, network and block-I/O metrics. Timer callbacks run in the worker pool and publish summary sensors and periodic
log records. Docker socket access must be provided by the container runtime.

Public API:

  - ``AppServerStats``: collects and publishes the statistics:

    - ``on_cpu_load(data)``: publish the 15 minute load average with the 1 and 5 minute averages as attributes
    - ``on_stats(data)``: collect and publish the host and container statistics
    - ``docker_get(url, path)``: get and decode a JSON answer from the Docker API

Settings:

  - ``docker_url``: the Docker API, ``unix://`` for a socket or ``http://`` and ``https://`` (default ``unix:///var/run/docker.sock``).
  - ``interval_stats``: seconds between two statistics runs (default 900); also the period of the network and block-I/O rates (in kB/s, 1 kB = 1024 bytes).
  - ``interval_cpu_load``: seconds between two CPU load runs (default 60).
  - ``log_every``: the number of statistics runs per log record (default 100).
  - ``hass_sensor_stats`` and ``hass_sensor_cpu_load``: the sensors (defaults ``sensor.server_stats`` and ``sensor.server_cpu_load``).
  - ``disk_fstypes`` and ``disk_device_prefixes``: select the reported disks (defaults ``["ext4"]`` and ``["/dev/sd"]``).
  - ``meminfo_fields``: maps the ``/proc/meminfo`` keys to names (default ``MemTotal``, ``MemAvailable``, ``MemFree``, ``SwapFree`` and ``SwapTotal``).

Events:

  - ``sensor.server_stats``, written: the state is the number of running containers. The attributes are ``containers_rows`` (one row per container with name, status,
    health, restarts, uptime, CPU, memory and I/O rates) and the ``host_*`` values for memory (MB), uptime (days), load averages and disks (GB).
  - ``sensor.server_cpu_load``, written: the state is the 15 minute load average; the attributes are ``load1`` and ``load5``.

Behavior:

  - The CPU load timer has offset 7 and the statistics timer offset 5. Both callbacks are plain functions, so they run in the worker pool.
  - The Docker API is read with a timeout of 10 seconds and an answer is limited to 16 MiB; a container that fails is logged and skipped.
  - When the Docker API is unavailable the host metrics are published alone; when the host metrics are unavailable the run is logged and nothing is published.
  - The CPU percentage and the I/O rates are deltas since the previous run, so the first run gives no CPU value.
  - The Docker client and the ``/proc`` directory can be replaced before start through ``state["docker_get"]`` and ``state["proc_root"]``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

# OWN MODULES
from core import App, AppConfig, TrigEvery
from modules.steps import steps_base, steps_entities
from modules.steps.steps_base import PipelineState

# =============================================================================
# GLOBALS
# =============================================================================
STATUS_ICONS = {"running": "▶", "created": "○", "paused": "⏸", "restarting": "↻", "removing": "🗑", "exited": "■", "dead": "✘"}
HEALTH_ICONS = {"healthy": "✔", "unhealthy": "✘", "starting": "…", "none": "-"}
DOCKER_TIMEOUT = 10.0
MAX_RESPONSE = 16 * 1024 * 1024

DockerGet = Callable[[str, str], Any]


# =============================================================================
# APP CLASS
# =============================================================================
class AppServerStats(App):
  """Publish Docker and host statistics."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and settings.

    Settings: ``docker_url``; ``interval_stats`` and ``interval_cpu_load`` in seconds; ``log_every`` stats runs per log record; the sensors;
    ``disk_fstypes`` and ``disk_device_prefixes`` selecting the reported disks; ``meminfo_fields`` mapping ``/proc/meminfo`` keys to names.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(
      log_file="/applog/docker.log",
      log_level="INFO",
      settings={
        "docker_url": "unix:///var/run/docker.sock",
        "interval_stats": 900,
        "log_every": 100,
        "interval_cpu_load": 60,
        "hass_sensor_stats": "sensor.server_stats",
        "hass_sensor_cpu_load": "sensor.server_cpu_load",
        "disk_fstypes": ["ext4"],
        "disk_device_prefixes": ["/dev/sd"],
        "meminfo_fields": {"MemTotal": "total", "MemAvailable": "available", "MemFree": "free", "SwapFree": "swap_free", "SwapTotal": "swap_total"},
      },
    )

  def initialize(self) -> None:
    """Prepare the CPU and I/O delta state and register the CPU load timer and the statistics timer.

    ``state["docker_get"]`` and ``state["proc_root"]`` may be set before start to replace the Docker client and the ``/proc`` directory.
    """
    state = self.ctx.state
    state.setdefault("docker_get", AppServerStats.docker_get)
    state.setdefault("proc_root", "/proc")
    state["cpu_prev"] = {}
    state["io_prev"] = {}
    state["log_run"] = 0
    settings = self.ctx.config.settings
    self.add_handle("cpu_load", TrigEvery(7, settings["interval_cpu_load"]), AppServerStats.on_cpu_load)
    self.add_handle("stats", TrigEvery(5, settings["interval_stats"]), AppServerStats.on_stats)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def on_cpu_load(self, _: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Publish the 15 minute load average with the 1 and 5 minute averages as attributes.

    Args:
      _ (dict[str, Any]): Timer data, not used.
    """
    try:
      host = self._host_metrics()
    except OSError as error:
      self.logger.warning("Host metrics unavailable: %s", error)
      return
    self.logger.debug("cpu_load: host=%s", host)
    self._publish_cpu_load(host)

  def on_stats(self, _: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Collect and publish the host and container statistics, and log them every ``log_every`` runs.

    The host metrics are published alone when the Docker API is unavailable.

    Args:
      _ (dict[str, Any]): Timer data, not used.
    """
    try:
      host = self._host_metrics()
    except OSError as error:
      self.logger.warning("Host metrics unavailable: %s", error)
      return
    try:
      rows = self._container_rows()
    except (OSError, ValueError, TypeError, AttributeError) as error:
      self.logger.warning("Docker API unavailable; publishing host metrics only: %s", error)
      rows = []
    state = self.ctx.state
    self.logger.debug("stats: host=%s containers=%d %s", host, len(rows), [row["name"] for row in rows])
    state["log_run"] += 1
    if state["log_run"] % self.ctx.config.settings["log_every"] == 1:
      self.logger.info("Server stats host=%s containers=%s", host, rows)
    self._publish(host, rows)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _host_metrics(self) -> dict[str, dict[str, Any]]:
    """Read the host memory, uptime, load average and the configured disks.

    Returns:
      dict[str, dict[str, Any]]: ``mem`` (MB), ``uptime`` (``{"uptime": days}``), ``cpu`` (load averages) and ``disk`` (by device, GB).

    Raises:
      OSError: A ``/proc`` file is not readable.
    """
    settings = self.ctx.config.settings
    proc = Path(self.ctx.state["proc_root"])
    fields = settings["meminfo_fields"]
    mem: dict[str, Any] = {}
    for line in (proc / "meminfo").read_text(encoding="utf-8").splitlines():
      key, separator, value = line.partition(":")
      if separator and key in fields:
        mem[f"mem_{fields[key]}"] = round(float(value.split()[0]) / 1024, 1)
    if "mem_total" in mem and "mem_available" in mem:
      mem["mem_used"] = round(mem["mem_total"] - mem["mem_available"], 1)
    uptime = round(float((proc / "uptime").read_text(encoding="utf-8").split()[0]) / 86400, 1)
    loads = [float(item) for item in (proc / "loadavg").read_text(encoding="utf-8").split()[:3]]
    cpu = {"load1": round(loads[0], 2), "load5": round(loads[1], 2), "load15": round(loads[2], 2)}
    return {"mem": mem, "uptime": {"uptime": uptime}, "cpu": cpu, "disk": self._disks(proc)}

  def _disks(self, proc: Path) -> dict[str, Any]:
    """Read the size of the mounted disks selected by device prefix and file system type.

    Args:
      proc (Path): The ``/proc`` directory.

    Returns:
      dict[str, Any]: Disk values in GB by device; empty when the platform has no ``statvfs``.
    """
    settings = self.ctx.config.settings
    disks: dict[str, Any] = {}
    statvfs = getattr(os, "statvfs", None)
    mounts = proc / "mounts"
    if statvfs is None or not mounts.exists():
      return disks
    for line in mounts.read_text(encoding="utf-8").splitlines():
      parts = line.split()
      if len(parts) < 3:
        continue
      source, path, fstype = parts[:3]
      if not source.startswith(tuple(settings["disk_device_prefixes"])) or fstype not in settings["disk_fstypes"]:
        continue
      try:
        stat = statvfs(path)
      except OSError as error:
        self.logger.warning("Disk %s not readable: %s", path, error)
        continue
      total = stat.f_blocks * stat.f_frsize
      free = stat.f_bavail * stat.f_frsize
      used = total - stat.f_bfree * stat.f_frsize
      disks[source] = {
        "name": Path(source).name,
        "filesystem": fstype,
        "total": round(total / 1e9, 2),
        "used": round(used / 1e9, 2),
        "free": round(free / 1e9, 2),
        "used_pct": 0.0 if total == 0 else round(used / (used + free) * 100, 1),
      }
    return disks

  def _running_metrics(self, container_id: str, row: dict[str, Any], inspect: dict[str, Any]) -> None:
    """Fill the uptime, CPU, memory and I/O rates of a running container.

    Args:
      container_id (str): Container id.
      row (dict[str, Any]): Row to update.
      inspect (dict[str, Any]): Docker inspect document of the container.
    """
    state = self.ctx.state
    settings = self.ctx.config.settings
    get: DockerGet = state["docker_get"]
    started = str((inspect.get("State") or {}).get("StartedAt", ""))
    if len(started) >= 19:
      started_time = datetime.strptime(started[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)
      row["uptime"] = round((datetime.now(UTC) - started_time).total_seconds() / 86400, 1)
    stats = get(settings["docker_url"], f"/containers/{container_id}/stats?stream=false&one-shot=true")
    cpu = stats.get("cpu_stats") or {}
    total = int((cpu.get("cpu_usage") or {}).get("total_usage", 0))
    system = int(cpu.get("system_cpu_usage", 0))
    previous = state["cpu_prev"].get(container_id)
    if previous is not None and total > previous[0] and system > previous[1]:
      row["cpu"] = round((total - previous[0]) / (system - previous[1]) * int(cpu.get("online_cpus", 1)) * 100, 2)
    state["cpu_prev"][container_id] = (total, system)
    memory = stats.get("memory_stats") or {}
    usage = int(memory.get("usage", 0))
    limit = int(memory.get("limit", 0))
    row["mem"] = round(usage / 1048576, 1)
    if limit > 0:
      row["mem_pct"] = round(usage / limit * 100, 1)
    networks = (stats.get("networks") or {}).values()
    counters = (
      sum(int(network.get("rx_bytes", 0)) for network in networks),
      sum(int(network.get("tx_bytes", 0)) for network in networks),
      AppServerStats._sum_blkio(stats, "read"),
      AppServerStats._sum_blkio(stats, "write"),
    )
    previous_io = state["io_prev"].get(container_id, counters)
    for key, now, before in zip(("net_rx", "net_tx", "blk_r", "blk_w"), counters, previous_io, strict=True):
      row[key] = round(max(now - before, 0) / 1024 / settings["interval_stats"], 2)
    state["io_prev"][container_id] = counters

  def _container_rows(self) -> list[dict[str, Any]]:
    """Query the Docker API for every container: status, health, restarts, uptime, CPU, memory and I/O rates since the previous run.

    A container that fails is logged and skipped.

    Returns:
      list[dict[str, Any]]: One row per container.

    Raises:
      OSError: The container list is not available.
    """
    settings = self.ctx.config.settings
    get: DockerGet = self.ctx.state["docker_get"]
    rows: list[dict[str, Any]] = []
    for container in get(settings["docker_url"], "/containers/json?all=1"):
      container_id = str(container.get("Id", ""))
      try:
        inspect = get(settings["docker_url"], f"/containers/{container_id}/json")
        status = str(container.get("State", "unknown"))
        health = (inspect.get("State") or {}).get("Health")
        names = container.get("Names") or [container_id]
        row: dict[str, Any] = {
          "name": str(names[0]).lstrip("/"),
          "status": status,
          "health": "none" if health is None else str(health.get("Status", "none")),
          "restarts": int(inspect.get("RestartCount", 0)),
          "uptime": 0.0,
          "cpu": 0.0,
          "mem": 0.0,
          "mem_pct": 0.0,
          "net_rx": 0.0,
          "net_tx": 0.0,
          "blk_r": 0.0,
          "blk_w": 0.0,
        }
        if status == "running":
          self._running_metrics(container_id, row, inspect)
        rows.append(row)
      except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        self.logger.warning("Docker container stats failed: container=%s reason=%s", container_id, error)
    return rows

  def _publish_sensor(self, entity: str, value: Any, attrs: dict[str, Any], trig: str) -> None:
    """Write a value and its attributes to a Home Assistant sensor.

    Args:
      entity (str): Sensor entity id.
      value (Any): Sensor state.
      attrs (dict[str, Any]): Sensor attributes.
      trig (str): Name of the run, used in log lines.
    """
    state = PipelineState.init_pipeline(self, {"state": value, "attr": attrs}, trigger=trig)
    with steps_base.section(state, log=True):
      steps_entities.set_sensor_attr(state, entity_id=entity)

  def _publish_cpu_load(self, host: dict[str, dict[str, Any]]) -> None:
    """Publish the 15 minute load average with the 1 and 5 minute averages as attributes.

    Args:
      host (dict[str, dict[str, Any]]): Result of ``_host_metrics``.
    """
    cpu = host["cpu"]
    self._publish_sensor(self.ctx.config.settings["hass_sensor_cpu_load"], cpu["load15"], {"load1": cpu["load1"], "load5": cpu["load5"]}, "cpu_load")

  def _publish(self, host: dict[str, dict[str, Any]], rows: list[dict[str, Any]]) -> None:
    """Publish the number of running containers with the host and container details as attributes, and the CPU load.

    Args:
      host (dict[str, dict[str, Any]]): Result of ``_host_metrics``.
      rows (list[dict[str, Any]]): Result of ``_container_rows``.
    """
    running = sum(1 for row in rows if row["status"] == "running")
    display = [{**row, "status": STATUS_ICONS.get(row["status"], "?"), "health": HEALTH_ICONS.get(row["health"], "?")} for row in rows]
    attrs: dict[str, Any] = {"containers_rows": display}
    for group in host.values():
      for key, value in group.items():
        attrs[f"host_{key}"] = value
    self._publish_sensor(self.ctx.config.settings["hass_sensor_stats"], running, attrs, "stats")
    self._publish_cpu_load(host)

  @staticmethod
  def _sum_blkio(stats: dict[str, Any], op: str) -> int:
    """Sum the block-I/O bytes of one operation.

    Args:
      stats (dict[str, Any]): Docker stats document.
      op (str): ``read`` or ``write``.

    Returns:
      int: Total bytes.
    """
    blocks = (stats.get("blkio_stats") or {}).get("io_service_bytes_recursive") or []
    return sum(int(block.get("value", 0)) for block in blocks if str(block.get("op", "")).lower() == op)

  @staticmethod
  def docker_get(url: str, path: str) -> Any:
    """Get and decode a JSON answer from the Docker API, over a Unix socket for ``unix://`` URLs and over HTTP otherwise.

    Blocking: the timer callbacks of this app run in the worker pool.

    Args:
      url (str): Docker API URL.
      path (str): Request path, for example ``/containers/json?all=1``.

    Returns:
      Any: Decoded JSON document.

    Raises:
      OSError: The connection failed or timed out.
      ValueError: The answer is not valid JSON, is too large, or has an error status.
    """
    if url.startswith("unix://"):
      transport: httpx.BaseTransport | None = httpx.HTTPTransport(uds=url[7:])
      base = "http://docker"
    elif url.startswith(("http://", "https://")):
      transport = None
      base = url.rstrip("/")
    else:
      raise ValueError("Docker URL must start with unix://, http:// or https://")
    try:
      with httpx.Client(transport=transport, timeout=DOCKER_TIMEOUT) as client, client.stream("GET", base + path) as response:
        if response.status_code != 200:
          raise ValueError(f"Docker API returned status {response.status_code} for {path}")
        body = bytearray()
        for chunk in response.iter_bytes():
          body += chunk
          if len(body) > MAX_RESPONSE:
            raise ValueError(f"Docker API answer for {path} exceeds {MAX_RESPONSE} bytes")
    except httpx.HTTPError as error:
      raise OSError(f"Docker API request failed for {path}: {error}") from error
    return json.loads(body)
