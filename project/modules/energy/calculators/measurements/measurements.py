"""Calculator ``measurements``: one snapshot of every datasource field of the topology per tick.

The values come from the Home Assistant state cache, so a read costs no network call, and every rule of the tick sees the same values. With the
option ``max_age_seconds`` a value whose ``last_updated`` is older than that counts as missing. Each field is read with the reader of its type in the model
(``EnergyModel.field_type``): a number, a switch (1 or 0) or a timestamp (Unix time). The result is
``{"values": {device id: {field: number}}, "settings": {name: text}}``; a field without a usable value is left out, never set to zero, and a device
without any value is left out. ``settings`` holds the runtime setting helpers of the topology settings as lower-case text, so every rule of the tick
sees the same mode and presets."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any, ClassVar

# OWN MODULES
from core import AppContext

from ...config import RuleConfig
from ...model import EnergyModel
from ...rule import PipelineState, Rule
from ...store import ResultStore


# =============================================================================
# MEASUREMENTS CALCULATOR CLASS
# =============================================================================
class Measurements(Rule):
  """Snapshot every available datasource field and runtime setting for the current tick.

  Attributes:
    _OPTIONS: ClassVar. Supported age-filter option names.
    _READERS: ClassVar. Mapping from model field types to Home Assistant reader methods.
    _max_seconds: Internal. Maximum datasource age accepted, in seconds, or None for no age limit."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _OPTIONS: ClassVar[frozenset[str]] = frozenset({"max_age_seconds"})
  _READERS: ClassVar[dict[str, str]] = {"float": "get_float", "bool": "get_bool", "timestamp": "get_timestamp"}

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the measurements rule and validate the optional datasource age limit.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: ``max_age_seconds`` is not a positive number."""
    super().__init__(config, tick_seconds, model, ctx, store)
    age = self._options.get("max_age_seconds")
    if age is not None and (isinstance(age, bool) or not isinstance(age, (int, float)) or age <= 0):
      raise ValueError(f"calculators.{self.name}.options.max_age_seconds: must be a number above 0")
    self._max_seconds = None if age is None else float(age)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _run(self, state: PipelineState) -> None:
    """Read all configured datasource fields and settings, then publish one consistent snapshot.

    Args:
      state: Run state of the current pipeline tick."""
    client = self.ctx.state["hass"]
    values: dict[str, dict[str, float]] = {}
    for device, info in self._model.devices.items():
      fields = {}
      for field, entity in info["data"].items():
        number = self._read(client, field, entity)
        if number is not None:
          fields[field] = number
      if fields:
        values[device] = fields
    self._store_result({"values": values, "settings": self._settings_text(client)})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helpers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _read(self, client: Any, field: str, entity: str) -> float | None:
    """Read one datasource field with its model-declared Home Assistant reader.

    Switches are returned as 0 or 1 and timestamps as Unix seconds. Missing, stale, or invalid values return None.

    Args:
      client: Home Assistant state client.
      field: Topology datasource field name.
      entity: Home Assistant entity identifier.

    Returns:
      The numeric field value, or None when it cannot be used."""
    reader = getattr(client, self._READERS[self._model.field_type(field)])
    value = reader(entity, max_age=self._max_seconds, now=self._at)
    return None if value is None else float(value)

  def _settings_text(self, client: Any) -> dict[str, str]:
    """Return available runtime setting values as stripped lower-case text.

    The datasource age limit does not apply because settings change only when the user changes them.

    Args:
      client: Home Assistant state client.

    Returns:
      Mapping from topology setting names to their current text values."""
    texts: dict[str, str] = {}
    for name, entity in self._model.settings.items():
      text = client.get_string(entity, lower=True)
      if text is not None:
        texts[name] = text
    return texts
