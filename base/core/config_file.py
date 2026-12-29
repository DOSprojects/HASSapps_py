"""Config file: read YAML configuration files and merge app settings over their defaults.

Public API:

  - ``app_yaml_path(app_file)``: the optional YAML file of an app, the app file with the suffix ``.yaml``.
  - ``load_yaml(path)``: read one YAML mapping file.
  - ``merge_settings(defaults, overrides, source)``: merge the settings of an app YAML file over the defaults of its ``AppConfig``.

Behavior:

  - ``load_yaml`` uses the safe loader, so only plain YAML is accepted. An empty file is an empty mapping.
  - ``load_yaml`` raises ``FileNotFoundError`` for a missing file and ``ValueError`` for invalid YAML or a top level that is not a mapping.
    The message names the file and the line, never the offending source text, because that can be a secret value.
  - ``merge_settings`` merges mappings key by key at every depth; lists and scalars are replaced as a whole. It returns a new mapping.
  - ``merge_settings`` raises ``ValueError`` for an unknown top-level key, so a typo is an error, and for a mapping replaced by a non-mapping or the reverse.
    Keys below the top level are not checked, so a free-form mapping stays open.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from pathlib import Path
from typing import Any

# THIRD PARTY
import yaml


# =============================================================================
# PUBLIC FUNCTIONS
# =============================================================================
def app_yaml_path(app_file: str | Path) -> Path:
  """Return the optional YAML file of an app: the app file with the suffix ``.yaml``.

  Args:
    app_file (str | Path): Python file of the app.

  Returns:
    Path: Path of the YAML file; the file may not exist.
  """
  return Path(app_file).with_suffix(".yaml")


def load_yaml(path: str | Path) -> dict[str, Any]:
  """Read one YAML mapping file.

  An empty file is an empty mapping. Only plain YAML is accepted: no Python objects are built. Errors name the file, never the source text.

  Args:
    path (str | Path): YAML file to read.

  Returns:
    dict[str, Any]: Parsed top-level mapping.

  Raises:
    FileNotFoundError: The file does not exist.
    ValueError: The file is not valid YAML or its top level is not a mapping.
  """
  path = Path(path)
  try:
    text = path.read_text(encoding="utf-8")
  except FileNotFoundError:
    raise FileNotFoundError(f"Missing configuration file: {path}") from None
  try:
    data = yaml.safe_load(text)
  except yaml.YAMLError as exc:
    # The default message quotes the offending source line, which can be a secret value.
    mark = getattr(exc, "problem_mark", None)
    where = f" at line {mark.line + 1}" if mark is not None else ""
    raise ValueError(f"Invalid YAML in {path}{where}: {getattr(exc, 'problem', 'parse error')}") from None
  if data is None:
    return {}
  if not isinstance(data, dict):
    raise ValueError(f"Top level of {path} must be a mapping")
  return data


def merge_settings(defaults: dict[str, Any], overrides: dict[str, Any], source: str | Path) -> dict[str, Any]:
  """Merge the settings of an app YAML file over the defaults of its ``AppConfig``.

  Mappings merge key by key at every depth. Lists and scalars are replaced as a whole. Only top-level keys are checked against the defaults, so a
  typo is an error while the contents of a free-form mapping such as a topology stay open.

  Args:
    defaults (dict[str, Any]): Settings of the app code; they list every top-level key.
    overrides (dict[str, Any]): Settings read from the YAML file.
    source (str | Path): Name of the YAML file, used in error messages.

  Returns:
    dict[str, Any]: New merged mapping; the arguments are not changed.

  Raises:
    ValueError: A top-level key is unknown, or a mapping is replaced by a non-mapping or the reverse.
  """
  unknown = sorted(overrides.keys() - defaults.keys())
  if unknown:
    raise ValueError(f"Unknown settings in {source}: {', '.join(map(str, unknown))}")
  return _merge(defaults, overrides, "", source)


# =============================================================================
# LOCAL HELPERS
# =============================================================================
def _merge(defaults: dict[str, Any], overrides: dict[str, Any], prefix: str, source: str | Path) -> dict[str, Any]:
  """Merge two mappings recursively, naming the key path of a type conflict."""
  merged = dict(defaults)
  for key, value in overrides.items():
    current = defaults.get(key)
    if isinstance(current, dict) != isinstance(value, dict) and key in defaults and current is not None:
      raise ValueError(f"{source}: {prefix}{key} must be {'a mapping' if isinstance(current, dict) else 'not a mapping'}")
    merged[key] = _merge(current, value, f"{prefix}{key}.", source) if isinstance(current, dict) and isinstance(value, dict) else value
  return merged
