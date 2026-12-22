#!/bin/bash
# frs-mac.sh - macOS installer for the Free-Redacted Stack (Phase 1 MVP)
# Components: carrier (redact-proxy) + gsb (Gemini bridge). The opencode
# bridge is native on macOS in principle (Bun supports darwin), but it is
# wired only after the TLS fingerprint gate passes (later phase).
# bash 3.2 compatible (macOS /usr/bin/bash): no assoc arrays, no ${var,,},
# no mapfile. No admin rights required.
#
# Usage:
#   bash frs-mac.sh
#   env: FRS_REF = branch or tag (default main); FRS_REPO = owner/repo;
#        FRS_GSB_VER = gsb release tag (default v0.4.5)
set -u

REPO="${FRS_REPO:-kirijin/frs}"
REF="${FRS_REF:-v1.3.30}"
GSBVER="${FRS_GSB_VER:-v0.4.5}"
ROOT="$HOME/.redact-proxy"
CONFD="$HOME/.config/frs"
ENVF="$CONFD/.env"
GSBDIR="$HOME/.gemini-stealth-bridge"
UID_N="$(id -u)"

step() { echo "== $1"; }
ok()   { echo "  OK  $1"; }
warn() { echo "  WARN  $1"; }
die()  { echo "  FAIL  $1"; exit 1; }

# ---- 1. probe
step "1. probe"
[ "$(uname -s)" = "Darwin" ] || die "this installer is for macOS; on Linux use the regular install.sh"
MVER="$(sw_vers -productVersion 2>/dev/null || echo 0)"
MMajor="${MVER%%.*}"
[ "${MMajor:-0}" -ge 13 ] || die "macOS 13+ required; got $MVER"
ok "macOS $MVER"
case "$(uname -m)" in
  arm64)  ARCH="arm64" ;;
  x86_64) ARCH="amd64" ;;
  *) die "unsupported arch: $(uname -m)" ;;
esac
ok "arch: $ARCH"
if curl -fsSL --max-time 15 https://codeload.github.com -o /dev/null 2>/dev/null; then
  ok "egress: reachable"
else
  warn "egress probe: codeload.github.com unreachable - fetch will fail if the network blocks it"
fi
if launchctl print "gui/$UID_N" >/dev/null 2>&1; then
  ok "launchd gui domain: available"
else
  die "launchd gui domain unavailable - log in to the macOS GUI session once, then re-run (SSH installs need an Aqua session)"
fi
if [ -f "$ROOT/redactproxy.py" ]; then
  warn "existing stack detected - staging over it (gates + rollback protect; .prev kept)"
fi

# ---- 2. python 3.11+
step "2. python 3.11+"
PY=""
probe_py() { # $1 = candidate binary; echoes version iff 3.11+ and imports work
  "$1" -c 'import sys,urllib,json,sqlite3;v=sys.version.split()[0];a,b=v.split(".")[:2];exit(0) if (int(a),int(b))>=(3,11) else exit(1)' 2>/dev/null
}
for cand in \
  "$(command -v python3 2>/dev/null)" \
  /opt/homebrew/bin/python3 \
  /usr/local/bin/python3 \
  "$(ls /Library/Frameworks/Python.framework/Versions/*/bin/python3 2>/dev/null | sort -r | head -1)"; do
  [ -n "$cand" ] && [ -x "$cand" ] || continue
  if probe_py "$cand"; then
    PY="$cand"
    break
  fi
done
if [ -z "$PY" ]; then
  if { [ -x /opt/homebrew/bin/brew ] || [ -x /usr/local/bin/brew ]; } && [ -t 0 ]; then
    die "no python 3.11+ found. Run: brew install python@3.13  (then re-run this installer)"
  fi
  die "no python 3.11+ found (macOS CLT python3 is 3.9 - too old). Install via Homebrew: brew install python@3.13, or python.org"
fi
ok "python $( "$PY" -c 'import sys;print(sys.version.split()[0])' ) at $PY"

