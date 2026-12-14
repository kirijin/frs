#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-only
# install.sh — bootstrap for the Free-Redacted Stack.
#   curl -fsSL https://raw.githubusercontent.com/kirijin/frs/main/install.sh | bash -s -- install
# Fetches the repo tarball via codeload (LIVE — the raw.githubusercontent
# CDN can serve a stale tree for minutes after a push) and executes
# the frs CLI from it. FRS_REPO/FRS_REF override the source.
set -eu
# named prereqs BEFORE any fetch: a curl-less or bash-less box should not
# pay for the download to learn the bad news
command -v curl >/dev/null 2>&1 || {
  echo "curl not found — install.sh fetches the stack with curl (install it with your package manager)" >&2
  exit 1
}
command -v bash >/dev/null 2>&1 || {
  echo "bash not found — the frs CLI needs bash (install it with your package manager)" >&2
  exit 1
}
REPO="${FRS_REPO:-kirijin/frs}"
REF="${FRS_REF:-v1.2.0}"
tmpd="$(mktemp -d)"
trap 'rm -rf "$tmpd"' EXIT HUP INT TERM
# a ref may be a branch (refs/heads/) or a tag (refs/tags/, e.g. FRS_REF=v1.0)
curl -fsSL --retry 3 "https://codeload.github.com/${REPO}/tar.gz/refs/heads/${REF}" -o "$tmpd/src.tgz" \
  || curl -fsSL --retry 3 "https://codeload.github.com/${REPO}/tar.gz/refs/tags/${REF}" -o "$tmpd/src.tgz"
TGZ_SIZE="$(wc -c < "$tmpd/src.tgz" | tr -d ' ')"
[ "${TGZ_SIZE:-0}" -gt 10240 ] || { echo "fetched tarball too small (${TGZ_SIZE}B) — invalid download" >&2; rm -rf "$tmpd"; exit 1; }
tar -xzf "$tmpd/src.tgz" -C "$tmpd"
# macOS: same link, different installer - frs-mac.sh (launchd, no systemd)
if [ "$(uname -s)" = "Darwin" ]; then
  mac=""
  for f in "$tmpd"/*/deploy/frs-mac.sh; do
    [ -s "$f" ] && { mac="$f"; break; }
  done
  [ -n "$mac" ] || { echo "frs-mac.sh not found in fetched tree (wrong ref?)" >&2; exit 1; }
  export FRS_TREE="$tmpd"
  exec bash "$mac"
fi
# no args -> frs opens the interactive MENU; any args passthrough
# (install --components ..., status, info, ...)
found=""
for f in "$tmpd"/*/frs; do
  [ -s "$f" ] && { found="$f"; break; }
done
if [ -z "$found" ]; then
  echo "frs not found in fetched tree (wrong ref?)" >&2
  exit 1
fi
# hand the fetched tree to the manager: one download per install, not two
FRS_TREE="$(dirname "$found")" bash "$found" "$@"
exit $?
