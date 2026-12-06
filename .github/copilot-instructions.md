# Julia-to-Python migration specification

## Purpose

Migrate HASSapps_JL completely from Julia to Python while preserving runtime behavior, application concepts, operational reliability, and Home Assistant behavior.

The migration is a parallel implementation. The Julia runtime remains the behavioral reference until the Python runtime reaches parity.

The Python implementation lives in `_hassapps_py/` at repository root while migration is in progress.

Mirror the existing runtime layout:

```text
_hassapps_py/
  base/
    core/
    integrations/
    modules/
  project/
  tests/
```

## Scope

The migration includes:

- The Python implementation under `_hassapps_py/`.
- The application runtime in `base/`.
- Core integrations.
- Project modules.
- Project applications.
- Tests, development tooling, and directly related documentation.

The migration does not include unrelated feature work or redesign of Home Assistant entities.

## Behavioral contract

Preserve these concepts and semantics:

- Project configuration and secret resolution.
- Explicit module, integration, and application loading.
- Application lifecycle: initialize, terminate, start, stop, and reload.
- Named event bus.
- State-change triggers.
- One-shot and repeating timers.
- Scheduled and long-running tasks.
- Per-application state and handles.
- Per-application logging.
- Callback statistics and health monitoring.
- Callback failure handling.
- Restart supervision and backoff.
- Bounded callback queues.
- Clean shutdown and cancellation.
- HTTP, MQTT, Modbus, OAuth2, device, and Home Assistant behavior.

Do not translate Julia syntax mechanically. Preserve externally observable behavior and clear concepts, then use idiomatic Python.

## Python runtime architecture

Use a hybrid runtime:

- One `asyncio` event loop for timers, event delivery, lifecycle, and asynchronous integrations.
- A bounded shared `ThreadPoolExecutor` for synchronous callbacks and blocking libraries.
- A per-application lock so callbacks from one application do not overlap.
- Per-application queue limits with explicit warning logs when work is dropped.
- Optional process-pool execution only for demonstrably CPU-heavy work.

The runtime must support both callback forms:

```python
async def on_weather(app, data):
  result = await client.get(...)
  await publish(app, result)
```

```python
def on_simple_timer(app, data):
  update_state()
```

Async callbacks run as event-loop tasks. Synchronous callbacks run in the bounded worker pool. The dispatcher must preserve the same per-application serialization and health accounting for both forms.

Never create one operating-system thread per application. Never run blocking calls directly on the event loop.

## Blocking and asynchronous I/O

Prefer asynchronous clients for HTTP, MQTT, and Home Assistant websocket work.

For integrations without a suitable asynchronous client, run blocking operations through `asyncio.to_thread()` or the bounded executor.

Use explicit timeouts, cancellation, retries, and circuit-breaking behavior. A timeout must not leave an application lock, socket, timer, or worker permanently held.

## Callback semantics

The current Julia runtime starts callback work in shared worker threads, serializes callbacks belonging to one app with an app lock, and allows other apps to continue. Python must preserve this behavior.

An application lock remains held for the complete callback operation, including an awaited network request, unless the application explicitly creates independent work. This preserves current ordering and prevents state races.

Callback execution must:

- Track start and completion.
- Record success, failure, soft stop, silent stop, and spawned work where applicable.
- Log exceptions with application context.
- Respect callback and shutdown cancellation.
- Release queue counters and locks in `finally` blocks.

## Configuration and secrets

Use YAML configuration. Runtime secrets and the apps list keep the same keys as the Julia TOML project.

- Never log or commit secret values.
- Resolve secret references before application startup.
- Report missing secrets explicitly.
- Keep paths platform-independent.
- Preserve configuration validation and startup errors.

## Migration order

1. Define Python package layout and compatibility boundaries.
2. Implement project store, configuration, secrets, logging, and basic application types.
3. Implement event bus, lifecycle, callback dispatch, locks, timers, and queue limits.
4. Implement health tracking, restart supervision, and shutdown.
5. Port `HassSim`.
6. Port `example2`.
7. Port `example1` with a fake Home Assistant client for tests.
8. Run both examples together and verify event and state interactions.
9. Port focused core and simulator tests.
10. Port HTTP, MQTT, Home Assistant, Modbus, OAuth2, and device integrations.
11. Port project modules.
12. Port production applications one at a time.
13. Run Julia and Python in parallel during cutover.
14. Remove Julia only after production parity is demonstrated.

## First acceptance slice

The first Python slice is complete only when it can:

- Load a minimal project configuration.
- Register and start an application.
- Run synchronous and asynchronous callbacks.
- Dispatch named events.
- Run repeating and delayed timers.
- Store per-application state.
- Serialize callbacks for one app.
- Run different apps concurrently.
- Cancel handles during shutdown.
- Log callback failures.
- Run `example2`.
- Run `example1` against a fake Home Assistant client.
- Pass focused tests without a live Home Assistant instance.

## Testing and parity

Add focused tests before porting each subsystem. Compare observable behavior with the Julia implementation.

Required coverage includes:

- Event ordering and payload shape.
- Timer cancellation and timing behavior.
- Callback serialization.
- Queue limits and dropped-event logging.
- Async callback timeout and cancellation.
- Synchronous blocking callback execution.
- Callback exceptions and health counters.
- Hung callbacks and restart supervision.
- App reload and cleanup.
- Shutdown with queued or active callbacks.
- Secret resolution and validation.
- Integration retry and timeout behavior.

Tests must use simulators or fakes for Home Assistant, MQTT, HTTP, and Modbus where possible. Hardware tests remain separate.

## Performance expectations

The current workload is primarily low-rate, I/O-bound Home Assistant, HTTP, MQTT, and Modbus work. Correctness, timeout behavior, restart safety, and maintainability matter more than raw dispatch throughput.

Do not claim performance parity without measurement. At minimum, compare:

- Startup time.
- Memory use.
- Timer drift.
- Callback latency.
- Event throughput.
- Queue drops.
- Behavior during slow or blocked I/O.
- Restart and shutdown time.

Use the Julia runtime as the baseline. Optimize only after a measured regression.

## Code quality

- Prefer explicit types and protocols at runtime boundaries.
- Keep application APIs small and stable.
- Reuse helpers instead of duplicating retry, timeout, logging, or lifecycle logic.
- Avoid broad exception catches and silent fallbacks.
- Log failures with enough context to diagnose them.
- Keep comments limited to non-obvious decisions.
- Preserve documentation for public runtime and integration APIs.
- Use formatters, linters, and type checking already adopted by the Python project.

## Python style

- Use two spaces for indentation.
- Add parameter and return annotations to functions whenever practical.
- Keep a function definition on one line when it remains readable.
- Wrap long definitions only when the one-line form would harm readability.

## Security

- Never expose secrets in logs, test output, generated files, or commits.
- Keep tokens and credentials outside source code.
- Validate external input.
- Use bounded queues, timeouts, and payload limits.
- Do not weaken TLS or authentication to simplify migration.

## Completion criteria

Migration is complete when:

- All active project applications run on Python.
- Core and integration tests pass.
- Python behavior matches the documented Julia behavior for supported features.
- Production integrations survive reconnects, timeouts, failures, reloads, and shutdown.
- No known blocking operation can freeze the event loop.
- Deployment and recovery procedures are documented.
- Julia runtime can be removed without losing required functionality.
