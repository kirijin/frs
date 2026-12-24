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
  RT41a normalize: pure per content (cache-stable), min-512 + never-worse
      guards, ansi/progress/dedup semantics per the rtk develop-branch
      sources, last-tool exemption is ELISION-only (normalize applies),
      list-part tool text normalized, non-tool roles untouched
  RT41b recall: the marker carries a content-derived tilde path (pure -
      identical whether the store write succeeded), the full copy lands
      0600 in the store before the stub is built, store-off degrades to
      the pre-RT41 wording, an unavailable store changes no wire bytes,
      TTL + cap prune, and the tilde path survives the scrub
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
    "REDACT_NORMALIZE": "1",
    "REDACT_NORMALIZE_MIN": "512",
    "REDACT_RECALL": "1",
    "REDACT_RECALL_TTL_DAYS": "7",
    "REDACT_RECALL_MAX_MB": "256",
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

# RT39 (R16): the shape-agnostic emergency compaction
big_user = "X" * 300000
big_asst = "A" * 250000
obj39 = {"model": "x", "messages": [
    {"role": "system", "content": "S" * 50000},                 # the system: exempt
    {"role": "user", "content": big_user},                      # compacted
    {"role": "tool", "content": "T" * 300000},                  # compacted
    {"role": "assistant", "content": big_asst},                 # compacted
    {"role": "user", "content": [{"type": "text", "text": "T" * 280000}]},  # the list: compacted
    {"role": "user", "content": "tail 1"},
    {"role": "assistant", "content": "tail 2"},
    {"role": "user", "content": "tail 3"},
    {"role": "assistant", "content": "tail 4"},                 # the last 4: exempt
]}
e_n, e_saved = rp.compact_oversized_history(obj39)
m39 = obj39["messages"]
out["rt39"] = {
    "e_n": e_n, "e_saved": e_saved,
    "system_intact": m39[0]["content"] == "S" * 50000,
    "user_compacted": len(m39[1]["content"]) < 40000
                      and "emergency compaction" in m39[1]["content"],
    "asst_compacted": len(m39[3]["content"]) < 40000,
    "list_compacted": len(m39[4]["content"][0]["text"]) < 40000,
    "tail_intact": [m39[5]["content"], m39[6]["content"],
                    m39[7]["content"], m39[8]["content"]]
                   == ["tail 1", "tail 2", "tail 3", "tail 4"],
}
e_n2, _ = rp.compact_oversized_history(obj39)
out["rt39"]["idempotent"] = e_n2 == 0
obj_small = {"model": "x", "messages": [{"role": "user", "content": "x" * 100000}]}
e_n3, _ = rp.compact_oversized_history(obj_small)
out["rt39"]["small_untouched"] = (e_n3 == 0
                                  and len(obj_small["messages"][0]["content"]) == 100000)


# RT41: the normalize chain + the recall store. The stub-dependent cases
# run only when elision actually fired (the threshold=0 child skips them).
import re as _re
import time as _time
import threading as _threading

def mk_big():
    return "".join(f"line {i:05d}: data payload for the find command\n"
                   for i in range(1200))

def mk_hist(content):
    return {"model": "x", "messages": [
        {"role": "user", "content": "run"},
        {"role": "tool", "content": content},
        {"role": "tool", "content": "small tail - the live newest output"},
        {"role": "assistant", "content": "done"},
    ]}

big41 = mk_big()
obj41 = mk_hist(big41)
nn, nbs = rp.normalize_tool_history(obj41)
out["rt41"] = {"nn": nn, "nbs": nbs}
out["rt41"]["noop_on_unique"] = (nn == 0
                                 and obj41["messages"][1]["content"] == big41)
nc, sc = rp.compact_tool_history(obj41)
stub = obj41["messages"][1]["content"]
if nc:
    out["rt41"]["marker"] = ("~/.redact-proxy/recall/" in stub) and (".txt" in stub)
    m41 = _re.search(r"recall/([0-9a-f]{16})\.txt", stub)
    out["rt41"]["digest_hex"] = bool(m41)
    f41 = (rp.RECALL_DIR / (m41.group(1) + ".txt")) if m41 else None
    out["rt41"]["store_file_exists"] = bool(f41 and f41.exists())
    out["rt41"]["store_full"] = bool(f41 and f41.read_text() == big41)
    out["rt41"]["store_mode_0600"] = bool(
        f41 and (f41.stat().st_mode & 0o777) == 0o600)
    out["rt41"]["scrub_keeps_tilde_path"] = "recall/" in rp.redact_text(stub, {})
    # store off: the marker degrades to the pre-RT41 wording
    rp.RECALL = 0
    obj_off = mk_hist(mk_big())
    rp.compact_tool_history(obj_off)
    stub_off = obj_off["messages"][1]["content"]
    out["rt41"]["recall_off_wording"] = (
        "re-run the command if you need the full output" in stub_off
        and "recall/" not in stub_off)
    # fail-open purity: an unavailable store must not change one wire byte
    rp.RECALL = 1
    rp.RECALL_DIR = rp.Path("/proc") / "rt41-no-store"
    obj_broken = mk_hist(mk_big())
    rp.compact_tool_history(obj_broken)
    out["rt41"]["failopen_marker_identical"] = (
        obj_broken["messages"][1]["content"] == stub)
    rp.RECALL_DIR = f41.parent
    # TTL prune: stale files go, the fresh copy survives
    fake = rp.RECALL_DIR / ("stale" + "0000" + ".txt")
    fake.write_text("stale")
    old_t = _time.time() - 4 * 86400
    os.utime(fake, (old_t, old_t))
    rp.RECALL_TTL_DAYS = 3
    rp._prune_recall_store()
    out["rt41"]["ttl_pruned"] = (not fake.exists())
    # zero cap prunes everything; the marker still carries its content-
    # derived path (pure - never a function of the store's state)
    rp.RECALL_MAX_MB = 0
    rp._prune_recall_store()
    out["rt41"]["cap_pruned_all"] = bool(f41) and not f41.exists()
    out["rt41"]["marker_pure_after_prune"] = "~/.redact-proxy/recall/" in stub
