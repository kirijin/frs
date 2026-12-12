#!/usr/bin/env bash
# LEGACY (2026-12-12): superseded by frs as the canonical installer/manager.
# Kept for Windows/macOS reference until dedicated platform scripts land.
# NOTE: this script wires ~/.hermes/.env; frs uses ~/.config/frs/.env.
# deploy.sh — one-shot fresh-system deploy of the free-model access stack:
#   opencode-free-bridge (:20129) -> gemini-stealth-bridge (:20133)
#   -> redact-proxy carrier (:8130) -> smoke suite.
# Idempotent: existing installs are left running; FORCE=1 reinstalls.
# Never prints secret values. Flags via env: SKIP_OPENCODE, SKIP_GSB,
# SKIP_CARRIER, SKIP_SMOKE, FORCE, GSB_VERSION (default v0.4.5).
set -u -o pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
HOME_DIR="${HOME?}"
FAILURES=0
step() { printf '\n== %s\n' "$*"; }
ok()   { printf '  OK  %s\n' "$*"; }
warn() { printf '  WARN %s\n' "$*"; }
fail() { printf '  FAIL %s\n' "$*"; FAILURES=$((FAILURES+1)); }

step "0. prerequisites"
for c in python3 git curl systemctl; do
  command -v "$c" >/dev/null 2>&1 && ok "$c present" || fail "$c missing — install it first"
done
if ! systemctl --user show-environment >/dev/null 2>&1; then
  fail "systemd --user unavailable (no user session / not systemd)"
else
  ok "systemd --user reachable"
  if [ "$(loginctl show-user "$(id -un)" --property=Linger --value 2>/dev/null)" != "yes" ]; then
    loginctl enable-linger 2>/dev/null && ok "linger enabled (user units survive logout)" \
      || warn "could not enable linger — user units stop at logout; run 'loginctl enable-linger' from an active session"
  else
    ok "linger already enabled"
  fi
fi
declare -A PORT_OWNER=([20129]=opencode-free-bridge [20133]=gemini-stealth-bridge [8130]=redact-proxy)
for port in 20129 20133 8130; do
  if command -v ss >/dev/null 2>&1 && ss -tln 2>/dev/null | grep -q ":${port} "; then
    owner="${PORT_OWNER[$port]}"
    if systemctl --user is-active --quiet "$owner" 2>/dev/null; then
      ok "port ${port} served by ${owner} (ours)"
    else
      warn "port ${port} already in use by a foreign listener — move it or stop it first"
    fi
  fi
done
command -v openssl >/dev/null 2>&1 && ok "openssl present (key generation)" \
  || warn "openssl missing — generate BRIDGE_API_KEY another way"

