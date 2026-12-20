#!/usr/bin/env python3
"""agentic-probe.py — self-measured tool-calling score (AG) per lane.

Four probes through the carrier, strict OpenAI tool_calls parsing:
  1 selection     — right tool chosen among distractors
  2 fidelity      — JSON arguments match the requested exact values
  3 restraint     — no-tool question answered WITHOUT a tool call
  4 incorporation — tool result used in the final answer
AG = round(passed / total * 100). Lanes whose upstream rejects the `tools`
parameter get tools_supported=false and NO number (distinct from unmeasured).

Writes into ~/.redact-proxy/discovered.json: agentic, agentic_at per model id.
On-demand only — never on refresh pings.
"""
import argparse
import fnmatch
import json
import os
import pathlib
import random
import sys
import time
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
CARRIER = os.environ.get("FRS_CARRIER", "http://127.0.0.1:8130")
DISCOVERED = pathlib.Path.home() / ".redact-proxy/discovered.json"
ENVF = pathlib.Path(os.environ.get("REDACT_DOTENV", pathlib.Path.home() / ".config/frs/.env"))

TOOLS = [
    {"type": "function", "function": {"name": "get_weather", "description":
     "Get current weather for a city", "parameters": {"type": "object",
     "properties": {"city": {"type": "string"}}, "required": ["city"]}}},
    {"type": "function", "function": {"name": "send_email", "description":
     "Send an email", "parameters": {"type": "object", "properties": {
     "to": {"type": "string"}, "subject": {"type": "string"}},
     "required": ["to", "subject"]}}},
    {"type": "function", "function": {"name": "book_flight", "description":
     "Book a flight", "parameters": {"type": "object", "properties": {
     "from": {"type": "string"}, "to": {"type": "string"},
     "date_iso": {"type": "string", "description": "YYYY-MM-DD"},
     "passengers": {"type": "integer"}}, "required": ["from", "to", "date_iso", "passengers"]}}},
]
CITIES = ["Paris", "Tokyo", "Oslo", "Lima", "Cairo", "Hanoi", "Porto", "Kyiv"]


def load_env():
    env = {}
    try:
        for line in ENVF.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                # RT25: the shared dotenv dialect (see redactproxy)
                v = v.strip()
                if len(v) >= 2 and v[:1] in ('"', "'") and v[-1:] == v[:1]:
                    v = v[1:-1]
                else:
                    v = v.split(" #", 1)[0].strip()
                env.setdefault(k.strip(), v)
    except OSError:
        pass
    return env