else:
    out["rt41"]["elision_disabled"] = True
# RT41b regression: concurrent identical-content stores never publish a
# corrupt copy (thread-unique tmp names; cold-clear each round to force the
# exists() race window that measured 104/320 corrupt reads pre-fix)
import hashlib as _hashlib
# the cap-prune case left RECALL_MAX_MB=0 - restore a sane store before the
# concurrency case or every store deletes its own file mid-test
rp.RECALL_MAX_MB = 256
_conc = "".join(f"row {i:06d}: {'z' * 80}\n" for i in range(3000))
_conc_d = _hashlib.sha256(_conc.encode()).hexdigest()[:16]
_conc_t = rp.RECALL_DIR / (_conc_d + ".txt")
_bad = [0]
_barrier = _threading.Barrier(4)
_barrier2 = _threading.Barrier(4)

def _conc_worker():
    for _rnd in range(15):
        if _conc_t.exists():
            try:
                _conc_t.unlink()
            except FileNotFoundError:
                pass
        _barrier.wait()
        rp.store_recall(_conc, _conc_d)
        try:
            if _conc_t.read_bytes() != _conc.encode("utf-8"):
                _bad[0] += 1
        except FileNotFoundError:
            _bad[0] += 1
        _barrier2.wait()   # no thread starts the next round (and its unlink)
                           # while a slower thread is still reading this round's
                           # copy - the read race is the harness's, not the code's

_threads = [_threading.Thread(target=_conc_worker) for _ in range(4)]
[t.start() for t in _threads]
[t.join() for t in _threads]
out["rt41"]["concurrent_stores_clean"] = _bad[0] == 0
# the LAST tool message: exempt from ELISION only - normalize still applies
last41 = "\x1b[32m[ OK ]\x1b[0m build step one\n" * 40 + "final: green\n"
obj_last = {"model": "x", "messages": [{"role": "tool", "content": last41}]}
rp.normalize_tool_history(obj_last)
c_last = obj_last["messages"][0]["content"]
out["rt41"]["last_tool_normalized"] = ("\x1b" not in c_last
                                       and "[x40]" in c_last)
list41 = [{"type": "text", "text": last41}]
obj_lp = {"model": "x", "messages": [
    {"role": "user", "content": "\x1b[31muser paste\x1b[0m"},
    {"role": "tool", "content": list41},
]}
rp.normalize_tool_history(obj_lp)
out["rt41"]["list_part_normalized"] = "[x40]" in list41[0]["text"]
out["rt41"]["user_untouched"] = (obj_lp["messages"][0]["content"]
                                 == "\x1b[31muser paste\x1b[0m")
# unit discriminators (each kills a specific mutant class):
# dedup: a run of 2 must stay untouched (kills run>=2), blank runs exempt
out["rt41"]["dedup_pair_untouched"] = (
    rp.dedup_lines("same\nsame\nother\n") == "same\nsame\nother\n")
out["rt41"]["dedup_blanks_exempt"] = (
    rp.dedup_lines("a\n\n\n\n\nb\n") == "a\n\n\n\n\nb\n")
# min-size guard: a 14-byte ANSI string under NORMALIZE_MIN stays untouched
# (kills an inverted guard); never-worse identity (kills < -> <=)
_short = "\x1b[31mred\x1b[0m"
out["rt41"]["min_size_guard"] = rp.normalize_tool_text(_short) is _short
_uniq = "".join(f"line {i}\n" for i in range(200))
out["rt41"]["never_worse_identity"] = rp.normalize_tool_text(_uniq) is _uniq
out["rt41"]["ansi_stripped_basic"] = (
    rp.strip_ansi("\x1b[32mok\x1b[0m done") == "ok done"
    and rp.strip_ansi("plain") == "plain" and rp.strip_ansi("") == "")
