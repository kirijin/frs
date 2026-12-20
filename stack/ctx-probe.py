#!/usr/bin/env python3
"""ctx-probe.py — measure the ENFORCED context window of fleet models.

Why: /v1/models ctx values are claims. Claims come from three sources
(catalog pin > discovery capture > DEFAULT floor) and none of them proves
what the upstream actually enforces — the 2026-12-13 incident served
alibaba/qwen-3-30b at the 262144 floor while its real window was 40960
(vercel's own listing), 6.4x overstated, on the fleet's most-hopped model.

Method (marker-recall boundary probe):
  For a candidate size S (tokens, ~4 chars/token) build a filler prompt of
  ~S tokens ending with a unique runtime-generated marker and the one-line
  instruction to reply with that marker.
    200 + marker in reply   -> the model SAW the end: window >= S  (accept)
    200 w/o marker          -> silently truncated:      window < S  (reject)
    4xx / 413               -> over-limit rejection:    window < S  (reject)
    429 / network           -> NO EVIDENCE about the window (inconclusive:
                               never counted as a reject — a rate limit says
                               nothing about geometry)
  Search: double from --min to first reject, then bisect twice between the
  last accept and the first reject. The reported value is the largest
  ACCEPTED size — a measured LOWER BOUND on the enforced window, rounded
  down to 1K. It can understate by at most the final bisection step; it
  can never overstate what the upstream demonstrated. Serving a measured
  lower bound is fail-safe: sessions built on it always fit.

Apply (--apply):
  catalog pin mids  -> context_length written into catalog.json (restart to
                       serve)
  discovery mids    -> ctx written into discovered.json (field-level merge
                       keeps it alive; a later real capture overrides it)

Usage:
  python3 ctx-probe.py                          # probe every ctx_source=default model
  python3 ctx-probe.py --model 'alibaba/qwen-3-30b [vercel]'
  python3 ctx-probe.py --all-unknown --apply
Env: REDACT_CATALOG/REDACT_ROUTES/REDACT_DOTENV/REDACT_DISCOVERED (defaults =
the installed carrier dir). Direct-to-lane requests (bypasses the proxy so
scrub rules never touch the filler); custom UA required by freeinf-class WAFs.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CATALOG = Path(os.environ.get("REDACT_CATALOG", HERE / "catalog.json"))
ROUTESF = Path(os.environ.get("REDACT_ROUTES", HERE / "routes.json"))
DOTENV = Path(os.environ.get("REDACT_DOTENV", Path.home() / ".config/frs/.env"))
DISCOVERED = Path(os.environ.get("REDACT_DISCOVERED", HERE / "discovered.json"))
UA = "redactproxy/1.0"

WORDS = ("frame light water forest clock stone river cloud bridge paper signal "
         "window garden silver engine branch pocket hammer circle meadow anchor "
         "letter buffer canvas lantern margin peak ridge socket thread valley "
         "copper ember fabric glacier harbor island kernel ladder mirror noodle "
         "orchard pencil quarry ribbon shadow tunnel violet whistle yellow zephyr").split()

DOTENV_MAP = {}
if DOTENV.exists():
    for line in DOTENV.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            # RT25: the shared dotenv dialect (quoted body verbatim,
            # unquoted drops the ' # comment' tail and quotes)
            v = v.strip()
            if len(v) >= 2 and v[:1] in ('"', "'") and v[-1:] == v[:1]:
                v = v[1:-1]
            else:
                v = v.split(" #", 1)[0].strip()
            DOTENV_MAP.setdefault(k.strip(), v)


def resolve_key(env_name):
    """Exact env name wins, else fnmatch glob — same contract as the proxy."""
    import fnmatch
    if env_name in DOTENV_MAP:
        return env_name
    if any(c in env_name for c in "*?["):
        for k in sorted(DOTENV_MAP):
            if fnmatch.fnmatch(k, env_name):
                return k
    return env_name


def load_json(p, default):
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return default


class _LaneOriginRedirect(urllib.request.HTTPRedirectHandler):
    """RT27 (R8): the probe sends the REAL lane key direct-to-lane, and
    bare urlopen re-sends Authorization to ANY redirect target (the R5
    carrier fix, _LaneOriginRedirect). Same policy here: follow only
    within the lane's own origin; a cross-origin 3xx surfaces as the
    terminal error instead of leaking the credential."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            old, new = (urllib.request.urlsplit(req.full_url),
                        urllib.request.urlsplit(newurl))
        except ValueError:
            raise urllib.error.HTTPError(newurl, code, msg, headers, fp)
        oport = old.port or (443 if old.scheme == "https" else 80)
        nport = new.port or (443 if new.scheme == "https" else 80)
        upgrade = (old.scheme, new.scheme) == ("http", "https")
        if not ((old.hostname or "") == (new.hostname or "")
                and oport == nport and (old.scheme == new.scheme or upgrade)):
            raise urllib.error.HTTPError(newurl, code, msg, headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_LaneOriginRedirect())


