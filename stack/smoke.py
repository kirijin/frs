#!/usr/bin/env python3
"""smoke.py — one real chat per keyed lane through the redact-proxy carrier.

The lane-evaluation rule: a 200 on /v1/models proves reachability, never
usability. This suite sends one pinned model per route with a trivial
prompt and reports finish reason + content presence. Lanes whose key is
absent from the environment/dotenv are SKIPped (missing keys are a
provisioning matter, not a deploy failure).

Exit 0 = every attempted lane passed. Exit 1 = at least one failure.
"""
import argparse
import fnmatch
import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
_cands = [HERE / "catalog.json",          # carrier root (staged)
           HERE / ".." / "catalog.json",    # carrier scripts/ subdir
           HERE / ".." / "templates" / "catalog.json",   # pool-era layout
           HERE / ".." / "stack" / "templates" / "catalog.json"]  # frs repo
CATALOG = next((c.resolve() for c in _cands if c.exists()), _cands[0].resolve())
ENV_PATHS = [pathlib.Path(p) for p in (
    [os.environ["REDACT_DOTENV"]] if os.environ.get("REDACT_DOTENV") else
    [pathlib.Path.home() / ".config/frs/.env",   # frs canonical (default)
     pathlib.Path.home() / ".hermes/.env"]       # pre-frs fallback
)]
SMOKE_PROMPT = "Reply with exactly: OK"
BODY = {"messages": [{"role": "user", "content": SMOKE_PROMPT}],
        "max_tokens": 400}

DISPLAY_TAG = re.compile(r"\s\[.*$")

CANARIES_PATH = pathlib.Path(
    os.environ.get("REDACT_CANARIES",
                   pathlib.Path(__file__).resolve().parent / "canaries.json"))


def load_canary():
    """The current boot's canary from the carrier's registry (best-effort;
    no file -> no marker, the probe stays a plain round-trip)."""
    try:
        return json.loads(CANARIES_PATH.read_text(encoding="utf-8")) \
            ["history"][0]["canary"]
    except (OSError, ValueError, KeyError, IndexError):
        return None


def load_env():
    env = {}
    for path in ENV_PATHS:
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, _, v = line.partition("=")
                    # RT25: the shared dotenv dialect (see redactproxy)
                    v = v.strip()
                    if len(v) >= 2 and v[:1] in ('"', "'") and v[-1:] == v[:1]:
                        v = v[1:-1]
                    else:
                        v = v.split(" #", 1)[0].strip()
                    env.setdefault(k.strip(), v)   # first source wins
        except OSError:
            pass
    return env


def key_present(pattern, env):
    if not pattern:
        return True
    if pattern in env or pattern in os.environ:
        return True
    return any(fnmatch.fnmatch(k, pattern) for k in env)


def probe(url, model, timeout):
    canary = load_canary()
    content = SMOKE_PROMPT
    if canary:
        # the marker rides the probe prompt; the carrier tags this request
        # with X-FRS-Canary and exempts its response from leak scanning
        content = content + "\n[frs smoke marker: %s]" % canary
    body = {"model": model, "max_tokens": 400,
            "messages": [{"role": "user", "content": content}]}
    req = urllib.request.Request(
        url.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer smoke",  # proxy swaps in the lane key
                 "User-Agent": "redactproxy-smoke/1.0",
                 **({"X-FRS-Canary": "1"} if canary else {})},
        method="POST")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = json.loads(e.read()).get("error", {}).get("message", "")[:80]
        except Exception:
            pass
        return {"ok": False, "ms": int((time.time() - t0) * 1000),
                "note": f"HTTP {e.code} {detail}".strip()}
    except Exception as e:
        return {"ok": False, "ms": int((time.time() - t0) * 1000), "note": str(e)[:80]}
    ms = int((time.time() - t0) * 1000)
    if "choices" not in payload:
        return {"ok": False, "ms": ms, "note": "no choices in response"}
    choice = payload["choices"][0]
    content = (choice.get("message") or {}).get("content") or ""
    finish = choice.get("finish_reason")
    if finish == "stop" and content.strip():
        return {"ok": True, "ms": ms, "note": f"finish=stop content={content.strip()[:20]!r}"}
    if finish == "stop":
        return {"ok": False, "ms": ms,
                "note": "empty content — often a thinking budget: raise max_tokens"}
    return {"ok": False, "ms": ms, "note": f"finish={finish}"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--proxy", default="http://127.0.0.1:8130")
    ap.add_argument("--timeout", type=int, default=75)
    args = ap.parse_args()

    cat = json.loads(CATALOG.read_text(encoding="utf-8"))
    env = load_env()
    key_env = cat.get("key_env", {})
    pins = {}
    for m in cat.get("models", []):          # pins win; catalog order picks first
        route = m.get("route")
        if route and route not in pins:
            pins[route] = f'{m["id"]} [{route}]'
    # discovery-only lanes have no pins — take the alphabetically-first
    # roster entry per route so every lane is covered, not just curated ones
    try:
        with urllib.request.urlopen(args.proxy.rstrip("/") + "/v1/models", timeout=15) as r:
            for row in json.loads(r.read()).get("data", []):
                rid = row.get("id", "")
                if " [" not in rid:
                    continue
                # RT24: the route tag is the LAST " [" group (RT22 contract)
                label, rest = rid.rsplit(" [", 1)
                route = rest.split("]", 1)[0]
                if route not in pins and label:
                    pins[route] = rid
    except Exception as e:
        print(f"note: roster fetch failed ({e}); probing pins only")

    failed = skipped = passed = 0
    print(f"smoke against {args.proxy} — one model per keyed lane\n")
    for route in sorted(pins):
        label = pins[route]
        # RT24: rsplit - ids may contain " ["
        mid = label.rsplit(" [", 1)[0]
        pat = key_env.get(route, "")
        if not key_present(pat, env):
            skipped += 1
            print(f"  SKIP {route:<12} key {pat or '(none)'} not in env/dotenv")
            continue
        r = probe(args.proxy, label, args.timeout)
        mark = "PASS" if r["ok"] else "FAIL"
        if r["ok"]:
            passed += 1
        else:
            failed += 1
        print(f"  {mark} {route:<12} {mid[:38]:<38} {r['ms']:>6}ms  {r['note']}")

    print(f"\n{passed} passed, {failed} failed, {skipped} skipped (missing keys)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
