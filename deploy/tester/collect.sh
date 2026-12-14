#!/bin/bash
# frs macOS test collector - READ-ONLY: gathers facts into one report.
# Usage: bash collect.sh [pre|post|after-uninstall]
# Never prints or collects key values; the .env file is never read.
set -u
PHASE="${1:-pre}"
OUT="frs-test-report-$PHASE.md"
ROOT="$HOME/.redact-proxy"
CONF="$HOME/.config/frs"
GSB="$HOME/.gemini-stealth-bridge"
PY=""
[ -x "$ROOT/venv/bin/python" ] && PY="$ROOT/venv/bin/python"
[ -z "$PY" ] && PY="$(command -v python3 2>/dev/null || echo python3)"

r() { echo "$1"; }  # placeholder to keep the structure flat

{
  echo "# frs macOS test report — phase: $PHASE"
  echo
  echo "Collected: $(date)"
  echo
  echo "## Machine"
  echo
  echo "- macOS: $(sw_vers -productVersion 2>/dev/null || echo '?') build $(sw_vers -buildVersion 2>/dev/null || echo '?')"
  echo "- arch: $(uname -m)"
  echo "- model: $(sysctl -n machdep.cpu.brand_string 2>/dev/null || echo '?')"
  echo
  echo "## Disk footprint"
  echo
  for d in "$ROOT" "$CONF" "$GSB"; do
    if [ -d "$d" ]; then
      echo "- \`$d\`: $(du -sh "$d" 2>/dev/null | awk '{print $1}')"
    else
      echo "- \`$d\`: absent"
    fi
  done
  echo
  echo "## LaunchAgents"
  echo
  for pl in "$HOME/Library/LaunchAgents/"frs.*.plist; do
    [ -f "$pl" ] && echo "- $(basename "$pl")"
  done 2>/dev/null
  [ -f "$HOME/Library/LaunchAgents/frs.carrier.plist" ] || echo "- frs.carrier.plist: absent"
  echo
  echo "## frsman status"
  echo
  if [ -f "$ROOT/frsman.py" ]; then
    "$PY" "$ROOT/frsman.py" status 2>&1 || echo "(status failed)"
  else
    echo "frsman.py absent"
  fi
  echo
  echo "## frsman check"
  echo
  if [ -f "$ROOT/frsman.py" ]; then
    "$PY" "$ROOT/frsman.py" check --json 2>&1 || echo "(check failed)"
  fi
  echo
  echo "## Carrier endpoint"
  echo
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 http://127.0.0.1:8130/v1/models 2>/dev/null || echo 000)"
  n="$(curl -s --max-time 10 http://127.0.0.1:8130/v1/models 2>/dev/null | "$PY" -c 'import sys,json
try: print(len(json.load(sys.stdin).get("data",[])))
except Exception: print(0)' 2>/dev/null || echo 0)"
  echo "- GET /v1/models: HTTP $code, models: $n"
  gcode="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 http://127.0.0.1:20133/health 2>/dev/null || echo 000)"
  echo "- GET gsb /health: HTTP $gcode"
  echo
  echo "## Lane health (smoke)"
  echo
    CERT="$( "$PY" -c 'import certifi,os;print(os.path.join(os.path.dirname(certifi.__file__), "cacert.pem"))' 2>/dev/null || echo "")"
  if [ -f "$ROOT/scripts/smoke.py" ] && [ -n "$PY" ]; then
    (cd "$ROOT" && REDACT_DOTENV="$CONF/.env" SSL_CERT_FILE="$CERT" "$PY" scripts/smoke.py 2>&1 | tail -20) || echo "(smoke failed)"
  else
    echo "smoke.py not staged"
  fi
  echo
  echo "## Launch services"
  echo
  UID_N="$(id -u)"
  for lbl in frs.carrier frs.gsb frs.version-check frs.opencode; do
    if launchctl print "gui/$UID_N/$lbl" >/dev/null 2>&1; then
      st="$(launchctl print "gui/$UID_N/$lbl" 2>/dev/null | grep -m1 'state =' | awk '{print $3}')"
      echo "- $lbl: loaded, state $st"
    else
      echo "- $lbl: not loaded"
    fi
  done
  echo
  echo "## Update marker (if present)"
  echo
  if [ -f "$CONF/update-available.json" ]; then
    echo '```'; cat "$CONF/update-available.json"; echo '```'
  else
    echo "none"
  fi
  echo
  echo "## Installed files (names only, no contents)"
  echo
  echo '```'
  find "$ROOT" -type f -not -path '*/venv/*' 2>/dev/null | sed "s|$HOME|~|"
  echo '```'
} > "$OUT" 2>&1

echo "report written: $OUT"
