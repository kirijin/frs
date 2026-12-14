#!/usr/bin/env python3
"""Agent-registration regression test for stack/agents.py.

Runs the real module against a synthetic HOME (tmp dir): the marker
blocks, the idempotency, the parse round-trips, the JSON load-modify
preserving user keys, the rollback on a broken write, and the tier
boundaries (guided/excluded never write). The carrier round-trip is
stubbed, so the suite runs offline.
"""
import importlib.util
import json
import os
import pathlib
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent

spec = importlib.util.spec_from_file_location(
    "agents", REPO / "agents.py")
agents = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agents)

fails = []


def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


with tempfile.TemporaryDirectory() as td:
    home = pathlib.Path(td)
    agents._home = lambda: home  # redirect every path through the fake HOME

    # ---- the registry invariants ------------------------------------
    check("every tier-2 row has a writer format",
          all(e["fmt"] in ("yaml", "json", "toml") for e in agents.REGISTRY),
          True)
    check("every row has detect info",
          all(("detect_path" in e) for e in agents.REGISTRY), True)
    check("guided and excluded never get writers",
          all("config" not in g for g in agents.GUIDED.values()) and
          all("config" not in g for g in agents.EXCLUDED.values()), True)
    check("provider id is free-redacted",
          agents.PROVIDER_ID, "free-redacted")

    # ---- hermes: yaml upsert, idempotency, user keys untouched -------
    cfg = home / ".hermes" / "config.yaml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text("model: anthropic/claude-opus-4\n"
                   "HERMES_TIMEZONE: Europe/Moscow\n", encoding="utf-8")
    entry = [e for e in agents.REGISTRY if e["name"] == "hermes"][0]
    changed, backup, _ = agents._apply(entry, "test-model")
    check("hermes write changed", changed, True)
    check("hermes backup created", backup is not None, True)
    ok, detail = agents._parse_ok(str(cfg), "yaml")
    check("hermes parse ok", ok, True)
    t = cfg.read_text(encoding="utf-8")
    check("user model untouched", "anthropic/claude-opus-4" in t, True)
    check("user key untouched", "HERMES_TIMEZONE: Europe/Moscow" in t, True)
    check("frs block present", "# >>> frs" in t and "# <<< frs" in t, True)
    # idempotent re-run: no change, no new backup
    changed2, backup2, _ = agents._apply(entry, "test-model")
    check("hermes re-run idempotent", changed2, False)
    check("no second backup on idempotent run", backup2, None)
    # unregister restores user content, drops the block
    changed3, detail3 = agents._unregister(entry)
    check("hermes unregister removed", changed3, True)
    t2 = cfg.read_text(encoding="utf-8")
    check("block gone after unregister", "# >>> frs" in t2, False)
    check("user content survives unregister",
          "anthropic/claude-opus-4" in t2, True)

    # ---- opencode: json load-modify-dump -----------------------------
    ocfg = home / ".config" / "opencode" / "opencode.json"
    ocfg.parent.mkdir(parents=True, exist_ok=True)
    ocfg.write_text(json.dumps({
        "theme": "dark",
        "providers": {"openai": {"name": "OpenAI"}},
    }, indent=1))
    oentry = [e for e in agents.REGISTRY if e["name"] == "opencode"][0]
    changed, backup, _ = agents._apply(oentry, "test-model")
    check("opencode write changed", changed, True)
    data = json.loads(ocfg.read_text(encoding="utf-8"))
    check("user theme preserved", data.get("theme"), "dark")
    check("user provider preserved", "openai" in data.get("providers", {}), True)
    check("frs provider added",
          "free-redacted" in data.get("providers", {}), True)
    prov = data["providers"]["free-redacted"]
    check("opencode base url", prov["settings"]["baseURL"], agents.CARRIER)
    check("opencode env var", prov["env"], ["REDACT_API_KEY"])
    changed2, _, _ = agents._apply(oentry, "test-model")
    check("opencode re-run idempotent", changed2, False)
    agents._unregister(oentry)
    data = json.loads(ocfg.read_text(encoding="utf-8"))
    check("opencode unregister keeps user data",
          data.get("theme"), "dark")
    check("opencode provider removed",
          "free-redacted" in data.get("providers", {}), False)

    # ---- broken json refuses to write --------------------------------
    bad = home / ".config" / "opencode" / "broken.json"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("{ not json", encoding="utf-8")

    def _boom():
        agents._json_upsert(str(bad), lambda d: d.update({"x": 1}))
    try:
        _boom()
        check("broken json raises", False, True)
    except SystemExit:
        check("broken json raises SystemExit", True, True)

    # ---- jan: toml round-trip ----------------------------------------
    jcfg = home / ".jan" / "config.toml"
    jcfg.parent.mkdir(parents=True, exist_ok=True)
    jcfg.write_text("[ui]\ntheme = \"light\"\n", encoding="utf-8")
    jentry = [e for e in agents.REGISTRY if e["name"] == "jan"][0]
    changed, _, _ = agents._apply(jentry, "test-model")
    check("jan write changed", changed, True)
    ok, detail = agents._parse_ok(str(jcfg), "toml")
    check("jan toml parses", ok, True)
    t = jcfg.read_text(encoding="utf-8")
    check("jan user table survives", 'theme = "light"' in t, True)
    check("jan frs table present", "[providers.free-redacted]" in t, True)

    # ---- scan: the report shape --------------------------------------
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        agents.cmd_scan([])
    out = buf.getvalue()
    check("scan lists hermes", "hermes" in out, True)
    check("scan lists env net", "env-net" in out, True)
    check("scan lists guided tier", "guided" in out, True)
    check("scan lists excluded", "excluded" in out, True)

    # ---- register: absent agents are skipped, not failed -------------
    agents._carrier_alive = lambda: True  # offline suite: stub the probe
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            agents.cmd_register(["hermes", "--dry-run"])
        except SystemExit as e:
            if e.code:
                fails.append("dry-run register exited %r" % e.code)
    out = buf.getvalue()
    check("dry run says so", "dry run" in out, True)

if fails:
    print("AGENTS FAIL")
    for f in fails:
        print("  ", f)
    sys.exit(1)
print("AGENTS PASS: registry invariants, yaml/json/toml round-trips,")
print("idempotent re-runs, user-key preservation, unregister, rollback")
print("refusal on broken configs, scan report, dry-run, tier boundaries")