# ---- 3. certifi + SSL_CERT_FILE (measured requirement)
step "3. certifi + SSL_CERT_FILE"
# brew python is PEP 668 externally-managed: pip install --user refuses.
# A venv at the stack root sidesteps it and gives every phase (gates,
# plists, smoke) one interpreter.
VENV="$ROOT/venv"
if [ ! -x "$VENV/bin/python" ]; then
  mkdir -p "$ROOT"
  "$PY" -m venv "$VENV" || die "venv creation failed at $VENV"
fi
VPY="$VENV/bin/python"
"$VPY" -m pip install --quiet --upgrade pip 2>/dev/null || true
"$VPY" -m pip install --quiet certifi || die "certifi install failed (pip rc $?)"
CERT="$("$VPY" -c 'import certifi;print(certifi.where())' | tail -1 | tr -d '[:space:]')"
[ -n "$CERT" ] && [ -f "$CERT" ] || die "certifi installed but cacert.pem not found - discovery 403s on some lanes without it (measured)"
export SSL_CERT_FILE="$CERT"
ok "SSL_CERT_FILE: $CERT"

if [ -n "${FRS_TREE:-}" ] && [ -f "$FRS_TREE/deploy/frs-mac.sh" ]; then
  STAGE="$FRS_TREE"
  trap 'rm -rf "$STAGE"' EXIT
  ok "using the bootstrap-fetched tree (one download per install)"
else
  # ---- 4. fetch the stack
  step "4. fetch the stack (ref $REF)"
  TARBALL="$(mktemp -t frs-stack).tar.gz"
  dl=0
  for rp in "refs/heads/$REF" "$REF" "refs/tags/$REF"; do
    if curl -fsSL --max-time 300 "https://codeload.github.com/$REPO/tar.gz/$rp" -o "$TARBALL" 2>/dev/null; then
      if [ "$(wc -c < "$TARBALL")" -gt 10240 ]; then dl=1; break; fi
    fi
  done
  [ "$dl" = "1" ] || die "stack fetch failed from $REPO@$REF (branch and tag both failed)"
  STAGE="$(mktemp -d frs-stage.XXXXXX)"
  trap 'rm -rf "$STAGE"' EXIT
  tar -xzf "$TARBALL" -C "$STAGE" --strip-components=1 || die "tar extract failed"
  rm -f "$TARBALL"
  ok "stack fetched ($REF)"
fi

STAMP="$REF"
STAMP="$(curl -fsSL --max-time 20 "https://api.github.com/repos/$REPO/commits/$REF" 2>/dev/null | "$VPY" -c 'import sys,json
try: print(json.load(sys.stdin)["sha"])
except Exception: print("")')"
[ -n "$STAMP" ] || STAMP="$REF"

# ---- 5. stage (flat at the stack root, .prev rollback, virgin configs)
step "5. stage"
mkdir -p "$ROOT"
for f in redactproxy.py frsman.py test_ordering.py test_failover_guard.py test_compaction.py smoke.py agentic-probe.py; do
  [ -f "$STAGE/stack/$f" ] && cp -f "$STAGE/stack/$f" "$ROOT/$f"
done
# the carrier itself stages as .new: py_compile + the gates run BEFORE the
# swap, and the OLD live copy sits in .prev until they pass (Linux
# install_carrier parity - staging over the live file left failing-gate
# code live with no rollback)
[ -f "$STAGE/stack/redactproxy.py" ] && cp -f "$STAGE/stack/redactproxy.py" "$ROOT/redactproxy.py.new"
for f in catalog.json routes.json rules.json key_shapes.json policy.json; do
  if [ -f "$STAGE/stack/templates/$f" ] && [ ! -f "$ROOT/$f" ]; then
    cp "$STAGE/stack/templates/$f" "$ROOT/$f"   # virgin-only: never clobber live configs
  elif [ ! -f "$ROOT/$f" ]; then
    die "missing template: $f"
  fi
