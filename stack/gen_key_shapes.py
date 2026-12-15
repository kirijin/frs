#!/usr/bin/env python3
"""Generate stack/templates/key_shapes.json from the secrets-patterns-db.

Source: https://github.com/mazen160/secrets-patterns-db (rules-stable.yml).
License: CC BY-SA 4.0; the Trufflehog-derived subset is AGPL — frs is
AGPL-3, compatible. Provenance is written into the generated file.

Curation (the filter IS the design decision — measured 2026-12-15: an
ungated 877-pattern alternation costs 381ms per 40KB tool output, so the
import is PREFIX-GATED):

  - confidence == high only (the DB's own tier)
  - compiles under Python re (mid-expression inline flags, atomic and
    possessive constructs are skipped — fail-closed curation)
  - <= 200 chars (compile/match cost)
  - MUST start with a distinctive LITERAL prefix of >= PREFIX_MIN characters: the
    carrier gates each pattern behind a str.find on that prefix, so the
    regex only runs when its literal lead-in is present in the string.
    Case-insensitive (?i)-prefixed patterns are dropped (the gate is
    case-sensitive by design).
  - no infrastructure-identifier shapes (hostnames, ARNs, endpoints) —
    not secrets, would over-redact
  - no keyword-prefixed assignment shapes (frs env_value + json_secret
    cover that context)
  - benign-corpus guard: a candidate matching a sha-1/sha-256, UUID,
    plain URL, IP, version, date, prose or PATH value is dropped — the
    D2 lesson (broad matchers destroy working ability)
  - deduped by regex text, sorted deterministically, capped at CAP

Runtime contract: the carrier holds [(prefix, compiled, name)] and runs
a pattern only after its literal prefix is found in the string.

Output: {"_doc": provenance, "key_shapes": [{"name", "re", "prefix"}]}.
Run: python3 gen_key_shapes.py [--source URL|path] [--out path].
"""
import argparse
import datetime
import hashlib
import json
import pathlib
import re
import sys
import urllib.request
import uuid as _uuid

DEFAULT_URL = ("https://raw.githubusercontent.com/mazen160/secrets-patterns-db/"
               "master/db/rules-stable.yml")
OUT_DEFAULT = pathlib.Path(__file__).resolve().parent / "templates" / "key_shapes.json"
PREFIX_MIN = 3
CAP = 200
META = set("[](){}|+*.?^$\\")

BENIGN = [
    "plain prose sentence with several ordinary words",
    hashlib.sha1(b"x").hexdigest(),
    hashlib.sha256(b"y").hexdigest(),
    str(_uuid.uuid4()),
    "https://example.com/some/path?query=1",
    "v1.2.3 build 2026.12.15",
    "2026-12-15",
    "/usr/local/bin:/usr/bin",
    "[IP-16]",
    "[REDACTED-CRED]",
    "[EMAIL-8]",
    "10.0.0.1",
]
HOSTISH = re.compile(r"amazonaws|execute-api|\.internal|arn:|\.compute|\.elb"
                     r"|\.amazonaws|herokuapp|\.servicebus|windows\.net"
                     r"|\.cloudfront|graph\.microsoft|\.salesforce|drift\.com")
KEYWORD_PREFIX = re.compile(
    r"^(?:\(\?i\))?(?:password|passwd|secret|token|api[_-]?key|"
    r"access[_-]?key|private[_-]?key|auth(?:orization)?|credential)\b",
    re.IGNORECASE)


def fetch(source):
    if source.startswith("http"):
        req = urllib.request.Request(source, headers={"User-Agent": "frs-gen"})
        return urllib.request.urlopen(req, timeout=60).read().decode("utf-8")
    return pathlib.Path(source).read_text()


def literal_prefix(regex):
    """The leading literal run of the pattern (after anchors/case flags),
    or ''. 'sk_live_[A-Za-z0-9]{24}' -> 'sk_live_'; 'AKIA[0-9A-Z]{16}' ->
    'AKIA'; '(?i)foo' and '[0-9]{20}' -> ''."""
    r = regex
    if r.startswith("(?i)"):
        return ""                       # case-insensitive: gate can't honor
    if r.startswith(("^", "\\b", "\\A")):
        r = re.sub(r"^(?:\^|\\b|\\A)+", "", r)
    out = []
    for ch in r:
        if ch in META:
            break
        out.append(ch)
    prefix = "".join(out)
    return prefix if len(prefix) >= PREFIX_MIN else ""


def curate(patterns):
    import yaml
    data = yaml.safe_load(patterns)
    kept, dropped = [], {"compile": 0, "hostish": 0, "keyword": 0,
                         "benign": 0, "long": 0, "low": 0, "dup": 0,
                         "noprefix": 0}
    seen = set()
    for entry in data.get("patterns", []):
        pat = entry.get("pattern", {})
        r, name, conf = pat.get("regex", ""), pat.get("name", ""), \
            pat.get("confidence", "")
        if conf != "high":
            dropped["low"] += 1
            continue
        if not r or len(r) > 200:
            dropped["long"] += 1
            continue
        if HOSTISH.search(r):
            dropped["hostish"] += 1
            continue
        if KEYWORD_PREFIX.match(r):
            dropped["keyword"] += 1
            continue
        if re.search(r"\(\s*=\s*\|", r):
            # '(=| =|:| :)' assignment-context tails: env_value's domain,
            # even when the DB marks them high
            dropped["assignctx"] = dropped.get("assignctx", 0) + 1
            continue
        if r in seen:
            dropped["dup"] += 1
            continue
        try:
            rx = re.compile(r)
        except re.error:
            dropped["compile"] += 1
            continue
        if any(rx.search(b) for b in BENIGN):
            dropped["benign"] += 1
            continue
        prefix = literal_prefix(r)
        if not prefix:
            dropped["noprefix"] += 1
            continue
        seen.add(r)
        kept.append((name, r, prefix))
    kept.sort(key=lambda k: (-len(k[2]), k[0]))
    return kept[:CAP], dropped


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default=DEFAULT_URL)
    ap.add_argument("--out", default=str(OUT_DEFAULT))
    args = ap.parse_args()
    kept, dropped = curate(fetch(args.source))
    out = {
        "_doc": "GENERATED by stack/gen_key_shapes.py - do not hand-edit; "
                "rerun the generator. Source: %s (%s). License: CC BY-SA 4.0; "
                "Trufflehog-derived subset AGPL (frs is AGPL-3). Filter: "
                "confidence=high, <=200 chars, literal prefix >= %d chars "
                "(the carrier gates each regex behind a find() on it), no "
                "host/ARN/endpoint shapes, no keyword-prefixed assignments, "
                "benign-corpus guard (hashes, UUIDs, URLs, IPs, versions, "
                "prose survive), deduped, capped at %d, sorted by prefix "
                "length. Replacement: [REDACTED-CRED]."
                % (args.source, datetime.date.today().isoformat(),
                   PREFIX_MIN, CAP),
        "key_shapes": [{"name": re.sub(r"[^A-Za-z0-9]", "_", name)[:48],
                        "re": r, "prefix": prefix}
                       for name, r, prefix in kept],
    }
    pathlib.Path(args.out).write_text(json.dumps(out, indent=1) + "\n")
    print("kept %d patterns (dropped: %s) -> %s"
          % (len(kept), dict(dropped), args.out))


if __name__ == "__main__":
    main()
