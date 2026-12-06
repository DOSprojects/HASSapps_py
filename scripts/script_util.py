"""
Shared helper utilities for deployment and maintenance scripts.

This module centralizes common operations such as repository path resolution,
secrets loading, SSH connection setup, and filesystem helpers used by scripts.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import getpass
import os
import posixpath
from pathlib import Path
from typing import Any

import yaml


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================
def get_repo_root(script_file: str) -> Path:
  return Path(script_file).resolve().parents[1]


def load_secrets() -> dict[str, object]:
  """Load deployment settings from the root secrets.yaml, which is never uploaded to the Docker host."""
  secrets_file = get_repo_root(__file__) / "secrets.yaml"
  if not secrets_file.exists():
    return {}
  with secrets_file.open("rb") as stream:
    return yaml.safe_load(stream) or {}


def get_credentials() -> tuple[str, str, str | None, str | None]:
  """Return SSH and root-path credentials from loaded secrets."""
  secrets = load_secrets()
  user = str(secrets.get("docker_user", "")).strip()
  host = str(secrets.get("docker_host", "")).strip()
  password = str(secrets.get("docker_pwd", "")).strip() or None
  remote_root = str(secrets.get("docker_root", "")).strip() or None
  return user, host, password, remote_root


def connect_ssh() -> Any:
  """Create and return an authenticated SSH client connection."""
  import paramiko

  user, host, pwd, _ = get_credentials()
  client = paramiko.SSHClient()
  client.load_system_host_keys()
  client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
  if pwd:
    try:
      client.connect(hostname=host, username=user, password=pwd, look_for_keys=False, allow_agent=False, timeout=10)
      return client
    except (paramiko.AuthenticationException, paramiko.SSHException):
      pass
  try:
    client.connect(hostname=host, username=user, look_for_keys=True, allow_agent=True, timeout=10)
    return client
  except (paramiko.AuthenticationException, paramiko.SSHException):
    prompt_password = getpass.getpass(f"SSH password for {user}@{host}: ")
    client.connect(hostname=host, username=user, password=prompt_password, look_for_keys=False, allow_agent=False, timeout=10)
    return client


def iter_files(local_root: Path, include_paths: list[str], excluded_dirs: set[str] | None = None):
  """Yield regular files under included paths (directories or single files), pruning excluded directories."""
  excluded_dirs = excluded_dirs or set()
  for base in include_paths:
    base_path = local_root / base
    if not base_path.exists():
      continue
    if base_path.is_file():
      yield base_path
      continue
    for root, dirs, files in os.walk(base_path):
      dirs[:] = [directory for directory in dirs if directory not in excluded_dirs]
      for filename in files:
        yield Path(root) / filename


def ensure_remote_dir(sftp: Any, remote_dir: str, created: set[str]) -> None:
  """Ensure a remote directory exists, creating parents when needed."""
  if not remote_dir or remote_dir in created:
    return
  parent = posixpath.dirname(remote_dir)
  if parent and parent != remote_dir:
    ensure_remote_dir(sftp, parent, created)
  try:
    sftp.stat(remote_dir)
  except FileNotFoundError:
    sftp.mkdir(remote_dir)
  created.add(remote_dir)