done
mkdir -p "$ROOT/scripts" "$ROOT/logs"
[ -f "$STAGE/stack/smoke.py" ] && cp -f "$STAGE/stack/smoke.py" "$ROOT/scripts/smoke.py"
ok "staged at $ROOT (live configs never clobbered)"

# ---- 6. gates (the portable subset)
step "6. gates"
"$VPY" -m py_compile "$ROOT/redactproxy.py.new" || die "staged proxy does not compile"
PREV=0
if [ -f "$ROOT/redactproxy.py" ]; then
  mkdir -p "$ROOT/.prev" 2>/dev/null
  cp -f "$ROOT/redactproxy.py" "$ROOT/.prev/redactproxy.py"
  PREV=1
fi
mv -f "$ROOT/redactproxy.py.new" "$ROOT/redactproxy.py"
for t in test_ordering.py test_failover_guard.py test_compaction.py; do
  if [ -f "$ROOT/$t" ]; then
    ( cd "$ROOT" && REDSRC="$ROOT" "$VPY" "$t" >/dev/null 2>&1 ) \
      || { [ "$PREV" = "1" ] && cp -f "$ROOT/.prev/redactproxy.py" "$ROOT/redactproxy.py"; die "$t regression failed - previous version restored"; }
    ok "$t passes"
  fi
done
ok "gates passed - previous version preserved via .prev"

# ---- 7. canonical env + state stamp
step "7. canonical env"
mkdir -p "$CONFD"
if [ ! -f "$ENVF" ]; then
  : > "$ENVF"
  ok "canonical env created: $ENVF"
else
  ok "canonical env kept: $ENVF"
fi
chmod 600 "$ENVF"
STAMPMSG="$( "$VPY" - "$STAMP" "$REPO" "$REF" "$GSBVER" <<'PYEOF'
import json, sys, os
stamp, repo, ref, gsbver = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
path = os.path.expanduser("~/.config/frs/state.json")
s = {}
try:
    with open(path) as f: s = json.load(f)
except Exception: pass
s["resolved_commit"], s["repo"], s["ref"], s["gsb_ver"] = stamp, repo, ref, gsbver
import os
with open(path + ".tmp", "w") as f: json.dump(s, f, indent=1)
os.replace(path + ".tmp", path)
print("state stamped (resolved_commit %s, gsb %s)" % (stamp[:7], gsbver))
PYEOF
)"
[ -n "$STAMPMSG" ] && ok "$STAMPMSG" || warn "state stamp write failed"
HERMES_ENV="$HOME/.hermes/.env"
if [ -f "$HERMES_ENV" ] && ! grep -q '=' "$ENVF" 2>/dev/null; then
  grep -E '^[A-Z][A-Z0-9_]*(API_KEY|_KEY)=.+' "$HERMES_ENV" >> "$ENVF" 2>/dev/null \
    && ok "keys imported from the legacy env: $(grep -c '=' "$ENVF")"
fi

# ---- 8. carrier launchd service
step "8. carrier launchd service"
PLIST_D="$HOME/Library/LaunchAgents"
mkdir -p "$PLIST_D"
CARRIER_PLIST="$PLIST_D/frs.carrier.plist"
cat > "$CARRIER_PLIST.tmp" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>frs.carrier</string>
  <key>ProgramArguments</key>
  <array>
    <string>$VPY</string>
    <string>$ROOT/redactproxy.py</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>REDACT_DOTENV</key><string>$ENVF</string>
    <key>REDACT_LISTEN</key><string>127.0.0.1:8130</string>
    <key>SSL_CERT_FILE</key><string>$CERT</string>
    <key>PATH</key><string>/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$ROOT/logs/carrier.log</string>
  <key>StandardErrorPath</key><string>$ROOT/logs/carrier.err.log</string>
</dict>
</plist>
PLIST
mv -f "$CARRIER_PLIST.tmp" "$CARRIER_PLIST"
plutil -lint "$CARRIER_PLIST" >/dev/null || die "carrier plist invalid (plutil lint)"
launchctl bootout "gui/$UID_N/frs.carrier" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$UID_N" "$CARRIER_PLIST" || die "launchctl bootstrap failed (frs.carrier)"
ck=0
for i in $(seq 1 24); do
  sleep 5
  n="$(curl -s --max-time 5 http://127.0.0.1:8130/v1/models | "$VPY" -c 'import sys,json
