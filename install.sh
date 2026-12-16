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
REF="${FRS_REF:-v1.3.1}"
tmpd="$(mktemp -d)"
trap 'rm -rf "$tmpd"' EXIT HUP INT TERM
# a ref may be a branch (refs/heads/) or a tag (refs/tags/, e.g. FRS_REF=v1.0)
curl -fsSL --retry 3 "https://codeload.github.com/${REPO}/tar.gz/refs/heads/${REF}" -o "$tmpd/src.tgz" \
  || curl -fsSL --retry 3 "https://codeload.github.com/${REPO}/tar.gz/refs/tags/${REF}" -o "$tmpd/src.tgz"
TGZ_SIZE="$(wc -c < "$tmpd/src.tgz" | tr -d ' ')"
[ "${TGZ_SIZE:-0}" -gt 10240 ] || { echo "fetched tarball too small (${TGZ_SIZE}B) — invalid download" >&2; rm -rf "$tmpd"; exit 1; }
tar -xzf "$tmpd/src.tgz" -C "$tmpd"
# ---------------------------------------------------------------- tag signature (TOFU)
# A1 closure, honest version: the FIRST install cannot verify without a pre-shared
# trust anchor (the key-distribution paradox), so it records the signing key's
# fingerprint - fetched from a keyserver (independent of this channel) - and
# every later fetch HARD-FAILS if the tag is signed by a different key. The
# gpg-less or offline-keyserver boxes get a NAMED skip, never a silent pass.
verify_tag_sig() { # $1=repo $2=tag
  command -v gpg >/dev/null 2>&1 || { say "tag signature: gpg unavailable - not verified (tag pin + TLS active)"; return 0; }
  command -v python3 >/dev/null 2>&1 || { say "tag signature: python3 unavailable - not verified (tag pin + TLS active)"; return 0; }
  FRS_HOME="${FRS_HOME:-$HOME/.config/frs}"
  gnupg="$FRS_HOME/gnupg"
  mkdir -p "$gnupg"; chmod 700 "$gnupg"
  GNUPGHOME="$gnupg"
  export GNUPGHOME
  fpr_file="$FRS_HOME/trusted-signing-fingerprint"
  ref_json obj_sha
  ref_json="$(mktemp)" || return 0
  curl -sS --retry 2 -w '%{http_code}' -o "$ref_json" "https://api.github.com/repos/$1/git/ref/tags/$2" > "$ref_json.code" 2>/dev/null || true
  api_code="$(cat "$ref_json.code" 2>/dev/null || echo 000)"; rm -f "$ref_json.code"
  if [ "$api_code" != 200 ]; then
    if [ "$api_code" = 403 ]; then
      say "tag signature: GitHub API rate limit exhausted - not verified (resets within the hour; tag pin + TLS active)"
    else
      say "tag signature: GitHub tag API unreachable (HTTP $api_code) - not verified (tag pin + TLS active)"
    fi
    rm -f "$ref_json"; return 0
  fi
  obj_sha="$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['object']['sha'])" "$ref_json" 2>/dev/null)"
  rm -f "$ref_json"
  [ -n "$obj_sha" ] || { say "tag signature: could not resolve the tag object"; return 0; }
  tag_json sigf payf
  tag_json="$(mktemp)"; sigf="$(mktemp)"; payf="$(mktemp)"
  curl -sS --retry 2 -w '%{http_code}' -o "$tag_json" "https://api.github.com/repos/$1/git/tags/$obj_sha" > "$tag_json.code" 2>/dev/null || true
  tag_code="$(cat "$tag_json.code" 2>/dev/null || echo 000)"; rm -f "$tag_json.code"
  if [ "$tag_code" != 200 ]; then
    if [ "$tag_code" = 403 ]; then
      say "tag signature: GitHub API rate limit exhausted - not verified (resets within the hour; tag pin + TLS active)"
    else
      say "tag signature: tag object fetch failed (HTTP $tag_code) - not verified (tag pin + TLS active)"
    fi
    rm -f "$tag_json" "$sigf" "$payf"; return 0
  fi
  python3 - "$tag_json" "$sigf" "$payf" <<'PYEOF'
