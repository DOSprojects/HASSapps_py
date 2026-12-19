"""Calculator ``measurements``: one snapshot of every datasource field of the topology per tick.

The values come from the Home Assistant state cache, so a read costs no network call, and every rule of the tick sees the same values. With the
option ``max_age_seconds`` a value whose ``last_updated`` is older than that counts as missing. The result is
``{"values": {device id: {field: number}}, "settings": {name: text}}``; a field without a usable value is left out, never set to zero, and a device without any value is
left out. ``settings`` holds the runtime setting helpers of the topology settings as lower-case text, so every rule of the tick sees the same mode and presets."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import datetime
import math
from typing import Any

# OWN MODULES
from ...rule import Rule


# =============================================================================
# MEASUREMENTS CALCULATOR CLASS
# =============================================================================
class Measurements(Rule):
  """Snapshot the datasource fields of all devices."""

  OPTIONS = frozenset({"max_age_seconds"})

  def __init__(self, *args: Any, **kwargs: Any) -> None:
    """Create the rule.

    Raises:
      ValueError: ``max_age_seconds`` is not a positive number."""
    super().__init__(*args, **kwargs)
    age = self.options.get("max_age_seconds")
    if age is not None and (isinstance(age, bool) or not isinstance(age, (int, float)) or age <= 0):
      raise ValueError(f"calculators.{self.name}.options.max_age_seconds: must be a number above 0")
    self.max_seconds = None if age is None else float(age)

  def on_tick(self, data: dict[str, Any]) -> None:
    """Read every field and store the values."""
    client, now = self.hass, float(data["at"])
    values: dict[str, dict[str, float]] = {}
    for device, info in self.model.devices.items():
      fields = {}
      for field, entity in info["data"].items():
        number = self.number(client.get_state(entity), now)
        if number is not None:
          fields[field] = number
      if fields:
        values[device] = fields
    self.put({"values": values, "settings": self.settings_text(client)})

  def settings_text(self, client: Any) -> dict[str, str]:
    """Return the state text (stripped, lower case) of every runtime setting helper; a missing, unavailable or unknown one is left out.

    The age check does not apply: a helper changes only when the user does."""
    texts: dict[str, str] = {}
    for name, entity in self.model.settings.items():
      state = client.get_state(entity)
      text = "" if state is None else str(state.get("state", "")).strip().lower()
      if text not in ("", "unavailable", "unknown"):
        texts[name] = text
    return texts

  def number(self, state: dict[str, Any] | None, now: float) -> float | None:
    """Convert a cached Home Assistant state to a number, or None when it is missing, too old or not numeric.

    ``on`` and ``off`` become 1 and 0, numeric text is parsed, and an ISO timestamp becomes Unix time; a timestamp without offset is UTC."""
    if state is None:
      return None
    if self.max_seconds is not None:
      updated = self.timestamp(state.get("last_updated"))
      if updated is None or now - updated > self.max_seconds:
        return None
    raw = str(state.get("state", ""))
    if raw in ("on", "off"):
      return 1.0 if raw == "on" else 0.0
    try:
      value = float(raw)
    except ValueError:
      value = self.timestamp(raw)
    return value if value is not None and math.isfinite(value) else None

  @staticmethod
  def timestamp(raw: Any) -> float | None:
    """Return the Unix time of an ISO text, or None when it is not one."""
    try:
      parsed = datetime.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
      return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=datetime.UTC)).timestamp()
