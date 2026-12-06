# Secrets

Credentials and site-specific values live in `project/_config/secrets.yaml`. This file is local, listed in `.gitignore` and must never be committed or logged. `secrets.example.yaml` shows the keys with dummy values.

```yaml
athome_latitude: 1.111111
athome_longitude: 1.111111
athome_elevation: 3
athome_time_zone: "timezonestr"

mqtt_host: "xxx.xxx.xxx.xxx"
mqtt_port: 1883
mqtt_user: "abcdefgh"
mqtt_password: "123456789"

ha_url: "http://xxx.xxx.xxx.xxx"
ha_port: 12345
ha_token: "the_token"

app_url: "http://0.0.0.0"
app_port: 12345
```

Quote string values. Unquoted YAML turns `no` and `off` into booleans and `1.10` into a number, which changes a password or token silently.

## References

In `project.yaml`, a value is replaced by a secret with an inline mapping:

```yaml
token: {secret: ha_token}
```

References are resolved before any integration or app starts. A reference to a key that is not in `secrets.yaml` stops the startup with an error that names the key, never the value. A YAML syntax error names the file and line, never the content.

## Deployment

`scripts/copy2host.py` uploads `project/`, which includes `secrets.yaml`, to the Docker host. The SSH settings of the deploy scripts come from a separate `secrets.yaml` in the repository root, which is never uploaded.
