"""
Repair ownership of remote HASSapps_PY files.

This script connects to the configured Docker host and executes a recursive
chown on a path inside docker_root so container and host processes can read
and write files with the expected user/group permissions.

Usage: fix_ownership.py [path]  (path is relative to docker_root, default "log", "." is the whole project)
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import getpass
import posixpath
import shlex
import sys

#
import paramiko

#
from script_util import connect_ssh, get_credentials, load_secrets


# =============================================================================
# EXECUTION
# =============================================================================
def main() -> int:
  """Fix ownership of files in the remote Python application log directory."""
  _user, _host, pwd, remote_root = get_credentials()
  secrets = load_secrets()
  owner = str(secrets.get("log_owner", "")).strip()
  group = str(secrets.get("log_group", "")).strip()
  if not remote_root or not owner or not group:
    print("ERROR: missing docker_root, log_owner, or log_group in secrets.yaml")
    return 1
  remote_root = posixpath.normpath(remote_root)
  if not posixpath.isabs(remote_root) or remote_root == "/":
    print(f"ERROR: unsafe docker_root: {remote_root}")
    return 1
  target = sys.argv[1].strip() if len(sys.argv) > 1 else "log"
  remote_logs_dir = posixpath.normpath(posixpath.join(remote_root, target.replace("\\", "/")))
  if remote_logs_dir != remote_root and not remote_logs_dir.startswith(remote_root + "/"):
    print(f"ERROR: path must stay inside {remote_root}: {target}")
    return 1
  client = None
  try:
    client = connect_ssh()
    command = f'sudo -S -p "" chown -R {shlex.quote(owner)}:{shlex.quote(group)} {shlex.quote(remote_logs_dir)}'
    stdin, stdout, stderr = client.exec_command(command)
    sudo_password = pwd or getpass.getpass("Sudo password: ")
    stdin.write(f"{sudo_password}\n")
    stdin.flush()
    stdin.channel.shutdown_write()
    exit_code = stdout.channel.recv_exit_status()
    out = stdout.read().decode("utf-8", errors="replace").strip()
    err = stderr.read().decode("utf-8", errors="replace").strip()
    if out:
      print(out)
    if err:
      print(err)
    if exit_code != 0:
      print("FAILED: log ownership update did not complete successfully.")
      return 1
    print(f"SUCCESS: ownership updated for {remote_logs_dir}")
    return 0
  except (paramiko.SSHException, OSError) as exc:
    print(f"ERROR: failed to fix remote log ownership: {exc}")
    return 1
  finally:
    if client is not None:
      client.close()


# =============================================================================
# ENTRY POINT
# =============================================================================
if __name__ == "__main__":
  raise SystemExit(main())
