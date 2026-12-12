#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-only
# install.sh — bootstrap for the Free-Redacted Stack.
#   curl -fsSL https://raw.githubusercontent.com/kirijin/frs/main/install.sh | bash -s -- install
# Fetches the repo tarball via codeload (LIVE — the raw.githubusercontent
# CDN can serve a stale frs.sh for minutes after a push) and executes
# frs.sh from it. FRS_REPO/FRS_REF override the source.
set -eu
REPO="${FRS_REPO:-kirijin/frs}"
REF="${FRS_REF:-main}"
tmpd="$(mktemp -d)"
curl -fsSL --retry 3 "https://codeload.github.com/${REPO}/tar.gz/refs/heads/${REF}" -o "$tmpd/src.tgz"
TGZ_SIZE="$(wc -c < "$tmpd/src.tgz" | tr -d ' ')"
[ "${TGZ_SIZE:-0}" -gt 10240 ] || { echo "fetched tarball too small (${TGZ_SIZE}B) — invalid download" >&2; rm -rf "$tmpd"; exit 1; }
tar -xzf "$tmpd/src.tgz" -C "$tmpd"
# bare `curl ... | sh` installs the full stack; args passthrough for
# any other command (status, info, install --clean, ...)
if [ $# -eq 0 ]; then
  set -- install --components carrier,opencode,gsb
fi
found=""
for f in "$tmpd"/*/frs.sh; do
  [ -s "$f" ] && { found="$f"; break; }
done
if [ -z "$found" ]; then
  echo "frs.sh not found in fetched tree (wrong ref?)" >&2
  rm -rf "$tmpd"; exit 1
fi
bash "$found" "$@"
rc=$?
rm -rf "$tmpd"
exit $rc
