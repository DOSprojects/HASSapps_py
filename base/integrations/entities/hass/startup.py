"""
Home Assistant integration startup.

Validates the YAML integration settings and registers a configured client with the engine.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

from typing import Any

from core.engine import Engine
from core.project_store import ProjectStore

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
    ValueError: When required Home Assistant settings are missing."""
  integrations = store.config.get("integrations", {})
  config = integrations.get("hass")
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
    ValueError: When value is not a list containing only strings."""
  if value is None:
    return None
  if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
    raise ValueError("[integrations.hass].events must be a list of strings")
  return list(value)


def _watch_links(value: Any) -> list[dict[str, Any]]:
  """Validate the optional ``watch`` list from YAML and fill in the defaults.

  Args:
    value: Configuration value expected to be a list of mappings, or None.

  Returns:
    list[dict[str, Any]]: Links with ``name``, ``entity``, ``up`` and ``expect_every``.

  Raises:
    ValueError: When the list or one of its links is invalid."""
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
