# Docker installation

HASSapps_PY runs in a container built from `python:3.13-slim-trixie`. The image holds Python and the runtime dependencies from `pyproject.toml`; the code is mounted at `/app`.

## Image

`_docker/Dockerfile` sets `PYTHONPATH=/app/base:/app`, installs the dependencies and uses `_docker/entrypoint.sh` as entrypoint, which runs `exec python /app/base/hassapp.py`. Build it on the target host:

```text
docker build -f _docker/Dockerfile -t hassapps_py .
```

## Mounts

| Host | Container | Purpose |
|---|---|---|
| `base/` | `/app/base` | Framework, integrations and modules. |
| `project/` | `/app/project` | Configuration, secrets, apps and project code. |
| `log/` | `/app/log` | Log files. |
| `/var/run/docker.sock` | `/var/run/docker.sock` | Docker API for the `server_stats` app. Without it the container table stays empty and `docker.log` warns `Docker API unavailable`. |

The image also contains `entrypoint.sh`. After changing it, the `Dockerfile` or the dependencies, run `HASSapps_PY Container: Copy to Docker host`, then the VS Code task `HASSapps_PY Container: build docker image` (`scripts/build_container.py`), then recreate the container so it uses the new image. A plain `docker restart` keeps the old image.

Because the code is mounted, a deployment copies files and restarts the container; no rebuild is needed unless `pyproject.toml` dependencies change.

## Running

Run the container with the mounts above, a restart policy (`unless-stopped`) and access to the Home Assistant, MQTT and listener ports configured in `project.yaml`. A graceful `docker stop` sends `SIGTERM`, which the process handles like `Ctrl+C`: apps stop first, then integrations, then the workers.

## Log ownership

Log files are written by the container user. If the host user cannot read them, run the VS Code task `HASSapps_PY Container: Fix ownership`.
