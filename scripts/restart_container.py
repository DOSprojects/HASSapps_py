"""
Restart a Docker container on the remote Docker host.

This helper validates a provided container name, opens an SSH session using
credentials from project secrets, executes docker restart remotely, and
reports command output and failures for deployment troubleshooting.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import re
import sys

#
import paramiko

#
from script_util import connect_ssh

# =============================================================================
# GLOBALS
# =============================================================================
_CONTAINER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


# =============================================================================
# EXECUTION
# =============================================================================
def main() -> int:
  """Validate input and restart one remote Docker container via SSH."""
  if len(sys.argv) < 2:
    print("Usage: restart_container.py <container_name>")
    return 1
  # validate container name
  container_name = sys.argv[1].strip()
  if not _CONTAINER_RE.fullmatch(container_name):
    print(f"ERROR: Invalid container name: {container_name}")
    print("Allowed characters: letters, numbers, underscore, dash, dot.")
    return 1
  # connect to remote host and restart container
  try:
    client = connect_ssh()
  except (paramiko.SSHException, OSError) as exc:
    print(f"ERROR: SSH connection failed: {exc}")
    return 1
  try:
    cmd = f"docker restart {container_name}"
    _, stdout, stderr = client.exec_command(cmd)
    exit_code = stdout.channel.recv_exit_status()
    # read output and error streams
    out = stdout.read().decode("utf-8", errors="replace").strip()
    err = stderr.read().decode("utf-8", errors="replace").strip()
    if out:
      print(out)
    if err:
      print(err)
    if exit_code != 0:
      print(f"Restart failed for container: {container_name}")
      return 1
    print(f"SUCCESS: container restarted: {container_name}")
    return 0
  except (paramiko.SSHException, OSError) as exc:
    print(f"ERROR: remote command failed: {exc}")
    return 1
  finally:
    client.close()


# =============================================================================
# ENTRY POINT
# =============================================================================
if __name__ == "__main__":
  raise SystemExit(main())
