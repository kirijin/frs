#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# frs.sh — Free-Redacted Stack installer & manager (Linux / systemd).
# Entry:  curl -fsSL https://frs.cache-node.online | sh   (interactive menu; args passthrough)
# All state in ~/.config/frs/state.json; canonical keys in ~/.config/frs/.env.
set -Eeuo pipefail

REPO_DEFAULT="kirijin/frs"
REF="${FRS_REF:-main}"
FRS_HOME="${FRS_HOME:-$HOME/.config/frs}"
STATE="$FRS_HOME/state.json"
ENVF="$FRS_HOME/.env"
CACHE="$HOME/.cache/frs"
CARRIER_DIR="$HOME/.redact-proxy"
GSB_DIR="$HOME/.gemini-stealth-bridge"
BRIDGE_DIR="$HOME/.opencode-free-bridge"
UNIT_DIR="$HOME/.config/systemd/user"
ensure_unit_dir() { mkdir -p "$UNIT_DIR"; }
install_bun() { # bun via github zip + python zipfile — no unzip dependency
  export PATH="$HOME/.bun/bin:$PATH"
  have bun && return 0
  have python3 || { fail "python3 missing — required to extract the bun archive"; return 1; }
  local bv="bun-v1.4.5" arch
  case "$(uname -m)" in x86_64) arch=x64;; aarch64) arch=aarch64;; *) fail "unsupported architecture: $(uname -m)"; return 1;; esac
  local tmp; tmp="$(mktemp -d)"
  curl -fsSL --retry 3 -o "$tmp/bun.zip" \
    "https://github.com/oven-sh/bun/releases/download/${bv}/bun-linux-${arch}.zip" \
    || { fail "bun download failed"; return 1; }
  python3 -m zipfile -e "$tmp/bun.zip" "$tmp/" \
    && mkdir -p "$HOME/.bun/bin" \
    && install -m 755 "$tmp/bun-linux-${arch}/bun" "$HOME/.bun/bin/bun" \
    && ok "bun installed ($(${HOME}/.bun/bin/bun --version 2>/dev/null))" \
    || { fail "bun extract failed"; return 1; }
  rm -rf "$tmp"
}
PORT_CARRIER=8130; PORT_OPENCODE=20129; PORT_GSB=20133

# tty-aware color: plain when piped/CI or NO_COLOR set (tokens stay greppable)
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
  C_STEP=$'\033[1;36m'; C_OK=$'\033[32m'; C_WARN=$'\033[33m'
  C_FAIL=$'\033[31m';   C_DIM=$'\033[2m';  C_B=$'\033[1m'; C_X=$'\033[0m'
else
  C_STEP=""; C_OK=""; C_WARN=""; C_FAIL=""; C_DIM=""; C_B=""; C_X=""
fi

say()  { printf '%s\n' "$*"; }
ok()   { printf '  %sOK%s  %s\n' "$C_OK" "$C_X" "$*"; }
warn() { printf '  %sWARN%s %s\n' "$C_WARN" "$C_X" "$*"; }
fail() { printf '  %sFAIL%s %s\n' "$C_FAIL" "$C_X" "$*"; FAILURES=$((FAILURES+1)); }
die()  { fail "$*"; exit 1; }
step() { printf '\n%s== %s%s\n' "$C_STEP" "$*" "$C_X"; }
dim()  { printf '%s%s%s\n' "$C_DIM" "$*" "$C_X"; }
have() { command -v "$1" >/dev/null 2>&1; }
# this tool installs INTO ~/.local/bin (gsb, frs) and ~/.bun/bin (bun) —
# non-interactive shells (ssh cmd, cron) don't have them on PATH
export PATH="$HOME/.local/bin:$HOME/.bun/bin:$PATH"

FRS_VERSION="1.0.0"
banner() {
  printf '%sfrs — Free-Redacted Stack v%s%s\n' "$C_B" "$FRS_VERSION" "$C_X"
  printf '%sfree models · one endpoint · identity stays home%s\n' "$C_DIM" "$C_X"
}
DRY_RUN=0; FAILURES=0
RESOLVED_SHA=""
CLEAN=0
if [ "${1:-}" = "--dry-run" ]; then DRY_RUN=1; shift; fi
dry() { if [ "$DRY_RUN" = "1" ]; then say "  DRY  $*"; else "$@"; fi; }

json_read() { python3 -c "import json,sys;print(json.dumps(json.load(open('$1'))))" 2>/dev/null || echo '{}'; }
state_get() { python3 -c "import json,sys;s=json.load(open('$STATE'));print(s$1)" 2>/dev/null || echo "${2:-}"; }
state_set() { # state_set '["components"]["carrier"]' value
  [ "$DRY_RUN" = "1" ] && { say "  DRY  state $1 = $2"; return; }
  python3 - "$STATE" "$1" "$2" <<'EOF'
import json, sys
path, key, val = sys.argv[1], sys.argv[2], sys.argv[3]
try: s = json.load(open(path))
except Exception: s = {}
cur = s
parts = [p.strip('"][') for p in key.replace('["', '.').replace('"]', '.').split('.') if p]
for p in parts[:-1]: cur = cur.setdefault(p, {})
try: val = json.loads(val)
except Exception: pass
cur[parts[-1]] = val
json.dump(s, open(path, "w"), indent=1)
EOF
}

fetch_stack() { # stack sources -> $CACHE/src
  if [ -n "${FRS_LOCAL:-}" ]; then
    rm -rf "$CACHE/src"; mkdir -p "$CACHE/src"
    cp -r "${FRS_LOCAL}/." "$CACHE/src/"
    ok "stack sources from FRS_LOCAL=$FRS_LOCAL"
    return
  fi
  local repo="${FRS_REPO:-$REPO_DEFAULT}"   # N3: honor the same override install.sh honors
  # git may be absent (fresh debian) or github unreachable — provenance is
  # best-effort; a failed substitution must not abort the install (set -e)
  RESOLVED_SHA="$( { git ls-remote "https://github.com/${repo}.git" "refs/heads/${REF}" 2>/dev/null || true; } | awk '{print $1}' )"
  local url="https://codeload.github.com/${repo}/tar.gz/refs/heads/${REF}"
  mkdir -p "$CACHE"
  curl -fsSL --retry 3 --retry-delay 2 -o "$CACHE/stack.tar.gz" "$url" \
    || die "stack fetch failed from $url (network? repo private?)"
  rm -rf "$CACHE/src"; mkdir -p "$CACHE/src"
  tar -xzf "$CACHE/stack.tar.gz" -C "$CACHE/src" --strip-components=1
  [ -f "$CACHE/src/frs.sh" ] || die "fetched tree has no frs.sh — wrong ref?"
  ok "stack sources fetched (ref $REF${RESOLVED_SHA:+, commit ${RESOLVED_SHA:0:8}})"
}

# ---------------------------------------------------------------- env strategy
env_init() {
  mkdir -p "$FRS_HOME"
  [ -f "$ENVF" ] || { touch "$ENVF"; chmod 600 "$ENVF"; ok "canonical env created: $ENVF"; }
  chmod 600 "$ENVF" 2>/dev/null || true
}

env_upsert() { # env_upsert KEY VALUE (value may be empty string)
  [ "$DRY_RUN" = "1" ] && { say "  DRY  env $1=<hidden>"; return; }
  touch "$ENVF"; chmod 600 "$ENVF"
  if grep -q "^$1=" "$ENVF"; then
    sed -i "s|^$1=.*|$1=$2|" "$ENVF"
  else
    printf '\n%s=%s\n' "$1" "$2" >> "$ENVF"
  fi
}

prune_backups() { # keep newest 5 per backup pattern (Q6: unbounded growth)
  # Guarded pipelines: a non-matching glob makes ls exit 2 and, under
  # pipefail+set -e, would abort the whole script mid-install.
  local p f
  for p in "$FRS_HOME/backups/discovered.clean-*.json" "$FRS_HOME/backups/catalog.clean-*.json" \
           "$FRS_HOME/backups/gsb-accounts.clean-*"; do
    { ls -t $p 2>/dev/null || true; } | tail -n +6 | while read -r f; do rm -rf "$f"; done
  done
  { ls -t "$HOME"/.hermes/.env.frs-backup-* 2>/dev/null || true; } | tail -n +6 \
    | while read -r f; do rm -f "$f"; done
  return 0
}

