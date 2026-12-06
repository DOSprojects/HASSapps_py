"""Read YAML configuration files for the runtime."""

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
# HELPER FUNCTIONS
# =============================================================================
def load_yaml(path: str | Path) -> dict[str, Any]:
  """Read one YAML mapping file and name the file when it is missing or invalid.

  An empty file is an empty mapping. Only plain YAML is accepted: the safe loader builds no Python objects.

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
