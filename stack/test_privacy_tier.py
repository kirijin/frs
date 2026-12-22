#!/usr/bin/env python3
"""Privacy-tier regression test for redactproxy (R19, CGV plan 1.1).

Contracts under test:
  P1  load_policy: boolean-train lanes kept, non-bool dropped, corrupt
      file -> error + empty (never raises)
  P2  _lane_trains: policy lane -> bool, unknown lane -> None, a
      leading-slash route name is tolerated
  P3  roster annotation: the lane policy fills may_train_on_prompts for
      entries with trains=null; the per-entry value overrides
  P4  chain filter (real model): privacy=True keeps only no-train
      lanes; the primary is filtered like any lane; a surviving mirror
      takes the request; an emptied chain sets privacy_no_lane
  P5  chain unchanged with privacy=False (today's behavior)
  P6  hopper pool filter: the pool narrows the same way
  P7  kill switch constant: PRIVACY_TIER defaults to 1 (the handler
      gates on it; default-on is asserted here, the env override is
      deployment config)
  P8  header hygiene: X-FRS-Privacy never rides to an upstream

Runs the proxy module in subprocesses against a synthetic fixture
(REDSRC override for CI, default = the installed carrier), like
test_compaction.py.
"""
import json
import os
import pathlib
import subprocess
import sys

