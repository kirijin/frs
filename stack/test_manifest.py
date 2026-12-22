#!/usr/bin/env python3
"""Manifest drift-guard (2026-12-15 BMad audit T6).

The gate list and the runtime file set each lived in three places
(AGENTS.md, ci.yml, frsman.py) and drifted silently - the Win/macOS
update shipped the new carrier with the OLD redaction rules because
rules.json/key_shapes.json were missing from the update file list.

This test pins every consumer to stack/manifest.json:
  M1  the manifest carries the canonical five gates
  M2  frsman's run_gates consumes the manifest (mutate the manifest ->
      the consumed list follows; the Demonstration for T6)
  M3  frsman's update ships every runtime + test + template file
  M4  ci.yml compiles every runtime+test file and runs every gate
  M5  the repo tree actually contains every listed file

Run: REDSRC=<stack dir> python3 test_manifest.py
"""
import json
import os
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parent
REDSRC = pathlib.Path(os.environ.get("REDSRC", str(REPO)))
fails = []


def check(name, got, want):
    if got != want:
        fails.append("%s: got %r, want %r" % (name, got, want))


manifest = json.loads((REDSRC / "manifest.json").read_text(encoding="utf-8"))
gates = manifest["gates"]
runtime = manifest["runtime_files"]
tests = manifest["test_files"]
templates = manifest["templates"]

# M1: the canonical gate contract
check("M1 ten gates in order",
      gates, ["test_ordering.py", "test_failover_guard.py",
              "test_compaction.py", "test_agents.py", "test_scrub.py",
              "test_token_economy.py", "test_ledger_pane.py",
              "test_privacy_tier.py", "test_peer_federation.py",
              "test_manifest.py"])

# M2: frsman consumes the manifest (mutation Demonstration: strip a file
# from the manifest copy and run_gates must follow)
sys.path.insert(0, str(REDSRC))
os.environ.setdefault("REDACT_RULES", str(REDSRC / "templates" / "rules.json"))
os.environ.setdefault("REDACT_CATALOG", str(REDSRC / "templates" / "catalog.json"))
os.environ.setdefault("REDACT_ROUTES", str(REDSRC / "templates" / "routes.json"))
os.environ.setdefault("REDACT_DOTENV", str(REDSRC / ".m-no.env"))
os.environ.setdefault("REDACT_DISCOVERED", str(REDSRC / ".m-discovered.json"))
os.environ.setdefault("REDACT_PRUNE_STATE", str(REDSRC / ".m-prune.json"))
os.environ.setdefault("REDACT_AUDIT", str(REDSRC / ".m-audit.jsonl"))
os.environ.setdefault("REDACT_CANARIES", str(REDSRC / ".m-canaries.json"))
os.environ.setdefault("REDACT_KEY_SHAPES", str(REDSRC / "templates" / "key_shapes.json"))
import frsman  # noqa: E402

mut = json.loads(json.dumps(manifest))
mut["gates"] = gates[:-1]                      # drop the last gate
mut_dir = REDSRC / ".manifest-mutant"
mut_dir.mkdir(exist_ok=True)
(mut_dir / "manifest.json").write_text(json.dumps(mut))
lists = frsman._manifest(str(mut_dir))
check("M2 run_gates follows the manifest",
      lists["gates"], mut["gates"])
check("M2b mutant differs from canonical",
      lists["gates"] != gates, True)

# M3: the update flow ships the complete file set (runtime + tests +
# manifest + templates with the rules merge path present in the source)
src = (REDSRC / "frsman.py").read_text()
# the update ships the manifest-driven file set: per-file literals are
# gone by design, so pin the MECHANISM + the merge/refresh semantics
check("M3 update consumes runtime+test lists",
      'm.get("runtime_files"' in src and 'm.get("test_files"' in src, True)
check("M3 update consumes template list", 'm["templates"]' in src, True)
check("M3 update ships manifest.json",
      '"manifest.json"' in src, True)
check("M3 rules merge present", 'live.get("exact", {})' in src, True)
check("M3 key_shapes refresh present", 'f == "key_shapes.json"' in src, True)

# M4: ci.yml compiles every runtime+test file and runs every gate
# (checkout layouts only - the installed flat dir has no .github/ tree;
# RT35: the checks SKIP there instead of failing the installed-layout
# gate battery that RT31 runs at install time)
_ci_candidates = [REPO.parent / ".github" / "workflows" / "ci.yml",
                  pathlib.Path.home() / "src" / "frs" / ".github" / "workflows" / "ci.yml"]
_ci_path = next((c for c in _ci_candidates if c.is_file()), None)
if _ci_path is None:
    # RT35: the installed flat layout has no .github/ tree - the ci-parity
    # checks are checkout-only and SKIP here instead of failing the
    # installed-layout gate battery that RT31 runs at install time
    check("M4 ci.yml absent from this layout - skipped", True, True)
else:
    ci = _ci_path.read_text()
    compile_m = re.search(r"python3 -m py_compile (.+)", ci)
    check("M4 ci compile step present", compile_m is not None, True)
    if compile_m:
        compiled = compile_m.group(1).split()
        for f in runtime + tests:
            check("M4 ci compiles %s" % f, ("stack/" + f) in compiled, True)
    for g in gates:
        check("M4 ci runs %s" % g, ("python3 stack/" + g) in ci, True)

