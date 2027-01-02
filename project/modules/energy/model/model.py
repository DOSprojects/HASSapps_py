"""Model: energy topology model.

Public API:

  - ``EnergyModel``: registers the devices of a topology:

    - ``field_type(field)``: the value type of a datasource field: ``float``, ``bool`` or ``timestamp``
    - ``validate()``: fail when the topology has configuration problems

Behavior:

  - A datasource field must be one of ``_FIELD_TYPES``; an unknown name is a configuration problem, so a typo cannot read as a number silently.
  - A topology maps a kind (grid, inverter, solar, battery, home) to named devices.
    A device has a ``datasource`` of field name to sensor entity, or to ``{entity: ..., cumulative: true}``.
    ``cumulative`` (default false) marks a meter that only grows and may restart from 0 (energy, volume); it is kept in ``devices[id]["cumulative"]``.
  - The model keeps only that. Every other key of a device (``settings``, ``inverter``, ``functions``) belongs to the rule that uses it and is
    available in ``devices[id]["config"]``.
  - ``EnergyModel`` collects configuration problems instead of failing at the first one; ``validate`` raises them all.
  - It does not talk to Home Assistant.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any, ClassVar

# Value type of every datasource field: ``float``, ``bool`` (a switch) or ``timestamp`` (Unix time).


# =============================================================================
# CLASSES
# =============================================================================
class EnergyModel:
  """Register the devices of a topology.

  Attributes:
    _FIELD_TYPES: Value type defaults for datasource fields.
    problems: Configuration problems found while building the model; ``validate`` raises them.
    devices: Per device id: ``kind``, ``data`` (field name to sensor entity), ``cumulative`` (field name to whether it is a meter) and the full ``config``.
    settings: Runtime setting name to Home Assistant helper entity.
    """

  _FIELD_TYPES: ClassVar[dict[str, str]] = {
    "power_in": "float",
    "power_out": "float",
    "power_in_out": "float",
    "energy_in": "float",
    "energy_out": "float",
    "cap_pct": "float",
    "tariff": "float",
    "year_mean": "float",
    "month_peak": "float",
    "timestamp": "timestamp",
    "active": "bool",
  }

  @staticmethod
  def field_type(field: str) -> str:
    """Return the value type of a datasource field: ``float``, ``bool`` or ``timestamp``.

    Args:
      field: Datasource field name.

    Returns:
      str: ``float``, ``bool`` or ``timestamp``.

    Raises:
      KeyError: The field is not in ``_FIELD_TYPES``; the model rejects such a field at load.
    """
    return EnergyModel._FIELD_TYPES[field]

  def __init__(self, topology: dict[str, Any], settings: dict[str, Any] | None = None) -> None:
    """Register the devices of a topology and the runtime settings; a faulty device is skipped and recorded in ``problems``.

    Args:
      topology: The raw topology.
      settings: The settings.
    """
    self.devices: dict[str, dict[str, Any]] = {}
    self.problems: list[str] = []
    self.settings = self._entities("settings", settings or {})
    for kind, nodes in topology.items():
      if not isinstance(nodes, dict):
        self.problems.append(f"{kind}: devices must be a mapping")
        continue
      for owner, raw in nodes.items():
        self._add_device(str(kind), str(owner), raw)

  def validate(self) -> None:
    """Fail when the topology has configuration problems.

    Raises:
      ValueError: Lists every problem.
    """
    if self.problems:
      raise ValueError("Invalid energy topology: " + "; ".join(self.problems))

  def _add_device(self, kind: str, owner: str, config: Any) -> None:
    """Register one device and its datasource, or record why it is invalid.

    Args:
      kind: Device kind.
      owner: Device name.
      config: The unvalidated device configuration.
    """
    where = f"{kind}.{owner}"
    if owner in self.devices:
      self.problems.append(f"{where}: duplicate device name")
      return
    if not isinstance(config, dict):
      self.problems.append(f"{where}: device must be a mapping")
      return
    datasource = config.get("datasource", {})
    if not isinstance(datasource, dict):
      self.problems.append(f"{where}: datasource must be a mapping")
      return
    data: dict[str, str] = {}
    cumulative: dict[str, bool] = {}
    for name, raw in datasource.items():
      if name not in self._FIELD_TYPES:
        self.problems.append(f"{where}.datasource.{name}: unknown field; use one of {', '.join(self._FIELD_TYPES)}")
        continue
      if isinstance(raw, dict):
        if not set(raw) <= {"entity", "cumulative"}:
          self.problems.append(f"{where}.datasource.{name}: only entity and cumulative are allowed")
          continue
        entity, flag = raw.get("entity"), raw.get("cumulative", False)
      else:
        entity, flag = raw, False
      if not isinstance(flag, bool):
        self.problems.append(f"{where}.datasource.{name}.cumulative: must be true or false")
        continue
      checked = self._entities(f"{where}.datasource", {name: entity})
      if checked:
        data[str(name)], cumulative[str(name)] = checked[name], flag
    self.devices[owner] = {"kind": kind, "data": data, "cumulative": cumulative, "config": config}

  def _entities(self, where: str, raw: dict[str, Any]) -> dict[str, str]:
    """Return a mapping of name to entity; a value that is not a sensor entity is recorded in ``problems`` and left out.

    Args:
      where: Path of the value used in problem messages.
      raw: Mapping of name to entity.

    Returns:
      dict[str, str]: Entity per name, without the invalid values.
    """
    entities: dict[str, str] = {}
    for name, entity in raw.items():
      if not isinstance(entity, str) or not entity.strip() or entity.strip().startswith("="):
        self.problems.append(f"{where}.{name}: must be a sensor entity")
        continue
      entities[str(name)] = entity.strip()
    return entities
