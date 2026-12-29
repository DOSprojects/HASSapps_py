"""Project store: resolve project configuration, secrets and runtime paths.

The project store provides immutable paths and resolved settings to the runtime and its components.

Public API:

  - ``ProjectStore``: frozen dataclass with ``project_root``, ``config``, ``secrets``, ``app_dir``, ``integration_dir``, ``module_dir``, ``log_dir`` and ``local_time``.

    - ``from_config``: build a store from the raw configuration and the secrets
    - ``default``: build a store with the default directories and UTC
    - ``get_secret``: one secret by name
    - ``logs``: the ``engine.logs`` settings, empty when absent
    - ``runtime_path``: path of ``project/_config/runtime.yaml``
  - ``resolve_secrets``: recursively replace every ``{"secret": "name"}`` mapping in a value by the secret.
  - ``SecretError``: a ``ValueError`` for a secret that is not configured.

Settings:

  - ``engine.app_dir``: directory of the applications (required)
  - ``engine.integration_dir``: directory of the integrations (required)
  - ``engine.module_dir``: directory of the project modules (``modules``)
  - ``engine.logs.log_dir``: directory of the log files (``log``)
  - ``location.time_zone``: IANA time zone of ``local_time`` (``UTC``)

Behavior:

  - Directories are resolved against the project root to absolute paths.
  - A mapping with the single key ``secret`` is replaced by the secret of that name; a missing secret raises ``SecretError`` naming it, never its value.
  - Secrets are resolved once, when the store is built.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

# OWN MODULES
from core.utils_time import LocalTime


# =============================================================================
# DATA TYPES
# =============================================================================
class SecretError(ValueError):
  """Raised when a configured secret cannot be resolved."""


# =============================================================================
# PROJECT STORE
# =============================================================================
@dataclass(frozen=True)
class ProjectStore:
  """Resolved project settings and absolute paths used by the runtime.

  Attributes:
    project_root (Path): Absolute root directory of the project.
    config (dict[str, Any]): Configuration after nested secret references are resolved.
    secrets (dict[str, Any]): Secret mapping retained for explicit runtime lookups.
    app_dir (Path): Absolute directory containing application files.
    integration_dir (Path): Absolute directory containing project integrations.
    module_dir (Path): Absolute directory of project modules, which the runtime adds to ``sys.path``.
    log_dir (Path): Absolute directory for rotating log files.
    local_time (LocalTime): Time context of the configured project time zone.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  project_root: Path
  config: dict[str, Any]
  secrets: dict[str, Any]
  app_dir: Path
  integration_dir: Path
  module_dir: Path
  log_dir: Path
  local_time: LocalTime

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @property
  def runtime_path(self) -> Path:
    """Path of ``runtime.yaml``: the apps to start and the log levels, both applied live when the file changes."""
    return self.project_root / "project" / "_config" / "runtime.yaml"

  @property
  def logs(self) -> dict[str, Any]:
    """Return the ``engine.logs`` settings of project.yaml, or an empty mapping when absent."""
    return self.config.get("engine", {}).get("logs") or {}

  @classmethod
  def default(cls, project_root: str | Path) -> ProjectStore:
    """Create a project store using runtime default directories and UTC.

    Args:
      project_root (str | Path): Project root directory.

    Returns:
      ProjectStore: Store populated with default directories and UTC time.
    """
    root = Path(project_root).expanduser().resolve()
    config = {
      "engine": {
        "app_dir": "apps",
        "integration_dir": "integrations",
        "logs": {"log_dir": "log"},
      },
    }
    return cls.from_config(root, config, {})

  @classmethod
  def from_config(cls, project_root: str | Path, config: dict[str, Any], secrets: dict[str, Any]) -> ProjectStore:
    """Build an immutable project store from raw configuration and secrets.

    Args:
      project_root (str | Path): Project root directory.
      config (dict[str, Any]): Raw project configuration mapping.
      secrets (dict[str, Any]): Secret values used to resolve configuration references.

    Returns:
      ProjectStore: Store with resolved settings, absolute runtime paths, and configured time zone.
    """
    root = Path(project_root).expanduser().resolve()
    resolved_config = resolve_secrets(config, secrets)
    engine = resolved_config.get("engine", {})
    logs = engine.get("logs") or {}
    location = resolved_config.get("location", {})
    return cls(
      project_root=root,
      config=resolved_config,
      secrets=dict(secrets),
      app_dir=(root / str(engine["app_dir"])).resolve(),
      integration_dir=(root / str(engine["integration_dir"])).resolve(),
      module_dir=(root / str(engine.get("module_dir", "modules"))).resolve(),
      log_dir=(root / str(logs.get("log_dir", "log"))).resolve(),
      local_time=LocalTime.from_name(str(location.get("time_zone", "UTC"))),
    )

  def get_secret(self, name: str) -> Any:
    """Return one configured secret or raise an explicit error.

    Args:
      name (str): Secret key to retrieve.

    Returns:
      Any: Configured value associated with ``name``.

    Raises:
      SecretError: A referenced secret name is not present in ``secrets``.
    """
    if name not in self.secrets:
      raise SecretError(f"Secret '{name}' is not configured")
    return self.secrets[name]


# =============================================================================
# SECRET RESOLUTION
# =============================================================================
def resolve_secrets(value: Any, secrets: dict[str, Any]) -> Any:
  """Recursively replace nested secret references in a configuration value.

  Args:
    value (Any): Scalar, mapping, or list that may contain ``{"secret": "name"}``.
    secrets (dict[str, Any]): Secret values keyed by reference name.

  Returns:
    Any: Value with all nested secret references replaced.

  Raises:
    SecretError: No configured value exists for ``name``.
  """
  if isinstance(value, dict):
    if len(value) == 1 and "secret" in value:
      name = str(value["secret"])
      if name not in secrets:
        raise SecretError(f"Secret '{name}' is not configured")
      return secrets[name]
    return {str(key): resolve_secrets(item, secrets) for key, item in value.items()}
  if isinstance(value, list):
    return [resolve_secrets(item, secrets) for item in value]
  return value
