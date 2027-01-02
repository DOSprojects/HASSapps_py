"""Actor ``result_log``: append the results of the tick to a JSON lines file.

Records what the other rules decided, so a day can be reviewed afterwards. It only reports and commands nothing.

Public API:

  - ``ResultLog``: the ``Rule`` that appends one line per run:

    ::

      {"ts": <Unix seconds>, "tick": <tick counter>, "results": {input name: result}}

    - ``results``: the report of every input that has a current result; a missing or stale input is left out.
      The report is what the rule returns from ``snapshot(level)``; by default its result.
      A value that is not plain JSON is converted: a dataclass becomes a dict, a set a list, an object with ``as_dict()`` that dict, anything else its text.
  - ``append_line(path, line, max_bytes)``: append one line to a file, rotating it first when it would grow beyond ``max_bytes``.

Settings:

  - ``file``: the JSON lines file inside the project root (required).
  - ``max_mb``: size in megabytes at which the file is renamed to ``<file>.1`` and a new one starts (default 5).
  - ``levels``: the level (``info`` or ``debug``) per input name; an input that is not listed is reported at ``info`` (default none).

Behavior:

  - Any number of inputs, of any role. The schedule (``n_ticks`` or ``n_seconds``) sets how often a line is written.
  - The file is written in a worker thread, so the tick does not wait on the disk.
  - One old file is kept, so the total size stays below twice ``max_mb``.
  - It writes in observe mode too, because the file is not a command.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import dataclasses
import json
import os
from pathlib import Path
from typing import Any, ClassVar

# OWN MODULES
from core import AppContext
from core.utils import is_number

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...result_store import ResultStore
from ...rule import PipelineState, Rule

# =============================================================================
# GLOBALS
# =============================================================================
DEFAULT_MAX_MB = 5.0
LEVELS = ("info", "debug")


# =============================================================================
# CLASSES
# =============================================================================
class ResultLog(Rule):
  """Append the results of the inputs to a JSON lines file.

  Attributes:
    _SETTINGS: Setting keys the rule accepts.
    _path: Internal. The log file.
    _max_bytes: Internal. Size at which the file rotates.
    _levels: Internal. Level per input name.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"file", "max_mb", "levels"})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: There is no input, or the file or the size is invalid.
    """
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"actors.{self.name}"
    problems: list[str] = []
    if not self.config.input:
      problems.append(f"{where}.input: needs at least one input")
    name = self._settings.get("file")
    root = Path(self.ctx.store.project_root).resolve()
    self._path = root
    if not isinstance(name, str) or not name:
      problems.append(f"{where}.settings.file: required text")
    elif not (root / name).resolve().is_relative_to(root):
      problems.append(f"{where}.settings.file: {name} escapes the project root")
    else:
      self._path = (root / name).resolve()
    max_mb = self._settings.get("max_mb", DEFAULT_MAX_MB)
    if not is_number(max_mb, above=0):
      problems.append(f"{where}.settings.max_mb: must be a number above 0")
      max_mb = DEFAULT_MAX_MB
    self._max_bytes = int(float(max_mb) * 1024 * 1024)
    levels = self._settings.get("levels", {})
    if not isinstance(levels, dict) or any(name not in self.config.input or level not in LEVELS for name, level in levels.items()):
      problems.append(f"{where}.settings.levels: must map an input name to one of {', '.join(LEVELS)}")
      levels = {}
    self._levels: dict[str, str] = levels
    if problems:
      raise ValueError("; ".join(problems))

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def _run(self, state: PipelineState) -> None:
    """Append one line with the current results of the inputs.

    Args:
      state: Run state of the tick, shared with the other rules.

    Raises:
      OSError: The file cannot be written; the failure is logged and counted.
    """
    results = {}
    for name in self.config.input:
      if self._read_input(name) is None:
        continue
      try:
        report = self._store.report(name, self._levels.get(name, "info"))
      except Exception:
        self._logger.exception("%s: the report of %s failed", self.name, name)
        continue
      if report is not None:
        results[name] = report
    line = json.dumps({"ts": int(self._at), "tick": self._tick, "results": results}, default=_plain, separators=(",", ":"))
    await asyncio.to_thread(append_line, self._path, line, self._max_bytes)


# =============================================================================
# FUNCTIONS
# =============================================================================
def append_line(path: Path, line: str, max_bytes: int) -> None:
  """Append one line to a file, rotating it first when it would grow beyond ``max_bytes``.

  Args:
    path: The file; its folder is created when missing.
    line: The text of the line, without a line end.
    max_bytes: Size limit of the file; the full file becomes ``<name>.1`` and replaces an older one.

  Raises:
    OSError: The folder or the file cannot be written.
  """
  path.parent.mkdir(parents=True, exist_ok=True)
  if path.exists() and path.stat().st_size + len(line) + 1 > max_bytes:
    os.replace(path, path.with_name(path.name + ".1"))
  with path.open("a", encoding="utf-8", newline="\n") as handle:
    handle.write(line + "\n")


def _plain(value: Any) -> Any:
  """Convert a value that JSON cannot hold: a dataclass to a dict, a set to a sorted list, an object with ``as_dict()`` to that dict, anything else to its text."""
  if dataclasses.is_dataclass(value) and not isinstance(value, type):
    return dataclasses.asdict(value)
  if isinstance(value, (set, frozenset)):
    return sorted(value, key=str)
  as_dict = getattr(value, "as_dict", None)
  if callable(as_dict):
    return as_dict()
  return str(value)
