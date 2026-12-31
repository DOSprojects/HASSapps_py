"""Calculator ``measurements``: one snapshot of every datasource field of the topology per tick.

The values come from the Home Assistant state cache, so a read costs no network call, and every rule of the tick sees the same values.

Public API:

  - ``Measurements``: the ``Rule`` that takes the snapshot. Its result is:

    ::

      {
        "values": {device id: {field: number}},
        "settings": {name: text},
      }

    - ``values``: for each topology device the numbers of its datasource fields,
      for example ``values["grid"]["power_in"]`` in kW.
      A field that is unavailable or older than ``max_age_seconds`` is absent,
      so a reader must treat a missing field as unknown.
    - ``settings``: for each entity of ``entities`` its state as lower-case text,
      for example ``{"mode": "manual_idle"}``.
      A rule reads the snapshot of the tick,
      so every rule sees the same mode and presets and a change shows on the next tick.

Settings:

  - ``max_age_seconds``: a value whose ``last_updated`` is older than that counts as missing.

Behavior:

  - It has no inputs.
  - Each field is read with the reader of its type in the model (``EnergyModel.field_type``):
    a number, a switch (1 or 0) or a timestamp (Unix time).
  - A field without a usable value is left out, never set to zero,
    and a device without any value is left out.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any, ClassVar

# OWN MODULES
from core import AppContext
from core.entities import Entities
from core.utils import is_number

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...result_store import ResultStore
from ...rule import PipelineState, Rule


# =============================================================================
# MEASUREMENTS CALCULATOR CLASS
# =============================================================================
class Measurements(Rule):
  """Snapshot every available datasource field and runtime setting for the current tick.

  Attributes:
    _SETTINGS: ClassVar. Supported age-filter setting names.
    _READERS: ClassVar. Mapping from model field types to Home Assistant reader methods.
    _max_seconds: Internal. Maximum datasource age accepted, in seconds, or None for no age limit."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"max_age_seconds"})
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
    age = self._settings.get("max_age_seconds")
    if age is not None and not is_number(age, above=0):
      raise ValueError(f"calculators.{self.name}.settings.max_age_seconds: must be a number above 0")
    self._max_seconds = None if age is None else float(age)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _run(self, state: PipelineState) -> None:
    """Read all configured datasource fields and settings, then publish one consistent snapshot.

    Args:
      state: Run state of the current pipeline tick."""
    client = Entities(self.ctx.state)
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