env_agents() { # shell snippets + per-agent append block; args: agent list (hermes)
  # (a) generated shell snippets
  [ "$DRY_RUN" = "1" ] || {
    { echo "# generated by frs.sh — source from your login shell"; \
      grep -E '^[A-Za-z_][A-Za-z0-9_]*=' "$ENVF" | sed -E "s/^([A-Za-z_][A-Za-z0-9_]*)=(.*)$/export \1='\2'/"; } > "$FRS_HOME/env.sh"
    if have fish || [ -d "$HOME/.config/fish" ]; then
      { echo "# generated by frs.sh"; grep -E '^[A-Za-z_][A-Za-z0-9_]*=' "$ENVF" | sed -E "s/^([A-Za-z_][A-Za-z0-9_]*)=(.*)$/set -gx \1 '\2'/"; } > "$FRS_HOME/env.fish" 2>/dev/null || true
    fi
  }
  ok "shell snippets: $FRS_HOME/env.sh (+env.fish if fish)"
  # (b) agent .env: APPEND-ONLY frs block. Agent file backed up first; its
  #     own keys never touched; re-runs replace only the marked block.
  local agent
  for agent in "$@"; do
    case "$agent" in
      hermes)
        local dst="$HOME/.hermes/.env"
        mkdir -p "$(dirname "$dst")"
        if [ -L "$dst" ]; then
          [ "$DRY_RUN" = "1" ] || {
            cp -L "$dst" "$dst.frs-backup-$(date +%s)" 2>/dev/null || true
            rm -f "$dst"; cp "$ENVF" "$dst"; chmod 600 "$dst"
          }
          ok "hermes .env: legacy symlink dereferenced (backup kept)"
        elif [ -f "$dst" ]; then
          [ "$DRY_RUN" = "1" ] || cp "$dst" "$dst.frs-backup-$(date +%s)"
          ok "hermes .env backed up"
        else
          [ "$DRY_RUN" = "1" ] || { touch "$dst"; chmod 600 "$dst"; }
        fi
        if [ "$DRY_RUN" != "1" ]; then
          python3 - "$dst" "$ENVF" <<'PYEOF'
import pathlib, sys
dst, envf = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
src = dst.read_text(encoding="utf-8") if dst.exists() else ""
lines = src.splitlines()
M0, M1 = "# >>> frs (generated by frs.sh - do not edit)", "# <<< frs"
b0 = lines.index(M0) if M0 in lines else None
b1 = lines.index(M1) if M1 in lines else None
body = lines[:b0] if (b0 is not None and b1 is not None and b1 > b0) else lines
have = {l.split("=", 1)[0].strip() for l in body if "=" in l and not l.startswith("#")}
canon = [l for l in envf.read_text(encoding="utf-8").splitlines()
         if "=" in l and not l.startswith("#") and l.split("=", 1)[0].strip() not in have]
block = [M0] + canon + [M1]
while body and body[-1] == "": body.pop()
dst.write_text("\n".join(body + block) + "\n", encoding="utf-8")
PYEOF
          chmod 600 "$dst"
        fi
        ok "hermes .env: frs block appended (agent keys untouched)"
        ;;
      *) warn "unknown agent target: $agent" ;;
    esac
  done
  prune_backups
}

# ---------------------------------------------------------------- carrier
install_carrier() {
  step "${1:+[$1] }carrier: redact-proxy (:${PORT_CARRIER})"
  have python3 || { fail "python3 missing"; return; }
  mkdir -p "$CARRIER_DIR"
  cp "$CACHE/src/stack/redactproxy.py" "$CARRIER_DIR/redactproxy.py.new"
  cp "$CACHE/src/stack/smoke.py" "$CARRIER_DIR/scripts/smoke.py" 2>/dev/null || {
    mkdir -p "$CARRIER_DIR/scripts"; cp "$CACHE/src/stack/smoke.py" "$CARRIER_DIR/scripts/"; }
  cp "$CACHE/src/stack/test_ordering.py" "$CARRIER_DIR/" 2>/dev/null || true
  cp "$CACHE/src/stack/agentic-probe.py" "$CACHE/src/stack/aa-fetch.py" "$CARRIER_DIR/" 2>/dev/null || true
  cp "$CACHE/src/stack/templates/"*.json "$CARRIER_DIR/"
  # canonical env must exist before first start (REDACT_DOTENV points at it)
  env_init
  # gates run against the STAGED copy; on failure the previous version
  # stays live (the running process holds the old code in memory)
  python3 -m py_compile "$CARRIER_DIR/redactproxy.py.new" \
    || { fail "staged proxy does not compile — keeping previous version live"; rm -f "$CARRIER_DIR/redactproxy.py.new"; return; }
  ok "staged proxy compiles"
  local prev=0
  [ -f "$CARRIER_DIR/redactproxy.py" ] && { mv "$CARRIER_DIR/redactproxy.py" "$CARRIER_DIR/redactproxy.py.prev"; prev=1; }
  mv "$CARRIER_DIR/redactproxy.py.new" "$CARRIER_DIR/redactproxy.py"
  if ! ( cd "$CARRIER_DIR" && python3 test_ordering.py >/dev/null 2>&1 ); then
    fail "ordering regression failed — previous version kept live"
    rm -f "$CARRIER_DIR/redactproxy.py"
    [ "$prev" = "1" ] && mv "$CARRIER_DIR/redactproxy.py.prev" "$CARRIER_DIR/redactproxy.py"
    return
  fi
  rm -f "$CARRIER_DIR/redactproxy.py.prev"
  ok "fleet-order regression passes"
  ensure_unit_dir
  local unit="$UNIT_DIR/redact-proxy.service"
  cat > "$unit" <<EOF
[Unit]
Description=Free-Redacted Stack carrier (redact-proxy)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
Environment=REDACT_LISTEN=127.0.0.1:${PORT_CARRIER}
Environment=REDACT_DOTENV=%h/.config/frs/.env
Environment=REDACT_UPSTREAM=https://freeinference.org
ExecStart=$( [ -x /usr/bin/python3 ] && echo /usr/bin/python3 || command -v python3 ) %h/.redact-proxy/redactproxy.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now redact-proxy >/dev/null 2>&1 || true
  sleep 3
  if curl -sf "http://127.0.0.1:${PORT_CARRIER}/__health" >/dev/null 2>&1; then
    ok "carrier healthy on :${PORT_CARRIER}"
  else
    fail "carrier /__health — journalctl --user -u redact-proxy"
  fi
}