def chat(url, key, model, text, max_tokens=512, timeout=180):
    body = json.dumps({"model": model,
                       "messages": [{"role": "user", "content": text}],
                       "max_tokens": max_tokens, "temperature": 0,
                       "stream": False}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "User-Agent": UA, "Content-Type": "application/json",
        **({"Authorization": "Bearer " + key} if key else {})})
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:300]
    except Exception as e:
        return None, str(e)[:150].encode()


def build_prompt(target_tokens):
    """~4 chars/token quasi-unique filler + end-of-prompt marker recall test.
    Suffix-injected words keep the text token-hostile (no repetition
    compression) so the char->token estimate stays near 4:1."""
    marker = "mkr" + os.urandom(4).hex()
    filler_chars = max(0, target_tokens * 4 - 200)
    words = []
    i = 0
    while sum(len(w) + 1 for w in words) < filler_chars:
        w = WORDS[i % len(WORDS)]
        if i % 3 == 0:
            w += str((i * 37) % 90 + 10)   # breaks tokenizer compression
        words.append(w)
        i += 1
    filler = " ".join(words)
    return (filler + "\n\nAbove is filler. Reply with exactly one word, "
            "nothing else: " + marker), marker


def probe_size(url, key, model, text_marker=None):
    if text_marker is None:
        text, marker = build_prompt(256)
    else:
        text, marker = text_marker
    st, body = chat(url, key, model, text)
    if st == 200:
        try:
            j = json.loads(body)
            choice = j.get("choices", [{}])[0]
            content = choice.get("message", {}).get("content") or ""
            finish = choice.get("finish_reason")
        except Exception:
            return "inconclusive", f"unparseable 200: {body[:80]!r}"
        if marker in content:
            return "accept", "marker recalled"
        if not content and finish == "length":
            # thinking budget burned the completion before the marker —
            # a budget artifact, NOT window evidence (skill rule)
            return "inconclusive", "empty + finish=length (thinking budget)"
        return "reject", "200 without marker (truncated or non-compliant)"
    if st == 429:
        time.sleep(30)
        st, body = chat(url, key, model, text)   # one retry — a rate limit is
        if st == 200:                            # not window evidence
            try:
                content = (json.loads(body).get("choices", [{}])[0]
                           .get("message", {}).get("content") or "")
            except Exception:
                return "inconclusive", "unparseable 200 after retry"
            return ("accept", "marker recalled") if marker in content \
                else ("reject", "200 without marker after retry")
        if st == 429 or st is None:
            return "inconclusive", "429 twice (no evidence)"
        return "reject", f"http {st} after retry"
    if st is None:
        return "inconclusive", f"network: {body[:80]!r}"
    return "reject", f"http {st}"


