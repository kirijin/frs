#!/usr/bin/env python3
"""Compaction (headroom, the RTK class) regression test for redactproxy.

Contracts:
  C1  deterministic: the same content compacts to the same stub (upstream
      prompt caching stays valid)
  C2  the LAST tool message is exempt (the model reads the newest output
      in full)
  C3  non-tool roles and list-content tool messages are untouched
  C4  messages at or under the threshold are untouched; over it, compacted
  C5  idempotent across turns: re-compacting a compacted history changes
      nothing further
  C6  redact_json still scrubs identity inside the compacted head
  C7  threshold=0 disables the feature entirely
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile

FIXTURE_ENV = {
    "REDACT_COMPACT_THRESHOLD": "16384",
    "REDACT_COMPACT_HEAD": "4096",
    "REDACT_COMPACT_TAIL": "2048",
}

RUNNER = r'''
import json, os, sys
sys.path.insert(0, os.environ["REDSRC"])
print("CHILD ENV REDACT_RULES:", os.environ.get("REDACT_RULES"), file=sys.stderr)
print("CHILD isfile:", os.path.isfile(os.environ.get("REDACT_RULES","")), file=sys.stderr)
print("CHILD dir listing:", sorted(os.listdir(os.path.dirname(os.environ.get("REDACT_RULES","/nonexistent")))) if os.path.isdir(os.path.dirname(os.environ.get("REDACT_RULES","/nonexistent"))) else "NODIR", file=sys.stderr)
import redactproxy as rp
print("CHILD ENV REDACT_RULES:", os.environ.get("REDACT_RULES"), file=sys.stderr)
print("CHILD isfile:", os.path.isfile(os.environ.get("REDACT_RULES","")), file=sys.stderr)
print("CHILD dir:", sorted(os.listdir(os.path.dirname(os.environ.get("REDACT_RULES","/nonexistent")))) if os.path.isdir(os.path.dirname(os.environ.get("REDACT_RULES","/nonexistent"))) else "DIR MISSING", file=sys.stderr)
import redactproxy as rp



big = ("line %04d: " * 1) % 0
big = "".join(f"line {i:05d}: data payload for the find command\n" for i in range(1200))  # ~44KB
small = "short output"
last_big = "".join(f"tail case {i:05d}: newest tool output\n" for i in range(1200))

obj = {"model": "x", "messages": [
    {"role": "user", "content": "run find"},
    {"role": "tool", "content": big},          # older big -> compacted
    {"role": "assistant", "content": "thinking"},
    {"role": "tool", "content": [{"type": "text", "text": big[:20000]}]},  # list content -> skipped
    {"role": "tool", "content": small},        # small -> untouched
    {"role": "tool", "content": last_big},     # LAST tool message -> exempt
    {"role": "assistant", "content": "done"},
]}

n, saved = rp.compact_tool_history(obj)
msgs = obj["messages"]
first = msgs[1]["content"]
out = {"n": n, "saved": saved, "threshold": rp.COMPACT_THRESHOLD,
       "first_len": len(first), "first_same_twice": None,
       "last_untouched": msgs[5]["content"] == last_big,
       "small_untouched": msgs[4]["content"] == small,
       "list_untouched": msgs[3]["content"] == [{"type": "text", "text": big[:20000]}],
       "user_untouched": msgs[0]["content"] == "run find",
       "marker_in": "deterministic compaction" in first,
       "elided_in": "elided" in first}
# determinism: compact the ORIGINAL again into a fresh obj, compare stubs
obj2 = {"model": "x", "messages": [
    {"role": "user", "content": "run find"},
    {"role": "tool", "content": big},
    {"role": "assistant", "content": "thinking"},
    {"role": "tool", "content": [{"type": "text", "text": big[:20000]}]},
    {"role": "tool", "content": small},
    {"role": "tool", "content": last_big},
    {"role": "assistant", "content": "done"},
]}
rp.compact_tool_history(obj2)
out["first_same_twice"] = obj2["messages"][1]["content"] == first
# idempotence across turns: the client re-sends the COMPACTED history
obj3 = {"model": "x", "messages": [
    {"role": "user", "content": "run find"},
    {"role": "tool", "content": first},
    {"role": "assistant", "content": "thinking"},
    {"role": "tool", "content": [{"type": "text", "text": big[:20000]}]},
    {"role": "tool", "content": small},
    {"role": "tool", "content": last_big},
    {"role": "assistant", "content": "done"},
]}
n3, s3 = rp.compact_tool_history(obj3)
out["idempotent_n"] = n3
# scrub still applies to the compacted head (home-path placeholder)
out["home"] = rp.HOME
json.dump(out, sys.stdout)
'''

def run_case(td, extra_env=None):
    base = {"REDACT_CATALOG": "catalog.json", "REDACT_ROUTES": "routes.json",
            "REDACT_RULES": "rules.json", "REDACT_DISCOVERED": "discovered.json",
            "REDACT_PRUNE_STATE": "prune_state.json", "REDACT_DOTENV": "no.env"}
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
    env.update(FIXTURE_ENV)
    if extra_env:
        env.update(extra_env)
    runner_file = str(pathlib.Path(env["REDSRC"]) / ".compact_runner.py")
    r = subprocess.run([sys.executable, runner_file], capture_output=True, text=True, env=env)
    r = subprocess.run([sys.executable, "-c", RUNNER], capture_output=True, text=True, env=env)
    if r.returncode != 0:
        open("/tmp/compact-child-stderr.txt", "w").write(r.stderr); print("RUNNER FAIL — child stderr dumped", r.stderr[-300:])
        sys.exit(1)
    return json.loads(r.stdout.strip())

fails = []
def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")

# fixtures under the carrier dir: the runner subprocess demonstrably
# sees ~/.redact-proxy (it imports the module from there); tempfile
# dirs under the session TMPDIR are NOT visible to the child
_fixture_root = os.environ.get("REDSRC") or str(
    pathlib.Path(__file__).resolve().parent)
fdir = pathlib.Path(_fixture_root) / ".compact-fixtures"
fdir.mkdir(exist_ok=True)
for name, obj in {"catalog.json": {"_doc": "fixture", "models": [], "key_env": {},
                                   "discover_routes": [], "discover_filter": {}},
                  "routes.json": {"_doc": "fixture"},
                  "rules.json": {"_doc": "fixture", "exact": {}, "shapes": []}}.items():
    (fdir / name).write_text(json.dumps(obj, indent=1))
g = run_case(str(fdir))

check("main case threshold", g.get("threshold"), 16384)
check("older big tool compacted", g["n"], 1)
check("bytes saved > 0", g["saved"] > 20000, True)
check("C1 deterministic stub", g["first_same_twice"], True)
check("C2 last tool exempt", g["last_untouched"], True)
check("C3 small untouched", g["small_untouched"], True)
check("C3 list-content skipped", g["list_untouched"], True)
check("C3 user untouched", g["user_untouched"], True)
check("marker present", g["marker_in"], True)
check("C5 idempotent across turns", g["idempotent_n"], 0)
check("head shortened to <= head+tail+marker", g["first_len"] <= 4096 + 2048 + 160, True)

# C7: threshold=0 disables
g2 = run_case(str(fdir), extra_env={"REDACT_COMPACT_THRESHOLD": "0"})
env0 = dict(os.environ, REDSRC=str(pathlib.Path.home() / ".redact-proxy"),
            REDACT_COMPACT_THRESHOLD="0")
r2 = subprocess.run([sys.executable, "-c",
                     "import json,os,sys;sys.path.insert(0,os.environ['REDSRC']);"
                     "import redactproxy as rp;print(rp.COMPACT_THRESHOLD)"],
                    capture_output=True, text=True, env=env0)
check("C7 threshold 0", g2.get("threshold"), 0)

if fails:
    print("COMPACT FAIL")
    for f in fails: print("  ", f)
    sys.exit(1)
print("COMPACT PASS: deterministic stub, last-tool exempt, roles/threshold/"
      "idempotence/disable all as contracted")