try: print(len(json.load(sys.stdin).get("data",[])))
except Exception: print(0)' 2>/dev/null)" || n=0
  if [ "${n:-0}" -gt 0 ] 2>/dev/null; then ck=1; break; fi
done
[ "$ck" = "1" ] && ok "carrier serving $n models on :8130" \
  || die "carrier /v1/models failed after start (see $ROOT/logs/carrier.err.log)"

# ---- 9. gsb (Gemini bridge)
step "9. gsb (Gemini bridge)"
GSBBIN="$GSBDIR/gsb_darwin_$ARCH"
if [ ! -x "$GSBBIN" ]; then
  mkdir -p "$GSBDIR"
  curl -fsSL --max-time 300 "https://github.com/azrinaldi/gemini-stealth-bridge/releases/download/$GSBVER/gsb_darwin_$ARCH" -o "$GSBDIR/gsb_darwin_$ARCH.tmp" \
    || die "gsb download failed ($GSBVER darwin_$ARCH)"
  curl -fsSL --max-time 60 "https://github.com/azrinaldi/gemini-stealth-bridge/releases/download/$GSBVER/SHA256SUMS" -o "$GSBDIR/SHA256SUMS" \
    || die "SHA256SUMS download failed"
  expected="$(grep "gsb_darwin_$ARCH\$" "$GSBDIR/SHA256SUMS" | awk '{print $1}')"
  actual="$(shasum -a 256 "$GSBDIR/gsb_darwin_$ARCH.tmp" | awk '{print $1}')"
  [ -n "$expected" ] && [ "$expected" = "$actual" ] || die "gsb SHA256 mismatch"
  mv -f "$GSBDIR/gsb_darwin_$ARCH.tmp" "$GSBBIN"
  xattr -d com.apple.quarantine "$GSBBIN" >/dev/null 2>&1 || true
  chmod +x "$GSBBIN"
  ok "gsb $GSBVER downloaded (SHA256 verified)"
fi
GCONF="$GSBDIR/config.env"
if [ ! -f "$GCONF" ]; then
  key="$("$VPY" -c 'import secrets;print(secrets.token_hex(24))')"
  printf 'BRIDGE_HOST=127.0.0.1\nBRIDGE_PORT=20133\nBRIDGE_API_KEY=%s\nBRIDGE_WEB_UI=true\n' "$key" > "$GCONF.tmp" && mv "$GCONF.tmp" "$GCONF"
  chmod 600 "$GCONF"
  ok "config.env created (random pool key)"
else
  ok "config.env kept"
fi
confkey="$(grep -E '^BRIDGE_API_KEY=' "$GCONF" | head -1 | cut -d= -f2-)"
grep -v '^GSB_API_KEY=' "$ENVF" > "$ENVF.tmp" 2>/dev/null || true
printf 'GSB_API_KEY=%s\n' "$confkey" >> "$ENVF.tmp"
mv -f "$ENVF.tmp" "$ENVF"
chmod 600 "$ENVF"
GSB_PLIST="$PLIST_D/frs.gsb.plist"
cat > "$GSB_PLIST.tmp" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>frs.gsb</string>
  <key>ProgramArguments</key>
  <array>
    <string>$GSBBIN</string>
    <string>--web</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$ROOT/logs/gsb.log</string>
  <key>StandardErrorPath</key><string>$ROOT/logs/gsb.err.log</string>
</dict>
</plist>
PLIST
mv -f "$GSB_PLIST.tmp" "$GSB_PLIST"
plutil -lint "$GSB_PLIST" >/dev/null || die "gsb plist invalid (plutil lint)"
launchctl bootout "gui/$UID_N/frs.gsb" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$UID_N" "$GSB_PLIST" || die "launchctl bootstrap failed (frs.gsb)"
gk=0
for i in $(seq 1 15); do
  sleep 2
  if curl -s --max-time 3 http://127.0.0.1:20133/health 2>/dev/null | grep -q '"ok"'; then gk=1; break; fi
