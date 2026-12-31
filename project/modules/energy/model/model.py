"""Model: energy topology model.

Public API:

  - ``EnergyModel``: registers the devices of a topology:

    - ``field_type(field)``: the value type of a datasource field: ``float``, ``bool`` or ``timestamp``; a field that is not in ``_FIELD_TYPES`` is a ``float``
    - ``validate()``: fail when the topology has configuration problems

Behavior:

  - A topology maps a kind (grid, inverter, solar, battery, home) to named devices.
    A device has a ``datasource`` of field name to sensor entity.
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

# Value type of every datasource field in use: ``float`` (the default for a field not listed), ``bool`` (a switch) or ``timestamp`` (Unix time).


# =============================================================================
# CLASSES
# =============================================================================
class EnergyModel:
  """Register the devices of a topology.

  Attributes:
    _FIELD_TYPES: Value type defaults for datasource fields.
    problems: Configuration problems found while building the model; ``validate`` raises them.
    devices: Per device id: ``kind``, ``data`` (field name to sensor entity) and the full ``config``.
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
    "tstamp": "timestamp",
    "active": "bool",
  }

  @staticmethod
  def field_type(field: str) -> str:
    """Return the value type of a datasource field: ``float``, ``bool`` or ``timestamp``; a field that is not in ``_FIELD_TYPES`` is a ``float``.

    Args:
      field: Datasource field name.

    Returns:
      str: ``float``, ``bool`` or ``timestamp``.
    """
    return EnergyModel._FIELD_TYPES.get(field, "float")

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
    data = self._entities(f"{where}.datasource", datasource)
    self.devices[owner] = {"kind": kind, "data": data, "config": config}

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
