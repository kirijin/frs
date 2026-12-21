#!/usr/bin/env python3
"""Token-economy regression test for redactproxy (R18).

Contracts under test:
  E1  _usage_of: a JSON response's usage object -> int fields only
      (bools and nested detail dicts dropped); garbage/oversize -> None;
      never raises
  E2  _usage_from_line: the SSE variant - the usage chunk parses, [DONE]
      and non-usage chunks yield None, last one wins is the caller's job
  E3  gates: _dead_gate unchanged (S2 shape preserved); _unknown_gate
      escalates from the 30-min base and caps; _unprune_gate escalates
      and caps at 6h
  E4  _retry_after_s: int form parsed, capped at RETRY_AFTER_CAP;
      HTTP-date form parsed; absent/unsensible -> None
  E5  _probe_body: nonce uniqueness (S8), output budget = PROBE_MAX_TOKENS
      (R18: the 1-token false-400 fix), instruction-shaped content
  E6  _apply_reach_verdict: unk_streak accrues on unknowns and resets on
      ANY real verdict (200 AND 404/410); unprune_n survives unknowns,
      resets on 200; ra_until recorded only for non-200s
  E7  audit(): usage rides the audit line; the token ledger rolls up
      per lane per day; no usage -> no usage key, ledger untouched
  E8  token ledger: a stale day key resets the rollup (today-only view)

Runs the proxy module in subprocesses against a synthetic fixture catalog
(REDSRC override for CI, default = the installed carrier), like
test_compaction.py.
"""
import email.utils
import json
import os
import pathlib
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

