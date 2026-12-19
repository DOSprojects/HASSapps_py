"""Settings of the energy controller: read the yaml dict and validate it.

The settings have a ``topology``, ``settings`` (the ``tick_seconds`` clock, and setting name to Home Assistant helper entity) and three sections of rules: ``calculators``, ``arbitrators`` and ``actors``. A section maps
an instance name to ``use`` (the registered class, default the name), ``mode``, ``n_ticks`` (or ``every_seconds`` for a calculator), ``input``, ``provides`` and
``options``. A rule provides one quantity, named by the required ``provides``, and reads the quantities named in ``input``, so a reader never names a producer.
``Config.parse`` collects every problem and raises them together; it does not build any rule."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any

# OWN MODULES

# =============================================================================
# GLOBALS
# =============================================================================
ROLES = ("calculators", "arbitrators", "actors")
TOP_KEYS = {"topology", "settings", *ROLES}
ENTRY_KEYS = {"use", "mode", "n_ticks", "every_seconds", "input", "provides", "options"}
# the roles a rule may read as input; a later phase is never readable
READABLE = {"calculators": {"calculators"}, "arbitrators": {"calculators", "arbitrators"}, "actors": set(ROLES)}
MIN_TICK_SECONDS = 1.0


# =============================================================================
# RULE SPECIFICATION CLASS
# =============================================================================
@dataclass(frozen=True)
class RuleSpec:
  """One enabled rule as configured.

  Attributes:
    name: Instance name, unique over all sections.
    role: Section of the rule: ``calculators``, ``arbitrators`` or ``actors``.
    use: Name of the registered class.
    n_ticks: The rule takes part in every n-th base tick; None for a free-timed calculator.
    every_seconds: Period of a free-timed calculator; None for a tick-driven rule.
    input: Quantities it reads; each is provided by exactly one other rule.
    provides: The quantity it provides, the name under which its result is stored and read.
    options: Settings owned by the rule."""

  name: str
  role: str
  use: str
  n_ticks: int | None
  every_seconds: float | None
  input: tuple[str, ...]
  provides: str
  options: dict[str, Any]


# =============================================================================
# CONFIG CLASS
# =============================================================================
@dataclass(frozen=True)
class Config:
  """Validated settings.

  Attributes:
    tick_seconds: Period of the base tick.
    topology: Raw topology, read and checked by ``EnergyModel``.
    rules: Enabled rules in running order: calculators, arbitrators, actors, each after the rules it reads.
    settings: Raw runtime settings, a mapping of setting name to the Home Assistant helper entity; checked by ``EnergyModel``."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Instance attributes (No Class Variables)
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  tick_seconds: float
  topology: dict[str, Any]
  rules: tuple[RuleSpec, ...]
  settings: dict[str, Any] = field(default_factory=dict)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def section(self, role: str) -> tuple[RuleSpec, ...]:
    """Return the rules of one section in running order."""
    return tuple(spec for spec in self.rules if spec.role == role)

  @classmethod
  def parse(cls, settings: Mapping[str, Any], known: Mapping[str, Collection[str]]) -> Config:
    """Validate the settings and return them in running order.

    Args:
      settings: The merged yaml settings of the app.
      known: Registered class names per section.

    Raises:
      ValueError: Lists every problem."""
    problems: list[str] = []
    unknown = sorted(str(key) for key in settings if key not in TOP_KEYS)
    if unknown:
      problems.append(f"unknown settings {', '.join(unknown)}")
    runtime = settings.get("settings", {})
    if not isinstance(runtime, dict):
      problems.append("settings: must be a mapping of setting names to helper entities")
      runtime = {}
    tick = cls._tick_seconds(runtime.get("tick_seconds"), problems)
    runtime = {key: value for key, value in runtime.items() if key != "tick_seconds"}
    topology = settings.get("topology")
    if not isinstance(topology, dict) or not topology:
      problems.append("topology: required, a mapping of kinds to devices")
      topology = {}
    entries: dict[str, tuple[str, Any]] = {}
    for role in ROLES:
      section = settings.get(role)
      if section is None:
        continue
      if not isinstance(section, dict):
        problems.append(f"{role}: must be a mapping of instance names to settings")
        continue
      for name, raw in section.items():
        if str(name) in entries:
          problems.append(f"{role}.{name}: name already used in {entries[str(name)][0]}")
          continue
        entries[str(name)] = (role, raw)
    specs = [spec for name, (role, raw) in entries.items() if (spec := cls._entry(role, name, raw, known, problems)) is not None]
    names = {spec.name for spec in specs}
    switched_off = set(entries) - names
    ordered = cls._order(specs, entries, switched_off, problems)
    if problems:
      raise ValueError("Invalid energy settings: " + "; ".join(problems))
    return cls(tick, dict(topology), ordered, dict(runtime))

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Private methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @staticmethod
  def _tick_seconds(value: Any, problems: list[str]) -> float:
    """Return the base tick, or record why it is invalid."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < MIN_TICK_SECONDS:
      problems.append(f"settings.tick_seconds: required, a number of at least {MIN_TICK_SECONDS:g}")
      return MIN_TICK_SECONDS
    return float(value)

  @staticmethod
  def _entry(role: str, name: str, raw: Any, known: Mapping[str, Collection[str]], problems: list[str]) -> RuleSpec | None:
    """Return the rule of one entry, or None when it is switched off or invalid; invalid parts are recorded in ``problems``."""
    where = f"{role}.{name}"
    if raw is None:
      raw = {}
    if not isinstance(raw, dict):
      problems.append(f"{where}: must be a mapping")
      return None
    count = len(problems)
    unknown = sorted(str(key) for key in raw if key not in ENTRY_KEYS)
    if unknown:
      problems.append(f"{where}: unknown keys {', '.join(unknown)}")
    mode = raw.get("mode", "on")
    if mode in ("on", True):
      enabled = True
    elif mode in ("off", False):
      enabled = False
    else:
      problems.append(f"{where}.mode: must be on or off")
      enabled = False
    use = str(raw.get("use", name))
    if enabled and use not in known.get(role, ()):
      problems.append(f"{where}.use: unknown {use!r}; known: {', '.join(sorted(known.get(role, ()))) or 'none'}")
    n_ticks, every = raw.get("n_ticks"), raw.get("every_seconds")
    if n_ticks is not None and every is not None:
      problems.append(f"{where}: n_ticks and every_seconds exclude each other")
    if every is not None and role != "calculators":
      problems.append(f"{where}.every_seconds: only a calculator may run free-timed")
    if n_ticks is not None and (isinstance(n_ticks, bool) or not isinstance(n_ticks, int) or n_ticks < 1):
      problems.append(f"{where}.n_ticks: must be a whole number of at least 1")
    if every is not None and (isinstance(every, bool) or not isinstance(every, (int, float)) or every <= 0):
      problems.append(f"{where}.every_seconds: must be a positive number")
    inputs = raw.get("input", [])
    if not isinstance(inputs, list) or not all(isinstance(item, str) for item in inputs):
      problems.append(f"{where}.input: must be a list of quantity names")
      inputs = []
    provides = raw.get("provides")
    if provides is None:
      problems.append(f"{where}.provides: required")
      provides = name
    elif not isinstance(provides, str) or not provides.strip():
      problems.append(f"{where}.provides: must be a quantity name")
      provides = name
    options = raw.get("options", {})
    if options is None:
      options = {}
    if not isinstance(options, dict):
      problems.append(f"{where}.options: must be a mapping")
      options = {}
    if not enabled or len(problems) > count:
      return None
    return RuleSpec(name, role, use, None if every is not None else (n_ticks or 1), None if every is None else float(every), tuple(inputs), provides.strip(), options)

  @staticmethod
  def _order(specs: list[RuleSpec], entries: dict[str, tuple[str, Any]], off: set[str], problems: list[str]) -> tuple[RuleSpec, ...]:
    """Check the inputs and return the rules in running order, each after the rules that provide what it reads."""
    by_name = {spec.name: spec for spec in specs}
    provider: dict[str, RuleSpec] = {}
    for spec in specs:
      if spec.provides in provider:
        problems.append(f"{spec.role}.{spec.name}.provides: {spec.provides} is already provided by {provider[spec.provides].name}")
      else:
        provider[spec.provides] = spec
    # a switched-off or invalid rule still owns its quantity, so a reader gets a clear message
    off_quantities = {str(raw.get("provides", name)) if isinstance(raw, dict) else name for name, (_, raw) in entries.items() if name in off}
    graph: dict[str, tuple[str, ...]] = {}
    for spec in specs:
      valid: list[str] = []
      for item in spec.input:
        where = f"{spec.role}.{spec.name}.input"
        source = provider.get(item)
        if source is None and item in off_quantities:
          problems.append(f"{where}: {item} is switched off or invalid")
        elif source is None:
          problems.append(f"{where}: unknown quantity {item}")
        elif source.role not in READABLE[spec.role]:
          problems.append(f"{where}: {item} is in {source.role}, a {spec.role[:-1]} cannot read it")
        elif source.name == spec.name:
          problems.append(f"{where}: {item} reads itself")
        else:
          valid.append(source.name)
      graph[spec.name] = tuple(valid)
    pending = sorted(specs, key=lambda spec: ROLES.index(spec.role))
    ordered: list[RuleSpec] = []
    placed: set[str] = set()
    while pending:
      ready = next((spec for spec in pending if all(item in placed for item in graph[spec.name])), None)
      if ready is None:
        problems.append(f"input cycle between {', '.join(spec.name for spec in pending)}")
        break
      pending.remove(ready)
      placed.add(ready.name)
      ordered.append(by_name[ready.name])
    return tuple(ordered)
