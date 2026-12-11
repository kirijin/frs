# Cold-start proof — 2026-12-11

`deploy.sh` executed from zero in a fresh container (AlmaLinux 9, systemd
pid1, dedicated user `tester` with linger, pool mounted read-only at
`/opt/pool`). Nothing pre-existing: no bun, no clones, no keys, no units.

## Result

**ALL GATES GREEN** across two runs (run 1 caught the bugs below; run 2 —
the recorded proof — deployed all three services and the final smoke passed
**11/11 keyed lanes, 0 failed** (2 SKIP: absent keys), including
`gemini-adapts-to-your-needs [gemini-web]` end-to-end at 4.5s from a
seeded account file.

## Bugs the proof caught (all fixed in deploy.sh)

1. `$USER` unbound under `set -u` in `podman exec` sessions → `id -un`.
2. bun.sh installer needs `unzip`; minimal images lack it → auto-install
   attempt + prereq documented.
3. **SHA256 check could never pass**: the binary was saved as `gsb` while
   `sha256sum --check` looked for `gsb_linux_amd64` — and the flow
   installed the unverified binary anyway. Fixed (correct filename;
   verification failure now blocks install).
4. Transient network failures during downloads → `curl --retry 3`.
5. Container prep note: rootless podman volumes need
   `--security-opt label=disable` on SELinux hosts (or `:Z`), else the
   mount is denied regardless of unix permissions.

## Real-world issues surfaced (documented in DEPLOYMENT.md)

- `GSB_API_KEY` desync: restoring an old `.env` over a freshly generated
  config.env 401s the gemini-web lane — re-copy the key, restart carrier.
- Discovery race: carrier boot discovery can hit a still-loading satellite
  (lane absent up to 30 min); carrier restart re-triggers immediately.

## Reproduce

    podman run -d --name stack-coldstart --systemd=always \
      --security-opt label=disable \
      -v "$HOME/src/the-pool:/opt/pool:ro" docker.io/library/almalinux:9 /sbin/init
    podman exec stack-coldstart bash -c \
      "dnf install -y git curl python3 openssl iproute unzip; \
       useradd -m tester; mkdir -p /var/lib/systemd/linger; \
       touch /var/lib/systemd/linger/tester; systemctl start user@\$(id -u tester)"
    podman exec -u tester -e XDG_RUNTIME_DIR=/run/user/1000 \
      -e DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus \
      stack-coldstart bash /opt/pool/redact-proxy/deploy/deploy.sh
    # keys phase: copy your ~/.hermes/.env in, restart redact-proxy, then
    podman exec -u tester stack-coldstart \
      python3 /opt/pool/redact-proxy/deploy/smoke.py
