#!/usr/bin/env python3
"""aa-fetch.py — Artificial Analysis Intelligence Index fetcher (one request
covers the whole fleet; free tier 100 req/24h). Normalizes AA model ids to
local ids and writes aa_ii + aa_ver + aa_at into discovered.json.
Attribution required by AA's terms: https://artificialanalysis.ai/
"""
import json
import os
import pathlib
import re
import sys
import time
import urllib.request

CARRIER = os.environ.get("FRS_CARRIER", "http://127.0.0.1:8130")
DISCOVERED = pathlib.Path.home() / ".redact-proxy/discovered.json"
ENVF = pathlib.Path(os.environ.get("REDACT_DOTENV", pathlib.Path.home() / ".config/frs/.env"))
API = "https://artificialanalysis.ai/api/v2/language/models"


def aa_key():
    for line in ENVF.read_text(encoding="utf-8").splitlines() if ENVF.exists() else []:
        if line.startswith("AA_API_KEY="):
            return line.split("=", 1)[1].strip()
    if os.environ.get("AA_API_KEY"):
        return os.environ["AA_API_KEY"]
    sys.exit("AA_API_KEY not set — add it: frs.sh keys add AA_API_KEY=… (https://artificialanalysis.ai)")


def norm(s):
    """Normalize a model name for fuzzy matching: lowercase, strip vendor
    prefixes/suffixes, collapse separators."""
    s = s.lower()
    s = re.sub(r"^(?:meta-llama|openai|google|deepseek-ai|qwen|alibaba|mistralai|nvidia|z-ai|moonshotai)[-_/]", "", s)
    s = re.sub(r":free$|-free$", "", s)
    s = re.sub(r"[^a-z0-9.]", "", s)
    return s


def main():
    key = aa_key()
    req = urllib.request.Request(API, headers={"x-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            payload = json.loads(r.read())
    except urllib.error.HTTPError as e:
        sys.exit(f"AA API {e.code}: {e.read()[:120]!r} (tier/limit? see their docs)")
    data = payload.get("data", [])
    if not data:
        sys.exit("AA returned no models")

    aa_by_norm = {}
    for m in data:
        mid = m.get("model") or m.get("slug") or ""
        ii = m.get("artificial_analysis_intelligence_index")
        ver = m.get("intelligence_index_version", "")
        if mid and isinstance(ii, (int, float)):
            aa_by_norm[norm(mid)] = (ii, ver)

    ledger = json.loads(DISCOVERED.read_text()) if DISCOVERED.exists() else {}
    matched, unmatched = 0, []
    for mid, entry in ledger.items():
        n = norm(mid)
        if n in aa_by_norm:
            ii, ver = aa_by_norm[n]
            entry["aa_ii"] = round(float(ii))
            entry["aa_ver"] = ver
            entry["aa_at"] = time.time()
            matched += 1
        else:
            unmatched.append(mid)
            entry.pop("aa_ii", None)      # stale score out when AA drops/renames
            entry.pop("aa_ver", None)
    tmp = DISCOVERED.with_suffix(".json.tmp")   # Q1: atomic ledger write
    tmp.write_text(json.dumps(ledger, indent=1), encoding="utf-8")
    os.replace(tmp, DISCOVERED)
    print(f"AA models: {len(data)} | matched to fleet: {matched}/{len(ledger)}")
    print(f"unmatched (no II shown): {', '.join(sorted(unmatched)[:8])}{' …' if len(unmatched) > 8 else ''}")
    print("restart the carrier to re-render labels: systemctl --user restart redact-proxy")


if __name__ == "__main__":
    main()