# M6: the manifest equals the canonical contract (any drift from the
# agreed gates/files fails here - the seeded-mutation lesson)
check("M6 templates == canonical", templates,
      ["catalog.json", "routes.json", "rules.json", "key_shapes.json",
       "policy.json"])
check("M6 runtime == canonical", runtime,
      ["redactproxy.py", "frsman.py", "smoke.py", "agentic-probe.py",
       "agents.py", "gen_key_shapes.py", "ctx-probe.py", "ledger_pane.py"])
check("M6 tests == canonical", tests,
      ["test_ordering.py", "test_failover_guard.py", "test_compaction.py",
       "test_agents.py", "test_scrub.py", "test_token_economy.py",
       "test_ledger_pane.py", "test_privacy_tier.py",
       "test_peer_federation.py", "test_manifest.py"])

# M5: the tree contains every listed file (the installed flat layout
# keeps smoke.py under scripts/ - RT35: both locations count)
for f in runtime + tests + ["manifest.json"]:
    _present = (REDSRC / f).is_file() or (REDSRC / "scripts" / f).is_file()
    check("M5 exists %s" % f, _present, True)
# the layout-aware template check: the repo checkout = templates/ subdir,
# the deployed flat dir = the file sits beside the runtime files
tpl_dir = REDSRC / "templates" if (REDSRC / "templates").is_dir() else REDSRC
for f in templates:
    check("M5 exists templates/%s" % f, (tpl_dir / f).is_file(), True)

# M7: every platform installer's virgin-config staging list covers every
# manifest template (2026-12-20: frs-mac.sh + frs-win.ps1 staged only the
# original trio - fresh installs silently dropped key_shapes.json and ran
# the scrub without the 107 imported shapes; frsman's update path
# self-heals via the always-refresh rule, the fresh install does not).
# Checkout layouts only - the deployed flat dir has no deploy/ tree.
if (REPO.parent / "frs").is_file() and (REPO.parent / "deploy" / "frs-mac.sh").is_file() \
        and (REPO.parent / "deploy" / "frs-win.ps1").is_file():
    mac_txt = (REPO.parent / "deploy" / "frs-mac.sh").read_text()
    win_txt = (REPO.parent / "deploy" / "frs-win.ps1").read_text()
    frs_txt = (REPO.parent / "frs").read_text()
    mac_line = next((l for l in mac_txt.splitlines()
                     if "catalog.json" in l and l.lstrip().startswith("for f in")), "")
    win_line = next((l for l in win_txt.splitlines()
                     if "catalog.json" in l and "foreach" in l), "")
    check("M7 frs-mac.sh config list found", mac_line != "", True)
    check("M7 frs-win.ps1 config list found", win_line != "", True)
    for f in templates:
        check("M7 frs-mac.sh stages %s" % f, f in mac_line.replace(";", " ").split(), True)
        check("M7 frs-win.ps1 stages %s" % f, ("'%s'" % f) in win_line, True)
    # Linux frs stages the whole templates/ dir by glob - any manifest
    # template present in the tree rides along
    check("M7 frs stages templates via glob", 'templates/"*.json' in frs_txt, True)

# M8: the mac/win update path honors the TOFU contract (2026-12-20:
# frsman fetched refs/tags with zero signature verification - the third
# fetch path outside install.sh's A1 closure; a swapped tag would have
# installed silently). Mechanism pins, M3-style:
src = (REDSRC / "frsman.py").read_text()
check("M8 frsman verifies tag signatures", "verify_tag_sig(" in src, True)
check("M8 update gates tag refs",
      re.search(r'^\s*if ref\.startswith\("v"\) and not verify_tag_sig',
                src, re.M) is not None, True)
check("M8 refusal on signature mismatch", "TAG SIGNATURE MISMATCH" in src, True)
check("M8 fail-closed on unresolvable stored key", "IS UNAVAILABLE" in src, True)
check("M8 stamp: ref is the honest fallback", "stamp = ref" in src, True)
check("M8 tar members validated pre-extract", "unsafe member" in src, True)
check("M8 atomic state write", "os.replace(tmp, STATE)" in src, True)

# M9: the client-facing failover header routes model ids through _safe_mid
# (red-team R3, RT9: a hostile discovery id carrying CRLF is a response-
# splitting payload; the sink must sanitize, not just the ingestion)
r3_src = (REDSRC / "redactproxy.py").read_text()
check("M9 failover sink sanitizes ids",
      bool(re.search(r'X-Redact-Failover"\] = f"\{_safe_mid\(primary_mid\)\} -> '
                     r'\{_safe_mid\(mid or route\)\}"', r3_src)), True)
check("M9 discovery ingestion sanitizes ids",
      "mid = _safe_mid(mid)" in r3_src, True)

if fails:
    print("MANIFEST FAIL")
    for f in fails:
        print("  ", f)
    sys.exit(1)
print("MANIFEST PASS: gates/runtime/tests/templates pinned to the single")
print("source; frsman follows the manifest; ci.yml compiles and runs the")
print("full set; the repo tree carries every listed file")
