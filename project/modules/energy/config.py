"""Settings of the energy controller: read the yaml dict and validate it.

The settings have a ``topology`` and ``settings`` (the ``tick_seconds`` clock and Home Assistant helper entities), plus three rule sections: ``calculators``,
``arbitrators`` and ``actors``. A section maps
an instance name to ``use`` (the registered class, default the name), ``mode``, ``n_ticks`` (or ``every_seconds`` for a calculator), ``input``, ``provides`` and
``_OPTIONS``. A rule provides one quantity, named by the required ``provides``, and reads the quantities named in ``input``, so a reader never names a producer.
``Config.parse`` collects every problem and raises them together; it does not build any rule."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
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
class RuleConfig:
  """One enabled rule as configured.

  Attributes:
    name: Instance name, unique over all sections.
    role: Section of the rule: ``calculators``, ``arbitrators`` or ``actors``.
    use: Name of the registered class.
    n_ticks: The rule takes part in every n-th base tick; None for a free-timed calculator.
    every_seconds: Period of a free-timed calculator; None for a tick-driven rule.
    input: Quantities it reads; each is provided by exactly one other rule.
    provides: The quantity it provides, the name under which its result is stored and read.
    options: Settings owned by the rule.
    observe: True for an actor in mode ``observe``: it runs, but its writes and events are only logged."""

  name: str
  role: str
  use: str
  n_ticks: int | None
  every_seconds: float | None
  input: tuple[str, ...]
  provides: str
  options: dict[str, Any]
  observe: bool = False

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
  rules: tuple[RuleConfig, ...]
  settings: dict[str, Any] = field(default_factory=dict)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def section(self, role: str) -> tuple[RuleConfig, ...]:
    """Return the rules of one section in running order.

    Args:
      role: Section name to select.

    Returns:
      The rules in the requested section."""
    return tuple(rule_config for rule_config in self.rules if rule_config.role == role)

  @classmethod
  def parse(cls, settings: Mapping[str, Any], known: Mapping[str, Collection[str]], commanding: Collection[str] = ()) -> Config:
    """Validate the settings and return them in running order.

    Args:
      settings: The merged yaml settings of the app.
      known: Registered class names per section.
      commanding: Names of the registered actor classes that command a device; each may read only the last arbitrator.

    Returns:
      The validated settings.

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
    rule_configs = [rule_config for name, (role, raw) in entries.items() if (rule_config := cls._entry(role, name, raw, known, problems)) is not None]
    names = {rule_config.name for rule_config in rule_configs}
    switched_off = set(entries) - names
    ordered = cls._order(rule_configs, entries, switched_off, problems)
    problems.extend(cls._commanding_problems(ordered, set(commanding)))
    if problems:
      raise ValueError("Invalid energy settings: " + "; ".join(problems))
    return cls(tick, dict(topology), ordered, dict(runtime))

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Private methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @staticmethod
  def _tick_seconds(value: Any, problems: list[str]) -> float:
    """Return the base tick, or record why it is invalid.

    Args:
      value: The configured tick.
      problems: List to which problems are appended."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < MIN_TICK_SECONDS:
      problems.append(f"settings.tick_seconds: required, a number of at least {MIN_TICK_SECONDS:g}")
      return MIN_TICK_SECONDS
    return float(value)

  @staticmethod
  def _entry(role: str, name: str, raw: Any, known: Mapping[str, Collection[str]], problems: list[str]) -> RuleConfig | None:
    """Return the rule of one entry, or None when it is switched off or invalid; invalid parts are recorded in ``problems``.

    Args:
      role: Section of the rule.
      name: Instance name.
      raw: The unvalidated entry settings.
      known: Registered class names per section.
      problems: List to which problems are appended."""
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
    observe = False
    if mode in ("on", True):
      enabled = True
    elif mode in ("off", False):
      enabled = False
    elif mode == "observe" and role == "actors":
      enabled = observe = True
    else:
      problems.append(f"{where}.mode: must be {'on, observe or off' if role == 'actors' else 'on or off'}")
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
    return RuleConfig(
      name, role, use, None if every is not None else (n_ticks or 1),
      None if every is None else float(every), tuple(inputs), provides.strip(), options, observe,
    )

  @staticmethod
  def _order(rule_configs: list[RuleConfig], entries: dict[str, tuple[str, Any]], off: set[str], problems: list[str]) -> tuple[RuleConfig, ...]:
    """Check the inputs and return the rules in running order, each after the rules that provide what it reads.

    Args:
      rule_configs: The valid rule configurations.
      entries: All configured entries by name, as section and raw settings.
      off: Names of switched-off or invalid entries.
      problems: List to which problems are appended.

    Returns:
      The rules in running order."""
    by_name = {rule_config.name: rule_config for rule_config in rule_configs}
    provider: dict[str, RuleConfig] = {}
    for rule_config in rule_configs:
      if rule_config.provides in provider:
        problems.append(f"{rule_config.role}.{rule_config.name}.provides: {rule_config.provides} is already provided by {provider[rule_config.provides].name}")
      else:
        provider[rule_config.provides] = rule_config
    # a switched-off or invalid rule still owns its quantity, so a reader gets a clear message
    off_quantities = {str(raw.get("provides", name)) if isinstance(raw, dict) else name for name, (_, raw) in entries.items() if name in off}
    graph: dict[str, tuple[str, ...]] = {}
    for rule_config in rule_configs:
      valid: list[str] = []
      for item in rule_config.input:
        where = f"{rule_config.role}.{rule_config.name}.input"
        source = provider.get(item)
        if source is None and item in off_quantities:
          problems.append(f"{where}: {item} is switched off or invalid")
        elif source is None:
          problems.append(f"{where}: unknown quantity {item}")
        elif source.role not in READABLE[rule_config.role]:
          problems.append(f"{where}: {item} is in {source.role}, a {rule_config.role[:-1]} cannot read it")
        elif source.name == rule_config.name:
          problems.append(f"{where}: {item} reads itself")
        else:
          valid.append(source.name)
      graph[rule_config.name] = tuple(valid)
    pending = sorted(rule_configs, key=lambda rule_config: ROLES.index(rule_config.role))
    ordered: list[RuleConfig] = []
    placed: set[str] = set()
    while pending:
      ready = next((rule_config for rule_config in pending if all(item in placed for item in graph[rule_config.name])), None)
      if ready is None:
        problems.append(f"input cycle between {', '.join(rule_config.name for rule_config in pending)}")
        break
      pending.remove(ready)
      placed.add(ready.name)
      ordered.append(by_name[ready.name])
    return tuple(ordered)

  @staticmethod
  def _commanding_problems(rule_configs: Sequence[RuleConfig], commanding: set[str]) -> list[str]:
    """Return the commanding actors that do not read only the last arbitrator, so no command bypasses the safeguard.

    Args:
      rule_configs: The rules in running order.
      commanding: Names of the actor classes that command a device.

    Returns:
      One message per violation; empty when all commanding actors are fine."""
    arbitrators = {rule_config.provides for rule_config in rule_configs if rule_config.role == "arbitrators"}
    read_by_arbitrators = {item for rule_config in rule_configs if rule_config.role == "arbitrators" for item in rule_config.input}
    problems: list[str] = []
    for rule_config in rule_configs:
      if rule_config.role != "actors" or rule_config.use not in commanding:
        continue
      for item in rule_config.input:
        if item not in arbitrators:
          problems.append(f"actors.{rule_config.name}.input: {item} is not an arbitrator, a commanding actor reads only the last one")
        elif item in read_by_arbitrators:
          problems.append(f"actors.{rule_config.name}.input: {item} is not the last arbitrator")
    return problems
