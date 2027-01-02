"""Calculator ``read_measurements``: one snapshot of every datasource field of the topology per tick.

The values come from the Home Assistant state cache, so a read costs no network call, and every rule of the tick sees the same values.
It provides the quantity ``measurements``.

Public API:

  - ``ReadMeasurements``: the ``Rule`` that takes the snapshot. Its result is:

    ::

      {
        "values": {device id: {field: number}},
        "cumulative": {device id: {field: true or false}},
        "settings": {name: text},
      }

    - ``values``: for each topology device the numbers of its datasource fields,
      for example ``values["grid"]["power_in"]`` in kW.
      A field that is unavailable or older than ``max_age_seconds`` is absent,
      so a reader must treat a missing field as unknown.
    - ``cumulative``: for each topology device whether each datasource field is a meter that only grows (``cumulative: true`` in the topology),
      so a reader knows whether a number is a running total or a reading.
    - ``settings``: for each entity of ``entities`` its state as lower-case text,
      for example ``{"mode": "manual_idle"}``.
      A rule reads the snapshot of the tick,
      so every rule sees the same mode and presets and a change shows on the next tick.

Settings:

  - ``max_age_seconds``: required. A value whose ``last_updated`` is older than that counts as missing; 0 switches the age check off.

Behavior:

  - It has no inputs.
  - Each field is read with the reader of its type in the model (``EnergyModel.field_type``):
    a number, a switch (1 or 0) or a timestamp (Unix time).
  - A field without a usable value is left out, never set to zero, and a device without any value is left out.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import ClassVar

# OWN MODULES
from core import AppContext
from core.entities import Entities
from core.utils import is_number

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...result_store import ResultStore
from ...rule import PipelineState, Rule


# =============================================================================
# READ MEASUREMENTS CALCULATOR CLASS
# =============================================================================
class ReadMeasurements(Rule):
  """Snapshot every available datasource field and runtime setting for the current tick.

  Attributes:
    _SETTINGS: ClassVar. Supported age-filter setting names.
    _READERS: ClassVar. Mapping from model field types to Home Assistant reader methods.
    _max_seconds: Internal. Maximum datasource age accepted, in seconds, or None for no age limit.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"max_age_seconds"})
  _READERS: ClassVar[dict[str, str]] = {"float": "get_float", "bool": "get_bool", "timestamp": "get_timestamp"}

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule and validate the datasource age limit.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: ``max_age_seconds`` is missing or not a number of at least 0.
    """
    super().__init__(config, tick_seconds, model, ctx, store)
    age = self._settings.get("max_age_seconds")
    if age is None or not is_number(age, minimum=0):
      raise ValueError(f"calculators.{self.name}.settings.max_age_seconds: is required, a number of at least 0 (0 means no age check)")
    self._max_seconds = float(age) or None

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _run(self, state: PipelineState) -> None:
    """Read all configured datasource fields and settings, then publish one consistent snapshot.

    Args:
      state: Run state of the current pipeline tick.
    """
    client = Entities(self.ctx.state)
    # Group 1: the datasource fields of every topology device, read as numbers and age-checked.
    values: dict[str, dict[str, float]] = {}
    for device, info in self._model.devices.items():
      fields = {}
      for field, entity in info["data"].items():
        # Each field is read with the reader of its type: a number, a switch (1 or 0) or a timestamp (Unix time).
        reader = getattr(client, self._READERS[self._model.field_type(field)])
        value = reader(entity, max_age=self._max_seconds, now=self._at)
        if value is None:
          self._logger.debug("%s.%s: %s has no usable value (unknown, unreadable or older than %s s)", device, field, entity, self._max_seconds)
        else:
          fields[field] = float(value)
      if fields:
        values[device] = fields
    # Group 2: the helpers of the top-level ``entities:`` section (mode, policy, ...), read as text without an age check,
    # because a helper changes only when the user changes it.
    settings: dict[str, str] = {}
    for name, entity in self._model.settings.items():
      text = client.get_string(entity, lower=True)
      if text is not None:
        settings[name] = text
    # Store the collected values and settings as the result of this tick.
    cumulative = {device: dict(info["cumulative"]) for device, info in self._model.devices.items()}
    self._store_result({"values": values, "cumulative": cumulative, "settings": settings})