done
if [ "$gk" = "1" ]; then
  ok "gsb healthy"
else
  warn "gsb /health not ok yet - run: $GSBBIN --login (interactive, one time)"
fi

# ---- 10. updateability notifier (launchd timer, every 6h)
step "10. updateability notifier"
NOTIFY_PLIST="$PLIST_D/frs.version-check.plist"
cat > "$NOTIFY_PLIST.tmp" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>frs.version-check</string>
  <key>ProgramArguments</key>
  <array>
    <string>$VPY</string>
    <string>$ROOT/frsman.py</string>
    <string>check-notify</string>
  </array>
  <key>StartInterval</key><integer>21600</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$ROOT/logs/notify.log</string>
  <key>StandardErrorPath</key><string>$ROOT/logs/notify.err.log</string>
</dict>
</plist>
PLIST
mv -f "$NOTIFY_PLIST.tmp" "$NOTIFY_PLIST"
plutil -lint "$NOTIFY_PLIST" >/dev/null || die "notifier plist invalid (plutil lint)"
launchctl bootout "gui/$UID_N/frs.version-check" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$UID_N" "$NOTIFY_PLIST" || die "launchctl bootstrap failed (frs.version-check)"
ok "updateability notifier scheduled (frs.version-check, every 6h)"

# ---- 11. opencode-free-bridge (native on darwin; the TLS gate decides)
step "11. opencode-free-bridge (:20129)"
if [ "${SKIP_OPENCODE:-0}" = "1" ]; then
  warn "SKIP_OPENCODE=1 - the opencode bridge skipped"
elif ! command -v git >/dev/null 2>&1; then
  warn "git missing (xcode-select --install provides it) - the opencode bridge skipped"
