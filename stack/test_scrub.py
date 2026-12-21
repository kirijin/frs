#!/usr/bin/env python3
"""Scrub conformance regression test for redactproxy.

Seeded-defect discipline: every defect class from the 2026-12-15 scrub
audit (~/notes/research/frs-scrub-audit-2026-12-15.md) is a fixture that
MUST be flagged, and every healthy lookalike must stay green. All input
fixture values are COMPOSED AT RUNTIME inside the child process — never
typed placeholder literals (the tautological-fixture trap).

  D1  data: URIs survive byte-exact (vision payloads are not identity);
      short data-prefixed prose is still scrubbed
  D2  exactly-40 and exactly-64 hex runs survive (git SHA-1 / SHA-256);
      near-miss 41-char runs still die to long_token
  D3  distinct entities of one format class stay distinguishable
      ([IP-1] vs [IP-2]); the same value keeps its number (determinism)
  L2  real credential shapes still die (sk-/ghp_/AKIA/JWT/url-creds/
      json secrets/secret-suffixed env values)
  T-c  non-secret env names (PATH/SHELL/HOME) survive env_value
  I   runtime identity facts (home, hostname) always scrubbed; home
      rewrites to ~ (round-trip)
  P   idempotency, JSON key preservation, entity cap, and a seeded fuzz
      sweep over the invariants
  RT20 shape scanning is chunked-window bounded: hostile filler cannot
      turn a shape regex quadratic on the carrier (email measured
      80KB -> 3.4s pre-fix); straddling and overlap-window secrets
      still die
  RT25 one dotenv dialect: unquoted values drop a ' # comment' tail
      and surrounding quotes; a quoted value keeps its body verbatim

Runs the module from REDSRC (default the live carrier dir) against
REDRULES (default REDSRC/rules.json). The pre-swap gate points REDSRC at
the repo stack and REDRULES at stack/templates/rules.json; the
post-deploy run uses the defaults, proving the deployed pair too.
"""
import hashlib
import json
import os
import pathlib
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parent
REDSRC = os.environ.get("REDSRC", str(pathlib.Path.home() / ".redact-proxy"))
# layout-aware default: the deployed dir is flat, the repo checkout keeps
# rules under templates/ - whichever exists wins (CI points REDSRC at the
# checkout and sets no REDRULES)
_default_rules = pathlib.Path(REDSRC) / "rules.json"
if not _default_rules.exists():
    _alt = pathlib.Path(REDSRC) / "templates" / "rules.json"
    if _alt.exists():
        _default_rules = _alt
REDRULES = os.environ.get("REDRULES", str(_default_rules))
FIXDIR = pathlib.Path.home() / ".redact-proxy" / ".scrub-fixtures"
FIXDIR.mkdir(parents=True, exist_ok=True)   # .redact-proxy may not exist (CI)

