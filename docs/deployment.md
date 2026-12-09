# Deployment details

The README's [deployment guide](../README.md#deployment) covers the steps. The details:

- **systemd unit hardening.** `wanderlost.service` is a *user* unit with `UMask=0077` (new files
  are yours alone), `NoNewPrivileges`, `RestrictAddressFamilies` (IPv4, IPv6 and Unix sockets
  only), `LockPersonality` and `MemoryDenyWriteExecute`. Data written before this umask may still
  be group-readable: run `chmod -R go-rwx` on the data folder once. Filesystem sandboxing
  (`PrivateTmp`, `ProtectSystem`, `ReadWritePaths`) is in the unit but commented out: a user unit
  gets it only where unprivileged user namespaces are allowed, and systemd silently ignores it
  elsewhere (Ubuntu 24.04 and later restrict them by default). Check with `unshare -U -r true`
  before enabling it, keeping `ReadWritePaths` equal to `DATA_DIR`. The unit restarts the server
  if it fails (`Restart=on-failure`), and reads secrets from `~/.config/wanderlost/env`
  (`chmod 600`) if it exists.
- **Docker image.** `python:3.12-slim`, the `wanderlost/` package only, running as a system user
  (UID 10001) unless compose overrides it (`user:` in `docker-compose.yml`, default `1000:1000`
  so files in `./data` stay editable on the host). A health check fetches `/healthz` from
  inside the container every 30 s: it answers `ok` to a loopback peer in every state, including
  first-run setup mode (where the gate refuses everything else that is not local, and a
  compose `WANDERLOST_LOCAL_NETWORKS` list replaces loopback); any other peer gets the gate's
  usual answer. The compose file restarts the container (`restart: unless-stopped`), so it needs no
  systemd unit. If job times still look like UTC after setting `TZ`, the image has no zone data:
  mount the host's instead (`/etc/localtime:/etc/localtime:ro` under `volumes`).
- **Reverse proxy.** Terminate TLS in front of WanderLost. Send `X-Forwarded-Proto` (or set
  `WANDERLOST_SECURE_COOKIES=on`) and `X-Forwarded-For`; list a proxy on another host in
  `WANDERLOST_TRUSTED_PROXIES`; do not buffer `text/event-stream`; and do not log full `/s/…`
  URLs. Bind or firewall the port so the proxy is the only remote path in.
- **One process per data directory.** The parse cache, presence, sessions and edit checks all
  assume one server process owns `DATA_DIR`.