RUNNER = r'''
import json, os, sys, time
import email.utils
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.environ["REDSRC"])
import redactproxy as rp

out = {}

# E1: the JSON usage extractor
good = json.dumps({"id": "x", "choices": [{"message": {"role": "assistant"}}],
                   "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                             "total_tokens": 15,
                             "completion_tokens_details": {"reasoning": 3},
                             "cached": False}}).encode()
out["e1_full"] = rp._usage_of(good)
out["e1_garbage"] = rp._usage_of(b"<html>not json</html>")
out["e1_empty"] = rp._usage_of(b"")
old_limit = rp.USAGE_PARSE_LIMIT
rp.USAGE_PARSE_LIMIT = 16
out["e1_oversize"] = rp._usage_of(good)
rp.USAGE_PARSE_LIMIT = old_limit
out["e1_nousage"] = rp._usage_of(json.dumps({"choices": []}).encode())

# E2: the SSE variant
out["e2_chunk"] = rp._usage_from_line(
    b'data: {"usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}}\n\n')
out["e2_done"] = rp._usage_from_line(b"data: [DONE]\n\n")
out["e2_nousage"] = rp._usage_from_line(b'data: {"choices":[{"delta":{}}]}\n\n')
out["e2_junk"] = rp._usage_from_line(b": keep-alive comment\n\n")

# E3: the gates
out["e3_dead2"] = rp._dead_gate(2)
out["e3_dead3"] = rp._dead_gate(3)
out["e3_deadcap"] = rp._dead_gate(20)
out["e3_unk1"] = rp._unknown_gate(1)
out["e3_unk2"] = rp._unknown_gate(2)
out["e3_unk3"] = rp._unknown_gate(3)
out["e3_unkcap"] = rp._unknown_gate(9)
out["e3_unp0"] = rp._unprune_gate(0)
out["e3_unp1"] = rp._unprune_gate(1)
out["e3_unpcap"] = rp._unprune_gate(10)

# E4: Retry-After
out["e4_int"] = rp._retry_after_s({"Retry-After": "5"})
out["e4_cap"] = rp._retry_after_s({"Retry-After": "99999"})
out["e4_absent"] = rp._retry_after_s({})
out["e4_junk"] = rp._retry_after_s({"Retry-After": "soon"})
http_date = email.utils.format_datetime(
    datetime.now(timezone.utc) + timedelta(seconds=120))
v = rp._retry_after_s({"Retry-After": http_date})
out["e4_httpdate"] = v

# E5: the probe payload
b1, b2 = rp._probe_body("m1"), rp._probe_body("m1")
j1, j2 = json.loads(b1), json.loads(b2)
out["e5_max_tokens"] = j1["max_tokens"] == rp.PROBE_MAX_TOKENS
out["e5_nonce_unique"] = j1["messages"][0]["content"] != j2["messages"][0]["content"]
out["e5_content_shape"] = j1["messages"][0]["content"].startswith("OK ")
out["e5_role"] = j1["messages"][0]["role"] == "user"

# E6: verdict bookkeeping (fresh in-memory state; PRUNE_STATE is the fixture's)
for _ in range(3):
    rp._apply_reach_verdict("e6a", 429)
out["e6_unk_accrues"] = rp.REACH_STATE["e6a"]["unk_streak"]
rp._apply_reach_verdict("e6a", 200)
out["e6_unk_reset_200"] = rp.REACH_STATE["e6a"]["unk_streak"]
rp._apply_reach_verdict("e6b", 404)
out["e6_unk_reset_404"] = rp.REACH_STATE["e6b"]["unk_streak"]
rp._apply_reach_verdict("e6c", 429, ra_until=time.time() + 60)
out["e6_ra_set"] = "ra_until" in rp.REACH_STATE["e6c"]
rp._apply_reach_verdict("e6c", 200)
out["e6_ra_cleared_on_200"] = "ra_until" in rp.REACH_STATE["e6c"]
rp._apply_reach_verdict("e6d", 200)
rp.REACH_STATE["e6d"]["unprune_n"] = 3
rp._apply_reach_verdict("e6d", 500)   # unknown: survives
out["e6_unprune_survives"] = rp.REACH_STATE["e6d"]["unprune_n"]
rp._apply_reach_verdict("e6d", 200)   # live: resets
out["e6_unprune_reset"] = rp.REACH_STATE["e6d"]["unprune_n"]

# E7: audit line + token ledger
rp.audit("/openrouter/v1/chat/completions", {}, 10, 200, b"x", 1, "m1",
         usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120})
rp.audit("/kilo/v1/chat/completions", {}, 10, 200, b"y", 1, "m2",
         usage={"prompt_tokens": 7, "completion_tokens": 3})
rp.audit("/kilo/v1/chat/completions", {}, 10, 200, b"z", 1, "m2",
         usage={"prompt_tokens": 1, "completion_tokens": 1})
rp.audit("/kilo/v1/chat/completions", {}, 10, 200, b"w", 1, "m2")   # no usage
lines = [json.loads(l) for l in open(os.environ["REDACT_AUDIT"], encoding="utf-8")]
out["e7_usage_on_line"] = lines[0].get("usage")
out["e7_no_usage_key"] = "usage" in lines[3]
led = json.load(open(os.environ["REDACT_TOKEN_LEDGER"], encoding="utf-8"))
out["e7_ledger"] = json.loads(json.dumps(led))   # deep copy: E8 mutates led

# E8: a stale day key resets the rollup
led["day"] = "2000-01-01"
led["lanes"] = {"openrouter": {"prompt": 999999, "completion": 999999, "requests": 99}}
with open(os.environ["REDACT_TOKEN_LEDGER"], "w", encoding="utf-8") as f:
    json.dump(led, f)
rp.audit("/openrouter/v1/chat/completions", {}, 10, 200, b"q", 1, "m1",
         usage={"prompt_tokens": 5, "completion_tokens": 5})
out["e8_ledger"] = json.load(open(os.environ["REDACT_TOKEN_LEDGER"], encoding="utf-8"))

json.dump(out, sys.stdout)
'''


def run_case(td, extra_env=None):
    base = {"REDACT_CATALOG": "catalog.json", "REDACT_ROUTES": "routes.json",
            "REDACT_RULES": "rules.json", "REDACT_DISCOVERED": "discovered.json",
            "REDACT_PRUNE_STATE": "prune_state.json", "REDACT_DOTENV": "no.env",
            "REDACT_AUDIT": "audit.jsonl", "REDACT_TOKEN_LEDGER": "token_ledger.json",
            "REDACT_REACH": "reach.json"}
    env = dict(os.environ)
    for k, fn in base.items():
        env[k] = str(pathlib.Path(td) / fn)
    # the child imports the module under test from the SAME source the
    # parent was pointed at (REDSRC) - a hardcoded deployed-copy path
    # breaks the suite on any box without the deployment (CI, 2026-12-15)
    env["REDSRC"] = os.environ.get("REDSRC",
                                   str(pathlib.Path.home() / ".redact-proxy"))
    env.setdefault("REDACT_LISTEN", "127.0.0.1:8399")
    env.setdefault("REDACT_UPSTREAM", "https://upstream.invalid")
    if extra_env:
        env.update(extra_env)
    r = subprocess.run([sys.executable, "-c", RUNNER], capture_output=True,
                       text=True, env=env)
    if r.returncode != 0:
        sys.stderr.write(r.stderr[-2000:])
        sys.exit(1)
    return json.loads(r.stdout.strip())


