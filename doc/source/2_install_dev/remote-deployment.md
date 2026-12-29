# Remote deployment

Deployment scripts run on the development machine over SSH:

```text
python scripts\clear_apps.py --yes
python scripts\copy2host.py
python scripts\restart_container.py <container name>
```

`clear_apps.py` removes the remote `base/`, `project/` and `log/` contents. Use it only when a clean copy is intended. `copy2host.py` then uploads `base/`, `project/`, `_docker/` and `pyproject.toml`, including `project/_config/secrets.yaml`.

The remote root and SSH settings (`docker_user`, `docker_host`, `docker_pwd`, `docker_root`) are read from the root `secrets.yaml`, which is never uploaded. The Docker host must already have the Docker image or Compose deployment expected by the restart script.

The VS Code tasks `HASSapps_PY Container: Copy to Docker host`, `HASSapps_PY Container: Restart`, `HASSapps_PY Container: Delete base, project and logs` and `HASSapps_PY Container: Fix ownership` wrap these scripts.
