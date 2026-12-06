"""
Scrape everything readable from Home Assistant into YAML files.

Reads ha_url, ha_port and ha_token from secrets.yaml in the repository root, or from project/_config/secrets.yaml when missing there.
It asks Home Assistant for its configuration, states, services, registries, integrations and more over the websocket API and writes YAML files
to ha_scrape/<timestamp>/ in subfolders: system, registries, people, helpers, dashboards, configs (automations, scripts, scenes), entities (all.yaml)
and integrations (one file per integration with manifest, config entries, devices, services and entities).
A section Home Assistant refuses (for example for lack of admin rights) is reported and skipped.

Usage: scrape_hass.py [output_dir]
The output holds personal data (location, device names). It stays on the dev PC and the token is never written.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import asyncio
import json
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

#
import websockets
import yaml

#
from script_util import get_repo_root

# =============================================================================
# SETTINGS
# =============================================================================
TIMEOUT = 30
MAX_MESSAGE = 64 * 1024 * 1024

# Output file name and websocket command of every section.
SECTIONS: dict[str, dict[str, Any]] = {
  "config": {"type": "get_config"},
  "states": {"type": "get_states"},
  "services": {"type": "get_services"},
  "panels": {"type": "get_panels"},
  "entity_registry": {"type": "config/entity_registry/list"},
  "device_registry": {"type": "config/device_registry/list"},
  "area_registry": {"type": "config/area_registry/list"},
  "floor_registry": {"type": "config/floor_registry/list"},
  "label_registry": {"type": "config/label_registry/list"},
  "config_entries": {"type": "config_entries/get"},
  "integration_manifests": {"type": "manifest/list"},
  "lovelace_dashboards": {"type": "lovelace/dashboards/list"},
  "lovelace_default": {"type": "lovelace/config", "force": False},
  "persistent_notifications": {"type": "persistent_notification/get"},
  "system_log": {"type": "system_log/list"},
  "user_list": {"type": "config/auth/list"},
  "person_list": {"type": "person/list"},
  "zone_list": {"type": "zone/list"},
  "input_boolean_list": {"type": "input_boolean/list"},
  "input_text_list": {"type": "input_text/list"},
  "input_number_list": {"type": "input_number/list"},
  "input_select_list": {"type": "input_select/list"},
  "input_datetime_list": {"type": "input_datetime/list"},
  "counter_list": {"type": "counter/list"},
  "timer_list": {"type": "timer/list"},
  "schedule_list": {"type": "schedule/list"},
  "tag_list": {"type": "tag/list"},
  "repairs": {"type": "repairs/list_issues"},
  "recorder_info": {"type": "recorder/info"},
  "system_health": {"type": "system_health/info"},
  "hardware": {"type": "hardware/info"},
}

# Domains whose stored configuration is read over REST per item.
CONFIG_DOMAINS = ("automation", "script", "scene")

# Subfolder of every section; others go to system. Sections in MERGED are only written inside integrations/ and entities/.
FOLDERS = {
  **dict.fromkeys(("area_registry", "floor_registry", "label_registry", "device_registry", "entity_registry"), "registries"),
  **dict.fromkeys(("user_list", "person_list", "zone_list", "tag_list"), "people"),
  **dict.fromkeys(
    ("input_boolean_list", "input_text_list", "input_number_list", "input_select_list", "input_datetime_list", "counter_list", "timer_list", "schedule_list"),
    "helpers",
  ),
  **dict.fromkeys(("lovelace_dashboards", "lovelace_default"), "dashboards"),
}
MERGED = {"states", "config_entries", "integration_manifests"}


# =============================================================================
# HELPERS
# =============================================================================
def load_ha_secrets() -> tuple[str, str]:
  """Return the websocket URL and the token; the dev-PC secrets.yaml wins over the project secrets."""
  root = get_repo_root(__file__)
  secrets: dict[str, Any] = {}
  for path in (root / "project" / "_config" / "secrets.yaml", root / "secrets.yaml"):
    if path.exists():
      with path.open("rb") as stream:
        secrets.update({key: value for key, value in (yaml.safe_load(stream) or {}).items() if key.startswith("ha_") and value not in (None, "")})
  url = str(secrets.get("ha_url", "")).strip().rstrip("/")
  token = str(secrets.get("ha_token", "")).strip()
  if not url or not token:
    raise SystemExit("ERROR: ha_url or ha_token missing in secrets.yaml or project/_config/secrets.yaml")
  port = str(secrets.get("ha_port", "")).strip()
  if port:
    url = f"{url}:{port}"
  return re.sub(r"^http", "ws", url) + "/api/websocket", token


def readable_times(data: Any) -> Any:
  """Return data with epoch-second values of keys ending in _at replaced by local ISO date and time."""
  if isinstance(data, dict):
    return {key: _readable(key, value) for key, value in data.items()}
  if isinstance(data, list):
    return [readable_times(item) for item in data]
  return data


def _readable(key: Any, value: Any) -> Any:
  """Convert one value when its key names a timestamp and it is a plausible epoch in seconds."""
  if isinstance(key, str) and key.endswith("_at") and isinstance(value, (int, float)) and not isinstance(value, bool) and 1e9 < value < 4e9:
    return datetime.fromtimestamp(value).astimezone().isoformat(timespec="seconds")
  return readable_times(value)


class IndentedDumper(yaml.SafeDumper):
  """Indent list items under their key so editors can fold a whole list."""

  def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
    """Never use the indentless list style."""
    return super().increase_indent(flow, False)


def write_yaml(path: Path, data: Any) -> None:
  """Write data as readable YAML, keeping the key order and non-ASCII text."""
  with path.open("w", encoding="utf-8") as stream:
    yaml.dump(readable_times(data), stream, Dumper=IndentedDumper, sort_keys=False, allow_unicode=True, width=160)


class Session:
  """One authenticated websocket connection with numbered commands."""

  def __init__(self, socket: Any) -> None:
    """Keep the socket and start message numbering."""
    self.socket = socket
    self.counter = 0

  async def command(self, payload: dict[str, Any]) -> Any:
    """Send one command and return its result, or raise RuntimeError with the reason Home Assistant gives."""
    self.counter += 1
    message_id = self.counter
    await self.socket.send(json.dumps({**payload, "id": message_id}))
    while True:
      reply = json.loads(await asyncio.wait_for(self.socket.recv(), TIMEOUT))
      if reply.get("id") != message_id:
        continue
      if reply.get("success"):
        return reply.get("result")
      error = reply.get("error") or {}
      raise RuntimeError(f"{error.get('code', 'error')}: {error.get('message', '')}")


async def authenticate(socket: Any, token: str) -> None:
  """Complete the websocket authentication handshake."""
  hello = json.loads(await asyncio.wait_for(socket.recv(), TIMEOUT))
  if hello.get("type") != "auth_required":
    raise RuntimeError(f"unexpected greeting: {hello.get('type')}")
  await socket.send(json.dumps({"type": "auth", "access_token": token}))
  answer = json.loads(await asyncio.wait_for(socket.recv(), TIMEOUT))
  if answer.get("type") != "auth_ok":
    raise RuntimeError("authentication failed: check ha_token")


def fetch_config(ws_url: str, token: str, domain: str, item_id: str) -> Any:
  """Read the stored configuration of one automation, script or scene over REST; return the error text when it is not available."""
  base = re.sub(r"^ws", "http", ws_url).removesuffix("/api/websocket")
  request = urllib.request.Request(f"{base}/api/config/{domain}/config/{urllib.parse.quote(item_id)}", headers={"Authorization": f"Bearer {token}"})
  try:
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
      return json.loads(response.read())
  except (OSError, ValueError) as exc:
    return {"error": str(exc)}


def join_entities(sections: dict[str, Any]) -> list[dict[str, Any]]:
  """Join every state with its registry entry, device and area into one record per entity."""
  registry = {item["entity_id"]: item for item in sections.get("entity_registry") or []}
  devices = {item["id"]: item for item in sections.get("device_registry") or []}
  areas = {item["area_id"]: item.get("name") for item in sections.get("area_registry") or []}
  entities = []
  for state in sorted(sections.get("states") or [], key=lambda item: item["entity_id"]):
    entity_id = state["entity_id"]
    entry = registry.get(entity_id, {})
    device = devices.get(entry.get("device_id") or "", {})
    area_id = entry.get("area_id") or device.get("area_id")
    entities.append({
      "entity_id": entity_id,
      "state": state.get("state"),
      "attributes": state.get("attributes"),
      "last_changed": state.get("last_changed"),
      "last_updated": state.get("last_updated"),
      "platform": entry.get("platform"),
      "name": entry.get("name") or entry.get("original_name"),
      "device": device.get("name_by_user") or device.get("name"),
      "manufacturer": device.get("manufacturer"),
      "model": device.get("model"),
      "area": areas.get(area_id),
      "disabled_by": entry.get("disabled_by"),
      "hidden_by": entry.get("hidden_by"),
      "labels": entry.get("labels"),
    })
  return entities


def group_integrations(sections: dict[str, Any], entities: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
  """Collect manifest, config entries, devices, services and entities per integration domain."""
  manifests = {item["domain"]: item for item in sections.get("integration_manifests") or []}
  entries: dict[str, list[dict[str, Any]]] = {}
  for entry in sections.get("config_entries") or []:
    entries.setdefault(entry["domain"], []).append(entry)
  services = sections.get("services") or {}
  domains = set(entries) | {item["platform"] for item in entities if item.get("platform")}
  result = {}
  for domain in sorted(domains):
    entry_ids = {entry["entry_id"] for entry in entries.get(domain, [])}
    devices = [device for device in sections.get("device_registry") or [] if entry_ids & set(device.get("config_entries") or [])]
    result[domain] = {
      "domain": domain,
      "manifest": manifests.get(domain),
      "config_entries": entries.get(domain, []),
      "devices": devices,
      "services": services.get(domain),
      "entities": [item for item in entities if item.get("platform") == domain],
    }
  return result


# =============================================================================
# EXECUTION
# =============================================================================
async def scrape(output: Path) -> int:
  """Run every section command and write the results; return the process exit code."""
  url, token = load_ha_secrets()
  sections: dict[str, Any] = {}
  failed: dict[str, str] = {}
  async with websockets.connect(url, open_timeout=TIMEOUT, max_size=MAX_MESSAGE) as socket:
    await authenticate(socket, token)
    session = Session(socket)
    for name, payload in SECTIONS.items():
      try:
        sections[name] = await session.command(payload)
      except (RuntimeError, TimeoutError) as exc:
        failed[name] = str(exc) or type(exc).__name__
        continue
      folder = output / FOLDERS.get(name, "system")
      folder.mkdir(exist_ok=True)
      if name not in MERGED:
        write_yaml(folder / f"{name}.yaml", sections[name])
    configs: dict[str, Any] = {}
    for state in sections.get("states") or []:
      domain, _, object_id = state["entity_id"].partition(".")
      item_id = object_id if domain == "script" else (state.get("attributes") or {}).get("id")
      if domain in CONFIG_DOMAINS and item_id:
        configs.setdefault(domain, {})[state["entity_id"]] = await asyncio.to_thread(fetch_config, url, token, domain, str(item_id))
    (output / "configs").mkdir(exist_ok=True)
    for domain, items in configs.items():
      write_yaml(output / "configs" / f"{domain}.yaml", items)
  entities = join_entities(sections)
  if entities:
    (output / "entities").mkdir(exist_ok=True)
    write_yaml(output / "entities" / "all.yaml", entities)
  integrations = group_integrations(sections, entities)
  (output / "integrations").mkdir(exist_ok=True)
  for domain, data in integrations.items():
    write_yaml(output / "integrations" / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', domain)}.yaml", data)
  summary = {
    "scraped_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    "entities": len(entities),
    "integrations": sorted(integrations),
    "written": sorted(name for name in sections),
    "failed": failed,
  }
  write_yaml(output / "summary.yaml", summary)
  print(f"Wrote {len(sections)} sections, {len(entities)} entities and {len(integrations)} integrations to {output}")
  for name, reason in failed.items():
    print(f"  skipped {name}: {reason}")
  return 0 if sections else 1


def main() -> int:
  """Scrape Home Assistant into the given or a timestamped output folder."""
  if len(sys.argv) > 1:
    output = Path(sys.argv[1])
  else:
    output = get_repo_root(__file__) / "ha_scrape" / datetime.now().strftime("%Y%m%d_%H%M%S")
  try:
    output.mkdir(parents=True, exist_ok=True)
    return asyncio.run(scrape(output))
  except (OSError, RuntimeError, websockets.WebSocketException) as exc:
    print(f"ERROR: scrape failed: {exc}")
    return 1


# =============================================================================
# ENTRY POINT
# =============================================================================
if __name__ == "__main__":
  raise SystemExit(main())