def measure(url, key, model, lo, hi, verbose=True):
    """CONTROL first (compliance check at 256 tokens), then geometric ascent
    + 2 bisections. Two modes:
      marker  (control passed) — accept = marker recalled; a 200 without the
               marker is treated as truncation -> reject
      error   (control failed — model cannot echo markers reliably) — accept =
               any 200, reject = 4xx; silent truncation is UNDETECTABLE in
               this mode and is reported as a lower bound only
    Returns (floor_tokens|None, steps, mode)."""
    verdict, why = probe_size(url, key, model)
    if verbose:
        print(f"    control(256)   -> {verdict:12s} {why[:60]}")
    steps = 1
    if verdict != "accept":
        mode = "error"
        if verbose:
            print("    mode=error: marker compliance failed — 200=accept, "
                  "4xx=reject; silent truncation undetectable (floor only)")
    else:
        mode = "marker"

    def sized_probe(size):
        text, marker = build_prompt(size)
        if mode == "error":
            st, body = chat(url, key, model, text)
            if st == 200:
                return "accept", "200 (error-mode)"
            if st == 429:
                time.sleep(3)
                st, body = chat(url, key, model, text)
                if st == 200:
                    return "accept", "200 (error-mode, after retry)"
                if st == 429 or st is None:
                    return "inconclusive", "429 twice (no evidence)"
            if st is None:
                return "inconclusive", f"network: {body[:80]!r}"
            return "reject", f"http {st}"
        return probe_size(url, key, model, (text, marker))

    size = lo
    last_accept = None
    first_reject = None
    while size <= hi:
        verdict, why = sized_probe(size)
        steps += 1
        if verbose:
            print(f"    S={size:>8} -> {verdict:12s} {why[:60]}")
        if verdict == "accept":
            last_accept = size
            size *= 2
        elif verdict == "reject":
            first_reject = size
            break
        else:
            print("    inconclusive — stopping (no window evidence)")
            return last_accept, steps, mode
        # token-bucket providers (cerebras-class) throttle by tokens/min:
        # pause in proportion to the payload just burned, or every ascent
        # step 429s into an inconclusive stop
        time.sleep(1.0 + size / 8192 * 8.0)
    for _ in range(2):
        if last_accept is None or first_reject is None:
            break
        mid = (last_accept + first_reject) // 2 // 1024 * 1024
        if mid <= last_accept or mid >= first_reject:
            break
        verdict, why = sized_probe(mid)
        steps += 1
        if verbose:
            print(f"    S={mid:>8} -> {verdict:12s} {why[:60]}")
        if verdict == "accept":
            last_accept = mid
        else:
            first_reject = mid
        time.sleep(1.0)
    return last_accept, steps, mode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", help="display id, e.g. 'alibaba/qwen-3-30b [vercel]'")
    ap.add_argument("--all-unknown", action="store_true",
                    help="probe every ctx_source=default model on the carrier")
    ap.add_argument("--min", type=int, default=8192)
    ap.add_argument("--max", type=int, default=262144)
    ap.add_argument("--apply", action="store_true",
                    help="write measured floors: catalog pin mids -> catalog.json, "
                         "discovery mids -> discovered.json")
    ap.add_argument("--carrier", default="http://127.0.0.1:8130")
    args = ap.parse_args()

    cat = load_json(CATALOG, {})
    routes = load_json(ROUTESF, {})
    # resolve ${VAR} in route targets exactly like the proxy does
    import re
    env_all = dict(os.environ)
    env_all.update(DOTENV_MAP)
    ROUTES = {}
    for k, v in routes.items():
        if k.startswith("_"):
            continue
        ROUTES[k.lstrip("/")] = re.sub(
            r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)",
            lambda m: env_all.get(m.group(1) or m.group(2), m.group(0)), v).rstrip("/")
    key_env = cat.get("key_env", {})

    # roster from the carrier (authoritative served state incl. ctx_source)
    req = urllib.request.Request(args.carrier + "/v1/models",
                                 headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        rows = json.loads(r.read())["data"]

    if args.model:
        targets = [row for row in rows if row["id"] == args.model
                   or row["id"].startswith(args.model + " ")]
        if not targets:
            sys.exit(f"model not on carrier roster: {args.model}")
    elif args.all_unknown:
        targets = [row for row in rows if row.get("ctx_source") == "default"]
    else:
        sys.exit("choose --model <display id> or --all-unknown")

    catalog_models = {m["id"]: m for m in cat.get("models", [])}
    results = []
    for row in targets:
        label = row["id"]
        # RT24: rsplit - the route tag is the LAST " [" group
        mid = label.rsplit(" [", 1)[0]
        route = label.rsplit(" [", 1)[1].split("]", 1)[0].strip()
        entry = catalog_models.get(mid, {})
        um = entry.get("upstream_model") or mid
        base = ROUTES.get(route)
        if not base:
            print(f"  {label}: no route target — skipped")
            continue
        env_name = resolve_key(key_env.get(route, ""))
        key = DOTENV_MAP.get(env_name, "")
        # keyless lanes keep the client's auth; probe without a header then
        url = base + "/v1/chat/completions"
        print(f"  {label}  (served {row.get('context_length')}, "
              f"source {row.get('ctx_source')})")
        floor, steps, mode = measure(url, key, um, args.min, args.max)
        results.append((label, mid, route, floor, steps, mode))
        if floor:
            print(f"    MEASURED FLOOR: {floor} tokens (~{_fmt(floor)}, "
                  f"mode={mode}) in {steps} probes")
        else:
            print(f"    NO ACCEPT even at --min={args.min} — window below floor "
                  "or lane dead; treat as unprobed")
        time.sleep(1.0)

    if args.apply:
        cat_changed = False
        disc = load_json(DISCOVERED, {})
        disc_changed = False
        now = time.time()
        for label, mid, route, floor, _steps, _mode in results:
            if not floor:
                continue
            if mid in catalog_models:
                catalog_models[mid].setdefault("context_length", floor)
                if catalog_models[mid].get("context_length") == floor:
                    cat_changed = True
                    print(f"  pin  {mid}: context_length={floor}")
                else:
                    print(f"  skip {mid}: pin already "
                          f"{catalog_models[mid].get('context_length')} >= measured")
            else:
                ent = disc.get(mid)
                if not isinstance(ent, dict) or ent.get("ctx") != floor:
                    # RT26: field-level update - a wholesale replace dropped
                    # enrichment fields (agentic, norm captures) that the
                    # carrier's merge would only restore on the next sighting
                    if not isinstance(ent, dict):
                        ent = {"route": route}
                        disc[mid] = ent
                    ent.setdefault("route", route)
                    ent["ts"] = now
                    ent["ctx"] = floor
                    disc_changed = True
                    print(f"  ledger {mid}: ctx={floor}")
        if cat_changed:
            # atomic: a crash mid-write must never truncate the LIVE
            # catalog (an empty/truncated catalog = empty fleet at the
            # next carrier start; same tmp+replace discipline as the
            # discovered.json write below)
            cat_tmp = CATALOG.with_suffix(".json.tmp")
            with open(cat_tmp, "w", encoding="utf-8") as f:
                json.dump(cat, f, indent=2)
            os.replace(cat_tmp, CATALOG)
            print(f"  catalog.json updated (restart redact-proxy to serve)")
        if disc_changed:
            # atomic write, NO carrier lock: self-heals via the carrier's
            # disk-first save_discovered() merge
            tmp = DISCOVERED.with_suffix(".json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(disc, f, indent=1)
            os.replace(tmp, DISCOVERED)
            print(f"  discovered.json updated (next save or restart serves it)")
    print("\nsummary:")
    for label, _mid, _route, floor, steps, mode in results:
        print(f"  {label[:58]:60s} floor={'?none' if not floor else floor:>8} "
              f"({steps} probes, mode={mode})")


def _fmt(n):
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}".rstrip("0").rstrip(".") + "M"
    return f"{round(n / 1000)}K"


if __name__ == "__main__":
    main()