# ---------------------------------------------------------------- opencode bridge
if [ "${SKIP_OPENCODE:-0}" != "1" ]; then
  step "1. opencode-free-bridge (:20129)"
  BRIDGE_DIR="$HOME_DIR/.opencode-free-bridge"
  export PATH="$HOME_DIR/.bun/bin:$HOME_DIR/.local/bin:$PATH"
  if ! command -v bun >/dev/null 2>&1; then
    if ! command -v unzip >/dev/null 2>&1; then
      warn "unzip missing — bun.sh installer needs it; attempting install"
      dnf install -y -q unzip >/dev/null 2>&1 || apt-get install -y -q unzip >/dev/null 2>&1 \
        || fail "unzip not installable non-interactively — install it, then re-run"
    fi
    step "  bun missing — installing via bun.sh (user-local)"
    curl -fsSL https://bun.sh/install | bash 2>/dev/null \
      && ok "bun installed" || fail "bun install failed — install Bun >= 1.4 manually (TLS gate requires it)"
  else
    ok "bun present: $(bun --version 2>/dev/null)"
  fi
  if [ ! -d "$BRIDGE_DIR" ] || [ "${FORCE:-0}" = "1" ]; then
    rm -rf "$BRIDGE_DIR"
    git clone --depth 50 https://github.com/azrinaldi/opencode-free-bridge.git "$BRIDGE_DIR" \
      && ok "upstream cloned" || fail "clone failed — is github.com reachable from this network?"
  else
    ok "bridge dir exists (FORCE=1 to reinstall)"
  fi
  if [ -d "$BRIDGE_DIR/.git" ]; then
    if [ "${FORCE:-0}" = "1" ]; then
      BASE="$(grep -m1 -oE 'at .[0-9a-f]{40}' "$HERE/../stack/opencode-bridge-overlay/MANIFEST.md" | grep -oE '[0-9a-f]{40}')"
      [ -n "$BASE" ] || warn "no base hash in MANIFEST — proceeding on HEAD; gates decide"
      if [ -n "$BASE" ]; then
        git -C "$BRIDGE_DIR" fetch --depth 1 origin "$BASE" >/dev/null 2>&1 \
          && git -C "$BRIDGE_DIR" checkout -q "$BASE" 2>/dev/null \
          && ok "pinned to verified base ${BASE:0:8}" \
          || warn "could not pin base ${BASE:0:8} — proceeding on HEAD; gates decide"
      fi
      cp "$HERE/../stack/opencode-bridge-overlay/server.js" "$BRIDGE_DIR/server.js" \
        && cp "$HERE/../stack/opencode-bridge-overlay/identity.js" "$BRIDGE_DIR/identity.js" \
        && cp "$HERE/../stack/opencode-bridge-overlay/test/models-context.test.js" "$BRIDGE_DIR/test/" 2>/dev/null \
        && for f in egress-proxy.js gate-drill.js panel.js proxy.js transport-fingerprint.js tunnel-doctor.sh; do
              cp "$HERE/../stack/opencode-bridge-overlay/$f" "$BRIDGE_DIR/$f"; done \
        && ok "overlay applied (gate fixes + declared-ctx exposure)"
    else
      ok "existing install left untouched (FORCE=1 to re-pin + overlay)"
    fi
    ( cd "$BRIDGE_DIR" && timeout 300 bun test test/*.test.js >/dev/null 2>&1 ) \
      && ok "bun test passed" || fail "bun test failed — do not ship this overlay"
    ( cd "$BRIDGE_DIR" && timeout 60 bun transport-fingerprint.js --check >/dev/null 2>&1 ) \
      && ok "TLS fingerprint matches the OpenCode CLI baseline" \
      || fail "TLS fingerprint drift — upgrade Bun >= 1.4; node server.js would 403"
    ( cd "$BRIDGE_DIR" && timeout 300 bun gate-drill.js >/dev/null 2>&1 ) \
      && ok "gate-drill passed" || warn "gate-drill failed or skipped (needs live network; see skill references/diagnosis.md)"
  fi
  UNIT_DST="$HOME_DIR/.config/systemd/user/opencode-free-bridge.service"
  mkdir -p "$HOME_DIR/.config/systemd/user"
  cp "$HERE/opencode-free-bridge.service" "$UNIT_DST" && ok "unit installed (AUTO_UPDATE=0 — protects the overlay)"
  systemctl --user daemon-reload
  if ! systemctl --user is-active --quiet opencode-free-bridge; then
    systemctl --user enable --now opencode-free-bridge && ok "service enabled + started"
  else
    ok "service already active"
  fi
  u=0; while [ $u -lt 12 ]; do
    curl -sf http://127.0.0.1:20129/health >/dev/null 2>&1 && break; u=$((u+1)); sleep 5
  done
  n=$(curl -sf http://127.0.0.1:20129/v1/models 2>/dev/null | python3 -c "import json,sys;print(len(json.load(sys.stdin).get('data',[])))" 2>/dev/null || echo 0)
  [ "${n:-0}" -gt 0 ] 2>/dev/null && ok "bridge serves ${n} free models" \
    || fail "bridge /v1/models empty — check journalctl --user -u opencode-free-bridge"
fi

# ---------------------------------------------------------------- gsb
if [ "${SKIP_GSB:-0}" != "1" ]; then
  step "2. gemini-stealth-bridge (:20133)"
  GSB_VERSION="${GSB_VERSION:-v0.4.5}"
  BIN="$HOME_DIR/.local/bin/gsb"
  cur="$($BIN --version 2>/dev/null | awk '{print $2}')"
  if [ "${FORCE:-0}" = "1" ] || [ "$cur" != "${GSB_VERSION#v}" ]; then
    tmp="$(mktemp -d)"
    ok_dl=0
    curl -fsSL --retry 3 --retry-delay 2 -o "$tmp/gsb_linux_amd64" "https://github.com/azrinaldi/gemini-stealth-bridge/releases/download/${GSB_VERSION}/gsb_linux_amd64" \
      && curl -fsSL --retry 3 --retry-delay 2 -o "$tmp/SHA256SUMS" "https://github.com/azrinaldi/gemini-stealth-bridge/releases/download/${GSB_VERSION}/SHA256SUMS" \
      && ok_dl=1 || fail "gsb download failed (binary+SUMS) — see curl error above"
    if [ "$ok_dl" = "1" ]; then
      if (cd "$tmp" && grep gsb_linux_amd64 SHA256SUMS > one.sums && sha256sum --check one.sums >/dev/null 2>&1); then
        ok "gsb ${GSB_VERSION} downloaded (SHA256 verified)"
        mkdir -p "$HOME_DIR/.local/bin" && install -m 755 "$tmp/gsb_linux_amd64" "$BIN" \
          && ok "gsb ${GSB_VERSION} installed"
      else
        fail "gsb SHA256 verification failed — release integrity issue, DO NOT install"
      fi
    fi
    rm -rf "$tmp"
  else
    ok "gsb ${cur} already installed"
  fi
  CONF="$HOME_DIR/.gemini-stealth-bridge/config.env"
  if [ ! -f "$CONF" ]; then
    umask 077; mkdir -p "$HOME_DIR/.gemini-stealth-bridge"
    printf 'BRIDGE_HOST=127.0.0.1\nBRIDGE_PORT=20133\nBRIDGE_API_KEY=%s\nBRIDGE_WEB_UI=1\n' \
      "$(openssl rand -hex 24)" > "$CONF" && chmod 600 "$CONF" \
      && ok "config.env created (random pool key, UI on for onboarding — flip BRIDGE_WEB_UI=0 after)"
  else
    ok "config.env already present (kept)"
  fi
  UNIT_DST="$HOME_DIR/.config/systemd/user/gemini-stealth-bridge.service"
  cp "$HERE/gemini-stealth-bridge.service" "$UNIT_DST" && ok "unit installed"
  systemctl --user daemon-reload
  if ! systemctl --user is-active --quiet gemini-stealth-bridge; then
    systemctl --user enable --now gemini-stealth-bridge && ok "service enabled + started"
  else
    ok "service already active"
  fi
  sleep 2
  acc=$(curl -sf http://127.0.0.1:20133/health 2>/dev/null | python3 -c "import json,sys;print(json.load(sys.stdin).get('accounts',-1))" 2>/dev/null || echo -1)
  if [ "$acc" = "0" ]; then
    warn "no gsb account yet — manual step: run 'gsb --login acc1' (browser sign-in) or 'gsb --import-cookie acc1 --cookie-file <file>', then 'gsb --probe'; delete cookie files afterwards"
  elif [ "$acc" -ge 1 ] 2>/dev/null; then
    ok "gsb loaded ${acc} account(s)"
  else
    fail "gsb /health unreachable"
  fi
  KEY="$(grep '^BRIDGE_API_KEY=' "$CONF" 2>/dev/null | cut -d= -f2)"
  if [ -n "$KEY" ] && [ -f "$HOME_DIR/.hermes/.env" ] && ! grep -q '^GSB_API_KEY=' "$HOME_DIR/.hermes/.env"; then
    printf '\nGSB_API_KEY=%s\n' "$KEY" >> "$HOME_DIR/.hermes/.env" && ok "GSB_API_KEY added to ~/.hermes/.env"
  elif [ -n "$KEY" ]; then
    ok "GSB_API_KEY already in ~/.hermes/.env"
  fi
fi

# ---------------------------------------------------------------- carrier
if [ "${SKIP_CARRIER:-0}" != "1" ]; then
  step "3. redact-proxy carrier (:8130)"
  RP="$HOME_DIR/.redact-proxy"
  mkdir -p "$RP" "$HOME_DIR/.hermes"
  if [ "${FORCE:-0}" = "1" ] || [ ! -f "$RP/redactproxy.py" ]; then
    cp "$HERE/../stack/templates/catalog.json" "$HERE/../stack/templates/routes.json" \
       "$HERE/../stack/templates/rules.json" "$HERE/../stack/templates/redact-proxy.service" "$RP/" \
      && cp "$HERE/../stack/redactproxy.py" "$HERE/../stack/test_ordering.py" \
            "$HERE/../stack/test_failover_guard.py" "$RP/" \
      && ok "templates + code staged" || fail "staging failed"
  else
    ok "carrier files present (FORCE=1 to restage)"
  fi
  [ -f "$HOME_DIR/.hermes/.env" ] || (umask 077; touch "$HOME_DIR/.hermes/.env"; chmod 600 "$HOME_DIR/.hermes/.env")
  python3 -m py_compile "$RP/redactproxy.py" && ok "proxy compiles" || fail "redactproxy.py does not compile"
  ( cd "$RP" && python3 test_ordering.py >/dev/null 2>&1 ) && ok "fleet-order regression passes" \
    || fail "test_ordering.py failed"
  ( cd "$RP" && python3 test_failover_guard.py >/dev/null 2>&1 ) && ok "failover ctx-guard regression passes" \
    || fail "test_failover_guard.py failed"
  python3 - "$RP/catalog.json" "$HOME_DIR/.hermes/.env" <<'EOF'
import json, sys, os, fnmatch
cat, envp = sys.argv[1], sys.argv[2]
env = {}
try:
    for line in open(envp, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("="); env.setdefault(k.strip(), v.strip())
except OSError:
    pass
def have(pat):
    if pat in env or pat in os.environ: return True
    return any(fnmatch.fnmatch(k, pat) for k in env)
cat = json.load(open(cat, encoding="utf-8"))
missing = sorted({r for r, pat in cat.get("key_env", {}).items() if not have(pat)} -
                 {r for r in cat.get("discover_routes", [])} - {"cohere", "poe"})
routes = {r for r in cat.get("key_env", {})}
print("  key coverage:")
for r in sorted(routes):
    if r in ("cohere", "poe"):  # listed for reference, no route entry
        continue
    print(f"    {'OK  ' if not (r in missing) else 'MISS'} {r}")
EOF
  UNIT_DST="$HOME_DIR/.config/systemd/user/redact-proxy.service"
  if [ "${FORCE:-0}" = "1" ] || [ ! -f "$UNIT_DST" ]; then
    cp "$HERE/../stack/templates/redact-proxy.service" "$UNIT_DST" && ok "unit installed"
  else
    ok "unit already present (kept)"
  fi
  systemctl --user daemon-reload
  if ! systemctl --user is-active --quiet redact-proxy; then
    systemctl --user enable --now redact-proxy && ok "service enabled + started"
  else
    ok "service already active"
  fi
  u=0; while [ $u -lt 24 ]; do
    n=$(curl -sf http://127.0.0.1:8130/v1/models 2>/dev/null | python3 -c "import json,sys;print(len(json.load(sys.stdin).get('data',[])))" 2>/dev/null || echo 0)
    [ "${n:-0}" -ge 1 ] 2>/dev/null && break; u=$((u+1)); sleep 5
  done
  [ "${n:-0}" -ge 1 ] 2>/dev/null && ok "carrier serves ${n} models (discovery warm)" \
    || fail "carrier roster empty — check journalctl --user -u redact-proxy"
fi

# ---------------------------------------------------------------- smoke
if [ "${SKIP_SMOKE:-0}" != "1" ]; then
  step "4. smoke suite (one real chat per keyed lane)"
  python3 "$HERE/../stack/smoke.py" || FAILURES=$((FAILURES+1))
fi

step "next: Hermes wiring (manual by design)"
cat <<'EOF'
  1. ~/.hermes/config.yaml: ONE provider —
       providers:
         free-redact:
           name: Free-Redacted
           base_url: http://127.0.0.1:8130/v1
           api_key: <any non-empty string; the proxy replaces it per lane>
       model:
         default: <a model id from /v1/models>
         provider: custom:free-redact
  2. Re-point auxiliary tasks to free-redact (they gain failover).
  3. rm ~/.hermes/provider_models_cache.json once, so the picker sees ctx.
  Full guide: DEPLOYMENT.md section "Hermes wiring".
EOF

rc=0; [ $FAILURES -eq 0 ] || rc=1
printf '\n== deploy summary: %s\n' "$([ $FAILURES -eq 0 ] && echo 'ALL GATES GREEN' || echo "${FAILURES} GATE(S) FAILED — fix before use")"
exit "$rc"