RUNNER = r'''
import json, os, sys
sys.path.insert(0, os.environ["REDSRC"])
import redactproxy as rp

out = {}

# P1: the policy loader
lanes, err = rp.load_policy()
out["p1_load"] = {"lanes": sorted(lanes), "err": err}
(p, tmp) = rp.POLICY_PATH, rp.POLICY_PATH.with_suffix(".bad.json")
tmp.write_text("{not json at all")
saved = rp.POLICY_PATH
rp.POLICY_PATH = tmp
bad, bad_err = rp.load_policy()
rp.POLICY_PATH = saved
tmp.unlink()
out["p1_corrupt"] = {"empty": bad == {}, "err_named": bool(bad_err)}
rp.POLICY_PATH = saved

# P2: the lane lookup
out["p2_known"] = rp._lane_trains("groq")
out["p2_unknown"] = rp._lane_trains("nope")
out["p2_slash"] = rp._lane_trains("/groq")

# P4-P6: chain filtering (in-memory state; no network)
rp.PRUNED_ACTIVE = set()
rp.POLICY = {"groq": {"trains": False}, "gemini": {"trains": True}}
rp.CATALOG_MODELS = {
    "m-groq": ("groq", "shared-model"),
    "m-gem": ("gemini", "shared-model"),      # same upstream id: a mirror
    "m-unknown": ("unknownlane", "solo"),     # no policy: unknown class
    "loose-hopper": ("hop", "hop"),
}
rp.CATALOG_CTX = {}
rp.SUPP_IDS = set()
hits = {}
chain, primary = rp.build_failover_chain({"model": "m-groq"}, hits, privacy=True)
out["p4_primary_ok"] = [c[0] for c in chain]      # groq primary + no-train mirrors only
out["p4_primary_ok_flag"] = hits.get("privacy_no_lane", False)
hits = {}
chain, primary = rp.build_failover_chain({"model": "m-gem"}, hits, privacy=True)
out["p4_primary_filtered"] = [c[0] for c in chain]  # gemini primary dropped, no no-train mirror
out["p4_primary_filtered_flag"] = hits.get("privacy_no_lane", False)
out["p4_filtered_count"] = hits.get("privacy_filtered", 0)
hits = {}
chain, primary = rp.build_failover_chain({"model": "m-groq"}, hits, privacy=False)
out["p5_off_unchanged"] = [c[0] for c in chain]
hits = {}
chain, primary = rp.build_failover_chain({"model": "m-unknown"}, hits, privacy=True)
out["p4_unknown_excluded"] = [c[0] for c in chain]
out["p4_unknown_flag"] = hits.get("privacy_no_lane", False)
# P6: the hopper pool narrows the same way
hits = {}
chain, primary = rp.build_failover_chain({"model": "loose-hopper"}, hits, privacy=True)
out["p6_pool"] = sorted(c[0] for c in chain)
out["p6_pool_flag"] = hits.get("privacy_no_lane", False)

# P7: the kill-switch constant default
out["p7_default"] = rp.PRIVACY_TIER

# P8: the header never rides upstream
hdrs = [("X-FRS-Privacy", "1"), ("X-Keep", "v"), ("Content-Type", "application/json")]
sent = rp._outbound_headers(hdrs, "/groq", None)
out["p8_names"] = sorted(k.lower() for k, _ in sent)

# P3: the roster annotation (union_models_response over the live state)
rp.POLICY = {"groq": {"trains": False}, "gemini": {"trains": True}}
rp.CATALOG_MODELS = {
    "m-groq": ("groq", "shared-model"),
    "m-gem": ("gemini", "shared-model"),
}
rp.CATALOG_CTX = {}
resp = json.loads(rp.union_models_response())
rows = {r["id"].split(" [")[0]: r for r in resp["data"]}
out["p3_lane_fill"] = rows.get("m-groq", {}).get("may_train_on_prompts")
out["p3_lane_fill_gem"] = rows.get("m-gem", {}).get("may_train_on_prompts")
# the per-entry value (discovery-captured) overrides the lane policy
rp.DISCOVERED = {"m-override": {"route": "groq", "trains": True}}
rp.CATALOG_MODELS = {"m-override": ("groq", "x")}
resp = json.loads(rp.union_models_response())
rows = {r["id"].split(" [")[0]: r for r in resp["data"]}
out["p3_entry_overrides"] = rows.get("m-override", {}).get("may_train_on_prompts")
# and a discovered trains=None (unknown capture) falls back to the lane
rp.DISCOVERED = {"m-override": {"route": "groq", "trains": None}}
resp = json.loads(rp.union_models_response())
rows = {r["id"].split(" [")[0]: r for r in resp["data"]}
out["p3_null_entry_falls_back"] = rows.get("m-override", {}).get("may_train_on_prompts")

# P9 (review F3/F10): the intent parser — variants, opt-outs, kill switch
rp.PRIVACY_TIER = 1
rp.DISCOVERED = {}
rp.CATALOG_MODELS = {"m-groq": ("groq", "x")}
class _H:
    def __init__(self, d): self._d = d
    def get(self, k, default=None): return self._d.get(k, default)
out["p9_exact"] = rp._privacy_requested(_H({"X-FRS-Privacy": "1"}))
out["p9_space"] = rp._privacy_requested(_H({"X-FRS-Privacy": " 1 "}))
out["p9_true"] = rp._privacy_requested(_H({"X-FRS-Privacy": "true"}))
out["p9_absent"] = rp._privacy_requested(_H({}))
out["p9_zero"] = rp._privacy_requested(_H({"X-FRS-Privacy": "0"}))
out["p9_false"] = rp._privacy_requested(_H({"X-FRS-Privacy": "false"}))
saved_tier = rp.PRIVACY_TIER
rp.PRIVACY_TIER = 0
out["p9_killswitch"] = rp._privacy_requested(_H({"X-FRS-Privacy": "1"}))
rp.PRIVACY_TIER = saved_tier

# P10 (review F2): the passthrough lane guard — POST-only, lane-policy key
out["p10_default_blocked"] = rp._privacy_passthrough_blocked(True, "POST", "default")
out["p10_groq_allowed"] = rp._privacy_passthrough_blocked(True, "POST", "groq")
out["p10_gemini_blocked"] = rp._privacy_passthrough_blocked(True, "POST", "gemini")
out["p10_get_passes"] = rp._privacy_passthrough_blocked(True, "GET", "gemini")
out["p10_off_passes"] = rp._privacy_passthrough_blocked(False, "POST", "gemini")

# P11 (review F4): the filter honors the SAME merge the roster shows —
# a per-entry False on a may-train lane SURVIVES, a per-entry True on a
# no-train lane is filtered
rp.PRIVACY_TIER = 1
rp.POLICY = {"groq": {"trains": False}, "gemini": {"trains": True}}
rp.DISCOVERED = {"m-gem": {"route": "gemini", "trains": False}}
rp.CATALOG_MODELS = {
    "m-groq": ("groq", "shared"),
    "m-gem": ("gemini", "shared"),
}
hits = {}
chain, primary = rp.build_failover_chain({"model": "m-gem"}, hits, privacy=True)
out["p11_entry_false_survives"] = [c[0] for c in chain]
rp.DISCOVERED = {"m-groq": {"route": "groq", "trains": True}}
hits = {}
chain, primary = rp.build_failover_chain({"model": "m-groq"}, hits, privacy=True)
out["p11_entry_true_filtered"] = [c[0] for c in chain]
out["p11_flag"] = hits.get("privacy_no_lane", False)
rp.DISCOVERED = {}

json.dump(out, sys.stdout)
'''


