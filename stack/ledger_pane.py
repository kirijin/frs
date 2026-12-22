#!/usr/bin/env python3
"""ledger-pane — frs statistics and logs pane (read-only).

Consumes only what the carrier already produces; changes nothing:
  redact_audit.jsonl (+ .old.jsonl rotation)   the per-request log
  token_ledger.json                            today's per-lane rollup
  reach.json                                   per-model availability
  GET /__health                                live carrier verdicts
  journald --user -u redact-proxy (--follow)   carrier event lines

Modes:
  ledger-pane.py             one-shot digest, exits
  ledger-pane.py --follow    live pane: audit tail + journald, Ctrl-C
  ledger-pane.py --json      one-shot machine output

Window honesty: the carrier rotates the ledger by RENAMING it at
512 KB (current -> .old.jsonl), so history is a bounded window of
about 1 MB across two files. The digest states its window extent and
never claims lifetime totals.

Privacy: the audit line carries no content by construction — sha256 of
the scrubbed body, counts, sizes, ids. This pane prints counts and
classes only; a secret-shaped value has no path into the output.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
AUDIT = Path(os.environ.get("REDACT_AUDIT", HERE / "redact_audit.jsonl"))
TOKEN_LEDGER = Path(os.environ.get("REDACT_TOKEN_LEDGER",
                                   HERE / "token_ledger.json"))
REACH = Path(os.environ.get("REDACT_REACH", HERE / "reach.json"))
REACH_TTL_S = int(os.environ.get("REDACT_REACH_TTL", 6 * 3600))
_LISTEN = os.environ.get("REDACT_LISTEN", "127.0.0.1:8130")
HEALTH_URL = os.environ.get(
    "FRS_HEALTH_URL",
    "http://" + _LISTEN.replace("0.0.0.0", "127.0.0.1") + "/__health")
JOURNAL_UNIT = os.environ.get("FRS_JOURNAL_UNIT", "redact-proxy")

# hit keys that are NOT redaction classes (bookkeeping counters on the
# same hits dict — the digest separates them from the scrub counts)
NON_REDACT_KEYS = {"stream_bytes", "catalog_route", "short_circuit",
                   "catalog", "compacted_tool_outputs",
                   "compacted_bytes_saved"}


def lane_of(upstream):
    """"freeinf/v1/chat/completions" -> "freeinf"."""
    return str(upstream).lstrip("/").split("/", 1)[0] or "default"


def _human(n):
    """Compact size for the follow line: 296k, 1.2M, 84G."""
    n = float(n)
    for div, unit in ((1e9, "G"), (1e6, "M"), (1e3, "k")):
        if abs(n) >= div:
            return f"{n / div:.1f}{unit}"
    return str(int(n))


def _human_full(n):
    """Digest sizes with binary units: 612 MB, 84.1 GB, 1023 B."""
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(n)} B"
            return f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} TB"


def compact_line(rec):
    """One audit record -> one pane line. The follow-mode renderer."""
    ts = str(rec.get("ts", ""))
    t = ts.split("T")[-1][:8] if "T" in ts else (ts or "??:??:??")
    lane = lane_of(rec.get("upstream", ""))
    model = str(rec.get("model", "?"))
    status = rec.get("status", "?")
    rb = rec.get("req_bytes", 0) or 0
    sb = (rec.get("hits") or {}).get("stream_bytes", 0) or 0
    line = (f"{t}  {lane:<10} {model[:28]:<28} {status}  "
            f"{_human(rb)}->{_human(sb)}")
    att = rec.get("attempt", 1)
    if isinstance(att, int) and att > 1:
        line += f"  attempt {att}"
    return line


def aggregate(records):
    """Digest aggregation over parsed audit records (old file first,
    so `first`/`last` span the whole window)."""
    a = {"requests": 0, "status": Counter(), "failover": 0,
         "lanes": Counter(), "models": Counter(), "req_bytes": 0,
         "stream_bytes": 0, "redact": Counter(), "compacted_n": 0,
         "compacted_saved": 0, "prompt": 0, "completion": 0,
         "cache_read": 0, "usage_reqs": 0, "first": None, "last": None,
         "bad_lines": 0}
    for rec in records:
        a["requests"] += 1
        a["status"][str(rec.get("status", "?"))] += 1
        att = rec.get("attempt", 1)
        if isinstance(att, int) and att > 1:
            a["failover"] += 1
        a["lanes"][lane_of(rec.get("upstream", ""))] += 1
        m = rec.get("model")
        if m:
            a["models"][str(m)] += 1
        a["req_bytes"] += rec.get("req_bytes", 0) or 0
        hits = rec.get("hits") or {}
        a["stream_bytes"] += hits.get("stream_bytes", 0) or 0
        a["compacted_n"] += hits.get("compacted_tool_outputs", 0) or 0
        a["compacted_saved"] += hits.get("compacted_bytes_saved", 0) or 0
        for k, v in hits.items():
            if k in NON_REDACT_KEYS:
                continue
            key = "exact:*" if str(k).startswith("exact:") else str(k)
            a["redact"][key] += v if isinstance(v, int) else 1
        u = rec.get("usage") or {}
        if isinstance(u, dict) and u:
            a["prompt"] += u.get("prompt_tokens", 0) or 0
            a["completion"] += u.get("completion_tokens", 0) or 0
            a["cache_read"] += u.get("cache_read_tokens", 0) or 0
            a["usage_reqs"] += 1
        ts = rec.get("ts")
        if ts:
            if a["first"] is None or ts < a["first"]:
                a["first"] = ts
            if a["last"] is None or ts > a["last"]:
                a["last"] = ts
    return a


def read_window():
    """All records from .old.jsonl (if any) then the current ledger.
    Corrupt lines are counted and skipped, never fatal — a crash-
    truncated line must not take the pane down (the F1 lesson)."""
    records = []
    bad = 0
    old = AUDIT.with_suffix(".old.jsonl")
    for path in (old, AUDIT):
        if not path.exists():
            continue
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    bad += 1
                    continue
                if isinstance(rec, dict):
                    records.append(rec)
                else:
                    bad += 1
    return records, bad


def read_token_ledger():
    """Today's per-lane rollup; day mismatch (stale file) returns the
    day it carries so the digest can say so instead of lying."""
    try:
        raw = json.load(open(TOKEN_LEDGER))
    except Exception:
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("lanes"), dict):
        return None
    return raw


def reach_digest(now=None):
    """reach.json buckets + freshness. Ages use the carrier's own TTL
    env (REDACT_REACH_TTL, 6h default) for parity."""
    try:
        raw = json.load(open(REACH))
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    now = now or time.time()
    ok = dead = unk = 0
    stalest_age = 0.0
    top_dead = None
    for mid, v in raw.items():
        if not isinstance(v, dict):
            continue
        if v.get("ok") is True:
            ok += 1
        elif v.get("dead_streak", 0) >= 2:
            dead += 1
        else:
            unk += 1
        age = max(0.0, now - v.get("ts", 0) or 0)
        stalest_age = max(stalest_age, age)
        ds = v.get("dead_streak", 0)
        if top_dead is None or ds > top_dead[1]:
            top_dead = (str(mid), ds)
    return {"ok": ok, "dead": dead, "unknown": unk,
            "stalest_age_s": int(stalest_age),
            "ttl_s": REACH_TTL_S, "top_dead": top_dead}


def health_digest(timeout=1.5):
    """/__health, degraded named — the carrier may be down."""
    try:
        raw = urllib.request.urlopen(HEALTH_URL, timeout=timeout).read()
        h = json.loads(raw)
        routes = h.get("routes") or {}
        return {"up": True,
                "routes_ok": sum(1 for v in routes.values() if v),
                "routes_total": len(routes),
                "canary_hit": h.get("canary_hit"),
                "catalog": h.get("catalog_models"),
                "discovered": h.get("discovered_models")}
    except Exception as e:
        return {"up": False, "err": str(e)[:60]}


def _status_bands(a):
    """200 / 4xx / 5xx / other from the status counter."""
    ok = four = five = other = 0
    for s, n in a["status"].items():
        if s == "200":
            ok += n
        elif s.isdigit() and s.startswith("4"):
            four += n
        elif s.isdigit() and s.startswith("5"):
            five += n
        else:
            other += n
    return ok, four, five, other


def digest_text(a, tl, rd, hh, bad):
    """The one-shot pane, as lines."""
    L = []
    if not a["requests"]:
        L.append(f"frs stats — audit ledger empty at {AUDIT}")
        L.append("no requests recorded yet in this rotation window")
        return L
    span = f"{a['first']} .. {a['last']}"
    L.append(f"frs stats — audit window {span} "
             f"({a['requests']} requests, window only — not lifetime)")
    if bad:
        L.append(f"  {bad} unreadable line(s) skipped (crash-truncated?)")
    ok, four, five, other = _status_bands(a)
    fail_pct = 100.0 * a["failover"] / a["requests"] if a["requests"] else 0.0
    L.append(f"traffic: {a['requests']} requests | 200 {ok} 4xx {four} "
             f"5xx {five} other {other} | failover fired "
             f"{a['failover']} ({fail_pct:.1f}%)")
    L.append(f"  egress (scrubbed) {_human_full(a['req_bytes'])} | "
             f"ingress (streamed) {_human_full(a['stream_bytes'])}")
    lanes = ", ".join(f"{k} {v}" for k, v in a["lanes"].most_common(6))
    L.append(f"lanes: {lanes}")
    models = ", ".join(f"{k} {v}" for k, v in a["models"].most_common(5))
    L.append(f"models top 5: {models}")
    red = ", ".join(f"{k} {v}" for k, v in a["redact"].most_common(6))
    L.append(f"redaction: {red if red else 'no redaction hits in window'}")
    L.append(f"compaction: {a['compacted_n']} tool outputs compacted, "
             f"{_human_full(a['compacted_saved'])} saved")
    if a["usage_reqs"]:
        pct = 100.0 * a["cache_read"] / a["prompt"] if a["prompt"] else 0.0
        L.append(f"tokens (window): prompt {_human_full(a['prompt'])} "
                 f"completion {_human_full(a['completion'])} | "
                 f"cache-read {pct:.1f}% of prompt "
                 f"({a['usage_reqs']} usage-bearing requests)")
    if tl:
        day = tl.get("day", "?")
        parts = [f"{k} p{v.get('prompt', 0)} c{v.get('completion', 0)} "
                 f"r{v.get('requests', 0)}"
                 for k, v in tl["lanes"].items()]
        L.append(f"tokens (today {day}, ledger): " + " | ".join(parts))
    else:
        L.append("tokens (today): ledger absent — no usage-bearing "
                 "request yet today")
    if rd:
        L.append(f"availability: ok {rd['ok']} dead {rd['dead']} "
                 f"unknown {rd['unknown']} | stalingest verdict "
                 f"{rd['stalest_age_s']}s old (TTL {rd['ttl_s']}s)")
        if rd.get("top_dead") and rd["top_dead"][1]:
            L.append(f"  top dead-streak: {rd['top_dead'][0]} "
                     f"({rd['top_dead'][1]})")
    if hh and hh.get("up"):
        L.append(f"carrier: UP — routes {hh['routes_ok']}/"
                 f"{hh['routes_total']} ok | catalog {hh['catalog']} + "
                 f"discovered {hh['discovered']}")
        if hh.get("canary_hit"):
            L.append(f"CANARY HIT ({hh['canary_hit']}) — a stored probe "
                     "marker reappeared outside its own probe")
        else:
            L.append("canary: no hit")
    else:
        L.append("carrier: DOWN "
                 f"({(hh or {}).get('err', 'no verdict')}) — frs health")
    return L


class AuditTail:
    """Rotation-safe tail of the audit ledger. The carrier rotates by
    RENAMING current -> .old.jsonl at 512 KB; on an inode change this
    tail scans the renamed old file once from the last offset (the
    lines between the previous read and the rename), then continues on
    the fresh file. No line crosses the rotation boundary unseen.
    Known bound: if the ledger completes MORE than one full rotation
    between two polls (>= 512 KB written in one 0.3 s cycle), an
    intermediate rotation replaces .old.jsonl and its unread lines are
    lost — the one-shot digest's window extent still reports the truth
    of what survived."""

    def __init__(self, path, start_at_end=False):
        self.path = Path(path)
        self.old = self.path.with_suffix(".old.jsonl")
        self.fh = None
        self.inode = None
        self.offset = 0
        self.buf = b""
        self.skip_first = start_at_end

    def close(self):
        if self.fh:
            self.fh.close()
            self.fh = None

    def poll(self):
        """New complete records since the last poll (old file first on
        rotation, current file after). With start_at_end the first poll
        seeks to EOF (tail -f semantics) and returns nothing. Corrupt
        lines are skipped."""
        out = []
        if self.skip_first:
            self.skip_first = False
            st = self.path.stat()
            self.fh = open(self.path, "rb")
            self.inode = st.st_ino
            self.fh.seek(0, 2)
            self.offset = self.fh.tell()
            return out
        st = self.path.stat()
        if self.fh is None or st.st_ino != self.inode:
            if self.fh is not None and self.old.exists():
                try:
                    with open(self.old, "rb") as of:
                        of.seek(self.offset)
                        out.extend(self._records(of.read()))
                except OSError:
                    pass
            if self.fh:
                self.fh.close()
            self.fh = open(self.path, "rb")
            self.inode = self.path.stat().st_ino
            self.offset = 0
            self.buf = b""
        chunk = self.fh.read()
        if chunk:
            self.buf += chunk
            self.offset = self.fh.tell()
        if b"\n" in self.buf:
            *lines, self.buf = self.buf.split(b"\n")
            out.extend(self._records(b"\n".join(lines) + b"\n"))
        return out

    @staticmethod
    def _records(blob):
        recs = []
        for line in blob.split(b"\n"):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                recs.append(rec)
        return recs


def follow():
    """Live pane: audit tail + journald events, tagged, until Ctrl-C.
    Starts at EOF (tail -f semantics); the last few records print as
    named recent context."""
    tail = AuditTail(AUDIT, start_at_end=True)
    try:
        size = AUDIT.stat().st_size
        with open(AUDIT, "rb") as f:
            f.seek(max(0, size - 4096))
            recent = [l for l in f.read().decode(errors="replace")
                      .splitlines() if l.strip()][-5:]
        for line in recent:
            try:
                print("  (recent) " + compact_line(json.loads(line)))
            except (ValueError, TypeError):
                pass
    except OSError:
        pass
    events = []
    ev_lock = threading.Lock()
    stop = [False]
    pump = [None]
    if sys.platform.startswith("linux"):
        def _pump():
            try:
                p = subprocess.Popen(
                    ["journalctl", "--user", "-u", JOURNAL_UNIT, "-f",
                     "-o", "cat"], stdout=subprocess.PIPE, text=True,
                    bufsize=1, errors="replace")
            except Exception:
                return
            pump[0] = p
            while not stop[0]:
                line = p.stdout.readline()
                if not line:
                    break
                with ev_lock:
                    events.append("  . " + line.rstrip())
            p.terminate()
        threading.Thread(target=_pump, daemon=True).start()
    else:
        print(f"  . journald unavailable on {sys.platform} — audit tail "
              "only")
    print(f"following {AUDIT} (Ctrl-C exits; event lines carry the dot "
          "prefix)")
    try:
        while True:
            for rec in tail.poll():
                print(compact_line(rec), flush=True)
            with ev_lock:
                while events:
                    print(events.pop(0), flush=True)
            time.sleep(0.3)
    except KeyboardInterrupt:
        pass
    finally:
        stop[0] = True
        tail.close()
        # the journalctl child must not outlive the pane (daemon threads
        # die at interpreter exit; the CHILD process needs terminate())
        if pump[0] is not None:
            try:
                pump[0].terminate()
            except Exception:
                pass


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--follow" in argv:
        follow()
        return 0
    records, bad = read_window()
    a = aggregate(records)
    tl = read_token_ledger()
    rd = reach_digest()
    hh = health_digest()
    if "--json" in argv:
        out = {k: (dict(v) if isinstance(v, Counter) else v)
               for k, v in a.items()}
        out["token_ledger"] = tl
        out["reach"] = rd
        out["health"] = hh
        print(json.dumps(out))
        return 0
    print("\n".join(digest_text(a, tl, rd, hh, bad)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
