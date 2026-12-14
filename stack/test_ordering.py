#!/usr/bin/env python3
"""Ordering test for redactproxy.union_models_response — fleet order contract.

Runs the proxy module in a subprocess against a synthetic fixture catalog and
asserts the /v1/models order: supplementary last, then model id (case-insens.),
then provider name — and that the ctx suffix renders in short form (K/M) and
is absent for models with no reported context.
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
        "default_model": "zeta-model",
        "models": [
            {"id": "zeta-model", "route": "zeta", "upstream_model": "zeta-model"},
            {"id": "alpha-model", "route": "alpha", "upstream_model": "alpha-model",
             "context_length": 131072},
            {"id": "whisper-small", "route": "alpha", "upstream_model": "whisper-small"},
            {"id": "Beta-model", "route": "alpha", "upstream_model": "Beta-model",
             "context_length": 1048576},
            {"id": "nolimits-model", "route": "zeta", "upstream_model": "nolimits-model"},
            {"id": "aaa-model", "route": "zeta", "upstream_model": "aaa-model"},
        ],
        "key_env": {},
        "discover_routes": [],
        "supplementary": {"ids": [], "patterns": ["whisper"]},
        "discover_filter": {},
    },
    "routes.json": {"_doc": "fixture", "/alpha": "https://alpha.example",
                    "/zeta": "https://zeta.example"},
    "rules.json": {"_doc": "fixture", "exact": {}, "shapes": []},
}

run_py = r'''
import json, os, sys
# fail loudly when REDSRC does not hold the module — a wrong REDSRC
# otherwise dies as a bare ImportError (rc 2), which reads as a
# collection error, not a regression failure
assert os.path.isfile(os.path.join(os.environ["REDSRC"], "redactproxy.py")), \
    f"REDSRC={os.environ['REDSRC']!r} has no redactproxy.py — point it at the dir containing the module"

sys.path.insert(0, os.environ["REDSRC"])
import redactproxy as rp
# simulate discovery capturing a reported ctx for zeta-model (route zeta)
rp.DISCOVERED["zeta-model"] = {"route": "zeta", "ts": __import__("time").time(), "ctx": 262144}
rp.CATALOG_MODELS.setdefault("zeta-model", ("zeta", "zeta-model"))
payload = json.loads(rp.union_models_response())
order = [d["id"] for d in payload["data"]]
print(json.dumps({"order": order,
                  "ctx_field": {d["id"]: d.get("context_length") for d in payload["data"]}}))
'''

with tempfile.TemporaryDirectory() as td:
    for name, obj in FIXTURES.items():
        (pathlib.Path(td) / name).write_text(json.dumps(obj, indent=1))
    env = dict(os.environ,
               REDACT_CATALOG=os.path.join(td, "catalog.json"),
               REDACT_ROUTES=os.path.join(td, "routes.json"),
               REDACT_RULES=os.path.join(td, "rules.json"),
               REDACT_DISCOVERED=os.path.join(td, "discovered.json"),
               REDACT_DOTENV=os.path.join(td, "no.env"),
               # REDSRC: the module copy to test. Default = the INSTALLED
               # carrier (this is an install gate); CI overrides it to the
               # repo checkout via the REDSRC env var.
               REDSRC=os.environ.get("REDSRC", str(pathlib.Path.home() / ".redact-proxy")),
               REDACT_LISTEN="127.0.0.1:0")
    r = subprocess.run([sys.executable, "-c", run_py], capture_output=True, text=True, env=env)
    if r.returncode != 0:
        print(r.stderr[-1500:])
        sys.exit(1)
    out = json.loads(r.stdout.strip())
    order, ctx_field = out["order"], out["ctx_field"]

expected = [
    "1M-hopper [hop]",                  # hopper pseudo-models sort with the ids
    "256K-hopper [hop]",
    "aaa-model [zeta]",                 # id sort wins over route grouping
    "alpha-model [alpha] 131K",
    "Beta-model [alpha] 1M",
    "loose-hopper [hop]",
    "nolimits-model [zeta]",            # no reported ctx -> suffix absent
    "zeta-model [zeta] 262K",           # discovery-reported -> short form
    "whisper-small [alpha]",            # supplementary -> last, no reported ctx
]
fails = []
for i, (got, want) in enumerate(zip(order, expected)):
    if got != want:
        fails.append(f"position {i}: got {got!r}, want {want!r}")
if len(order) != len(expected):
    fails.append(f"length mismatch: {order}")

if fails:
    print("ORDER FAIL")
    for f in fails:
        print("  ", f)
    print("actual order:", order)
    sys.exit(1)
print("ORDER PASS:", order)
print("ctx fields:", ctx_field)
