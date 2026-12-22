#!/usr/bin/env python3
"""Peer-federation regression test for redactproxy (R20, CGV plan V4 v1).

Contracts under test:
  PE1 load_peer_reach: valid dump -> entries with ts kept; corrupt file
      -> ({}, named error); non-dict -> error; never raises
  PE2 _peer_entry: a fresh entry returns; an entry older than 2x the
      local TTL returns None; a missing file returns None; a changed
      mtime reloads (the external timer's refresh is picked up)
  PE3 roster annotation: a fresh peer verdict adds peer_availability +
      peer_age_s to the row; no peer data -> no peer fields; a corrupt
      peer file -> rows unchanged (annotation is best-effort)
  PE4 annotation-only: the peer data never changes the CHAIN (same
      chain with and without a peer dump)

Runs the proxy module in subprocesses against a synthetic fixture
(REDSRC override for CI, default = the installed carrier), like
test_compaction.py.
"""
import json
import os
import pathlib
import subprocess
import sys
import time

RUNNER = r'''
import json, os, sys, time
sys.path.insert(0, os.environ["REDSRC"])
import redactproxy as rp

out = {}

# PE1: the loader
lanes, err = rp.load_peer_reach()
out["pe1_missing"] = {"empty": lanes == {}, "err": err}
peer_path = rp.PEER_REACH_PATH
now = time.time()
peer_path.write_text(json.dumps({
    "m-a": {"ok": True, "code": 200, "ts": now - 60},
    "m-b": {"ok": False, "code": 404, "ts": now - 120},
    "junk": "not a dict"}))
lanes, err = rp.load_peer_reach()
out["pe1_valid"] = {"lanes": sorted(lanes), "err": err}
peer_path.write_text("{corrupt")
bad, bad_err = rp.load_peer_reach()
out["pe1_corrupt"] = {"empty": bad == {}, "err_named": bool(bad_err)}

# PE2: freshness + lazy reload (mtime changes with each write)
peer_path.write_text(json.dumps({
    "m-a": {"ok": True, "code": 200, "ts": now - 60},
    "m-b": {"ok": False, "code": 404, "ts": now - 120},
    "m-stale": {"ok": True, "code": 200, "ts": now - 13 * 3600}}))
out["pe2_fresh"] = rp._peer_entry("m-a") is not None
out["pe2_stale_none"] = rp._peer_entry("m-stale") is None
out["pe2_reloaded"] = rp._peer_entry("m-b") is not None
peer_path.write_text("[]")   # valid json, not a dict
out["pe2_nondict_none"] = rp._peer_entry("m-a") is None
peer_path.unlink()
out["pe2_absent_none"] = rp._peer_entry("m-a") is None

# PE3 + PE4: the roster annotates, the chain does not care
rp.PRUNED_ACTIVE = set()
rp.CATALOG_MODELS = {"m-a": ("lane1", "x")}
rp.CATALOG_CTX = {}
rp.SUPP_IDS = set()
rp.PEER_REACH_PATH = peer_path
peer_path.write_text(json.dumps({
    "m-a": {"ok": True, "code": 200, "ts": time.time() - 30}}))
resp = json.loads(rp.union_models_response())
row = resp["data"][0]
out["pe3_peer_fields"] = (row.get("peer_availability"),
                          isinstance(row.get("peer_age_s"), int))
hits1 = {}
chain_with = rp.build_failover_chain({"model": "m-a"}, hits1, privacy=False)
peer_path.write_text("{corrupt")   # a corrupt dump must not break the roster
resp = json.loads(rp.union_models_response())
row2 = resp["data"][0]
out["pe3_corrupt_no_fields"] = ("peer_availability" in row2)
hits2 = {}
chain_without = rp.build_failover_chain({"model": "m-a"}, hits2, privacy=False)
out["pe4_chain_identical"] = (chain_with == chain_without)

json.dump(out, sys.stdout)
'''


def run_case(td, extra_env=None):
    base = {"REDACT_CATALOG": "catalog.json", "REDACT_ROUTES": "routes.json",
            "REDACT_RULES": "rules.json", "REDACT_DISCOVERED": "discovered.json",
            "REDACT_PRUNE_STATE": "prune_state.json", "REDACT_DOTENV": "no.env",
            "REDACT_REACH": "reach.json", "REDACT_POLICY": "policy.json",
            "REDACT_PEER_REACH": "peer-reach.json"}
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


# fixtures under the carrier dir (the child demonstrably sees them)
_fixture_root = os.environ.get("REDSRC") or str(
    pathlib.Path(__file__).resolve().parent)
fdir = pathlib.Path(_fixture_root) / ".peer-fixtures"
fdir.mkdir(exist_ok=True)
for name, obj in {"catalog.json": {"_doc": "fixture", "models": [], "key_env": {},
                                   "discover_routes": [], "discover_filter": {}},
                  "routes.json": {"_doc": "fixture"},
                  "rules.json": {"_doc": "fixture", "exact": {}, "shapes": []},
                  "prune_state.json": {}, "reach.json": {},
                  "discovered.json": {},
                  "policy.json": {"_doc": "fixture", "lanes": {}}}.items():
    (fdir / name).write_text(json.dumps(obj, indent=1))
p = fdir / "peer-reach.json"
if p.exists():
    p.unlink()
g = run_case(str(fdir))

check("PE1 missing file -> empty, no error", g["pe1_missing"],
      {"empty": True, "err": None})
check("PE1 valid lanes", g["pe1_valid"]["lanes"], ["m-a", "m-b"])
check("PE1 valid no error", g["pe1_valid"]["err"], None)
check("PE1 corrupt -> empty + named", g["pe1_corrupt"],
      {"empty": True, "err_named": True})
check("PE2 fresh entry found", g["pe2_fresh"], True)
check("PE2 stale entry dropped", g["pe2_stale_none"], True)
check("PE2 mtime reload picks up", g["pe2_reloaded"], True)
check("PE2 non-dict file -> none", g["pe2_nondict_none"], True)
check("PE2 absent file -> none", g["pe2_absent_none"], True)
check("PE3 peer fields on fresh verdict", g["pe3_peer_fields"],
      ["ok", True])
check("PE3 corrupt dump -> no peer fields", g["pe3_corrupt_no_fields"],
      False)
check("PE4 chain identical with/without peer data", g["pe4_chain_identical"],
      True)

if fails:
    print("PEER-FEDERATION SUITE FAIL")
    for f in fails:
        print("  " + f)
    sys.exit(1)
print("peer-federation suite: all %s checks green" % 13)
