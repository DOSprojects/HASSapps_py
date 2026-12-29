"""
Benchmark the HASSapps_PY runtime on the local machine.

Measures startup time, memory, timer drift, callback latency, event throughput, queue drops, behavior during blocked
synchronous I/O, and restart and shutdown time. Everything runs against the real engine with synthetic apps, so no
Home Assistant, MQTT, or network is needed. Run it from the repository root:

  .venv\\Scripts\\python.exe scripts\\benchmark.py [--quick] [--json result.json]

Numbers depend on the machine; compare runs made on the same host, and use the same host for a Julia baseline.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import statistics
import subprocess
import sys
import time
import tracemalloc
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "base"))

from core import App, Engine, ProjectStore, TrigEvery  # noqa: E402

# =============================================================================
# HELPERS
# =============================================================================


class BenchApp(App):
  """Empty application used as the owner of benchmark callbacks."""


def _stats(values: list[float]) -> dict[str, float]:
  """Summarize a list of millisecond values.

  Args:
    values (list[float]): Samples in milliseconds.

  Returns:
    dict[str, float]: Count, mean, median, 95th percentile and maximum; zeros when there are no samples.
  """
  if not values:
    return {"n": 0, "mean": 0.0, "p50": 0.0, "p95": 0.0, "max": 0.0}
  ordered = sorted(values)
  return {
    "n": len(ordered),
    "mean": round(statistics.fmean(ordered), 3),
    "p50": round(ordered[len(ordered) // 2], 3),
    "p95": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 3),
    "max": round(ordered[-1], 3),
  }


def _engine(max_queued: int = 50, workers: int = 8) -> Engine:
  """Create an engine with a configurable queue limit and quiet logging.

  Args:
    max_queued (int): Queue limit per application.
    workers (int): Size of the shared worker pool for synchronous callbacks.

  Returns:
    Engine: Engine that has not been started.
  """
  store = ProjectStore.default(str(ROOT))
  store.config.setdefault("engine", {})["max_queued_per_app"] = max_queued
  logging.getLogger("hassapps").setLevel(logging.ERROR)
  return Engine(store, worker_count=workers)


async def _start(engine: Engine) -> asyncio.Task[None]:
  """Start the engine loop and let it settle.

  Args:
    engine (Engine): Engine with registered apps.

  Returns:
    asyncio.Task[None]: The task running ``engine.run()``.
  """
  task = asyncio.create_task(engine.run())
  await asyncio.sleep(0.05)
  return task


async def _wait_for(predicate: Any, timeout: float) -> bool:  # noqa: ASYNC109
  """Poll until a condition holds.

  Args:
    predicate (Any): Function returning true when the condition holds.
    timeout (float): Maximum wait in seconds.

  Returns:
    bool: True when the condition held before the timeout.
  """
  deadline = time.perf_counter() + timeout
  while time.perf_counter() < deadline:
    if predicate():
      return True
    await asyncio.sleep(0.005)
  return False


def _rss_mb() -> float | None:
  """Return the resident memory of this process in megabytes when psutil is installed.

  Returns:
    float | None: Resident set size, or ``None`` without psutil.
  """
  try:
    import psutil
  except ImportError:
    return None
  return round(psutil.Process().memory_info().rss / 1048576, 1)


# =============================================================================
# BENCHMARKS
# =============================================================================


def bench_import() -> dict[str, Any]:
  """Measure the cold import time of the core package in a fresh interpreter.

  Returns:
    dict[str, Any]: Import time in milliseconds.
  """
  code = "import time,sys;sys.path.insert(0,sys.argv[1]);t=time.perf_counter();import core;print((time.perf_counter()-t)*1000)"
  result = subprocess.run([sys.executable, "-c", code, str(ROOT / "base")], capture_output=True, text=True, check=True)
  return {"import_core_ms": round(float(result.stdout.strip()), 1)}


async def bench_startup_memory(apps: int) -> dict[str, Any]:
  """Measure engine startup, shutdown and memory with many registered apps.

  Args:
    apps (int): Number of apps to register, each with one timer and one event listener.

  Returns:
    dict[str, Any]: Startup and shutdown time and memory figures.
  """
  tracemalloc.start()
  rss_before = _rss_mb()
  started = time.perf_counter()
  engine = _engine()
  for index in range(apps):
    app = await engine.register_app(f"app{index}", BenchApp)
    app.add_handle("tick", TrigEvery(60, 60), lambda _a, _d: None)
    engine.add_event_listener(f"app{index}", "noop", lambda _a, _d: None)
  task = await _start(engine)
  ready = time.perf_counter() - started
  current, peak = tracemalloc.get_traced_memory()
  tracemalloc.stop()
  rss_after = _rss_mb()
  stop_started = time.perf_counter()
  await engine.stop()
  await task
  return {
    "apps": apps,
    "startup_ms": round(ready * 1000, 1),
    "shutdown_idle_ms": round((time.perf_counter() - stop_started) * 1000, 1),
    "heap_mb": round(current / 1048576, 2),
    "heap_peak_mb": round(peak / 1048576, 2),
    "rss_mb": rss_after,
    "rss_growth_mb": None if rss_before is None or rss_after is None else round(rss_after - rss_before, 1),
  }


async def bench_timer_drift(seconds: float, interval: float) -> dict[str, Any]:
  """Measure how far a repeating timer drifts from its ideal schedule.

  Args:
    seconds (float): Measurement duration.
    interval (float): Timer interval in seconds.

  Returns:
    dict[str, Any]: Interval error statistics and the accumulated drift at the end.
  """
  engine = _engine()
  app = await engine.register_app("timer", BenchApp)
  task = await _start(engine)
  fired: list[float] = []
  begin = time.perf_counter()
  app.add_handle("tick", TrigEvery(interval, interval), lambda _a, _d: fired.append(time.perf_counter()))
  await asyncio.sleep(seconds)
  await engine.stop()
  await task
  errors = [abs((b - a) - interval) * 1000 for a, b in zip(fired, fired[1:], strict=False)]
  drift = (fired[-1] - begin - len(fired) * interval) * 1000 if fired else 0.0
  return {"interval_ms": interval * 1000, "fires": len(fired), "interval_error_ms": _stats(errors), "accumulated_drift_ms": round(drift, 2)}


async def bench_latency(events: int) -> dict[str, Any]:
  """Measure the delay between firing an event and its callback starting.

  Args:
    events (int): Number of paced events per callback form.

  Returns:
    dict[str, Any]: Latency statistics for synchronous and asynchronous callbacks, in milliseconds.
  """
  engine = _engine()
  await engine.register_app("lat_sync", BenchApp)
  await engine.register_app("lat_async", BenchApp)
  samples: dict[str, list[float]] = {"sync": [], "async": []}

  def on_sync(_app: Any, data: dict[str, Any]) -> None:
    samples["sync"].append((time.perf_counter() - data["t"]) * 1000)

  async def on_async(_app: Any, data: dict[str, Any]) -> None:
    samples["async"].append((time.perf_counter() - data["t"]) * 1000)

  engine.add_event_listener("lat_sync", "lat_sync", on_sync)
  engine.add_event_listener("lat_async", "lat_async", on_async)
  task = await _start(engine)
  for _ in range(events):
    engine.fire_event("lat_sync", {"t": time.perf_counter()})
    engine.fire_event("lat_async", {"t": time.perf_counter()})
    await asyncio.sleep(0.002)
  await _wait_for(lambda: len(samples["sync"]) >= events and len(samples["async"]) >= events, 5)
  await engine.stop()
  await task
  return {"sync_ms": _stats(samples["sync"]), "async_ms": _stats(samples["async"])}


async def bench_throughput(events: int, form: str) -> dict[str, Any]:
  """Measure how many events per second one app handles when the queue limit does not drop anything.

  Args:
    events (int): Number of events fired in one burst.
    form (str): Either ``sync`` (worker pool) or ``async`` (event loop) callback.

  Returns:
    dict[str, Any]: Delivered count and events per second.
  """
  engine = _engine(max_queued=events + 10)
  await engine.register_app("thr", BenchApp)
  count = 0

  def on_sync(_app: Any, _data: dict[str, Any]) -> None:
    nonlocal count
    count += 1

  async def on_async(_app: Any, _data: dict[str, Any]) -> None:
    nonlocal count
    count += 1

  engine.add_event_listener("thr", "burst", on_sync if form == "sync" else on_async)
  task = await _start(engine)
  started = time.perf_counter()
  for _ in range(events):
    engine.fire_event("burst")
  done = await _wait_for(lambda: count >= events, 60)
  elapsed = time.perf_counter() - started
  await engine.stop()
  await task
  return {"form": form, "events": events, "delivered": count, "complete": done, "events_per_s": round(count / elapsed) if elapsed else 0}


async def bench_queue_drops(burst: int, limit: int) -> dict[str, Any]:
  """Measure how many events are dropped when a slow app receives a burst beyond its queue limit.

  Args:
    burst (int): Number of events fired at once.
    limit (int): Queue limit per application.

  Returns:
    dict[str, Any]: Delivered and dropped counts.
  """
  engine = _engine(max_queued=limit)
  await engine.register_app("slow", BenchApp)
  count = 0

  async def on_slow(_app: Any, _data: dict[str, Any]) -> None:
    nonlocal count
    await asyncio.sleep(0.005)
    count += 1

  engine.add_event_listener("slow", "burst", on_slow)
  task = await _start(engine)
  for _ in range(burst):
    engine.fire_event("burst")
  await asyncio.sleep(0.2 + burst * 0.005 * 0.1)
  await _wait_for(lambda: count >= burst, 2)
  await engine.stop()
  await task
  return {"burst": burst, "limit": limit, "delivered": count, "dropped": burst - count}


async def bench_blocked_io(block_seconds: float) -> dict[str, Any]:
  """Measure the effect of blocking synchronous callbacks on the event loop and on other apps.

  A synchronous callback sleeps in the worker pool. A heartbeat task watches the event-loop lag, and another app
  receives events meanwhile.

  Args:
    block_seconds (float): Duration of each blocking callback.

  Returns:
    dict[str, Any]: Maximum loop lag, latency of the other app, and how many blocking callbacks overlapped (should be 1).
  """
  engine = _engine()
  await engine.register_app("blocker", BenchApp)
  await engine.register_app("other", BenchApp)
  active = 0
  max_active = 0
  latencies: list[float] = []

  def on_block(_app: Any, _data: dict[str, Any]) -> None:
    nonlocal active, max_active
    active += 1
    max_active = max(max_active, active)
    time.sleep(block_seconds)
    active -= 1

  async def on_other(_app: Any, data: dict[str, Any]) -> None:
    latencies.append((time.perf_counter() - data["t"]) * 1000)

  engine.add_event_listener("blocker", "block", on_block)
  engine.add_event_listener("other", "other", on_other)
  task = await _start(engine)
  lags: list[float] = []

  async def watch() -> None:
    last = time.perf_counter()
    while True:
      await asyncio.sleep(0.01)
      now = time.perf_counter()
      lags.append((now - last - 0.01) * 1000)
      last = now

  watcher = asyncio.create_task(watch())
  for _ in range(3):
    engine.fire_event("block")
  for _ in range(20):
    engine.fire_event("other", {"t": time.perf_counter()})
    await asyncio.sleep(0.01)
  await asyncio.sleep(block_seconds * 3 + 0.2)
  watcher.cancel()
  await engine.stop()
  await task
  return {"block_s": block_seconds, "loop_lag_ms": _stats(lags), "other_app_latency_ms": _stats(latencies), "max_overlap_same_app": max_active}


async def bench_restart_shutdown() -> dict[str, Any]:
  """Measure app reload time and engine shutdown time with active callbacks.

  Returns:
    dict[str, Any]: Reload and shutdown durations in milliseconds.
  """
  engine = _engine()
  await engine.register_app("reload_me", BenchApp)
  await engine.register_app("busy_sync", BenchApp)
  await engine.register_app("busy_async", BenchApp)

  def sync_job(_app: Any, _data: dict[str, Any]) -> None:
    time.sleep(0.5)

  async def async_job(_app: Any, _data: dict[str, Any]) -> None:
    await asyncio.sleep(30)

  engine.add_event_listener("busy_sync", "job", sync_job)
  engine.add_event_listener("busy_async", "job", async_job)
  task = await _start(engine)
  started = time.perf_counter()
  await engine.reload_app("reload_me")
  reload_ms = (time.perf_counter() - started) * 1000
  for _ in range(3):
    engine.fire_event("job")
  await asyncio.sleep(0.1)
  started = time.perf_counter()
  await engine.stop()
  await task
  return {"reload_ms": round(reload_ms, 1), "shutdown_active_ms": round((time.perf_counter() - started) * 1000, 1)}


# =============================================================================
# MAIN
# =============================================================================


async def run_all(quick: bool) -> dict[str, Any]:
  """Run every benchmark and collect the results.

  Args:
    quick (bool): Use smaller sizes and durations for a fast smoke run.

  Returns:
    dict[str, Any]: Results by benchmark name, plus Python and platform details.
  """
  scale = 1 if quick else 5
  results: dict[str, Any] = {"python": sys.version.split()[0], "platform": sys.platform, "quick": quick}
  results["import"] = bench_import()
  results["startup_memory"] = await bench_startup_memory(20 * scale)
  results["timer_drift"] = await bench_timer_drift(2.0 * scale, 0.05)
  results["latency"] = await bench_latency(100 * scale)
  results["throughput_sync"] = await bench_throughput(1000 * scale, "sync")
  results["throughput_async"] = await bench_throughput(1000 * scale, "async")
  results["queue_drops"] = await bench_queue_drops(500, 50)
  results["blocked_io"] = await bench_blocked_io(0.3)
  results["restart_shutdown"] = await bench_restart_shutdown()
  return results


def main() -> int:
  """Parse arguments, run the benchmarks and print or save the results.

  Returns:
    int: Process exit code, zero on success.
  """
  parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  parser.add_argument("--quick", action="store_true", help="smaller sizes for a fast smoke run")
  parser.add_argument("--json", type=Path, help="write the results to this JSON file")
  args = parser.parse_args()
  results = asyncio.run(run_all(args.quick))
  text = json.dumps(results, indent=2)
  print(text)
  if args.json:
    args.json.write_text(text, encoding="utf-8")
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