else
  BRIDGE_DIR="$HOME/.opencode-free-bridge"
  export PATH="$HOME/.bun/bin:$PATH"
  if ! command -v bun >/dev/null 2>&1; then
    curl -fsSL https://bun.sh/install | bash >/dev/null 2>&1 \
      && ok "bun installed" || warn "bun install failed - install Bun >= 1.4 manually and re-run"
  fi
  if command -v bun >/dev/null 2>&1; then
    ok "bun: $(bun --version 2>/dev/null)"
    if [ ! -d "$BRIDGE_DIR/.git" ]; then
      git clone --depth 50 https://github.com/azrinaldi/opencode-free-bridge.git "$BRIDGE_DIR" 2>/dev/null \
        && ok "upstream cloned" || warn "clone failed - the opencode bridge skipped"
    else
      ok "bridge dir exists"
    fi
    if [ -d "$BRIDGE_DIR/.git" ]; then
      BASE="$(grep -m1 -oE 'at .[0-9a-f]{40}' "$STAGE/stack/opencode-bridge-overlay/MANIFEST.md" | grep -oE '[0-9a-f]{40}')"
      if [ -n "$BASE" ] && git -C "$BRIDGE_DIR" fetch --depth 1 origin "$BASE" >/dev/null 2>&1 \
         && git -C "$BRIDGE_DIR" checkout -q "$BASE" 2>/dev/null; then
        ok "pinned to verified base ${BASE:0:8}"
      else
        warn "could not pin the verified base - proceeding on HEAD; gates decide"
      fi
      cp "$STAGE/stack/opencode-bridge-overlay/server.js" "$BRIDGE_DIR/server.js" \
        && cp "$STAGE/stack/opencode-bridge-overlay/identity.js" "$BRIDGE_DIR/identity.js" \
        && cp "$STAGE/stack/opencode-bridge-overlay/test/models-context.test.js" "$BRIDGE_DIR/test/" 2>/dev/null
      for f in egress-proxy.js gate-drill.js panel.js proxy.js transport-fingerprint.js tunnel-doctor.sh; do
        cp "$STAGE/stack/opencode-bridge-overlay/$f" "$BRIDGE_DIR/$f"
      done
      ok "overlay applied (gate fixes + declared-ctx exposure)"
      gates_ok=1
      if ( cd "$BRIDGE_DIR" && timeout 300 bun test test/*.test.js >/dev/null 2>&1 ); then
        ok "bun test passed"
      else
        warn "bun test failed - the overlay must not ship"
        gates_ok=0
      fi
      fp_ok=0
      if ( cd "$BRIDGE_DIR" && timeout 60 bun transport-fingerprint.js --check >/dev/null 2>&1 ); then
        fp_ok=1
        ok "TLS fingerprint matches the OpenCode CLI baseline"
      else
        warn "TLS FINGERPRINT GATE FAILED on darwin - the opencode bridge is REFUSED (the lane stays absent); record the measurement in deploy/PLATFORMS.md"
        gates_ok=0
      fi
      if ( cd "$BRIDGE_DIR" && timeout 300 bun gate-drill.js >/dev/null 2>&1 ); then
        ok "gate-drill passed"
      else
        warn "gate-drill failed or skipped (needs live network)"
      fi
      if [ "$gates_ok" = "1" ]; then
        BUNBIN="$(command -v bun)"
        OC_PLIST="$ROOT/frs.opencode.plist"
        cat > "$OC_PLIST.tmp" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>frs.opencode</string>
  <key>ProgramArguments</key>
  <array>
    <string>$BUNBIN</string>
    <string>$BRIDGE_DIR/server.js</string>
  </array>
  <key>WorkingDirectory</key><string>$BRIDGE_DIR</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>AUTO_UPDATE</key><string>0</string>
    <key>PATH</key><string>/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key>
  <dict>
    <key>SuccessfulExit</key><false/>
  </dict>
  <key>StandardOutPath</key><string>$ROOT/logs/opencode.log</string>
  <key>StandardErrorPath</key><string>$ROOT/logs/opencode.err.log</string>
</dict>
</plist>
PLIST
        mv -f "$OC_PLIST.tmp" "$OC_PLIST"
        plutil -lint "$OC_PLIST" >/dev/null || die "opencode plist invalid (plutil lint)"
        launchctl bootout "gui/$UID_N/frs.opencode" >/dev/null 2>&1 || true
        launchctl bootstrap "gui/$UID_N" "$OC_PLIST" || die "launchctl bootstrap failed (frs.opencode)"
        oc=0
        for i in $(seq 1 12); do
          sleep 5
          ocn="$(curl -s --max-time 5 http://127.0.0.1:20129/v1/models | "$VPY" -c 'import sys,json
try: print(len(json.load(sys.stdin).get("data",[])))
except Exception: print(0)' 2>/dev/null)" || ocn=0
          if [ "${ocn:-0}" -gt 0 ] 2>/dev/null; then oc=1; break; fi
        done
        if [ "$oc" = "1" ]; then
          ok "bridge serves $ocn free models on :20129"
        else
          warn "bridge /v1/models empty - see $ROOT/logs/opencode.err.log"
        fi
      else
        warn "the opencode bridge not wired (gates) - the carrier routes everything else"
      fi
    fi
  else
    warn "bun unavailable - the opencode bridge skipped (install Bun >= 1.4 and re-run)"
  fi
fi

# ---- 12. smoke
step "12. smoke"
( cd "$ROOT" && REDACT_DOTENV="$ENVF" SSL_CERT_FILE="$CERT" "$VPY" scripts/smoke.py 2>&1 | tail -6 )

echo ""
echo "== done. Point any OpenAI client at http://127.0.0.1:8130/v1"
echo "   gemini-web cookies: $GSBBIN --login (interactive, one time)"
echo "   services run at login; to restart: launchctl kickstart -k gui/$UID_N/frs.carrier
   the opencode bridge (if wired): launchctl kickstart -k gui/$UID_N/frs.opencode"