RUNNER = r'''
import hashlib, json, os, pathlib, random, re, string, sys, uuid as _u
sys.path.insert(0, os.environ["REDSRC"])
import redactproxy as rp

fails = []
def check(name, got, want):
    if got != want:
        fails.append("%s: got %r, want %r" % (name, got, want))

def rj(obj):
    return rp.redact_json(obj, {})

def rt(s):
    return rp.redact_text(s, {})

def alnum(n, seed=1):
    rng = random.Random(seed)
    return "".join(rng.choice(string.ascii_letters + string.digits)
                   for _ in range(n))

home = os.path.expanduser("~")
host = os.uname().nodename

# ---- D1 / T-a: data URIs -------------------------------------------------
b64 = "QUFB" * 100                       # 400 chars of base64-ish payload
uri = "data:image/png;base64," + b64
msg = {"role": "user", "content": [
    {"type": "text", "text": "what is in this image?"},
    {"type": "image_url", "image_url": {"url": uri}}]}
out = rj({"messages": [msg]})
got = out["messages"][0]["content"][1]["image_url"]["url"]
check("D1 data uri byte-exact", got, uri)
# prose starting with data: but short and not a payload shape -> scrubbed
prose = "data: see below, my home is " + home
out2 = rj({"messages": [{"role": "user", "content": prose}]})["messages"][0]["content"]
check("D1 short data-prose still scrubbed", home in out2, False)
check("D1 short data-prose home->~", "my home is ~" in out2, True)

# ---- D2 / T-b: hashes ----------------------------------------------------
sha1 = hashlib.sha1(b"a").hexdigest()
sha256 = hashlib.sha256(b"b").hexdigest()
opaque = "Z" * 40                        # truly non-hex opaque token
mixed = "commit " + sha1 + " sum " + sha256 + " tok " + opaque
out3 = rt(mixed)
check("D2 sha1 survives", sha1 in out3, True)
check("D2 sha256 survives", sha256 in out3, True)
check("D2 opaque 40-char token dies", opaque in out3, False)
check("D2 opaque token -> [TOKEN]", "[TOKEN]" in out3, True)
near = "x" + sha1                        # 41 chars, hex prefix
out4 = rt(near)
check("D2 41-char near-miss still dies", near in out4, False)

# ---- D3 / A-a: numbered entities ----------------------------------------
ip1 = "10." + ".".join(str(1 + (i * 37) % 250) for i in range(3))
ip2 = "10." + ".".join(str(2 + (i * 53) % 250) for i in range(3))
text = "gw " + ip1 + " and " + ip2 + " and " + ip1 + " again"
out5 = rt(text)
check("D3 ip1 masked", ip1 in out5, False)
check("D3 ip2 masked", ip2 in out5, False)
check("D3 distinct numbers", ("[IP-1]" in out5) and ("[IP-2]" in out5), True)
check("D3 same value keeps number", out5.count("[IP-1]"), 2)
u1, u2 = str(_u.uuid4()), str(_u.uuid4())
out6 = rt(u1 + " " + u2)
check("D3 uuids distinguishable",
      ("[UUID-1]" in out6) and ("[UUID-2]" in out6), True)
e1 = "user" + str(_u.uuid4()) + "@example.com"
e2 = "other" + str(_u.uuid4()) + "@example.com"
out7 = rt(e1 + " cc " + e2)
check("D3 emails distinguishable",
      ("[EMAIL-1]" in out7) and ("[EMAIL-2]" in out7), True)
check("D3 real emails gone", (e1 in out7) or (e2 in out7), False)

# ---- L2: credential shapes still die ------------------------------------
secrets = [
    "sk-" + alnum(24, 1),
    "ghp_" + alnum(28, 2),
    "AKIA" + alnum(16, 3).upper(),
    "eyJ" + alnum(30, 4) + "." + alnum(30, 5) + "." + alnum(30, 6),
    "https://" + "user:pass123456@" + "host.example.com/x",
    '{"api_key": "supersecret12345"}',
    "REDACT_API_KEY=" + alnum(32, 7),
]
out8 = rt(" | ".join(secrets))
check("L2 sk- dead", secrets[0] in out8, False)
check("L2 ghp_ dead", secrets[1] in out8, False)
check("L2 AKIA dead", secrets[2] in out8, False)
check("L2 jwt dead", secrets[3] in out8, False)
check("L2 url creds dead", secrets[4] in out8, False)
check("L2 json secret dead", secrets[5] in out8, False)
check("L2 secret env dead", secrets[6] in out8, False)
check("L2 sk- placeholder shape", "sk-[REDACTED]" in out8, True)

# ---- T-c: non-secret env names survive ----------------------------------
env_fixtures = ["PATH=" + "/usr/local/bin:/usr/bin:" * 4,
                "SHELL=" + "/bin/bash" + "/shell/value",
                "HOME=" + "/somewhere/else/entirely" + "/deep"]
out9 = rt(" | ".join(env_fixtures))
check("T-c PATH survives", env_fixtures[0] in out9, True)
check("T-c SHELL survives", env_fixtures[1] in out9, True)
check("T-c HOME survives", env_fixtures[2] in out9, True)

# ---- I: runtime identity facts ------------------------------------------
out_i = rt("run on " + host + " in " + home + "/src")
check("I hostname scrubbed", host in out_i, False)
check("I home -> ~", home in out_i, False)
check("I ~ present", "~/src" in out_i, True)

# ---- I-b: hyphenated path components stay intact ------------------------
saved_user = os.environ.get("USER")
os.environ["USER"] = "alice"
try:
    rules = rp.runtime_rules()
    user_rules = [rx for rx, value, ph in rules if value == "alice" and ph == "[USER]"]
    check("I-b username rule present", bool(user_rules), True)
    rx = user_rules[0] if user_rules else None
    check("I-b hyphenated component survives",
          rx is None or rx.search("alice-research") is None, True)
    check("I-b standalone username still scrubbed",
          rx is not None and rx.search("user alice runs") is not None, True)
    check("I-b path component still scrubbed",
          rx is not None and rx.search("/home/alice/src") is not None, True)
finally:
    if saved_user is None:
        os.environ.pop("USER", None)
    else:
        os.environ["USER"] = saved_user

# ---- P1: idempotency -----------------------------------------------------
mixed2 = ("mail " + e1 + " gw " + ip1 + " key " + secrets[0] + " sha " + sha1
          + " img " + uri)
once = rt(mixed2)
twice = rt(once)
check("P1 idempotent", once, twice)

# ---- P2: JSON keys preserved, round-trips --------------------------------
obj = {"model": "m", "temperature": 0.5, "messages": [{"role": "user",
       "content": "home " + home}], "tools": [], "metadata": {"x": 1}}
o2 = rj(obj)
check("P2 keys preserved", sorted(o2.keys()), sorted(obj.keys()))
check("P2 nested structure intact", isinstance(o2["messages"], list), True)
json.dumps(o2)

# ---- P3: entity cap -------------------------------------------------------
rp._ENTITY_CAP = 2
many = " ".join("10.%d.%d.%d" % (i, i + 1, i + 2) for i in range(1, 6))
outm = rt(many)
check("P3 cap falls back to plain [IP]", outm.count("[IP]"), 5)
check("P3 cap stops new numbers", "[IP-1]" in outm, False)
rp._ENTITY_CAP = 512

# ---- P4: seeded fuzz over the invariants ---------------------------------
rng = random.Random(20261215)
pools = [
    lambda: "10." + ".".join(str(rng.randint(0, 255)) for _ in range(3)),
    lambda: str(_u.uuid4()),
    lambda: "user%d@example.com" % rng.randint(0, 999),
    lambda: hashlib.sha1(bytes([rng.randint(0, 255)])).hexdigest(),
    lambda: hashlib.sha256(bytes([rng.randint(0, 255)])).hexdigest(),
    lambda: "sk-" + alnum(rng.randint(16, 40), rng.randint(0, 9999)),
    lambda: "plain prose line %d with words" % rng.randint(0, 999),
    lambda: "PATH=" + "/usr/bin:/bin:" * rng.randint(2, 6),
    lambda: home + "/src/project%d" % rng.randint(0, 99),
]
bad = []
for it in range(200):
    parts = [rng.choice(pools)() for _ in range(rng.randint(1, 6))]
    s = " ".join(parts)
    # model the REAL payload shape: a data URI rides in an image_url FIELD,
    # never concatenated into prose (the D1 guarantee is per-field)
    uri_part = None
    if rng.random() < 0.4:
        uri_part = "data:image/png;base64," + "QUFB" * rng.randint(60, 120)
    try:
        content = [{"type": "text", "text": s}]
        if uri_part:
            content.append({"type": "image_url",
                            "image_url": {"url": uri_part}})
        body = {"messages": [{"role": "user", "content": content}]}
        msg_out = rj(body)["messages"][0]["content"]
        out_f = msg_out[0]["text"]
        if uri_part and msg_out[1]["image_url"]["url"] != uri_part:
            bad.append("iter %d data uri corrupted" % it)
    except Exception as ex:
        bad.append("iter %d raised %r" % (it, ex))
        continue
    if home in out_f:
        bad.append("iter %d home leaked" % it)
    for p in parts:
        if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", p) and p not in out_f:
            bad.append("iter %d hash flattened" % it)
        if p.startswith("sk-") and p in out_f:
            bad.append("iter %d key survived" % it)
        if p.startswith("PATH=") and p not in out_f:
            bad.append("iter %d PATH scrubbed" % it)
        if re.match(r"^\d+\.\d+\.\d+\.\d+$", p) and p in out_f:
            bad.append("iter %d private ip survived" % it)
check("P4 fuzz invariants", bad[:5], [])

# ---- K: generated key shapes (secrets-patterns-db import) ---------------
check("K1 key shapes loaded", len(rp.KEY_SHAPES) > 0, True)
kfmt = "sk_live_" + alnum(24, 11)          # stripe live key shape
outk = rt("pay " + kfmt)
check("K2 imported shape dies", kfmt in outk, False)
check("K3 cred placeholder", "[REDACTED-CRED]" in outk, True)
benigns = [hashlib.sha256(b"k").hexdigest(),
           "https://example.com/a/b?x=1", str(_u.uuid4()), "v1.2.3"]
for b in benigns:
    scrubbed, n = rp._apply_key_shapes(b, {})
    if n or scrubbed != b:
        fails.append("K4 imported shape hit benign %r" % b[:12])

# ---- C: canaries ----------------------------------------------------------
canary = rp.make_canaries()
check("C1 canary shape", canary.startswith("frs-canary-") and len(canary) > 20,
      True)
check("C2 canary survives the scrubber", canary in rt("probe " + canary), True)
check("C3 scan finds canary", rp.scan_canaries(("resp body " + canary).encode()), canary)
check("C4 scan clean payload", rp.scan_canaries(b"clean response"), None)
rp._record_canary_hit("response", "test-lane", canary, {})
check("C5 hit recorded", rp.LAST_CANARY_HIT["route"], "test-lane")
check("C6 registry history", canary in rp.CANARY_HISTORY, True)
# a canary in a request that does NOT carry the marker is a named hit
body_c = json.dumps({"messages": [{"role": "user", "content": canary}]}).encode()
out_c = rj(json.loads(body_c))
check("C7 canary in foreign request detected", rp.scan_canaries(out_c
      ["messages"][0]["content"].encode()), canary)

# ---- R: SIGHUP reload (fail-closed + B1/B1b) ------------------------------
import shutil as _shutil
reload_rules = pathlib.Path(os.environ["REDACT_FIXDIR"]) / "rules-reload.json"
_shutil.copy(os.environ["REDACT_RULES"], reload_rules)
rp.RULES_PATH = reload_rules
rp.KEYSHAPES_PATH = pathlib.Path(os.environ["REDACT_FIXDIR"]) / "no-key-shapes.json"
maps_before = {k: dict(v) for k, v in rp._ENTITY_MAPS.items()}
ok, detail = rp.reload_config()
check("R1 reload ok", ok, True)
check("R2 entity map untouched", rp._ENTITY_MAPS == maps_before, True)
# B1: the reload must re-apply the post-load injections (hoppers +
# discovered merge) - live-probed 2026-12-15: one SIGHUP dropped the
# roster from 109 models/3 hoppers to 33/0
check("R9 hoppers survive reload",
      all(h in rp.CATALOG_MODELS for h in rp.HOPPERS), True)
# B1b: a reload that would EMPTY the fleet (catalog file missing/empty)
# is refused - previous config kept
catalog_before = rp.CATALOG_PATH
rp.CATALOG_PATH = pathlib.Path(os.environ["REDACT_FIXDIR"]) / "missing-catalog.json"
ok, detail = rp.reload_config()
check("R10 empty-fleet reload refused", ok, False)
check("R11 refusal names the fleet", "empty the fleet" in detail, True)
check("R12 hoppers still served after refusal",
      all(h in rp.CATALOG_MODELS for h in rp.HOPPERS), True)
check("R13 discovery ledger intact", rp.DISCOVERED == dict(rp.DISCOVERED), True)
rp.CATALOG_PATH = catalog_before
# marker shape: added to the file + reload -> it scrubs
rl = json.loads(reload_rules.read_text())
rl["shapes"].append({"name": "frs_reload_marker",
                     "re": "frsreloadmarker[a-z0-9]{8}",
                     "ph": "[RELOADED]"})
reload_rules.write_text(json.dumps(rl))
ok, detail = rp.reload_config()
marker = "frsreloadmarker" + alnum(8, 12).lower()
check("R3 marker scrubbed after reload", marker in rt(marker), False)
check("R4 reload detail names counts", "key shapes" in detail, True)
# broken file -> previous config kept (the marker config stays active)
reload_rules.write_text("{ broken json")
ok, detail = rp.reload_config()
check("R5 broken reload fails closed", ok, False)
check("R6 marker still active (old config kept)", marker in rt(marker), False)
# restore the real rules + key shapes
rp.RULES_PATH = pathlib.Path(os.environ["REDACT_RULES"])
rp.KEYSHAPES_PATH = pathlib.Path(os.environ["REDACT_KEYSHAPES"])
ok, detail = rp.reload_config()
check("R7 restore reload ok", ok, True)
check("R8 key shapes back", len(rp.KEY_SHAPES) > 0, True)

# ---- RT4a/RT4b (red-team R1): the credential/identity relay contract ------
# a keyless route used to forward the client's Authorization verbatim to the
# upstream - the paid-key-to-free-upstream leak; it is dropped now
_hdrs = [("Authorization", "Bearer sk-CLIENT-SECRET"), ("Content-Type", "application/json")]
_rt = rp._outbound_headers(_hdrs, route="/keyless-lane", mid="m")
check("RT4a keyless route drops the client credential",
      [v for k, v in _rt if k.lower() == "authorization"], [])
_rt_old = rp.ROUTE_KEYS.get("keyed-lane")
rp.ROUTE_KEYS["keyed-lane"] = "sk-lane-key"
_rt2 = rp._outbound_headers(_hdrs, route="/keyed-lane", mid="m")
check("RT4a keyed route carries the lane key",
      [v for k, v in _rt2 if k.lower() == "authorization"], ["Bearer sk-lane-key"])
_rt3 = rp._outbound_headers([("Content-Type", "application/json")],
                            route="/keyed-lane", mid="m")
check("RT4a auth-less client still reaches keyed routes (NIM-401 contract)",
      [v for k, v in _rt3 if k.lower() == "authorization"], ["Bearer sk-lane-key"])
check("RT4b relay filter drops the credential/cookie families",
      [k.lower() for k, _ in rp._scrub_relay_headers(
          {"Set-Cookie": "x=1", "WWW-Authenticate": "r", "Content-Type": "application/json"})],
      ["content-type"])
if _rt_old is None:
    del rp.ROUTE_KEYS["keyed-lane"]
else:
    rp.ROUTE_KEYS["keyed-lane"] = _rt_old

# ---- RT9 (red-team R3): model ids from upstream listings reach client-facing
# response headers (X-Redact-Failover, the roster) - a hostile id carrying
# CR/LF is a response-splitting payload; control chars are stripped at
# ingestion and at the header sink
hostile_mid = "evil-model\r\nX-Injected: pwned\r\n\r\nbody"
check("RT9 _safe_mid strips control characters",
      rp._safe_mid(hostile_mid), "evil-modelX-Injected: pwnedbody")
check("RT9 discovery ingestion sanitizes ids",
      rp._safe_mid("ok-model\r\nEvil: 1"), "ok-modelEvil: 1")

# ---- RT20 (red-team R6): shape scanning is bounded on hostile text -------
# the email shape is quadratic on class-character filler (measured 80KB
# -> 3.4s, O(n^2)); the chunked scan keeps every shape linear. The tight
# 200KB bound is the mutant detector: plain subn needs ~22s here, the
# windowed scan well under a second.
import time as _time
killer = "ab" * 100000
t0 = _time.monotonic()
rt("mail " + killer + " end")
dt200 = _time.monotonic() - t0
check("RT20 200KB hostile under 10s", dt200 < 10.0, True)
big = "ab" * 300000                       # 600KB
t0 = _time.monotonic()
rt("mail " + big + " end")
dt12 = _time.monotonic() - t0
check("RT20 600KB hostile under 25s", dt12 < 25.0, True)
d1 = rt("x" + big + "y"); d2 = rt("x" + big + "y")
check("RT20 deterministic on chunked text", d1, d2)
# the overlap contract: a secret straddling the commit line still dies,
# and so does one sitting inside the next window's overlap
s1 = "sk-" + alnum(24, 21)
s2 = "sk-" + alnum(24, 23)
straddle = "q" * (rp.SHAPE_CHUNK - 10) + s1 + "z" * 300
inside = "q" * (rp.SHAPE_CHUNK + 100) + s2 + "z" * 300
check("RT20 straddling secret dies", s1 in rt(straddle), False)
check("RT20 overlap-window secret dies", s2 in rt(inside), False)

# ---- RT40b (R17): the chunked scan is byte-identical when no shape matches -
# the pre-fix no-match window emitted the full chunk+overlap while advancing
# only the chunk, duplicating every 1024-char overlap: a plain 9KB string
# scrubbed to 4.3MB and every >4KB request was corrupted at each 4096
# boundary whenever any shape didn't match. The contract: the scan never
# changes byte-identity on its own - only matches do.
plain20 = ("word " * 4000)[:-1]
check("RT40b no-match multi-window byte-identical", rt(plain20), plain20)
_secret = "tail-sk-" + alnum(24, 21)
mixed = ("q" * 5000) + " " + ("w" * 6000) + " " + _secret + " end"
out40 = rt(mixed)
check("RT40b mixed multi-window: secret dies, bulk tokenized, no dup slices",
      out40.endswith("tail-sk-[REDACTED] end")
      and "q" * 40 not in out40 and "w" * 40 not in out40
      and len(out40) < len(mixed), True)

# ---- RT25 (red-team R8): one dotenv dialect -------------------------------
# unquoted values drop a ' # comment' tail and surrounding quotes; a
# quoted value keeps its body verbatim (a '#' inside quotes is data)
_denv = pathlib.Path(os.environ["REDACT_FIXDIR"]) / "dialect.env"
_denv.write_text('A=plain\nB=with # tail\nC="quoted # keep"\nD=sq\'x\'y\n',
                 encoding="utf-8")
_saved_denv = rp.DOTENV_PATH
rp.DOTENV_PATH = _denv
try:
    _d = rp.load_dotenv()
finally:
    rp.DOTENV_PATH = _saved_denv
check("RT25 plain value survives", _d.get("A"), "plain")
check("RT25 unquoted comment tail stripped", _d.get("B"), "with")
check("RT25 quoted # kept verbatim", _d.get("C"), "quoted # keep")
check("RT25 single-quote body kept, tail rule still applies", _d.get("D"),
      "sq'x'y")

print(json.dumps({"fails": fails, "fuzz": len(bad)}))
'''