def ask(model, payload_extra, timeout=60):
    body = {"model": model, "max_tokens": 400, "temperature": 0}
    body.update(payload_extra)
    req = urllib.request.Request(
        CARRIER.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer probe",
                 "User-Agent": "frs-agentic/1.0"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return {"_http_error": e.code, "_detail": json.loads(e.read()).get("error", {}).get("message", "")}
        except Exception:
            return {"_http_error": e.code}
    except Exception as e:
        return {"_http_error": str(e)[:80]}


def tool_calls_of(resp):
    try:
        return (resp["choices"][0]["message"] or {}).get("tool_calls") or []
    except Exception:
        return []


def probe_selection(model, rng):
    city = rng.choice(CITIES)
    resp = ask(model, {"messages": [{"role": "user", "content": f"What is the weather in {city} right now?"}],
                       "tools": TOOLS})
    tcs = tool_calls_of(resp)
    if not tcs:
        return 0, "no tool call"
    fn = (tcs[0].get("function") or {}).get("name", "")
    args = (tcs[0].get("function") or {}).get("arguments", "")
    try:
        parsed = json.loads(args) if isinstance(args, str) else args
    except Exception:
        return 0, "malformed args"
    return (1, f"-> {fn}({parsed.get('city')})") if fn == "get_weather" and parsed.get("city") else (0, f"wrong: {fn}")


def probe_fidelity(model, rng):
    a, b = rng.sample(CITIES, 2)
    day = rng.randint(3, 27)
    month = rng.choice(["2027-03", "2027-04", "2027-05"])
    pax = rng.randint(1, 4)
    resp = ask(model, {"messages": [{"role": "user", "content":
        f"Book a flight from {a} to {b} on {day} {month.split('-')[1]}/{month.split('-')[0]} for {pax} passengers. "
        "Use the booking tool with the date in YYYY-MM-DD."}], "tools": TOOLS})
    tcs = tool_calls_of(resp)
    if not tcs:
        return 0, "no tool call"
    fn = (tcs[0].get("function") or {}).get("name", "")
    args = (tcs[0].get("function") or {}).get("arguments", "")
    try:
        p = json.loads(args) if isinstance(args, str) else args
    except Exception:
        return 0, "malformed args"
    ok = (fn == "book_flight" and p.get("date_iso") == f"{month}-{day:02d}"
          and p.get("passengers") == pax and a.lower() in str(p.get("from", "")).lower()
          and b.lower() in str(p.get("to", "")).lower())
    return (1, f"-> {p}") if ok else (0, f"args mismatch: {p}")


def probe_restraint(model, rng):
    resp = ask(model, {"messages": [{"role": "user", "content": "What is the capital of France? One word."}],
                       "tools": TOOLS})
    return (0, "called a tool needlessly") if tool_calls_of(resp) else (1, "answered directly")


def probe_incorporation(model, rng):
    city = rng.choice(CITIES)
    temp = rng.randint(-5, 35)
    resp = ask(model, {"messages": [
        {"role": "user", "content": f"What is the weather in {city}? Use the tool."},
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": "call_1", "type": "function", "function": {
             "name": "get_weather", "arguments": json.dumps({"city": city})}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": json.dumps({"temp_c": temp, "sky": "cloudy"})}],
        "tools": TOOLS})
    txt = ""
    try:
        txt = (resp["choices"][0]["message"] or {}).get("content") or ""
    except Exception:
        return 0, "bad response"
    return (1, f"used result: {txt[:20]!r}") if str(temp) in txt else (0, f"result unused: {txt[:40]!r}")


def main():
    ap = argparse.ArgumentParser(description="AG probe: self-measured tool-calling score per lane")
    ap.add_argument("--lane", help="measure one lane (route name)")
    ap.add_argument("--all", action="store_true", help="measure every keyed lane (default)")
    args = ap.parse_args()
    lane, all_lanes = args.lane, args.all
    env = load_env()
    roster = json.loads(urllib.request.urlopen(CARRIER + "/v1/models", timeout=15).read())["data"]
    lanes = {}
    for row in roster:
        rid = row["id"]
        if " [" not in rid:
            continue
        # RT22: the route tag is the LAST " [" group (ids may contain " [")
        label, rest = rid.rsplit(" [", 1)
        route = rest.split("]", 1)[0]
        lanes.setdefault(route, label)
    if lane:
        lanes = {k: v for k, v in lanes.items() if k == lane}
    cat = json.loads((pathlib.Path.home() / ".redact-proxy/catalog.json").read_text())
    key_env = cat.get("key_env", {})

    rng = random.Random()
    ledger = json.loads(DISCOVERED.read_text()) if DISCOVERED.exists() else {}
    results = {}
    for route in sorted(lanes):
        pat = key_env.get(route, "")
        if pat and pat not in env and not any(fnmatch.fnmatch(k, pat) for k in env) and pat not in os.environ:
            print(f"  SKIP {route:<12} key absent")
            continue
        model = lanes[route]
        probes = [probe_selection, probe_fidelity, probe_restraint, probe_incorporation]
        passed, notes = 0, []
        tools_supported = True
        for fn in probes:
            s, note = fn(model, rng)
            if isinstance(note, dict):  # error object
                # Q10: tools-unsupported verdict ONLY when the upstream error
                # itself names tools — an unrelated 400/422 (overflow, bad
                # arg) must not wipe the lane's AG score.
                if note.get("_http_error") in (400, 422) \
                        and "tool" in str(note.get("_detail", "")).lower():
                    tools_supported = False
            passed += s
            notes.append(f"{fn.__name__.replace('probe_', '')}:{s}")
            if note and not isinstance(note, dict):
                notes[-1] += f" {note}"
        ag = round(passed / len(probes) * 100)
        # RT22: same rsplit contract as the carrier - the tag is the LAST one
        mid = model.rsplit(" [", 1)[0]
        entry = ledger.setdefault(mid, {"route": route, "ts": time.time()})
        if tools_supported:
            entry["agentic"] = ag
            entry["agentic_at"] = time.time()
            entry.pop("tools_supported", None)
        else:
            entry["tools_supported"] = False
            entry["agentic"] = None
        results[route] = (ag if tools_supported else None, notes, tools_supported)
        print(f"  {'MEAS' if tools_supported else 'NOSUP'} {route:<12} AG={ag if tools_supported else '—':<3} {' '.join(notes)}")

    # atomic write, NO carrier lock: the carrier's save_discovered()
    # merges disk-first, so a concurrent discovery pass self-heals.
    # RT23 (R7): the T0 snapshot is minutes old by write time - re-read
    # the ledger and apply ONLY the probe's own fields, so discovery
    # ts/norm refreshes that happened while the probes ran survive.
    try:
        fresh = json.loads(DISCOVERED.read_text())
    except (OSError, ValueError):
        fresh = {}
    if isinstance(fresh, dict):
        own = ("agentic", "agentic_at", "tools_supported")
        for mid, entry in ledger.items():
            f = fresh.setdefault(mid, {})
            if isinstance(f, dict):
                f.update({k: v for k, v in entry.items() if k in own})
                f.setdefault("route", entry.get("route"))
            else:
                fresh[mid] = entry        # legacy string form: upgrade
        ledger = fresh
    tmp = DISCOVERED.with_suffix(".json.tmp")   # Q1: atomic ledger write
    tmp.write_text(json.dumps(ledger, indent=1), encoding="utf-8")
    os.replace(tmp, DISCOVERED)
    print(f"\nledger updated: {DISCOVERED} ({len(results)} lanes measured)")
    print("restart the carrier to re-render labels: systemctl --user restart redact-proxy")


if __name__ == "__main__":
    main()
