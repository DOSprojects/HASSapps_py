"""Build the HASSapps Docker image on the remote Docker host.

Run it after changes to ``pyproject.toml`` dependencies, ``_docker/Dockerfile`` or ``_docker/entrypoint.sh``, which are baked into the image.
Deploy the files first with ``scripts/copy2host.py``. The container is not recreated: do that afterwards so it uses the new image.
"""

from __future__ import annotations

import posixpath
import re
import shlex
import sys

import paramiko
from script_util import connect_ssh, get_credentials

_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]*$")


def main() -> int:
  """Build the image from the deployed sources and stream the Docker output."""
  image = sys.argv[1].strip() if len(sys.argv) > 1 else "hassapps_py"
  if not _IMAGE_RE.fullmatch(image):
    print(f"ERROR: Invalid image name: {image}")
    return 1
  remote_root = (get_credentials()[3] or "").strip()
  if not posixpath.isabs(remote_root) or posixpath.normpath(remote_root) == "/":
    print("ERROR: missing or unsafe docker_root in secrets.yaml")
    return 1
  try:
    client = connect_ssh()
  except (paramiko.SSHException, OSError) as exc:
    print(f"ERROR: SSH connection failed: {exc}")
    return 1
  try:
    command = f"cd {shlex.quote(posixpath.normpath(remote_root))} && docker build -f _docker/Dockerfile -t {image} . 2>&1"
    _, stdout, _ = client.exec_command(command)
    for line in stdout:
      print(line.rstrip())
    if stdout.channel.recv_exit_status() != 0:
      print(f"Build failed for image: {image}")
      return 1
    print(f"SUCCESS: image built: {image}. Recreate the container so it uses the new image.")
    return 0
  except (paramiko.SSHException, OSError) as exc:
    print(f"ERROR: remote command failed: {exc}")
    return 1
  finally:
    client.close()


if __name__ == "__main__":
  raise SystemExit(main())