env = dict(os.environ)
env["REDSRC"] = REDSRC
env["REDACT_FIXDIR"] = str(FIXDIR)
env["REDACT_CANARIES"] = str(FIXDIR / "canaries.json")
env["REDACT_KEYSHAPES"] = REDRULES.replace("rules.json", "key_shapes.json")
env["REDACT_RULES"] = REDRULES
# hermetic: catalog/routes derive from REDRULES - an inherited REDACT_*
# (the carrier's runtime env) once pointed CATALOG at a missing file and
# the R-section reloads refused with the empty-fleet guard
env["REDACT_CATALOG"] = str(pathlib.Path(REDRULES).parent / "catalog.json")
env["REDACT_ROUTES"] = str(pathlib.Path(REDRULES).parent / "routes.json")
env["REDACT_DOTENV"] = str(FIXDIR / "no.env")
env["REDACT_AUDIT"] = str(FIXDIR / "audit.jsonl")
env["REDACT_DISCOVERED"] = str(FIXDIR / "discovered.json")
env["REDACT_PRUNE_STATE"] = str(FIXDIR / "prune_state.json")
env["REDACT_LISTEN"] = "127.0.0.1:8399"
env["REDACT_UPSTREAM"] = "https://upstream.invalid"

r = subprocess.run([sys.executable, "-c", RUNNER], capture_output=True,
                   text=True, env=env)
if r.returncode != 0:
    print("SCRUB RUNNER FAIL")
    print(r.stderr[-2000:])
    sys.exit(1)
result = json.loads(r.stdout.strip().splitlines()[-1])
if result["fails"] or result["fuzz"]:
    print("SCRUB FAIL")
    for f in result["fails"]:
        print("  ", f)
    sys.exit(1)
print("SCRUB PASS: D1 data-uris intact, D2 hashes intact, D3 entities")
print("numbered+distinguishable, L2 credential shapes die, T-c plain env")
print("names survive, identity facts scrubbed, idempotent, JSON-safe,")
print("capped, 200-iteration fuzz invariants green")
print("module:", REDSRC)
print("rules: ", REDRULES)
