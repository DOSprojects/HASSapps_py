# HASSapps_py

A Python runtime for Home Assistant automation apps: an event bus, timers, health monitoring and integrations (Home Assistant, MQTT, HTTP, Modbus, OAuth2, serial, databases) around small applications. Read `README.md` and `doc/source` for the concepts.

## Layout

```text
base/
  core/          lifecycle, event bus, timers, health, supervision, entities, project store, utils
  integrations/  one package per external system
  modules/       reusable pipeline steps and helpers
project/
  apps/          the applications of this project
  modules/       project specific modules (for example energy)
  _config/       project.yaml, runtime.yaml and secrets references
tests/
doc/source/      Sphinx documentation
```

`core` must not import from `modules`. Rules per area are in `.github/instructions/`.

## Runtime model

- One `asyncio` event loop for timers, event delivery, lifecycle and asynchronous integrations.
- A bounded shared `ThreadPoolExecutor` for synchronous callbacks and blocking libraries. Never create a thread per application and never block the event loop.
- A per-application lock, so callbacks of one application never overlap. It stays held for the whole callback, including an awaited request, unless the application explicitly starts independent work.
- Per-application queue limits; dropped work is logged as a warning.
- Callbacks are `async def` (event-loop task) or plain `def` (worker pool). Both get the same serialization and health accounting.
- A callback records start and completion, logs exceptions with the application name, honours cancellation and releases queue counters and locks in `finally`.

## I/O

- Prefer asynchronous clients for HTTP, MQTT and the Home Assistant websocket. For blocking libraries use `asyncio.to_thread()` or the shared executor.
- Every network operation has an explicit timeout, is cancellable and retries with the shared backoff. A timeout must not leave a lock, socket, timer or worker held.
- Each connection reports its health to the engine (`link.ok`, `link.fail`, `link.expect`), so it shows in the health report.

## Entities

- Apps and steps read and write entity states through `Entities` (`self.entities`), never through a backend directly. The domain of the entity ID selects the backend (`hass` is the default, `mem` claims `mem.`).
- A backend declares `entity_domains` and caches records with `EntityStore` (`core/entity_store.py`).
- Pipeline steps for entities are in `modules/steps/steps_entities.py`; call them as `steps_entities.<step>(...)`.
- Home Assistant packages (`hass/source`, generated into `hass/_packages` by `packager.py`) declare only the entity, its helper settings and static fields such as the icon. They never declare attribute values: the app writes them at runtime. A template sensor that carries app-written attributes lists their names under ``attributes`` so the template keeps them.

## Configuration and secrets

- YAML configuration. Secrets are referenced by key and resolved before an application starts; a missing secret is reported explicitly.
- Never log or commit secret values. Keep paths platform independent.
- Keep configuration validation and startup errors explicit.

## Code quality

- Prefer explicit types and protocols at runtime boundaries. Keep application APIs small and stable.
- Reuse helpers instead of duplicating retry, timeout, logging or lifecycle logic. General parsers, validators and math helpers live in `core/utils.py`, time helpers in `core/utils_time.py`.
- Avoid broad exception catches and silent fallbacks. Log failures with enough context to diagnose them.
- Keep comments to non-obvious decisions. Public runtime and integration APIs keep their docstrings (see Docstrings).
- Use the formatter, linter and type checker already adopted by the project. Update the documentation under `doc/source` when behavior changes.

## Docstrings

Docstrings feed the Sphinx reference (autodoc and napoleon), so they must be valid reStructuredText. Write code names in double backticks (``name``).

- **Module:** a one-line summary, then the sections that apply, each a bullet list indented by two spaces:
  - `Public API:` the classes and functions with what each does; nested bullets for methods.
  - `Settings:` the configuration keys and their defaults.
  - `Events:` the events it fires or listens to, with the payload keys.
  - `Behavior:` the rules that are not obvious from the signatures: ordering, defaults, limits, errors, threading.
- **Class:** a one-line summary, then `Attributes:` with one line per public attribute; mark internal ones `Internal.`.
- **Function and method:** a one-line summary in the imperative, then Google style `Args:`, `Returns:` (with the type) and `Raises:` (the exception and the condition) when they apply. A multi-line docstring (module, class, function) puts the closing quotes on their own line. A private helper may have only the summary line.
- A docstring says what the code does and promises; it does not retell the implementation. Change it in the same edit as the behavior.

Module docstring template (the text after the colon is the content, one bullet per item, continuation lines indented):

```python
"""Entities: read and write entity states without knowing which backend holds them.

Public API:

  - ``Entities(backends)``: the one interface for entity states:

    - ``get_state(entity_id)``: a copy of the record, or None when the entity is unknown
    - ``set_state(entity_id, state, *, attributes=None, replace=False)``: write a state
  - ``DEFAULT_DOMAINS``: the value ``"*"`` that marks the default backend.

Settings:

  - ``key``: what it does; the default.

Events:

  - ``state_changed``: fired on every change. The payload keys are ``entity_id``, ``old``, ``new``.

Behavior:

  - A rule that is not obvious from the signatures: ordering, limits, errors, threading.
"""
```

Class and function templates:

```python
class Mem:
  """Keep tagged state in memory.

  Attributes:
    name: Public attribute and what it holds.
    _states: Internal. Record per entity ID.
  """

  def get_state(self, entity_id: str) -> dict[str, Any] | None:
    """Return a copy of one record.

    Args:
      entity_id: Entity ID to look up.

    Returns:
      dict[str, Any] | None: The record, or None when it is unknown.

    Raises:
      RuntimeError: No running backend owns the domain.
    """
```

## File layout

A source file has its module docstring first, then banner comments in this order, each banner 77 `=` wide with the name in capitals:

```python
# =============================================================================
# IMPORTS
# =============================================================================
# GLOBALS (constants), then one banner per group: TYPES, CLASSES, FUNCTIONS, START
```

Imports follow the `from __future__ import annotations` line and are grouped (standard library, third party, own modules). Inside the IMPORTS banner, label each group with `# STANDARD LIBRARY`, `# THIRD PARTY` or `# OWN MODULES`; `from __future__ import annotations` goes under `# STANDARD LIBRARY`. Inside a large class, small `# - - -` banners separate "Class initialization", "Public methods" and "Local helper methods". Order the content so the public API comes before the helpers.

## Python style

- Two spaces for indentation.
- Parameter and return annotations whenever practical.
- A function definition stays on one line when it remains readable; wrap only when the one-line form harms readability.

## Testing

- Run `.venv\Scripts\python.exe -m pytest`. Add focused tests for the behavior a change introduces or fixes.
- Cover event ordering and payload shape, timer cancellation, callback serialization, queue limits, timeouts and cancellation, callback exceptions and health counters, reload and cleanup, shutdown with queued or active callbacks, and secret resolution.
- Use simulators or fakes for Home Assistant, MQTT, HTTP and Modbus. Hardware tests stay separate.

## Performance

The workload is low-rate and I/O bound. Correctness, timeout behavior, restart safety and maintainability matter more than raw dispatch throughput. Measure before claiming a performance change, and optimize only after a measured regression.

## Security

- Never expose secrets in logs, test output, generated files or commits. Keep tokens and credentials outside source code.
- Validate external input. Use bounded queues, timeouts and payload limits.
- Do not weaken TLS or authentication.
