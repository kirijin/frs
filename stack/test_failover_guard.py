#!/usr/bin/env python3
"""Failover contract + auto-prune regression test for redactproxy.

Contracts under test:
  F1  A real model chains to ITSELF and same-upstream-id mirrors only —
      cross-model hops do not exist outside the hopper pseudo-models.
      Mirrors are guarded on SERVED ctx (a stale mirror pin must not
      shrink the window).
  F2  Hopper pseudo-models are the ONLY place model hopping exists.
      256K-hopper admits only models with SERVED ctx >= 262144;
      1M-hopper only >= 1048576; loose-hopper admits everything that
      fits the request (the request-size floor), hoppers themselves and
      supplementary entries excluded, hoppers never hop to hoppers.
  F3  A pruned primary yields an empty chain flagged to the caller, and
      pruned models vanish from /v1/models.
  F4  413 is not a failover status (payload cannot shrink by hopping).
  RT13 The client body read is bounded: a negative (read until EOF),
      over-cap or unparseable Content-Length is a named 413 and NEVER
      reaches rfile.read; a bounded body reads exactly its length.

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
                    "/mirror2": "https://mirror2.example",
                    "/strip": "https://strip.example/v1"},
    "rules.json": {"_doc": "fixture", "exact": {}, "shapes": []},
}

RUNNER = r'''
import json, os, sys, time
# fail loudly when REDSRC does not hold the module — a wrong REDSRC
# otherwise dies as a bare ImportError (rc 2), which reads as a
# collection error, not a regression failure
assert os.path.isfile(os.path.join(os.environ["REDSRC"], "redactproxy.py")), \
    f"REDSRC='" + os.environ.get("REDSRC", "unset") + "' has no redactproxy.py — point it at the dir containing the module"

sys.path.insert(0, os.environ["REDSRC"])
import redactproxy as rp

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
    return [[m, r] for (m, r, u) in ch], prim

out = {}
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
out["hoppers_in_roster"] = [r["id"] for r in rows if "[hop]" in r["id"]]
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
# hoppers: chain shapes (256K floor admits big1+equal1, excludes small1)
out["hop256"] = chain_for("256K-hopper")
out["hop1m"] = chain_for("1M-hopper")
out["hoploose"] = chain_for("loose-hopper")
out["reach_big1"] = None
out["reach_small1"] = None
out["dead_sinks"] = None
out["reach_summary"] = None
try:
    rp.REACH_STATE.clear()
    import time as _t
    rp.REACH_STATE["big1"] = {"ok": True, "code": 200, "ts": _t.time()}
    rp.REACH_STATE["small1"] = {"ok": False, "code": 404, "ts": _t.time()}
    rows = json.loads(rp.union_models_response())["data"]
    by_id = {r["id"]: r for r in rows}
    out["reach_big1"] = by_id.get("big1 [big] 1M", {}).get("availability")
    out["reach_small1"] = by_id.get("small1 [small] 262K", {}).get("availability")
    ids_only = [r["id"] for r in rows]
    out["dead_sinks"] = ids_only.index("small1 [small] 262K") > ids_only.index("big1 [big] 1M")
    out["reach_summary"] = rp.reach_summary()
    # reach cleaning: a dead streak prunes, a live verdict un-prunes
    rp.PRUNE_STATE.clear(); rp.PRUNED_ACTIVE.clear()
    out["clean_no_prune_streak1"] = rp._apply_reach_verdict("small1", 404)
    rp._apply_reach_verdict("small1", 404)                      # streak 2
    out["clean_pruned_at_streak2"] = "small1" in rp.PRUNED_ACTIVE
    out["clean_roster_without"] = ("small1 [small] 262K" not in
        [r["id"] for r in json.loads(rp.union_models_response())["data"]])
    out["clean_unprune_on_200"] = rp._apply_reach_verdict("small1", 200)
    out["clean_back_in_active"] = "small1" not in rp.PRUNED_ACTIVE
    out["clean_back_in_roster"] = ("small1 [small] 262K" in
        [r["id"] for r in json.loads(rp.union_models_response())["data"]])
    rp.PRUNE_STATE.clear(); rp.PRUNED_ACTIVE.clear()
    rp._apply_reach_verdict("big1", 502); rp._apply_reach_verdict("big1", 502)
    out["clean_5xx_never_prunes"] = "big1" not in rp.PRUNED_ACTIVE
    # B1: the /v1 strip is per hop (the fixture's /strip lane ends in /v1)
    out["hop_raw_rest"] = rp.resolve_upstream("/strip/v1/chat/completions")[1]
    out["hop_rest_strip"] = rp._hop_rest("strip", "/v1/chat/completions")
    out["hop_rest_v1"] = rp._hop_rest("big", "/v1/chat/completions")
    out["hop_rest_strip_models"] = rp._hop_rest("strip", "/v1/models")
    out["hop_rest_v1_models"] = rp._hop_rest("big", "/v1/models")
    out["hop_rest_plain"] = rp._hop_rest("big", "/chat/completions")
    # S2: the escalating dead re-check ladder (300s base, x2 per consecutive
    # dead past the prune threshold, capped at 1h)
    out["dead_gate"] = [rp._dead_gate(s) for s in (2, 3, 4, 5, 6, 7, 0)]
except Exception as e:
    out["reach_error"] = str(e)[:120]

# RT13: the client body read is bounded. Drive _forward with a fake
# handler; the refusal must fire BEFORE rfile.read is ever called, and a
# bounded body must read exactly its declared length. Outside the try
# above on purpose: a defect here must crash the runner loudly, not
# dissolve into reach_error.
import io as _io, email as _email, contextlib as _ctxlib
class _SpyBody:
    def __init__(self, data=b""):
        self._buf = _io.BytesIO(data)
        self.calls = []
    def read(self, n=-1):
        self.calls.append(n)
        return self._buf.read(n)

def _rt13(cl, body=b"", method="GET"):
    h = rp.Handler.__new__(rp.Handler)
    msg = _email.message.Message()
    if cl is not None:
        msg["Content-Length"] = cl
    h.headers = msg
    h.rfile = _SpyBody(body)
    h.path = "/v1/models"          # served locally — no upstream
    relayed = []
    h._relay = lambda status, payload, hdrs: relayed.append((status, payload))
    sink = _io.StringIO()          # capture the named-refusal print: it is
    with _ctxlib.redirect_stdout(sink):   # evidence, and must not pollute
        h._forward(method)                # the runner's JSON stdout
    return h.rfile.calls, relayed, sink.getvalue()

calls, relayed, named = _rt13(str(rp.MAX_REQUEST_BYTES + 1))
out["rt13_cap"] = (calls,
                   relayed[0][0] if relayed else None,
                   json.loads(relayed[0][1])["error"]["type"] if relayed else None,
                   "request body refused" in named)
calls, relayed, named = _rt13("-1")     # read(-1) reads until EOF = unbounded
out["rt13_neg"] = (calls, relayed[0][0] if relayed else None,
                   "request body refused" in named)
calls, relayed, named = _rt13("garbage")
out["rt13_garbage"] = (calls, relayed[0][0] if relayed else None,
                       "request body refused" in named)
calls, relayed, named = _rt13("5", b"hello")
out["rt13_pass"] = (calls, relayed[0][0] if relayed else None, named)
print(json.dumps(out))
'''

def run_case(td):
    env = dict(os.environ,
               REDACT_CATALOG=str(pathlib.Path(td) / "catalog.json"),
               REDACT_ROUTES=str(pathlib.Path(td) / "routes.json"),
               REDACT_RULES=str(pathlib.Path(td) / "rules.json"),
               REDACT_DISCOVERED=str(pathlib.Path(td) / "discovered.json"),
               REDACT_PRUNE_STATE=str(pathlib.Path(td) / "prune_state.json"),
               REDACT_DOTENV=str(pathlib.Path(td) / "no.env"),
               REDACT_AUDIT=str(pathlib.Path(td) / "audit.jsonl"),
               REDSRC=home if False else str(pathlib.Path(os.environ["REDSRC"])) if "REDSRC" in os.environ else str(pathlib.Path.home() / ".redact-proxy"),
               REDACT_LISTEN="127.0.0.1:0",
               REDACT_UPSTREAM="https://default.example")
    r = subprocess.run([sys.executable, "-c", RUNNER],
                       capture_output=True, text=True, env=env)
    if r.returncode != 0:
        print(f"RUNNER FAIL:", r.stderr[-1800:])
        sys.exit(1)
    return json.loads(r.stdout.strip())

fails = []
def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")

with tempfile.TemporaryDirectory() as td:
    for name, obj in FIXTURES.items():
        (pathlib.Path(td) / name).write_text(json.dumps(obj, indent=1))

    # ---- F1: real models chain to self + same-model mirrors only ----
    g = run_case(td)
    # big1 (1M) — live mirror in, stale mirror OUT (guard), small1/equal1 OUT
    check("big1 chain = self + guarded mirrors", g["big1"][0],
          [["big1", "big"], ["mirror/big1", "mirror"]])
    # small1 (262K): equal1 shares the ctx but is a DIFFERENT model — no hop
    check("small1 chain = self only", g["small1"][0],
          [["small1", "small"]])
    # unknown1 (DEFAULT): no mirrors, NO alternates — hopping does not exist
    check("unknown1 chain = self only", g["unknown1"][0],
          [["unknown1", "zeta"]])
    # G2 proof: mirror resolves via the shared id's live capture, stale pin wins for the stale mirror
    check("mirror ctx via shared id", g["mirror_ctx"], 1048576)
    check("stale mirror ctx pin wins", g["stale_mirror_ctx"], 262144)
    # F3: pruned primary -> empty chain + caller flag; roster excludes it
    check("pruned primary chain", (g["pruned_primary"][0], g["pruned_primary"][1]),
          ([], "small1"))
    check("roster excludes pruned", "small1 [small] 262K" in g["roster_ids"], False)
    check("roster keeps others", "big1 [big] 1M" in g["roster_ids"], True)
    mrow = [v for k, v in g["roster_ctx"].items() if k.startswith("mirror/big1 [mirror]")]
    check("roster mirror ctx via shared id", mrow, [1048576])
    # aliased-pin prune semantics: served via upstream id, real miss counted once
    check("aliased pin served via upstream id", g["aliased_pin_missing"], 0)
    check("aliased pin not pruned on upstream sighting", g["aliased_pin_pruned"], False)
    check("aliased pin real miss counted once", g["aliased_pin_missing_after_real_miss"], 1)
    # F4
    check("413 not a failover status", g["statuses_413"], False)
    # ctx_source contract: a guess never masquerades as a report
    check("DEFAULT is the 32768 floor", g["default_floor"], 32768)
    urow = [k for k in g["roster_src"] if k.startswith("unknown1 [zeta]")]
    check("unknown1 ctx_source=default", g["roster_src"].get(urow[0]), "default")
    mrow_src = [v for k, v in g["roster_src"].items() if k.startswith("mirror/big1 [mirror]")]
    check("mirror ctx_source=inherited", mrow_src, ["inherited"])
    brow = [v for k, v in g["roster_src"].items() if k.startswith("big1 [big]")]
    check("pin ctx_source=pin", brow, ["pin"])

    # ---- reach: the per-model availability annotations ----
    check("reach ok annotated", g["reach_big1"], "ok")
    check("reach dead annotated", g["reach_small1"], "dead")
    check("dead model sinks below the live", g["dead_sinks"], True)
    check("reach summary counts", (g["reach_summary"]["ok"], g["reach_summary"]["dead"]),
          (1, 1))

    # ---- reach cleaning: the stale positions leave the fleet ----
    check("the streak-1 dead does not prune", g["clean_no_prune_streak1"], False)
    check("the streak-2 dead prunes", g["clean_pruned_at_streak2"], True)
    check("the pruned position left the roster", g["clean_roster_without"], True)
    check("the 200 un-prunes", g["clean_unprune_on_200"], True)
    check("the recovered left PRUNED_ACTIVE", g["clean_back_in_active"], True)
    check("the recovered back on the roster", g["clean_back_in_roster"], True)
    check("the transient 5xx never prunes", g["clean_5xx_never_prunes"], True)


    # ---- F2: hoppers — the only model hopping ----
    h = g   # the out dict: hop256/hop1m/hoploose inside
    # 256K floor: big1(1M) + equal1(1M) in; small1(262K) in; unknown1(DEFAULT
    # 32768) OUT — a model with an unknown window cannot stand in for a
    # known larger one; whisper = supplementary, OUT; mirrors: mirror/big1
    # (upstream big1, 1M served) in, mirror-stale (262K pin) OUT.
    ids256 = [m for m, _ in h["hop256"][0]]
    check("256K-hopper has big1", "big1" in ids256, True)
    check("256K-hopper has equal1", "equal1" in ids256, True)
    check("256K-hopper has small1", "small1" in ids256, True)
    check("256K-hopper has mirror/big1", "mirror/big1" in ids256, True)
    check("256K-hopper: stale mirror IN (served 262144 = floor)",
          "mirror-stale/big1" in ids256, True)
    check("256K-hopper: unknown1 OUT (unknown window)", "unknown1" in ids256, False)
    check("256K-hopper: whisper OUT (supplementary)", "whisper-small" in ids256, False)
    check("256K-hopper: no hoppers in pool", any(x.endswith("-hopper") for x in ids256), False)
    # 1M floor: only big1(1M) and equal1(1M)
    ids1m = [m for m, _ in g["hop1m"][0]]
    check("1M-hopper has big1", "big1" in ids1m, True)
    check("1M-hopper has equal1", "equal1" in ids1m, True)
    check("1M-hopper: small1 OUT (262K < 1M)", "small1" in ids1m, False)
    # loose: everything fits the tiny request, hoppers/supplementary excluded
    idsloose = [m for m, _ in g["hoploose"][0]]
    check("loose has big1", "big1" in idsloose, True)
    check("loose has small1", "small1" in idsloose, True)
    check("loose has unknown1", "unknown1" in idsloose, True)
    check("loose: whisper OUT (supplementary)", "whisper-small" in idsloose, False)
    check("loose: no hoppers in pool", any(x.endswith("-hopper") for x in idsloose), False)
    # hoppers present in the roster with the [hop] tag
    check("hoppers listed with [hop] tag",
          [k for k in g["hoppers_in_roster"] if k.startswith("256K-hopper [hop]")],
          ["256K-hopper [hop]"])

    # ---- B1 regression: the /v1 strip is PER HOP, not baked into rest ----
    # resolve_upstream returns the raw rest; _hop_rest strips it exactly
    # for STRIP_V1 lanes. A STRIP_V1 primary must not hand its stripped
    # rest to a /v1 lane (the hop URL was wrong by the API prefix).
    check("strip lane keeps the /v1 prefix in raw rest",
          g["hop_raw_rest"], "/v1/chat/completions")
    check("strip lane hop rest", g["hop_rest_strip"], "/chat/completions")
    check("v1 lane hop rest", g["hop_rest_v1"], "/v1/chat/completions")
    check("strip lane models rest", g["hop_rest_strip_models"], "/models")
    check("non-strip lane models rest", g["hop_rest_v1_models"], "/v1/models")
    check("plain path untouched", g["hop_rest_plain"], "/chat/completions")
    # S2: the ladder — 300s at the prune threshold, doubling, 1h cap, and
    # a model with no dead history is not a dead-suspect at all (gate 300
    # is irrelevant: the caller gates on REACH_TTL for streak 0)
    check("dead gate ladder",
          g["dead_gate"], [300, 600, 1200, 2400, 3600, 3600, 300])

    # ---- RT13: the client body read is bounded (wants are JSON-shaped:
    # the runner round-trips through json.dumps, tuples arrive as lists) ----
    check("RT13 over-cap: no read, named 413 + refusal logged", g["rt13_cap"],
          [[], 413, "redactproxy_request_too_large", True])
    check("RT13 negative CL: no read, named 413", g["rt13_neg"],
          [[], 413, True])
    check("RT13 garbage CL: no read, named 413", g["rt13_garbage"],
          [[], 413, True])
    check("RT13 bounded body reads exactly its length, serves locally",
          g["rt13_pass"], [[5], 200, ""])

if fails:
    print("GUARD FAIL")
    for f in fails:
        print("  ", f)
    sys.exit(1)
print("GUARD PASS: real-model mirrors-only chains, hopper tiers (256K/1M/loose),")
print("prune, roster, mirror-ctx, 413, ctx_source, RT13 body cap — all as contracted")