fails = []
def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


# fixtures under the carrier dir: the runner subprocess demonstrably
# sees the carrier dir (it imports the module from there); tempfile
# dirs under the session TMPDIR are NOT visible to the child
_fixture_root = os.environ.get("REDSRC") or str(
    pathlib.Path(__file__).resolve().parent)
fdir = pathlib.Path(_fixture_root) / ".token-fixtures"
fdir.mkdir(exist_ok=True)
for name, obj in {"catalog.json": {"_doc": "fixture", "models": [], "key_env": {},
                                   "discover_routes": [], "discover_filter": {}},
                  "routes.json": {"_doc": "fixture"},
                  "rules.json": {"_doc": "fixture", "exact": {}, "shapes": []},
                  "prune_state.json": {},
                  "reach.json": {},
                  "discovered.json": {}}.items():
    (fdir / name).write_text(json.dumps(obj, indent=1))
for name in ("audit.jsonl", "token_ledger.json"):
    p = fdir / name
    if p.exists():
        p.unlink()
g = run_case(str(fdir))

# E1
check("E1 full parse", g["e1_full"],
      {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})
check("E1 garbage", g["e1_garbage"], None)
check("E1 empty", g["e1_empty"], None)
check("E1 oversize", g["e1_oversize"], None)
check("E1 no usage", g["e1_nousage"], None)
# E2
check("E2 usage chunk", g["e2_chunk"],
      {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5})
check("E2 [DONE]", g["e2_done"], None)
check("E2 non-usage chunk", g["e2_nousage"], None)
check("E2 junk line", g["e2_junk"], None)
# E3
check("E3 dead base", g["e3_dead2"], 300)
check("E3 dead escalate", g["e3_dead3"], 600)
check("E3 dead cap", g["e3_deadcap"], 3600)
check("E3 unknown base", g["e3_unk1"], 1800)
check("E3 unknown escalate", g["e3_unk2"], 3600)
check("E3 unknown escalate 2", g["e3_unk3"], 7200)
check("E3 unknown cap", g["e3_unkcap"], 7200)
check("E3 unprune base", g["e3_unp0"], 1800)
check("E3 unprune escalate", g["e3_unp1"], 3600)
check("E3 unprune cap", g["e3_unpcap"], 21600)
# E4
check("E4 int seconds", g["e4_int"], 5)
check("E4 capped", g["e4_cap"], 7200)
check("E4 absent", g["e4_absent"], None)
check("E4 junk", g["e4_junk"], None)
check("E4 http-date sane", 0 < g["e4_httpdate"] <= 7200, True)
# E5
check("E5 max_tokens floor", g["e5_max_tokens"], True)
check("E5 nonce unique", g["e5_nonce_unique"], True)
check("E5 content shape", g["e5_content_shape"], True)
check("E5 role", g["e5_role"], True)
# E6
check("E6 unk accrues", g["e6_unk_accrues"], 3)
check("E6 unk reset on 200", g["e6_unk_reset_200"], 0)
check("E6 unk reset on 404", g["e6_unk_reset_404"], 0)
check("E6 ra set on unknown", g["e6_ra_set"], True)
check("E6 ra cleared on 200", g["e6_ra_cleared_on_200"], False)
check("E6 unprune survives unknown", g["e6_unprune_survives"], 3)
check("E6 unprune resets on 200", g["e6_unprune_reset"], 0)
# E7
check("E7 usage on audit line", g["e7_usage_on_line"],
      {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120})
check("E7 no usage key when absent", g["e7_no_usage_key"], False)
check("E7 ledger shape", g["e7_ledger"]["lanes"], {
    "openrouter": {"prompt": 100, "completion": 20, "requests": 1},
    "kilo": {"prompt": 8, "completion": 4, "requests": 2}})
# E8
check("E8 stale day resets", g["e8_ledger"]["lanes"], {
    "openrouter": {"prompt": 5, "completion": 5, "requests": 1}})

if fails:
    print("TOKEN-ECONOMY SUITE FAIL")
    for f in fails:
        print("  " + f)
    sys.exit(1)
print("token-economy suite: all %s checks green" % 27)
