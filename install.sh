#!/bin/sh
# install.sh — bootstrap for the Free-Redacted Stack.
#   curl -fsSL https://raw.githubusercontent.com/kirijin/frs/main/install.sh | bash -s -- install
# Fetches frs.sh and executes it. FRS_BASE overrides the source URL
# (default: raw.githubusercontent.com/<repo>/<ref>).
set -eu
REPO="${FRS_REPO:-kirijin/frs}"
REF="${FRS_REF:-main}"
BASE="${FRS_BASE:-https://raw.githubusercontent.com/${REPO}/${REF}}"
tmp="$(mktemp)"
curl -fsSL --retry 3 "${BASE}/frs.sh" -o "$tmp"
[ -s "$tmp" ] || { echo "frs.sh fetch failed" >&2; rm -f "$tmp"; exit 1; }
exec bash "$tmp" "$@"