# ---------------------------------------------------------------- opencode bridge
install_opencode() {
  step "${1:+[$1] }opencode-free-bridge (:${PORT_OPENCODE})"
  install_bun || fail "bun installer failed"
  have bun || { fail "bun unavailable — skipping opencode bridge"; return; }
  ok "bun $(bun --version 2>/dev/null)"
  ensure_unit_dir
  have git || { fail "git missing — needed to clone the bridge"; return; }
  if [ ! -d "$BRIDGE_DIR/.git" ] || [ "${FORCE:-0}" = "1" ]; then
    rm -rf "$BRIDGE_DIR"
    git clone --depth 50 https://github.com/azrinaldi/opencode-free-bridge.git "$BRIDGE_DIR" >/dev/null 2>&1 \
      && ok "upstream cloned" || { fail "clone failed (network?)"; return; }
    local base; base="$(grep -m1 -oE 'at .[0-9a-f]{40}' "$CACHE/src/stack/opencode-bridge-overlay/MANIFEST.md" 2>/dev/null | grep -oE '[0-9a-f]{40}')"
    if [ -n "$base" ]; then
      git -C "$BRIDGE_DIR" checkout --quiet "$base" 2>/dev/null \
        || warn "base pin ${base:0:8} not in depth-50 clone — overlay on HEAD (gates decide)"
    else
      warn "no base hash in MANIFEST — overlay on HEAD (gates decide)"
    fi
  else
    ok "bridge dir exists (FORCE=1 to re-clone)"
  fi
  # overlay: vendored gate fixes + ctx exposure (upstream lacks both)
  if [ -d "$CACHE/src/stack/opencode-bridge-overlay" ]; then
    cp "$CACHE/src/stack/opencode-bridge-overlay/server.js" "$BRIDGE_DIR/" \
      && cp "$CACHE/src/stack/opencode-bridge-overlay/identity.js" "$BRIDGE_DIR/" \
      && cp "$CACHE/src/stack/opencode-bridge-overlay/test/"*.test.js "$BRIDGE_DIR/test/" 2>/dev/null || true
    for f in egress-proxy.js gate-drill.js panel.js proxy.js transport-fingerprint.js tunnel-doctor.sh; do
      cp "$CACHE/src/stack/opencode-bridge-overlay/$f" "$BRIDGE_DIR/$f" 2>/dev/null || true
    done
    ok "overlay applied (gate fixes + declared-ctx exposure)"
  fi
  ( cd "$BRIDGE_DIR" && timeout 300 bun test test/*.test.js >/dev/null 2>&1 ) \
    && ok "bun test passed" || fail "bun test failed"
  ( cd "$BRIDGE_DIR" && timeout 60 bun transport-fingerprint.js --check >/dev/null 2>&1 ) \
    && ok "TLS fingerprint matches baseline" || fail "TLS fingerprint drift — upgrade Bun >= 1.4"
  ( cd "$BRIDGE_DIR" && timeout 300 bun gate-drill.js >/dev/null 2>&1 ) \
    && ok "gate-drill passed" || warn "gate-drill failed/skipped (live network)"
  # Q12: stage the unit from the repo (single source of truth, portable %h)
  cp "$CACHE/src/deploy/opencode-free-bridge.service" "$UNIT_DIR/opencode-free-bridge.service" \
    && ok "unit staged from deploy/ (AUTO_UPDATE=0)"
  systemctl --user daemon-reload
  systemctl --user enable --now opencode-free-bridge >/dev/null 2>&1 || true
  sleep 3
  local n; n=$(curl -sf "http://127.0.0.1:${PORT_OPENCODE}/v1/models" 2>/dev/null | python3 -c "import json,sys;print(len(json.load(sys.stdin).get('data',[])))" 2>/dev/null || echo 0)
  [ "${n:-0}" -gt 0 ] 2>/dev/null && ok "bridge serves ${n} free models" \
    || fail "bridge /v1/models empty — journalctl --user -u opencode-free-bridge"
}

# ---------------------------------------------------------------- gsb
install_gsb() {
  step "${1:+[$1] }gemini-stealth-bridge (:${PORT_GSB})"
  local ver="v0.4.5" bin="$HOME/.local/bin/gsb"
  local arch; case "$(uname -m)" in x86_64) arch=amd64;; aarch64) arch=arm64;; *) fail "unsupported architecture: $(uname -m)"; return;; esac
  mkdir -p "$HOME/.local/bin" "$GSB_DIR/accounts"
  local tmp ok_dl=0
  local asset="gsb_linux_${arch}"
  for attempt in 1 2 3; do
    tmp="$(mktemp -d)"
    if curl -fsSL --retry 2 -o "$tmp/$asset" \
        "https://github.com/azrinaldi/gemini-stealth-bridge/releases/download/${ver}/${asset}" \
      && curl -fsSL --retry 2 -o "$tmp/SHA256SUMS" \
        "https://github.com/azrinaldi/gemini-stealth-bridge/releases/download/${ver}/SHA256SUMS"; then
      if ( cd "$tmp" && grep "${asset}" SHA256SUMS > one.sums && sha256sum --check one.sums >/dev/null 2>&1 ); then
        install -m 755 "$tmp/$asset" "$bin" && ok "gsb ${ver} installed (SHA256 verified)"
        ok_dl=1; rm -rf "$tmp"; break
      else
        warn "attempt ${attempt}: SHA256 mismatch — retrying"
      fi
    else
      warn "attempt ${attempt}: download failed — retrying"
    fi
    rm -rf "$tmp"; sleep 3
  done
  [ "$ok_dl" = "1" ] || { fail "gsb download/verify failed after 3 attempts"; return; }
  local conf="$GSB_DIR/config.env"
  if [ ! -f "$conf" ]; then
    local key; key="$(openssl rand -hex 24 2>/dev/null || head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
    umask 077; printf 'BRIDGE_HOST=127.0.0.1\nBRIDGE_PORT=%s\nBRIDGE_API_KEY=%s\nBRIDGE_WEB_UI=1\n' "$PORT_GSB" "$key" > "$conf"
    chmod 600 "$conf"; ok "config.env created (UI on for onboarding — flip BRIDGE_WEB_UI=0 after)"
  else
    ok "config.env kept"
  fi
  local gsbkey; gsbkey="$(grep '^BRIDGE_API_KEY=' "$conf" | cut -d= -f2)"
  env_upsert GSB_API_KEY "$gsbkey"
  ensure_unit_dir
  cp "$CACHE/src/deploy/gemini-stealth-bridge.service" "$UNIT_DIR/gemini-stealth-bridge.service" \
    && ok "unit staged from deploy/ (portable %h)"
  systemctl --user daemon-reload
  systemctl --user enable --now gemini-stealth-bridge >/dev/null 2>&1 || true
  sleep 3
  local acc; acc=$(curl -sf "http://127.0.0.1:${PORT_GSB}/health" 2>/dev/null | python3 -c "import json,sys;print(json.load(sys.stdin).get('accounts',-1))" 2>/dev/null || echo -1)
  if [ "$acc" = "0" ]; then
    warn "no gsb account — run: frs cookie  (browser sign-in, one time)"
  elif [ "$acc" -ge 1 ] 2>/dev/null; then
    ok "gsb loaded ${acc} account(s)"
  else
    fail "gsb /health unreachable"
  fi
}

# ---------------------------------------------------------------- commands
cmd_info() {
  cat <<'EOF'
Free-Redacted Stack — free-model access behind ONE scrubbing proxy.

  Hermes/any OpenAI client ─▶ redact-proxy :8130   scrub + route by model id
       ├── /opencode   ─▶ opencode-free-bridge :20129 (anonymous, IP-keyed)
       ├── /gemini-web ─▶ gemini-stealth-bridge :20133 (IDENTITY-BEARING)
       └── /<api-lane> ─▶ direct free APIs (keys in ~/.config/frs/.env)

Model ids look like:  glm-5.3-flash [freeinf] 1M II-62 AG-75
  [route] = lane · 1M = reported context · II = AA Intelligence Index
  AG = self-measured tool-calling score (our probe, lane-accurate)

WARNINGS
  * gemini-web is IDENTITY-BEARING: Google sees every prompt on that lane.
  * Egress decides lane verdicts: IP-keyed allowances, IP-filtered tokens,
    geo blocks. A 403/401 on a fresh box is egress until proven otherwise.
  * opencode lane specifically: its free-tier allowance is keyed to your
    EGRESS IP. On a VPN/tunnel host, opencode.ai MUST bypass it (route
    DIRECT, before the catch-all) or the allowance is dead. `frs health`
    verifies this — look for "opencode egress: direct ISP IP".
  * Free lanes change without notice — 'frs health' is the contract.
  * Scores: II is Artificial Analysis' methodology (attribution required);
    AG is self-measured here — the two are not comparable.

QUICK START
  frs install --components carrier,opencode,gsb --agents hermes
  #   add --clean to wipe an existing stack first (canonical env preserved)
  frs keys list               # what is missing
  frs cookie                  # gemini-web session: guide + 4 paths (login/import/capture/renew)
  frs health                  # per-lane verification
  Point your agent at http://127.0.0.1:8130/v1 (provider free-redact).
EOF
}

cmd_status() {
  step "status"
  local comp; for comp in carrier opencode gsb; do
    local svc="redact-proxy"
    [ "$comp" = "opencode" ] && svc="opencode-free-bridge"
    [ "$comp" = "gsb" ] && svc="gemini-stealth-bridge"
    if systemctl --user cat "$svc" >/dev/null 2>&1; then
      local st; st=$(systemctl --user is-active "$svc" 2>/dev/null || echo inactive)
      ok "$comp ($svc): $st"
    else
      warn "$comp: not installed"
    fi
  done
  local n; n=$(grep -cE '^[A-Za-z_][A-Za-z0-9_]*=' "$ENVF" 2>/dev/null || true); n=${n:-0}
  [ -f "$ENVF" ] && ok "env: $ENVF ($n keys)" || warn "env: not initialised"
  grep -q "^# >>> frs" "$HOME/.hermes/.env" 2>/dev/null && ok "hermes .env carries frs block" || true
  local rc; rc="$(state_get '["resolved_commit"]' '' | tr -d '"')"
  [ -n "$rc" ] && ok "sources: commit ${rc:0:8} (ref $(state_get '["ref"]' main | tr -d '"'))" || true
  local n_ok=0
  for comp in carrier opencode gsb; do
    local svc2="redact-proxy"
    [ "$comp" = "opencode" ] && svc2="opencode-free-bridge"
    [ "$comp" = "gsb" ] && svc2="gemini-stealth-bridge"
    systemctl --user is-active --quiet "$svc2" 2>/dev/null && n_ok=$((n_ok+1))
  done
  dim "  ${n_ok}/3 components active"
}

cmd_health() {
  step "health"
  curl -sf "http://127.0.0.1:${PORT_CARRIER}/__health" >/dev/null 2>&1 \
    && ok "carrier /__health" || fail "carrier down"
  curl -sf "http://127.0.0.1:${PORT_OPENCODE}/health" >/dev/null 2>&1 \
    && ok "opencode bridge" || warn "opencode bridge down/uninstalled"
  if systemctl --user cat opencode-free-bridge >/dev/null 2>&1; then
    # the opencode allowance is keyed to the EGRESS IP: on VPN/tunnel hosts
    # opencode.ai must bypass it. Differential probe: opencode.ai trace vs
    # a generic trace — same IP = tunneled = allowance keyed to the wrong IP.
    local oe cf
    oe="$(curl -s --max-time 8 https://opencode.ai/cdn-cgi/trace 2>/dev/null | grep '^ip=' | cut -d= -f2)"
    cf="$(curl -s --max-time 8 https://cloudflare.com/cdn-cgi/trace 2>/dev/null | grep '^ip=' | cut -d= -f2)"
    local em; em="$(curl -s --max-time 5 "http://127.0.0.1:${PORT_OPENCODE}/health" 2>/dev/null | python3 -c "import json,sys;print(json.load(sys.stdin).get('egress',{}).get('mode',''))" 2>/dev/null)"
    if [ -n "$em" ] && [ "$em" != "direct" ]; then
      warn "opencode bridge egress.mode=$em (panel/env proxy) — the traces below reflect THAT path, not this host's routing"
    fi
    if [ -z "$oe" ] || [ -z "$cf" ]; then
      warn "opencode egress: trace fetch failed (network?) — cannot verify the ISP-IP requirement"
    elif [ "$oe" = "$cf" ]; then
      warn "opencode egress follows the DEFAULT ROUTE ($cf) — with a VPN/tunnel up, the allowance is keyed to the wrong IP and the lane dies"
      say "  fix: route opencode.ai DIRECT in your VPN client (before the catch-all), then restart the bridge"
    else
      ok "opencode egress: direct ISP IP ($oe != tunnel/generic $cf) — requirement satisfied"
    fi
  fi
  curl -sf "http://127.0.0.1:${PORT_GSB}/health" >/dev/null 2>&1 \
    && ok "gsb" || warn "gsb down/uninstalled"
  if [ -f "$CARRIER_DIR/scripts/smoke.py" ]; then
    step "per-lane smoke"
    python3 "$CARRIER_DIR/scripts/smoke.py" || true
  fi
}

KEYS_SCAN_PATHS="$HOME/.env $HOME/.hermes/.env $HOME/.claude/.env $HOME/.codex/.env"
for d in "$HOME"/.config/*/; do KEYS_SCAN_PATHS="$KEYS_SCAN_PATHS ${d}.env"; done
for d in "$HOME"/src/*/; do KEYS_SCAN_PATHS="$KEYS_SCAN_PATHS ${d}.env"; done

keys_apiish() { # KEY is API-ish? (catalog key_env glob, or the standard names)
  local k="$1" pat
  case "$k" in
    *_API_KEY|*_TOKEN|*_SECRET|API_KEY) return 0 ;;
  esac
  while IFS='|' read -r pat; do
    [ -n "$pat" ] || continue
    [[ "$k" == "$pat" ]] && return 0
  done < <(python3 - "$CARRIER_DIR/catalog.json" <<'PYEOF'
import json, sys
try: cat = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception: sys.exit(0)
print("|".join(sorted(set(cat.get("key_env", {}).values()))))
PYEOF
)
  return 1
}

keys_import_file() { # $1=file $2=apiish(0/1) -> imports KEY=VALUE lines not already present
  local file="$1" apiish="${2:-0}" imported=0 skipped=0 considered=0 k v line
  [ -f "$file" ] || { warn "import source not found: $file"; return 1; }
  touch "$ENVF"; chmod 600 "$ENVF" 2>/dev/null || true
  while IFS= read -r line; do
    line="${line%$'\r'}"
    case "$line" in ''|'#'*) continue;; esac
    case "$line" in *=*) ;; *) continue;; esac
    k="${line%%=*}"; v="${line#*=}"
    k="$(printf '%s' "$k" | tr -d ' ')"; v="${v# }"
    [[ "$k" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
    considered=$((considered+1))
    if [ "$apiish" = "1" ] && ! keys_apiish "$k"; then continue; fi
    if grep -q "^$k=" "$ENVF"; then skipped=$((skipped+1)); continue; fi
    printf '%s=%s\n' "$k" "$v" >> "$ENVF"
    imported=$((imported+1))
  done < "$file"
  ok "imported from $file: $imported added, $skipped already present ($considered considered)"
}

keys_scan_and_import() { # scan generic locations, import API-ish keys not yet present
  local f total_imported=0
  for f in $KEYS_SCAN_PATHS; do
    [ -f "$f" ] || continue
    local before after
    before="$(grep -cE '^[A-Za-z_][A-Za-z0-9_]*=' "$ENVF" 2>/dev/null || echo 0)"
    keys_import_file "$f" 1 || continue
    after="$(grep -cE '^[A-Za-z_][A-Za-z0-9_]*=' "$ENVF" 2>/dev/null || echo 0)"
    [ "$after" -gt "$before" ] && total_imported=$((total_imported+after-before))
  done
  [ "$total_imported" -gt 0 ] && ok "scan total: $total_imported key(s) imported into the canonical env"
  return 0
}

cmd_keys() {
  local sub="${1:-list}"; shift || true
  case "$sub" in
    list)
      step "key coverage (per lane)"
      python3 - "$CARRIER_DIR/catalog.json" "$ENVF" <<'EOF'
import json, sys, os, fnmatch
cat, envp = sys.argv[1], sys.argv[2]
env = {}
try:
    for line in open(envp, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("="); env.setdefault(k.strip(), v.strip())
except OSError: pass
def have(pat):
    if not pat: return True
    if pat in env or pat in os.environ: return True
    return any(fnmatch.fnmatch(k, pat) for k in env)
cat = json.load(open(cat, encoding="utf-8"))
for r, pat in sorted(cat.get("key_env", {}).items()):
    print(f"  {'OK  ' if have(pat) else 'MISS'} {r}  ({pat})")
EOF
      ;;
    add)
      [ -n "${1:-}" ] || die "usage: frs keys add KEY=VALUE"
      env_upsert "${1%%=*}" "${1#*=}"
      ok "key ${1%%=*} written to canonical env"
      systemctl --user cat redact-proxy >/dev/null 2>&1 && \
        { systemctl --user restart redact-proxy 2>/dev/null || true; ok "carrier restarted"; }
      ;;
    remove)
      [ -n "${1:-}" ] || die "usage: frs keys remove NAME"
      [ "$DRY_RUN" = "1" ] || sed -i "/^$1=/d" "$ENVF"
      ok "key $1 removed"
      ;;
    import)
      if [ -n "${1:-}" ]; then
        keys_import_file "$1" 0
      else
        say "scanning generic env locations (importing API-ish keys only):"
        keys_scan_and_import
      fi
      ;;
    *) die "keys list|add K=V|remove NAME|import [FILE]" ;;
  esac
}

cmd_modify() {
  while [ $# -gt 0 ]; do
    case "$1" in
      --port) PORT_CARRIER="$2"; shift 2;;
      --listen) fail "listen change: edit $UNIT_DIR/redact-proxy.service (REDACT_LISTEN) + state"; shift;;
      --route)
        local prefix="$2" target="$3"; shift 3
        python3 - "$CARRIER_DIR/routes.json" "$prefix" "$target" <<'EOF'
import json, sys
r = json.load(open(sys.argv[1]))
r[sys.argv[2]] = sys.argv[3]
json.dump(r, open(sys.argv[1], "w"), indent=1)
EOF
        ok "route $prefix -> $target (carrier restarts)"
        systemctl --user restart redact-proxy 2>/dev/null || true
        ;;
      *) die "modify --port N | --route prefix --target url" ;;
    esac
  done
}

cookie_lane_healthy() { # accounts>=1 AND models>=1 on the gsb daemon
  local h; h="$(curl -s --max-time 5 "http://127.0.0.1:${PORT_GSB}/health" 2>/dev/null)"
  [ -n "$h" ] || return 1
  python3 - "$h" <<'PYEOF'
import json, sys
d = json.loads(sys.argv[1])
sys.exit(0 if d.get("accounts", 0) >= 1 and d.get("models", 0) >= 1 else 1)
PYEOF
}

find_cookie_source() { # sets CK_SOURCE/CK_KIND: newest export JSON, else browser DBs
  CK_SOURCE=""; CK_KIND=""
  local f
  while IFS= read -r f; do
    if python3 - "$f" <<'PYEOF' 2>/dev/null
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    sys.exit(1)
if isinstance(data, list) and data:
    g = [e for e in data if isinstance(e, dict)
         and e.get("name") and e.get("value")
         and "google" in str(e.get("domain", ""))]
    if g:
        print(len(g))
        sys.exit(0)
sys.exit(1)
PYEOF
      then CK_SOURCE="$f"; CK_KIND="json export"; return; fi
  done < <(find "$HOME/Downloads" -maxdepth 1 -name '*.json' -type f -printf '%T@\t%p\n' 2>/dev/null | sort -rn | cut -f2-)
  while IFS= read -r f; do
    CK_SOURCE="$f"; CK_KIND="browser db"; return
  done < <( { find "$HOME/.config/chromium" "$HOME/.config/google-chrome" -mindepth 2 -maxdepth 2 -name Cookies -type f -printf '%T@\t%p\n' 2>/dev/null; \
              find "$HOME/.mozilla/firefox" -mindepth 2 -maxdepth 2 -name cookies.sqlite -type f -printf '%T@\t%p\n' 2>/dev/null; } \
            | sort -rn | cut -f2- )
}

cookie_import_verified() { # $1=source $2=kind — backup, import, restart, probe, rollback.
  # Returns 0 on a VERIFIED session; 1 on failure (caller decides next step).
  # No die here: the auto ladder and the manual loop each handle failure.
  local prev=0
  [ -f "$GSB_DIR/accounts/acc1.json" ] && { cp -a "$GSB_DIR/accounts/acc1.json" "$GSB_DIR/accounts/acc1.json.prev"; prev=1; }
  if [ "$2" = "json export" ]; then
    gsb --import-cookie acc1 --cookie-file "$1" || { [ "$prev" = "1" ] && mv "$GSB_DIR/accounts/acc1.json.prev" "$GSB_DIR/accounts/acc1.json"; fail "import failed — source kept"; return 1; }
  else
    gsb --import-chrome acc1 --cookie-db "$1" || { [ "$prev" = "1" ] && mv "$GSB_DIR/accounts/acc1.json.prev" "$GSB_DIR/accounts/acc1.json"; fail "import failed (encrypted DB? App-Bound Chrome cannot be read — use the extension export)"; return 1; }
  fi
  systemctl --user cat gemini-stealth-bridge >/dev/null 2>&1 && \
    { systemctl --user restart gemini-stealth-bridge 2>/dev/null || true; sleep 3; ok "gsb daemon restarted (account loaded)"; }
  if ! gsb --probe >/dev/null 2>&1; then
    fail "imported session failed verification — previous account restored; source kept"
    rm -f "$GSB_DIR/accounts/acc1.json"
    [ "$prev" = "1" ] && mv "$GSB_DIR/accounts/acc1.json.prev" "$GSB_DIR/accounts/acc1.json"
    systemctl --user restart gemini-stealth-bridge 2>/dev/null || true
    return 1
  fi
  rm -f "$GSB_DIR/accounts/acc1.json.prev"
  gsb --probe 2>&1 | tail -3
  [ "$2" = "json export" ] && { rm -f -- "$1"; ok "source file deleted (live credential)"; }
  return 0
}

cookie_bridge_step() { # temporary unpacked extension + one-shot loopback listener.
  # Deploys in the background, opens the browser, waits for one click.
  # Leaves no traces: the staged dir is removed after the run.
  local bport="${FRS_BRIDGE_PORT:-8765}"
  local btime="${FRS_BRIDGE_TIMEOUT:-180}"
  local src="$CACHE/src/stack/frs-cookie-bridge"
  local dst; dst="$(mktemp -d /tmp/frs-cookie-bridge.XXXXXX)"
  cp "$CACHE/src/stack/frs-cookie-bridge/manifest.json" \
     "$CACHE/src/stack/frs-cookie-bridge/popup.html" \
     "$CACHE/src/stack/frs-cookie-bridge/popup.js" "$dst/" || { rm -rf "$dst"; return 1; }
  ok "temporary bridge extension staged: $dst"
  local chromium=""
  for c in chromium chromium-browser google-chrome google-chrome-stable; do
    have "$c" && chromium="$c" && break
  done
  [ -n "$chromium" ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] \
    && $chromium "chrome://extensions" >/dev/null 2>&1 &
  say "  in the browser: Developer mode (top-right) -> Load unpacked -> select:"
  say "    $dst"
  say "  then click the frs icon -> Send. Listening on 127.0.0.1:$bport for ${btime}s..."
  local recv; recv="$(mktemp)"
  python3 - "$bport" "$btime" "$recv" <<'PYEOF' & wait $!
import http.server, sys, os, threading
port, wait, out = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("content-length", 0)))
        open(out, "wb").write(body)
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
    def log_message(self, *a): pass
srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), H)
srv.timeout = wait
t = threading.Thread(target=srv.handle_request, daemon=True); t.start(); t.join(wait)
sys.exit(0 if os.path.exists(out) else 42)
PYEOF
  local brc=$?
  rm -rf "$dst"   # no traces: the temp extension dir goes away after the run
  [ $brc = 0 ] || { fail "nothing received within ${btime}s"; return 1; }
  cookie_import_verified "$recv" "json export" && ok "bridge import verified" || return 1
}

cookie_capture_setup_step() { # one-time: create + sign in to the capture profile
  local chromium=""
  for c in chromium chromium-browser google-chrome google-chrome-stable; do
    have "$c" && chromium="$c" && break
  done
  [ -n "$chromium" ] || { fail "no Chromium-family browser for the capture profile"; return 1; }
  say "  one-time: opening the capture profile browser — sign in to Google ONCE."
  say "  (DBSC is disabled in this profile, so sessions renew without prompts.)"
  $chromium --no-first-run --user-data-dir="$HOME/.config/frs/capture-profile" \
    --disable-features=DeviceBoundSessionCredentials --password-store=basic \
    "https://gemini.google.com/app" \
    && ok "capture profile signed in" || { fail "sign-in window closed before completion"; return 1; }
}

cookie_capture_step() { # renewal via the capture profile over CDP
  gsb-capture >/dev/null 2>&1 || { fail "capture profile not signed in (renewal needs: frs cookie — it will offer the one-time setup)"; return 1; }
  gsb --probe >/dev/null 2>&1 || { fail "capture renewal did not verify"; return 1; }
  gsb --probe 2>&1 | tail -2
  ok "renewed via capture profile"
}

cookie_login_step() { # gsb's own isolated browser sign-in (desktop)
  [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] || { fail "no desktop session — sign-in needs a browser window"; return 1; }
  say "  opening gsb's isolated browser — sign in to Google; the session saves as acc1."
  gsb --login acc1 && gsb --probe >/dev/null 2>&1 || { fail "sign-in did not complete"; return 1; }
  gsb --probe 2>&1 | tail -2
  ok "session created via login"
}

cookie_manual_mode() { # --manual: instructions + waits for correct input
  local attempt=0
  while [ $attempt -lt 3 ]; do
    attempt=$((attempt+1))
    say ""
    say "manual fallback, attempt $attempt/3 — give me the google.com session ONE of these ways:"
    say "  a) click Export in a cookie extension (Cookie-Editor) on a browser signed"
    say "     in to gemini.google.com, save the JSON, and enter its PATH here"
    say "  b) paste the raw Cookie header or the Cookie-Editor JSON, then Ctrl-D"
    printf "input (path or paste, Ctrl-D to finish): "
    local raw; raw="$(cat 2>/dev/null)" || raw=""
    local src=""; local kind=""
    if [ -n "$raw" ] && [ "$(printf '%s\n' "$raw" | wc -l)" = 1 ] && [ -f "$(printf '%s' "$raw" | tr -d ' ')" ]; then
      src="$(printf '%s' "$raw" | tr -d ' ')"; kind="json export"
    elif [ -n "$raw" ]; then
      src="$(mktemp)"; printf '%s\n' "$raw" > "$src"; kind="json export"
    else
      warn "empty input"; continue
    fi
    if cookie_import_verified "$src" "json export"; then
      [ "$kind" = "json export" ] && [ -f "$src" ] && { rm -f -- "$src"; ok "source removed (live credential)"; }
      ok "done — lane check: frs health"
      return 0
    fi
    say "  (that input did not verify — try again or Ctrl-C to abort)"
  done
  fail "3 failed attempts — see: frs cookie (auto tries everything first)"
  return 1
}

cmd_cookie() {
  # TWO surface options:
  #   frs cookie           run the automatic sequence (default)
  #   frs cookie --manual  instructions + waits for correct input
  have gsb || die "gsb not installed — run: frs install --components gsb"
  local mode="auto"
  case "${1:-}" in
    ""|auto) : ;;
    --manual|manual) mode="manual" ;;
    -h|--help)
      cat <<'EOF'
frs cookie — gemini-web lane session, two ways:

  frs cookie            AUTOMATIC (default): tries, in order — capture
                        profile renewal (and its one-time setup), the
                        bridge extension (temporary, one click, no
                        traces), a fresh cookie export in ~/Downloads,
                        local browser cookie DBs, gsb's own sign-in.
                        Stops at the first step that fixes the lane.

  frs cookie --manual   Guided fallback: prints what to do (cookie
                        extension export / raw Cookie header), waits
                        for your paste or a file path, verifies, and
                        re-asks until the session is correct.
EOF
      exit 0 ;;
    *) die "unknown cookie mode: $1 (only the default and --manual exist)" ;;
  esac

  if [ "$mode" = "manual" ]; then
    cookie_manual_mode
    return
  fi
  if cookie_lane_healthy; then
    ok "gemini-web lane already working — nothing to do (quota: frs health)"
    return 0
  fi
  say "gemini-web lane needs a session — running the automatic sequence:"

  # [1] capture profile: renewal, or first-time setup + renewal
  if [ -d "$HOME/.config/frs/capture-profile" ]; then
    say " [1/5] capture-profile renewal (CDP, no sign-in needed)..."
    cookie_capture_step && { ok "lane fixed via capture profile"; return 0; }
  fi
  # [2] bridge: temporary extension, one click in the browser
  if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    say " [2/5] bridge extension (temporary, one click in the browser)..."
    cookie_bridge_step && { ok "lane fixed via bridge"; return 0; }
  fi
  # [3] fresh cookie export in ~/Downloads
  say " [3/5] cookie export in ~/Downloads..."
  find_cookie_source
  if [ -n "$CK_SOURCE" ] && [ "$CK_KIND" = "json export" ]; then
    say "  found: $CK_SOURCE"
    cookie_import_verified "$CK_SOURCE" "$CK_KIND" && { ok "lane fixed via exported cookies"; return 0; }
  else
    say "  ${C_DIM}no fresh export found${C_X}"
  fi
  # [4] browser cookie DBs (readable schemes only)
  say " [4/5] local browser cookie DBs..."
  find_cookie_source >/dev/null 2>&1
  if [ -n "$CK_SOURCE" ] && [ "$CK_KIND" = "browser db" ]; then
    say "  found: $CK_SOURCE"
    cookie_import_verified "$CK_SOURCE" "$CK_KIND" && { ok "lane fixed via browser DB"; return 0; }
  else
    say "  ${C_DIM}no readable browser DB${C_X}"
  fi
  # [5] gsb's own isolated-browser sign-in (desktop)
  say " [5/5] gsb isolated-browser sign-in..."
  cookie_login_step && { ok "lane fixed via sign-in"; return 0; }

  # exhausted -> the guided fallback, which waits for correct input
  say ""
  say "automatic sequence exhausted. Falling back to the guided manual mode:"
  cookie_manual_mode
}

detect_existing() { # prints + warns about pre-existing stack artifacts; rc = count
  local found=()
  [ -d "$CARRIER_DIR" ] && found+=("carrier dir $CARRIER_DIR")
  [ -f "$UNIT_DIR/redact-proxy.service" ] && found+=("unit redact-proxy.service")
  [ -d "$BRIDGE_DIR" ] && found+=("opencode bridge $BRIDGE_DIR")
  [ -f "$UNIT_DIR/opencode-free-bridge.service" ] && found+=("unit opencode-free-bridge.service")
  [ -d "$GSB_DIR" ] && found+=("gsb data $GSB_DIR")
  [ -f "$UNIT_DIR/gemini-stealth-bridge.service" ] && found+=("unit gemini-stealth-bridge.service")
  [ -x "$HOME/.local/bin/gsb" ] && found+=("gsb binary ~/.local/bin/gsb")
  if [ "${#found[@]}" -gt 0 ]; then
    warn "existing stack detected — ${#found[@]} artifact(s):"
    local f; for f in "${found[@]}"; do say "  found: $f"; done
    say "  hint: 'install --clean' removes them for a fresh install"
    return "${#found[@]}"
  fi
  return 0
}

clean_existing() { # stop units, stash data, remove artifacts for a clean install.
  # Preserved: canonical env (~/.config/frs/.env), state.json, gsb accounts,
  # measurement ledger + catalog (stashed to FRS_HOME/backups; discovered.json
  # restored post-install so AG/ctx labels survive the wipe).
  local svc
  for svc in redact-proxy opencode-free-bridge gemini-stealth-bridge; do
    systemctl --user stop "$svc" >/dev/null 2>&1 || true
    systemctl --user disable "$svc" >/dev/null 2>&1 || true
  done
  local stamp; stamp="$(date +%s)"
  mkdir -p "$FRS_HOME/backups"
  [ -f "$CARRIER_DIR/discovered.json" ] && cp "$CARRIER_DIR/discovered.json" "$FRS_HOME/backups/discovered.clean-$stamp.json"
  [ -f "$CARRIER_DIR/catalog.json" ] && cp "$CARRIER_DIR/catalog.json" "$FRS_HOME/backups/catalog.clean-$stamp.json"
  if [ -d "$GSB_DIR/accounts" ] && [ -n "$(ls -A "$GSB_DIR/accounts" 2>/dev/null)" ]; then
    cp -a "$GSB_DIR/accounts" "$FRS_HOME/backups/gsb-accounts.clean-$stamp"
  fi
  rm -rf "$CARRIER_DIR" "$BRIDGE_DIR" "$GSB_DIR" "$HOME/.local/bin/gsb"
  rm -f "$UNIT_DIR/redact-proxy.service" "$UNIT_DIR/opencode-free-bridge.service" \
        "$UNIT_DIR/gemini-stealth-bridge.service"
  systemctl --user daemon-reload
  ok "clean slate: units stopped+removed, stack dirs removed"
  ok "preserved: canonical .env, state.json; ledger/catalog/accounts stashed in backups/"
}

cmd_install() {
  case "${1:-}" in -h|--help) sed -n '/^  frs install/,/^  #   add --clean/p' <(bash "$0" info) 2>/dev/null | head -4; exit 0;; esac
  local comps=(carrier) agents=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --components) IFS=',' read -ra comps <<< "$2"; shift 2;;
      --agents) IFS=',' read -ra agents <<< "$2"; shift 2;;
      --clean) CLEAN=1; shift;;
      *) die "unknown install option: $1" ;;
    esac
  done
  local pre_existing=0
  detect_existing || pre_existing=$?
  if [ "$pre_existing" -gt 0 ]; then
    if [ "$DRY_RUN" = "1" ]; then
      say "  DRY  would clean: stop+remove units, wipe stack dirs (keys/env preserved)"
    elif [ "${FRS_ASSUME_YES:-0}" = "1" ]; then
      clean_existing
      FRS_ASSUME_YES=0   # consume: only the first clean is auto-yes'd
    elif [ "$CLEAN" = "1" ]; then
      clean_existing
    elif [ -t 0 ]; then
      local a=""; read -t 30 -rp "frs: remove existing stack for a clean install? [y/N] " a || a=""
      case "$a" in y*|Y*) clean_existing ;; *) say "  keeping existing files (reinstall on top)" ;; esac
    fi
  fi
  # satellites imply the carrier
  case " ${comps[*]} " in *"opencode"*|*"gsb"*) grep -q carrier <<< "${comps[*]}" || comps+=("carrier");; esac
  banner
  step "install plan (frs v$FRS_VERSION): ${comps[*]}${agents:+ | agents: ${agents[*]}}"
  [ "$DRY_RUN" = "1" ] && { say "  DRY  nothing executed"; exit 0; }
  mkdir -p "$FRS_HOME"
  if have flock; then   # Q11: serialize mutating runs (double curl|sh races rm -rf/clone)
    exec 200>"$FRS_HOME/.install.lock"
    flock -w 120 200 || die "another frs run holds the install lock — wait for it or kill it"
  else
    warn "flock unavailable — concurrent frs runs are not serialized"
  fi
  fetch_stack
  env_init
  [ -n "$RESOLVED_SHA" ] && state_set '["resolved_commit"]' "\"$RESOLVED_SHA\"" || true
  # fresh install: the canonical env starts empty — import keys from the
  # generic env locations once (API-ish keys only, sources never modified)
  if [ "$(grep -cE '^[A-Za-z_][A-Za-z0-9_]*=' "$ENVF" 2>/dev/null || echo 0)" = 0 ]; then
    say "  fresh canonical env — scanning generic env locations for keys..."
    keys_scan_and_import
  fi
  # F1: the vacuum box must get a persistent `frs` command. rm first:
  # install(1) follows symlinks and would overwrite the link TARGET.
  mkdir -p "$HOME/.local/bin"
  rm -f "$HOME/.local/bin/frs"
  install -m 755 "$CACHE/src/frs.sh" "$HOME/.local/bin/frs" \
    && ok "CLI staged: ~/.local/bin/frs (use it for all later commands)" \
    || warn "could not stage ~/.local/bin/frs"
  # mark-dawn lesson: new LOGIN shells may not have ~/.local/bin on PATH
  case ":$PATH:" in
    *":$HOME/.local/bin:"*) : ;;
    *)
      local rc_file
      case "$(basename "${SHELL:-bash}")" in
        zsh) rc_file="$HOME/.zshrc" ;;
        bash) rc_file="$HOME/.bashrc" ;;
        *) rc_file="$HOME/.profile" ;;
      esac
      if ! grep -qxF 'export PATH="$HOME/.local/bin:$PATH"' "$rc_file" 2>/dev/null; then
        printf '\n# added by frs installer\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$rc_file"
        ok "PATH: ~/.local/bin added to $rc_file (new shells)"
      else
        ok "PATH: ~/.local/bin already persisted in $rc_file"
      fi
      ;;
  esac
  # B5: user units stop at logout without linger — the fresh-SSH-box trap
  if [ "$(loginctl show-user "$(id -un)" --property=Linger --value 2>/dev/null)" != "yes" ]; then
    loginctl enable-linger 2>/dev/null && ok "linger enabled (units survive logout/reboot)" \
      || warn "could not enable linger — units stop at logout; run: loginctl enable-linger"
  else
    ok "linger already enabled"
  fi
  local c
  local total=0 i=0
  for c in opencode gsb carrier; do grep -q "$c" <<< "${comps[*]}" && total=$((total+1)); done
  for c in opencode gsb carrier; do
    grep -q "$c" <<< "${comps[*]}" || continue
    i=$((i+1))
    case "$c" in
      carrier) install_carrier "component ${i}/${total}" ;;
      opencode) install_opencode "component ${i}/${total}" ;;
      gsb) install_gsb "component ${i}/${total}" ;;
    esac
  done
  local stash; stash="$(ls -t "$FRS_HOME"/backups/discovered.clean-*.json 2>/dev/null | head -1 || true)"
  if [ -n "$stash" ] && [ ! -f "$CARRIER_DIR/discovered.json" ]; then
    cp "$stash" "$CARRIER_DIR/discovered.json"
    systemctl --user restart redact-proxy >/dev/null 2>&1 || true
    ok "measurement ledger restored from $(basename "$stash")"
  fi
  # symmetric restore: gsb accounts stashed by --clean go back to the live dir
  # symmetric restore: gsb accounts stashed by --clean go back to the live dir
  local acct_name; acct_name="$(cd "$FRS_HOME/backups" 2>/dev/null && ls -dt gsb-accounts.clean-* 2>/dev/null | head -1)"
  local acct_stash=""; [ -n "$acct_name" ] && acct_stash="$FRS_HOME/backups/$acct_name"
  if [ -n "$acct_stash" ] && [ -d "$GSB_DIR" ] && [ -z "$(ls -A "$GSB_DIR/accounts" 2>/dev/null)" ]; then
    mkdir -p "$GSB_DIR/accounts"
    cp -a "$acct_stash/." "$GSB_DIR/accounts/" 2>/dev/null \
      && ok "gsb accounts restored from $(basename "$acct_stash")"
  fi

  [ "${#agents[@]}" -gt 0 ] && env_agents "${agents[@]}"
  # union with previously-known components: installing the carrier alone
  # must not erase knowledge of still-running satellites
  state_set '["components"]' "$(python3 -c "
import json
try: old = set(json.load(open('$STATE')).get('components', []))
except Exception: old = set()
print(json.dumps(sorted(old | set('${comps[*]}'.split()))))")"
  # empty --agents = preserve the previously registered agents (a bare
  # reinstall must not erase agent integrations)
  if [ "${#agents[@]}" -gt 0 ]; then
    state_set '["agents"]' "$(python3 -c "import json;print(json.dumps('${agents[*]}'.split()))")"
  fi
  state_set '["ref"]' "\"$REF\""
  say ""
  say "install complete — next: frs keys list · frs cookie · frs health"
}

cmd_uninstall() {
  local keep_keys=1
  while [ $# -gt 0 ]; do
    case "$1" in --keep-keys) keep_keys=1; shift;; --purge-keys) keep_keys=0; shift;;
      *) die "uninstall [--keep-keys|--purge-keys]" ;; esac
  done
  if [ "$DRY_RUN" = "1" ]; then
    say "  DRY  uninstall: would stop+disable+remove 3 units, rm -rf stack dirs,"
    say "  DRY  strip frs block from agent .envs; keys $([ "$keep_keys" = 1 ] && echo kept || echo purged)"
    return
  fi
  step "uninstall"
  for svc in redact-proxy opencode-free-bridge gemini-stealth-bridge; do
    systemctl --user disable --now "$svc" >/dev/null 2>&1 || true
    rm -f "$UNIT_DIR/$svc.service"
    ok "$svc stopped+removed"
  done
  systemctl --user daemon-reload
  local stamp; stamp="$(date +%s)"
  [ -f "$CARRIER_DIR/discovered.json" ] && \
    cp "$CARRIER_DIR/discovered.json" "$FRS_HOME/backups/discovered.clean-$stamp.json"
  prune_backups
  rm -rf "$CARRIER_DIR" "$GSB_DIR" "$BRIDGE_DIR"
      local oldest; oldest="$(ls -t "$HOME"/.hermes/.env.frs-backup-* 2>/dev/null | tail -1)"
      local dst="$HOME/.hermes/.env"
      if [ -n "$oldest" ] && [ -f "$dst" ]; then
        python3 - "$dst" "$oldest" <<'PYEOF'
import sys, pathlib
dst, bak = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
cur = dst.read_text(encoding="utf-8") if dst.exists() else ""
base = bak.read_text(encoding="utf-8")
base_keys = {x.split("=", 1)[0].strip() for x in base.splitlines() if "=" in x and not x.startswith("#")}
noblk, inblk = [], False
for x in cur.splitlines():
    if x.startswith("# >>> frs"): inblk = True; continue
    if x.startswith("# <<< frs"): inblk = False; continue
    if not inblk: noblk.append(x)
extras = [x for x in noblk if "=" in x and not x.startswith("#")
          and x.split("=", 1)[0].strip() not in base_keys]
dst.write_text(base.rstrip("\n") + ("\n" + "\n".join(extras) + "\n" if extras else "\n"), encoding="utf-8")
PYEOF
        ok "hermes .env restored from the pre-frs backup (+ newer agent keys kept)"
      else
        ok "hermes .env left as-is (no frs backup found)"
      fi
  if [ "$keep_keys" = "1" ]; then
    ok "canonical env KEPT: $ENVF (--purge-keys to remove)"
  else
    rm -f "$ENVF" "$FRS_HOME/env.sh" "$FRS_HOME/env.fish" && ok "keys purged"
  fi
  ok "uninstall complete (state kept — frs adopt to re-register)"
}

cmd_reinstall() {
  step "reinstall (state preserved)"
  local saved; saved="$(python3 -c "import json;print(','.join(json.load(open('$STATE')).get('agents',[])))" 2>/dev/null || true)"
  cmd_uninstall --keep-keys
  case " $* " in
    *" --agents"*) cmd_install "$@" ;;
    *) if [ -n "$saved" ]; then cmd_install "$@" --agents "$saved"; else cmd_install "$@"; fi ;;
  esac
}

cmd_adopt() {
  step "adopt existing deployment"
  env_init
  local comps=()
  [ -f "$CARRIER_DIR/redactproxy.py" ] && comps+=("carrier")
  [ -d "$BRIDGE_DIR/.git" ] && comps+=("opencode")
  [ -f "$GSB_DIR/config.env" ] && comps+=("gsb")
  state_set '["components"]' "$(python3 -c "import json;print(json.dumps('${comps[*]}'.split()))")"
  ok "registered: ${comps[*]:-NOTHING}"
}

cmd_agentic() {
  local lane="" all=0
  while [ $# -gt 0 ]; do
    case "$1" in --lane) lane="$2"; shift 2;; --all) all=1; shift;; --refresh) shift;;
      *) die "agentic [--lane L|--all]" ;; esac
  done
  have python3 || die "python3 missing"
  local script="$CARRIER_DIR/agentic-probe.py"
  [ -f "$script" ] || script="$CACHE/src/stack/agentic-probe.py"
  [ -f "$script" ] || die "agentic-probe.py not found — install first"
  [ "$all" = "1" ] && exec python3 "$script" --all
  [ -n "$lane" ] && exec python3 "$script" --lane "$lane"
  exec python3 "$script" --all
}

cmd_aa() {
  [ "${1:-}" = "--refresh" ] || die "aa --refresh"
  local script="$CARRIER_DIR/aa-fetch.py"
  [ -f "$script" ] || script="$CACHE/src/stack/aa-fetch.py"
  [ -f "$script" ] || die "aa-fetch.py not found — install first"
  exec python3 "$script"
}

# ---------------------------------------------------------------- menu
menu() {
  while true; do
    banner
    printf '\n'
    printf ' %s1%s) info        %s5%s) health      %s9%s)  agentic (tool-calling probe)\n' "$C_B" "$C_X" "$C_B" "$C_X" "$C_B" "$C_X"
    printf ' %s2%s) install     %s6%s) keys        %s10%s) aa (AA index refresh)\n' "$C_B" "$C_X" "$C_B" "$C_X" "$C_B" "$C_X"
    printf ' %s3%s) status      %s7%s) cookie      %s11%s) reinstall\n' "$C_B" "$C_X" "$C_B" "$C_X" "$C_B" "$C_X"
    printf ' %s4%s) modify      %s8%s) uninstall   %s 0%s)  quit\n' "$C_B" "$C_X" "$C_B" "$C_X" "$C_B" "$C_X"
    printf '\n%sselect a number · enter = install with defaults%s\n' "$C_DIM" "$C_X"
    printf 'Choice: '
    local ch; read -r ch 2>/dev/null </dev/tty || { say "(no tty — use: frs <command>)"; exit 0; }
    case "$ch" in
      1) cmd_info ;;
      2) read -r -p "components [carrier,opencode,gsb]: " c </dev/tty
         read -r -p "agents to integrate [none]: " a </dev/tty
         if [ -n "$a" ]; then cmd_install --components "${c:-carrier,opencode,gsb}" --agents "$a"
         else cmd_install --components "${c:-carrier,opencode,gsb}"; fi ;;
      3) cmd_status ;;
      4) cmd_modify ;;
      5) cmd_health ;;
      6)
        while true; do
          printf '\n%s-- keys manager --%s\n' "$C_B" "$C_X"
          printf ' 1) list (lane coverage)   4) import from a file\n'
          printf ' 2) add KEY=VALUE          5) scan common env locations\n'
          printf ' 3) remove NAME            0) back\n'
          printf 'Choice: '
          local kch=""
          read -r kch </dev/tty 2>/dev/null || { say "(no tty)"; break; }
          case "$kch" in
            1) cmd_keys list ;;
            2) printf 'KEY=VALUE: '; read -r kv </dev/tty; [ -n "$kv" ] && cmd_keys add "$kv" ;;
            3) printf 'KEY to remove: '; read -r kn </dev/tty; [ -n "$kn" ] && cmd_keys remove "$kn" ;;
            4) printf 'file path: '; read -r kf </dev/tty; [ -n "$kf" ] && cmd_keys import "$kf" ;;
            5) cmd_keys import ;;
            0|"") break ;;
            *) say "  0-5 only" ;;
          esac
        done ;;
      7) cmd_cookie ;;
      8) cmd_uninstall --keep-keys ;;
      9) cmd_agentic --all ;;
      10) cmd_aa --refresh ;;
      11) cmd_reinstall --components carrier,opencode,gsb ;;
      0) exit 0 ;;
    esac
  done
}

# ---------------------------------------------------------------- dispatch
cmd="${1:-}"
[ -n "$cmd" ] || { menu; exit 0; }
shift || true
case "$cmd" in
  info) cmd_info ;;
  install) cmd_install "$@" ;;
  modify) cmd_modify "$@" ;;
  keys) cmd_keys "$@" ;;
  cookie) cmd_cookie "$@" ;;
  status) cmd_status ;;
  health) cmd_health ;;
  reinstall) cmd_reinstall "$@" ;;
  uninstall) cmd_uninstall "$@" ;;
  adopt) cmd_adopt ;;
  agentic) cmd_agentic "$@" ;;
  aa) cmd_aa "$@" ;;
  *) die "unknown command: $cmd (try: frs info)" ;;
esac
[ "$FAILURES" -eq 0 ] || exit 1