def run_case(td, extra_env=None):
    base = {"REDACT_CATALOG": "catalog.json", "REDACT_ROUTES": "routes.json",
            "REDACT_RULES": "rules.json", "REDACT_DISCOVERED": "discovered.json",
            "REDACT_PRUNE_STATE": "prune_state.json", "REDACT_DOTENV": "no.env",
            "REDACT_REACH": "reach.json", "REDACT_POLICY": "policy.json"}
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
fdir = pathlib.Path(_fixture_root) / ".privacy-fixtures"
fdir.mkdir(exist_ok=True)
for name, obj in {"catalog.json": {"_doc": "fixture", "models": [], "key_env": {},
                                   "discover_routes": [], "discover_filter": {}},
                  "routes.json": {"_doc": "fixture"},
                  "rules.json": {"_doc": "fixture", "exact": {}, "shapes": []},
                  "prune_state.json": {}, "reach.json": {},
                  "discovered.json": {}}.items():
    (fdir / name).write_text(json.dumps(obj, indent=1))
# the fixture policy: the deployed-shape lanes
(fdir / "policy.json").write_text(json.dumps({
    "_doc": "fixture", "lanes": {
        "groq": {"trains": False, "source": "fixture"},
        "gemini": {"trains": True, "source": "fixture"},
        "badtype": {"trains": "yes please"}}}, indent=1))
g = run_case(str(fdir))

check("P1 lanes kept", g["p1_load"]["lanes"], ["gemini", "groq"])
check("P1 valid load no error", g["p1_load"]["err"], None)
check("P1 corrupt -> empty", g["p1_corrupt"]["empty"], True)
check("P1 corrupt named", g["p1_corrupt"]["err_named"], True)
check("P2 known lane", g["p2_known"], False)
check("P2 unknown lane", g["p2_unknown"], None)
check("P2 leading slash", g["p2_slash"], False)
check("P4 no-train primary keeps its chain", g["p4_primary_ok"],
      ["m-groq"])
check("P4 no-lane flag unset when chain survives", g["p4_primary_ok_flag"],
      False)
check("P4 train-lane primary filtered", g["p4_primary_filtered"], [])
check("P4 emptied chain flagged", g["p4_primary_filtered_flag"], True)
check("P4 filter count", g["p4_filtered_count"], 1)
check("P5 privacy off = today", g["p5_off_unchanged"], ["m-groq", "m-gem"])
check("P4 unknown lane excluded", g["p4_unknown_excluded"], [])
check("P4 unknown flagged", g["p4_unknown_flag"], True)
check("P6 hopper pool narrowed", g["p6_pool"], ["m-groq"])
check("P6 pool flag unset (survivors)", g["p6_pool_flag"], False)
check("P7 kill-switch default", g["p7_default"], 1)
check("P8 privacy header stripped",
      "x-frs-privacy" in g["p8_names"], False)
check("P8 other headers kept", "x-keep" in g["p8_names"], True)
check("P3 lane policy fills null entry", g["p3_lane_fill"], False)
check("P3 lane policy fills (gemini)", g["p3_lane_fill_gem"], True)
check("P3 per-entry overrides lane", g["p3_entry_overrides"], True)
check("P3 null entry falls back to lane", g["p3_null_entry_falls_back"], False)
# P9
check("P9 exact 1", g["p9_exact"], True)
check("P9 padded 1", g["p9_space"], True)
check("P9 true word", g["p9_true"], True)
check("P9 absent", g["p9_absent"], False)
check("P9 explicit 0", g["p9_zero"], False)
check("P9 explicit false", g["p9_false"], False)
check("P9 kill switch", g["p9_killswitch"], False)
# P10
check("P10 default upstream blocked", g["p10_default_blocked"], True)
check("P10 no-train lane allowed", g["p10_groq_allowed"], False)
check("P10 train lane blocked", g["p10_gemini_blocked"], True)
check("P10 GET passes", g["p10_get_passes"], False)
check("P10 tier off passes", g["p10_off_passes"], False)
# P11
check("P11 entry False survives may-train lane", g["p11_entry_false_survives"],
      ["m-gem", "m-groq"])
check("P11 entry True filtered off no-train lane", g["p11_entry_true_filtered"],
      [])
check("P11 emptied chain flagged", g["p11_flag"], True)

if fails:
    print("PRIVACY-TIER SUITE FAIL")
    for f in fails:
        print("  " + f)
    sys.exit(1)
print("privacy-tier suite: all %s checks green" % 35)
