"""Home Assistant startup: validate the integration settings and register the client.

Validates the YAML integration settings and registers a configured client with the engine.

Public API:

  - ``start_from_config(engine, store)``: create, register and start the Home Assistant client from the project configuration.

Settings:

  - ``events``: event types to subscribe to; when omitted all events are subscribed.
  - ``timeout``: request timeout in seconds (default 10.0).
  - ``retry``, ``retry_max``: reconnect backoff in seconds (defaults 5.0 and 60.0).
  - ``retry_stable``: connection duration in seconds that resets the reconnect backoff (default 30.0).
  - ``refresh``: the configured refresh interval in seconds (default 0.0).
  - ``max_pending``: the most REST requests that may wait at once when started from the event loop; further ones are refused (default 200).
  - ``monitor.sensor``: entity that shows the engine health after every health cycle; empty disables it (default empty).
  - ``monitor.command``: ``input_text`` entity whose value runs an ``app:restart`` or ``app:snapshot`` command; empty disables it (default empty).
  - ``watch``: links of systems behind Home Assistant, checked every health cycle from the state of an entity. Each has ``name``, ``entity``,
    optional ``up`` states (default ``on``, ``online``, ``connected``) and ``expect_every`` (default 0).

Behavior:

  - Raises ``ValueError`` when required Home Assistant settings are missing.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any

# OWN MODULES
from core.engine import Engine
from core.project_store import ProjectStore
from core.utils import is_string_list

from .hass import HomeAssistantClient


# =============================================================================
# STARTUP
# =============================================================================
def start_from_config(engine: Engine, store: ProjectStore) -> HomeAssistantClient:
  """Create, register, and start the Home Assistant client from the project configuration.

  Args:
    engine: Runtime engine that owns integrations and events.
    store: Resolved project configuration containing the integration settings.

  Returns:
    HomeAssistantClient: The started client.

  Raises:
    ValueError: When required Home Assistant settings are missing.
    RuntimeError: When the integration is already started.
  """
  config = store.config.get("integrations", {}).get("hass")
  if not isinstance(config, dict):
    raise ValueError("Missing required configuration: [integrations.hass]")
  for key in ("url", "token"):
    if key not in config:
      raise ValueError(f"Missing required configuration: [integrations.hass].{key}")
  url = str(config["url"]).rstrip("/")
  if "port" in config:
    url = f"{url}:{config['port']}"
  monitor = config.get("monitor") or {}
  if not isinstance(monitor, dict):
    raise ValueError("[integrations.hass].monitor must be a mapping with sensor and command")
  client = HomeAssistantClient(
    engine,
    url,
    str(config["token"]),
    events=_string_list(config.get("events")),
    timeout=float(config.get("timeout", 10.0)),
    retry=float(config.get("retry", 5.0)),
    retry_max=float(config.get("retry_max", 60.0)),
    stable=float(config.get("retry_stable", 30.0)),
    refresh=float(config.get("refresh", 0.0)),
    max_pending=int(config.get("max_pending", 200)),
    monitor_sensor=str(monitor.get("sensor", "")),
    monitor_command=str(monitor.get("command", "")),
    watch=_watch_links(config.get("watch")),
  )
  if "hass" in engine.integrations:
    raise RuntimeError("Home Assistant integration already started")
  engine.integrations["hass"] = client
  client.start()
  return client


# =============================================================================
# VALIDATION
# =============================================================================
def _string_list(value: Any) -> list[str] | None:
  """Validate an optional list of event names from YAML.

  Args:
    value: Configuration value expected to be a list of strings, or None.

  Returns:
    list[str] | None: A copied list of event names, or None.

  Raises:
    ValueError: When value is not a list containing only strings.
  """
  if value is None:
    return None
  if not is_string_list(value):
    raise ValueError("[integrations.hass].events must be a list of strings")
  return list(value)


def _watch_links(value: Any) -> list[dict[str, Any]]:
  """Validate the optional ``watch`` list from YAML and fill in the defaults.

  Args:
    value: Configuration value expected to be a list of mappings, or None.

  Returns:
    list[dict[str, Any]]: Links with ``name``, ``entity``, ``up`` and ``expect_every``.

  Raises:
    ValueError: When the list or one of its links is invalid.
  """
  if value is None:
    return []
  if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
    raise ValueError("[integrations.hass].watch must be a list of mappings")
  links = []
  for item in value:
    if not item.get("name") or not item.get("entity"):
      raise ValueError("[integrations.hass].watch links need a name and an entity")
    links.append(
      {
        "name": str(item["name"]),
        "entity": str(item["entity"]),
        "up": [str(state) for state in item.get("up", ["on", "online", "connected"])],
        "expect_every": float(item.get("expect_every", 0)),
      }
    )
  return links
