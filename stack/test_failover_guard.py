#!/usr/bin/env python3
"""Failover ctx-guard + auto-prune regression test for redactproxy.

Contracts under test:
  G1  In ctx_guarded mode no alternate may have a SERVED ctx smaller than
      the primary's (the window the client was shown never shrinks).
  G2  An UNKNOWN window (DEFAULT_CTX) can never substitute for a known
      larger one (unknown < known-large is excluded, hop-up is allowed).
  G3  Same-upstream-id mirrors are guarded on SERVED values too — a stale
      mirror pin must not shrink the window.
  G4  same_model_only admits mirrors exclusively; legacy reproduces the
      pre-guard chain (unguarded mirrors + all fleet alternates, capped 3).
  G5  A pruned primary yields an empty chain flagged to the caller, and
      pruned models vanish from /v1/models.
  G6  413 is not a failover status (payload cannot shrink by hopping).

Runs the proxy module in subprocesses against a synthetic fixture catalog
(REDSRC override for CI, default = the installed carrier), like
test_ordering.py.
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

FIXTURES = {
    "catalog.json": {
        "_doc": "fixture",
        "models": [
            {"id": "big1", "route": "big", "upstream_model": "big1",
             "context_length": 1048576},
            {"id": "small1", "route": "small", "upstream_model": "small1",
             "context_length": 262144},
            {"id": "equal1", "route": "small2", "upstream_model": "equal1",
             "context_length": 1048576},
            {"id": "unknown1", "route": "zeta", "upstream_model": "unknown1"},
            {"id": "mirror/big1", "route": "mirror",
             "upstream_model": "big1"},
            {"id": "mirror-stale/big1", "route": "mirror2",
             "upstream_model": "big1", "context_length": 262144},
            {"id": "whisper-small", "route": "big",
             "upstream_model": "whisper-small"},
        ],
        "key_env": {},
        "discover_routes": [],
        "supplementary": {"ids": [], "patterns": ["whisper"]},
        "discover_filter": {},
    },
    "routes.json": {"_doc": "fixture", "/big": "https://big.example",
                    "/small": "https://small.example",
                    "/small2": "https://small2.example",
                    "/zeta": "https://zeta.example",
                    "/mirror": "https://mirror.example",
                    "/mirror2": "https://mirror2.example"},
    "rules.json": {"_doc": "fixture", "exact": {}, "shapes": []},
}

RUNNER = r'''
import json, os, sys, time
# fail loudly when REDSRC does not hold the module — a wrong REDSRC
# otherwise dies as a bare ImportError (rc 2), which reads as a
# collection error, not a regression failure
assert os.path.isfile(os.path.join(os.environ["REDSRC"], "redactproxy.py")), \
    f"REDSRC=[REDACTED] has no redactproxy.py — point it at the dir containing the module"

sys.path.insert(0, os.environ["REDSRC"])
import redactproxy as rp

mode = os.environ["EXPECTED_MODE"]
assert rp.FAILOVER_MODE == mode, (rp.FAILOVER_MODE, mode)

# live capture of the shared upstream id (mirror pins inherit it)
rp.DISCOVERED["big1"] = {"route": "big", "ts": time.time(), "ctx": 1048576}

def chain_for(mid, pruned=None):
    if pruned:
        rp.PRUNED_ACTIVE.clear()
        rp.PRUNED_ACTIVE.update(pruned)
    else:
        rp.PRUNED_ACTIVE.clear()
    hits = {}
    ch, prim = rp.build_failover_chain({"model": mid}, hits)
    # json round-trip turns tuples into lists — compare lists everywhere
    return [[m, r] for (m, r, u) in ch], prim

out = {"mode": mode}
out["big1"] = chain_for("big1")
out["small1"] = chain_for("small1")
out["unknown1"] = chain_for("unknown1")
out["pruned_primary"] = chain_for("small1", pruned={"small1"})
# roster: pruned models must vanish
rp.PRUNED_ACTIVE.clear(); rp.PRUNED_ACTIVE.add("small1")
rows = json.loads(rp.union_models_response())["data"]
out["roster_ids"] = [r["id"] for r in rows]
out["roster_ctx"] = {r["id"]: r.get("context_length") for r in rows}
out["roster_src"] = {r["id"]: r.get("ctx_source") for r in rows}
out["default_floor"] = rp.DEFAULT_CTX
out["statuses_413"] = 413 in rp.FAILOVER_STATUSES
# prune: aliased pin is SERVED when its upstream id is listed, even though
# the display id can never appear in a lane listing
rp.PRUNED_ACTIVE.clear(); rp.PRUNED_ACTIVE.update({"small1"})
rp.PRUNE_STATE.clear()
rp.prune_route("mirror", {"big1"}, 1)          # listing has big1, not mirror/big1
out["aliased_pin_missing"] = rp.PRUNE_STATE["models"].get("mirror/big1", {}).get("missing", 0)
out["aliased_pin_pruned"] = "mirror/big1" in rp.PRUNED_ACTIVE
rp.prune_route("mirror", set(), 1)             # upstream id gone too -> real miss
out["aliased_pin_missing_after_real_miss"] = rp.PRUNE_STATE["models"].get("mirror/big1", {}).get("missing", 0)
# served-ctx resolution proofs
out["mirror_ctx"] = rp._served_ctx("mirror/big1", "big1")      # via shared id
out["stale_mirror_ctx"] = rp._served_ctx("mirror-stale/big1", "big1")  # pin wins
print(json.dumps(out))
'''

def run_case(td, mode):
    env = dict(os.environ,
               REDACT_CATALOG=str(pathlib.Path(td) / "catalog.json"),
               REDACT_ROUTES=str(pathlib.Path(td) / "routes.json"),
               REDACT_RULES=str(pathlib.Path(td) / "rules.json"),
               REDACT_DISCOVERED=str(pathlib.Path(td) / "discovered.json"),
               REDACT_PRUNE_STATE=str(pathlib.Path(td) / "prune_state.json"),
               REDACT_DOTENV=str(pathlib.Path(td) / "no.env"),
               REDSRC=os.environ.get("REDSRC",
                                     str(pathlib.Path.home() / ".redact-proxy")),
               REDACT_LISTEN="127.0.0.1:0",
               REDACT_UPSTREAM="https://upstream.example",
               EXPECTED_MODE=mode)
    if mode != "ctx_guarded":   # module default is ctx_guarded
        env["REDACT_FAILOVER_MODE"] = mode
    r = subprocess.run([sys.executable, "-c", RUNNER],
                       capture_output=True, text=True, env=env)
    if r.returncode != 0:
        print(f"RUNNER FAIL ({mode}):", r.stderr[-1800:])
        sys.exit(1)
    return json.loads(r.stdout.strip())

fails = []
def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")

with tempfile.TemporaryDirectory() as td:
    for name, obj in FIXTURES.items():
        (pathlib.Path(td) / name).write_text(json.dumps(obj, indent=1))

    # ---- run 1: ctx_guarded (default) ----
    g = run_case(td, "ctx_guarded")
    # G1/G3: big1 (1M) — live mirror in, stale mirror OUT, small1/unknown1 OUT
    check("guarded big1 chain", g["big1"][0],
          [["big1", "big"], ["mirror/big1", "mirror"], ["equal1", "small2"]])
    # small1 (262K): hop-up allowed, equal-DEFAULT allowed, cap 3
    check("guarded small1 chain", g["small1"][0],
          [["small1", "small"], ["big1", "big"], ["equal1", "small2"]])
    # unknown1 (DEFAULT 262144): big1 admitted (hop-up)
    check("guarded unknown1 chain", g["unknown1"][0],
          [["unknown1", "zeta"], ["big1", "big"], ["equal1", "small2"]])
    # G2 proof: mirror resolves via the shared id's live capture, stale pin wins for the stale mirror
    check("mirror ctx via shared id", g["mirror_ctx"], 1048576)
    check("stale mirror ctx pin wins", g["stale_mirror_ctx"], 262144)
    # G5: pruned primary -> empty chain + caller flag; roster excludes it
    check("pruned primary chain", (g["pruned_primary"][0], g["pruned_primary"][1]),
          ([], "small1"))
    check("roster excludes pruned", "small1 [small] 262K" in g["roster_ids"], False)
    check("roster keeps others", "big1 [big] 1M" in g["roster_ids"], True)
    # roster ctx resolution mirrors the guard: mirror/big1 inherits the
    # shared id's live capture (1M), NOT DEFAULT
    mrow = [v for k, v in g["roster_ctx"].items() if k.startswith("mirror/big1 [mirror]")]
    check("roster mirror ctx via shared id", mrow, [1048576])
    # aliased-pin prune semantics: served via upstream id, real miss counted once
    check("aliased pin served via upstream id", g["aliased_pin_missing"], 0)
    check("aliased pin not pruned on upstream sighting", g["aliased_pin_pruned"], False)
    check("aliased pin real miss counted once", g["aliased_pin_missing_after_real_miss"], 1)
    # G6
    check("413 not a failover status", g["statuses_413"], False)
    # ctx_source contract: a guess never masquerades as a report
    check("DEFAULT is the 32768 floor", g["default_floor"], 32768)
    urow = [k for k in g["roster_src"] if k.startswith("unknown1 [zeta]")]
    check("unknown1 ctx_source=default", g["roster_src"].get(urow[0]), "default")
    mrow_src = [v for k, v in g["roster_src"].items() if k.startswith("mirror/big1 [mirror]")]
    check("mirror ctx_source=inherited", mrow_src, ["inherited"])
    brow = [v for k, v in g["roster_src"].items() if k.startswith("big1 [big]")]
    check("pin ctx_source=pin", brow, ["pin"])

    # ---- run 2: same_model_only ----
    s = run_case(td, "same_model_only")
    # mirrors only; the stale mirror is guard-excluded even as a mirror
    check("strict big1 chain", s["big1"][0],
          [["big1", "big"], ["mirror/big1", "mirror"]])
    check("strict small1 chain", s["small1"][0], [["small1", "small"]])

    # ---- run 3: legacy (pre-guard parity) ----
    l = run_case(td, "legacy")
    # mirrors unguarded in fleet order ('-' < '/'), then alternates, cap 3:
    # mirror-stale/big1 rides along exactly as the pre-guard code admitted it
    check("legacy big1 chain", l["big1"][0],
          [["big1", "big"], ["mirror-stale/big1", "mirror2"], ["mirror/big1", "mirror"]])
    check("legacy small1 chain", l["small1"][0],
          [["small1", "small"], ["big1", "big"], ["equal1", "small2"]])

if fails:
    print("GUARD FAIL")
    for f in fails:
        print("  ", f)
    sys.exit(1)
print("GUARD PASS: ctx_guarded / same_model_only / legacy chains, "
      "prune, roster, mirror-ctx, 413 all as contracted")
