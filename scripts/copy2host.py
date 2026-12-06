"""
Synchronize selected repository files to the remote Docker host.

The script scans configured local paths, compares file timestamps against the
remote tree via SFTP, creates missing remote directories, and uploads only
newer files to reduce deployment time and network usage.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import hashlib
import posixpath

#
import paramiko

#
from script_util import connect_ssh, ensure_remote_dir, get_credentials, get_repo_root, iter_files

# =============================================================================
# GLOBALS
# =============================================================================
EXCLUDED_DIRS = {".cache", "__pycache__"}
INCLUDE_PATHS = ("base", "project", "_docker", "pyproject.toml")


def _same_content(local_file, sftp, remote_file: str, size: int) -> bool:
  digest = hashlib.sha256()
  with local_file.open("rb") as stream:
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
      digest.update(chunk)
  remote_digest = hashlib.sha256()
  with sftp.open(remote_file, "rb") as stream:
    remaining = size
    while remaining:
      chunk = stream.read(min(1024 * 1024, remaining))
      if not chunk:
        return False
      remote_digest.update(chunk)
      remaining -= len(chunk)
  return digest.digest() == remote_digest.digest()


# =============================================================================
# EXECUTION
# =============================================================================
def main() -> int:
  """Deploy changed files to the configured remote root via SFTP."""
  local_root = get_repo_root(__file__)
  user, host, _, remote_root = get_credentials()
  if not user or not host or not remote_root:
    print("ERROR: missing required key in secrets.yaml: docker_user, docker_host, or docker_root")
    return 1
  remote_root = posixpath.normpath(remote_root)
  if not posixpath.isabs(remote_root) or remote_root == "/":
    print(f"ERROR: unsafe docker_root: {remote_root}")
    return 1
  if not local_root.exists():
    print(f"ERROR: local root not found: {local_root}")
    return 1
  total: int = 0
  pushed: int = 0
  skipped: int = 0
  excluded: int = 0
  errors: int = 0
  failed: list[str] = []
  sftp = None
  try:
    ssh = connect_ssh()
  except (paramiko.SSHException, OSError) as e:
    print(f"ERROR: SSH connection failed: {e}")
    return 1
  try:
    sftp = ssh.open_sftp()
    created_dirs: set[str] = set()
    for local_file in iter_files(local_root, list(INCLUDE_PATHS), EXCLUDED_DIRS):
      rel_path = local_file.relative_to(local_root)
      rel_posix = rel_path.as_posix()
      if any(part in EXCLUDED_DIRS for part in rel_path.parts):
        if "__pycache__" in rel_path.parts:
          skipped += 1
          print(f"skipped: {rel_path.as_posix()} [compiled]")
        else:
          excluded += 1
          print(f"excluded: {rel_path.as_posix()} [dir]")
        continue
      total += 1
      remote_file = posixpath.join(remote_root, rel_posix)
      remote_dir = posixpath.dirname(remote_file)
      try:
        local_stat = local_file.stat()
        local_mtime = int(local_stat.st_mtime)
        local_size = local_stat.st_size
      except OSError:
        errors += 1
        failed.append(rel_posix)
        print(f"error: {rel_posix} [local-stat]")
        continue
      try:
        remote_stat = sftp.stat(remote_file)
        remote_mtime = int(remote_stat.st_mtime or -1)
        remote_size = remote_stat.st_size
      except FileNotFoundError:
        remote_mtime = -1
        remote_size = -1
      except OSError:
        errors += 1
        failed.append(rel_posix)
        print(f"error: {rel_posix} [remote-stat]")
        continue
      unchanged = local_size == remote_size and remote_size >= 0 and local_mtime <= remote_mtime and _same_content(local_file, sftp, remote_file, local_size)
      if unchanged:
        skipped += 1
        print(f"skipped: {rel_posix} [not-newer]")
        continue
      try:
        ensure_remote_dir(sftp, remote_dir, created_dirs)
        sftp.put(str(local_file), remote_file)
        pushed += 1
        print(f"pushed: {rel_posix} [local-newer]")
      except OSError as exc:
        errors += 1
        failed.append(rel_posix)
        print(f"error: {rel_posix} [upload] {exc}")
    # feedback summary
    print("")
    print("Deployment summary:")
    print(f"  considered: {total}")
    print(f"  pushed    : {pushed}")
    print(f"  skipped   : {skipped}")
    print(f"  excluded  : {excluded}")
    print(f"  errors    : {errors}")
    if failed:
      print("")
      print("Failed files:")
      for rel in failed:
        print(f"  {rel}")
    if errors > 0:
      print("Deployment finished with errors.")
      return 1
    print("Deployment completed. Restart the Python container on remote if required.")
    return 0
  finally:
    if sftp is not None:
      try:
        sftp.close()
      except OSError:
        pass
    ssh.close()


# =============================================================================
# ENTRY POINT
# =============================================================================
if __name__ == "__main__":
  raise SystemExit(main())
