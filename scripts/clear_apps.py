"""
Clear the remote HASSapps_PY base, project and log directories over SSH.

This script connects to the configured Docker host, runs a privileged remove
command for all entries inside the remote base, project and log folders, and reports
the command result to stdout/stderr for operational use.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import posixpath
import shlex
import sys

#
import paramiko

#
from script_util import connect_ssh, get_credentials


# =============================================================================
# HELPERS
# =============================================================================
def _clear_directory(client, directory: str, password: str | None) -> tuple[int, str, str]:
  """Remove directory contents while preserving the directory itself."""
  command = f'sudo -S -p "" find {shlex.quote(directory)} -mindepth 1 -maxdepth 1 -exec rm -rf -- {{}} +'
  stdin, stdout, stderr = client.exec_command(command)
  stdin.write(f"{password or ''}\n")
  stdin.flush()
  stdin.channel.shutdown_write()
  exit_code = stdout.channel.recv_exit_status()
  out = stdout.read().decode("utf-8", errors="replace").strip()
  err = stderr.read().decode("utf-8", errors="replace").strip()
  return exit_code, out, err


# =============================================================================
# EXECUTION
# =============================================================================
def main() -> int:
  """Clear remote Python base, project and log directories."""
  if "--yes" not in sys.argv[1:]:
    print("Refusing to delete remote files without --yes.")
    print("Usage: clear_apps.py --yes")
    return 2
  _user, _host, pwd, remote_root = get_credentials()
  if not remote_root:
    print("ERROR: missing docker_root in secrets.yaml")
    return 1
  remote_root = posixpath.normpath(remote_root)
  if not posixpath.isabs(remote_root) or remote_root == "/":
    print(f"ERROR: unsafe docker_root: {remote_root}")
    return 1
  client = None
  try:
    client = connect_ssh()
    for name in ("project", "base", "log"):
      directory = posixpath.join(remote_root, name)
      exit_code, out, err = _clear_directory(client, directory, pwd)
      if out:
        print(out)
      if err:
        print(err)
      if exit_code != 0:
        print(f"FAILED: {directory} was not cleared successfully.")
        return 1
      print(f"SUCCESS: cleared all contents of {directory}")
    return 0
  except (paramiko.SSHException, OSError) as exc:
    print(f"ERROR: failed to clear remote project or base directory: {exc}")
    return 1
  finally:
    if client is not None:
      client.close()


# =============================================================================
# ENTRY POINT
# =============================================================================
if __name__ == "__main__":
  raise SystemExit(main())