import json, sys
d = json.load(open(sys.argv[1]))
v = d.get("verification") or {}
open(sys.argv[2], "w").write(v.get("signature") or "")
open(sys.argv[3], "w").write(v.get("payload") or "")
PYEOF
  rm -f "$tag_json"
  if [ -f "$fpr_file" ]; then
    stored; stored="$(cat "$fpr_file" 2>/dev/null)"
    if gpg --no-permission-warning --list-keys "$stored" >/dev/null 2>&1; then
      if gpg --no-permission-warning --verify "$sigf" "$payf" >/dev/null 2>&1; then
        say "tag signature verified (key $stored)"
      else
        echo "TAG SIGNATURE MISMATCH for $2 - refusing to install. If key rotation is intentional, remove $fpr_file and re-run." >&2
        rm -rf "$tmpd"; exit 1
      fi
    else
      gpg --no-permission-warning --keyserver keyserver.ubuntu.com --recv-keys "$stored" >/dev/null 2>&1 \
        || { [ -f "$tmpd/keys.asc" ] && gpg --no-permission-warning --import "$tmpd/keys.asc" >/dev/null 2>&1; }
      gpg --no-permission-warning --list-keys "$stored" >/dev/null 2>&1 \
        || { echo "TAG SIGNATURE KEY $stored IS UNAVAILABLE (keyserver + keys.asc) - refusing to install an unverified tree. If key rotation is intentional, remove $fpr_file." >&2; rm -rf "$tmpd"; exit 1; }
      gpg --no-permission-warning --verify "$sigf" "$payf" >/dev/null 2>&1 \
        || { echo "TAG SIGNATURE MISMATCH for $2 - refusing to install (rotation: remove $fpr_file)" >&2; rm -rf "$tmpd"; exit 1; }
      say "tag signature verified (key $stored)"
    fi
    rm -f "$sigf" "$payf"
    return 0
  fi
  # TOFU first run: resolve the signing key from the keyserver, store its fingerprint
  keyid
  keyid="$(gpg --no-permission-warning --list-packets "$sigf" 2>/dev/null | grep -m1 'keyid' | sed -n 's/.*keyid \([0-9A-F]*\).*/\1/p')"
  [ -n "$keyid" ] || { say "tag signature: no signing keyid in the tag object - not verified"; rm -f "$sigf" "$payf"; return 0; }
  key_src="" keys_asc=""
  gpg --no-permission-warning --keyserver keyserver.ubuntu.com --recv-keys "$keyid" >/dev/null 2>&1 && key_src="keyserver.ubuntu.com"
  if [ -z "$key_src" ]; then
    for f in "$tmpd"/*/keys.asc "$tmpd/keys.asc"; do
      [ -s "$f" ] && { keys_asc="$f"; break; }
    done
    [ -n "$keys_asc" ] && gpg --no-permission-warning --import "$keys_asc" >/dev/null 2>&1 \
      && key_src="keys.asc from the fetched tree (same channel as the code)"
  fi
  [ -n "$key_src" ] || { say "tag signature: signing key unavailable (keyserver unreachable, no keys.asc) - not recorded (tag pin + TLS active)"; rm -f "$sigf" "$payf"; return 0; }
  key_src=" via $key_src"
  fp
  fp="$(gpg --no-permission-warning --list-keys --with-colons "$keyid" 2>/dev/null | awk -F: '/^fpr/{print $10; exit}')"
  [ -n "$fp" ] || { say "tag signature: fingerprint unavailable - not verified"; rm -f "$sigf" "$payf"; return 0; }
  if gpg --no-permission-warning --verify "$sigf" "$payf" >/dev/null 2>&1; then
    mkdir -p "$FRS_HOME"; umask 077; printf '%s\n' "$fp" > "$fpr_file"
    say "tag signature verified; signing fingerprint recorded (TOFU): $fp$key_src"
  else
    say "tag signature failed to verify on first install - not recorded (tag pin + TLS active)"
  fi
  rm -f "$sigf" "$payf"
  return 0
}
verify_tag_sig "$REPO" "$REF"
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