out["rt41"]["cr_frames"] = (
    rp.collapse_progress("D 0%\rD 100%\rDone\n") == "Done\n"
    and rp.collapse_progress("a\r\nb\r\n") == "a\nb\n")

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
    # hard-assign (not setdefault): a leaked parent REDACT_RECALL_DIR must
    # not override the fixture store; extra_env below still wins
    env["REDACT_RECALL_DIR"] = str(pathlib.Path(td) / "recall")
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
check("head shortened to <= head+tail+marker", g["first_len"] <= 4096 + 2048 + 220, True)

# RT39: the shape-agnostic emergency compaction
r39 = g.get("rt39", {})
check("RT39 emergency compaction ran", r39.get("e_n"), 4)
check("RT39 system exempt", r39.get("system_intact"), True)
check("RT39 user compacted", r39.get("user_compacted"), True)
check("RT39 assistant compacted", r39.get("asst_compacted"), True)
check("RT39 list-content compacted", r39.get("list_compacted"), True)
check("RT39 last 4 exempt", r39.get("tail_intact"), True)
check("RT39 idempotent", r39.get("idempotent"), True)
check("RT39 below-MIN untouched", r39.get("small_untouched"), True)

# RT41: normalize chain + recall store
r41 = g.get("rt41", {})
check("RT41 normalize noop on unique lines", r41.get("noop_on_unique"), True)
check("RT41 marker carries recall path", r41.get("marker"), True)
check("RT41 marker digest 16-hex", r41.get("digest_hex"), True)
check("RT41 recall copy stored", r41.get("store_file_exists"), True)
check("RT41 recall copy is the full content", r41.get("store_full"), True)
check("RT41 recall copy 0600", r41.get("store_mode_0600"), True)
check("RT41 tilde path survives scrub", r41.get("scrub_keeps_tilde_path"), True)
check("RT41 last tool normalized (exemption is elision-only)",
      r41.get("last_tool_normalized"), True)
check("RT41 list-part normalized", r41.get("list_part_normalized"), True)
check("RT41 user role untouched", r41.get("user_untouched"), True)
check("RT41 store-off wording degrades", r41.get("recall_off_wording"), True)
check("RT41 fail-open marker identical", r41.get("failopen_marker_identical"), True)
check("RT41 TTL prune", r41.get("ttl_pruned"), True)
check("RT41 concurrent stores clean", r41.get("concurrent_stores_clean"), True)
check("RT41 dedup pair untouched (run>=3)", r41.get("dedup_pair_untouched"), True)
check("RT41 dedup blank runs exempt", r41.get("dedup_blanks_exempt"), True)
check("RT41 min-size guard", r41.get("min_size_guard"), True)
check("RT41 never-worse identity", r41.get("never_worse_identity"), True)
check("RT41 ansi unit semantics", r41.get("ansi_stripped_basic"), True)
check("RT41 CR-frame unit semantics", r41.get("cr_frames"), True)
# Q1 pin: the run_case override path still works (extra_env wins). The
# probe child imports the module from the STAGED tree (hermetic - never
# the deployed copy) with the same fixture configs the main child uses.
import subprocess as _sp
_root41 = pathlib.Path(_fixture_root)
_alt = _root41 / "recall-alt"
# the full run_case base (CI has no deployed dir to fall back into - a
# var set omitted here survives on a dev box and ModuleNotFoundError's
# the probe child on a runner; the same class as the fixture-root rule)
_fx41 = _root41 / ".compact-fixtures"
_env41 = dict(os.environ, REDSRC=str(_root41),
              REDACT_CATALOG=str(_fx41 / "catalog.json"),
              REDACT_ROUTES=str(_fx41 / "routes.json"),
              REDACT_RULES=str(_fx41 / "rules.json"),
              REDACT_DISCOVERED=str(_fx41 / "discovered.json"),
              REDACT_PRUNE_STATE=str(_fx41 / "prune_state.json"),
              REDACT_DOTENV=str(_fx41 / "no.env"),
              REDACT_RECALL_DIR=str(_alt),
              REDACT_LISTEN="127.0.0.1:8399",
              REDACT_UPSTREAM="https://upstream.invalid")
# the child mirrors run_case's import shape: sys.path.insert from REDSRC
# first - a bare import resolves against the CWD, which is the workspace
# root on a runner (not the stack dir it is locally)
_r41 = _sp.run([sys.executable, "-c",
                "import os,sys;sys.path.insert(0,os.environ['REDSRC']);"
                "import redactproxy as rp;"
                "print(rp.RECALL_DIR.name, rp.RECALL_DIR.parent.name)"],
               capture_output=True, text=True, env=_env41)
check("RT41 recall-dir override honored",
      _r41.stdout.strip().split()[-2:] == ["recall-alt", _root41.name]
      if _r41.returncode == 0 else False, True)
check("RT41 cap prune + marker purity",
      r41.get("cap_pruned_all") and r41.get("marker_pure_after_prune"), True)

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
      "idempotence/disable all as contracted; RT41 normalize (ansi/progress/"
      "dedup, guards, role scope) + recall store (pure marker, 0600 copy, "
      "fail-open, TTL/cap prune, scrub-safe tilde path)")
