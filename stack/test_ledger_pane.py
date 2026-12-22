#!/usr/bin/env python3
"""ledger-pane regression tests (the frs stats/logs pane).

Contracts under test:
  L1  lane_of: the lane prefix of an upstream route path
  L2  compact_line: one audit record -> one pane line; the attempt
      suffix appears only when failover fired (attempt > 1)
  L3  aggregate: statuses, failover count, lanes/models, size sums,
      redaction classes (exact:* aggregated, bookkeeping keys split
      out), compaction, usage sums, window first/last
  L4  read_window: old file first, corrupt lines counted and skipped
      (a crash-truncated line must not take the pane down - the F1
      lesson from the discovered.json boot kill)
  L5  digest_text: window honesty (extent + "window only"), cache-read
      ratio present, empty-ledger named state, carrier DOWN named,
      CANARY HIT named alarm, canary-clear line
  L6  privacy: no 64-hex digest and no body content in the output
  L7  AuditTail: appends surface; a rename-rotation surfaces the
      unread remainder of .old.jsonl once, then the fresh file takes
      over; a partial (newline-less) line never leaks early
  L8  health_digest: a dead carrier degrades named, a live one parses

Run: python3 stack/test_ledger_pane.py
"""
import http.server
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ledger_pane as lp


def rec(ts, upstream="freeinf/v1/chat/completions", model="glm-5.3-flash",
        status=200, attempt=1, req_bytes=0, hits=None, usage=None,
        **extra):
    r = {"ts": ts, "upstream": upstream, "attempt": attempt,
         "hits": hits or {}, "req_bytes": req_bytes, "status": status,
         "model": model}
    if usage:
        r["usage"] = usage
    r.update(extra)
    return r


class TestLaneAndLine(unittest.TestCase):
    def test_lane_of(self):
        self.assertEqual(lp.lane_of("freeinf/v1/chat/completions"), "freeinf")
        self.assertEqual(lp.lane_of("/openai/v1/x"), "openai")
        self.assertEqual(lp.lane_of(""), "default")

    def test_compact_line_shape(self):
        r = rec("2026-12-21T22:42:05Z", req_bytes=295951,
                hits={"stream_bytes": 151823})
        line = lp.compact_line(r)
        self.assertTrue(line.startswith("22:42:05"))
        self.assertIn("freeinf", line)
        self.assertIn("glm-5.3-flash", line)
        self.assertIn("200", line)
        self.assertIn("296.0k->151.8k", line)
        self.assertNotIn("attempt", line)  # attempt 1 is the quiet case

    def test_compact_line_failover_suffix(self):
        r = rec("2026-12-21T22:42:05Z", attempt=2, status=502)
        self.assertTrue(lp.compact_line(r).endswith("attempt 2"))

    def test_compact_line_partial_ts(self):
        r = rec("")
        self.assertIn("??:??:??", lp.compact_line(r))


class TestAggregate(unittest.TestCase):
    def _records(self):
        return [
            rec("2026-12-21T10:00:00Z", req_bytes=100,
                hits={"home_path": 16, "exact:aaaa11112222": 1,
                      "shape:long_token": 73, "stream_bytes": 500,
                      "compacted_tool_outputs": 2,
                      "compacted_bytes_saved": 64850},
                usage={"prompt_tokens": 69120, "completion_tokens": 1206,
                       "cache_read_tokens": 64512}),
            rec("2026-12-21T11:00:00Z", upstream="openai/v1/chat/completions",
                model="mimo-v2.6-flash-free", status=429, attempt=3,
                req_bytes=50, hits={"home_path": 1, "exact:aaaa11112222": 2,
                                    "catalog_route": 1}),
            rec("2026-12-21T12:00:00Z", status=502, req_bytes=10,
                hits={"stream_bytes": 250}),
            rec("2026-12-21T13:00:00Z",
                hits={"compacted_tool_outputs": 2,
                      "compacted_bytes_saved": 1000},
                usage={"prompt_tokens": 71564, "completion_tokens": 466,
                       "cache_read_tokens": 66816}),
        ]

    def test_counts_and_bands(self):
        a = lp.aggregate(self._records())
        self.assertEqual(a["requests"], 4)
        self.assertEqual(a["status"]["200"], 2)
        self.assertEqual(a["status"]["429"], 1)
        self.assertEqual(a["status"]["502"], 1)
        self.assertEqual(a["failover"], 1)  # only the attempt-3 record
        self.assertEqual(a["lanes"]["freeinf"], 3)
        self.assertEqual(a["lanes"]["openai"], 1)
        self.assertEqual(a["req_bytes"], 160)
        self.assertEqual(a["stream_bytes"], 750)

    def test_redaction_classes_split_from_bookkeeping(self):
        a = lp.aggregate(self._records())
        self.assertEqual(a["redact"]["home_path"], 17)
        self.assertEqual(a["redact"]["exact:*"], 3)      # aggregated
        self.assertEqual(a["redact"]["shape:long_token"], 73)
        self.assertNotIn("catalog_route", a["redact"])
        self.assertNotIn("stream_bytes", a["redact"])
        self.assertNotIn("compacted_tool_outputs", a["redact"])

    def test_compaction_and_usage(self):
        a = lp.aggregate(self._records())
        self.assertEqual(a["compacted_n"], 4)
        self.assertEqual(a["compacted_saved"], 65850)
        self.assertEqual(a["prompt"], 69120 + 71564)
        self.assertEqual(a["completion"], 1206 + 466)
        self.assertEqual(a["cache_read"], 64512 + 66816)
        self.assertEqual(a["usage_reqs"], 2)

    def test_window_extents(self):
        a = lp.aggregate(self._records())
        self.assertEqual(a["first"], "2026-12-21T10:00:00Z")
        self.assertEqual(a["last"], "2026-12-21T13:00:00Z")


class TestReadWindow(unittest.TestCase):
    def test_old_first_and_corrupt_skipped(self):
        with tempfile.TemporaryDirectory() as t:
            audit = Path(t) / "redact_audit.jsonl"
            old = Path(t) / "redact_audit.old.jsonl"
            old.write_text(
                json.dumps(rec("2026-12-20T09:00:00Z")) + "\n"
                + "{corrupt json\n"
                + json.dumps(rec("2026-12-20T10:00:00Z")) + "\n")
            audit.write_text(json.dumps(rec("2026-12-21T22:42:05Z")) + "\n")
            lp.AUDIT = audit
            try:
                records, bad = lp.read_window()
            finally:
                lp.AUDIT = Path(os.environ.get("REDACT_AUDIT",
                                               str(lp.HERE / "redact_audit.jsonl")))
            self.assertEqual(len(records), 3)
            self.assertEqual(bad, 1)
            self.assertEqual(records[0]["ts"], "2026-12-20T09:00:00Z")
            self.assertEqual(records[-1]["ts"], "2026-12-21T22:42:05Z")

    def test_absent_ledger_empty(self):
        with tempfile.TemporaryDirectory() as t:
            lp.AUDIT = Path(t) / "none.jsonl"
            try:
                records, bad = lp.read_window()
            finally:
                lp.AUDIT = Path(os.environ.get("REDACT_AUDIT",
                                               str(lp.HERE / "redact_audit.jsonl")))
            self.assertEqual((records, bad), ([], 0))


class TestDigestText(unittest.TestCase):
    def test_empty_ledger_named(self):
        a = lp.aggregate([])
        text = "\n".join(lp.digest_text(a, None, None, None, 0))
        self.assertIn("audit ledger empty", text)
        self.assertIn("no requests recorded yet", text)

    def test_window_honesty_and_cache_ratio(self):
        a = lp.aggregate(TestAggregate()._records())
        text = "\n".join(lp.digest_text(a, None, None, None, 0))
        self.assertIn("audit window 2026-12-21T10:00:00Z", text)
        self.assertIn("window only — not lifetime", text)
        self.assertIn("failover fired 1 (25.0%)", text)
        self.assertIn("cache-read", text)
        self.assertIn("% of prompt", text)
        self.assertIn("tokens (today): ledger absent", text)

    def test_carrier_down_named(self):
        a = lp.aggregate(TestAggregate()._records())
        text = "\n".join(lp.digest_text(
            a, None, None, {"up": False, "err": "connection refused"}, 0))
        self.assertIn("carrier: DOWN (connection refused)", text)
        self.assertIn("frs health", text)

    def test_canary_alarm_and_clear(self):
        a = lp.aggregate(TestAggregate()._records())
        up = {"up": True, "routes_ok": 15, "routes_total": 16,
              "canary_hit": None, "catalog": 109, "discovered": 3}
        self.assertIn("canary: no hit",
                      "\n".join(lp.digest_text(a, None, None, up, 0)))
        hit = dict(up, canary_hit="canary id b4b6e5deeec1")
        text = "\n".join(lp.digest_text(a, None, None, hit, 0))
        self.assertIn("CANARY HIT", text)

    def test_token_ledger_rendered(self):
        a = lp.aggregate(TestAggregate()._records())
        tl = {"day": "2026-12-21",
              "lanes": {"freeinf": {"prompt": 37637609,
                                    "completion": 182772,
                                    "requests": 213}}}
        text = "\n".join(lp.digest_text(a, tl, None, None, 0))
        self.assertIn("tokens (today 2026-12-21, ledger)", text)
        self.assertIn("freeinf p37637609", text)

    def test_privacy_no_hex_digest_in_output(self):
        # the audit line carries body_sha256; the pane must never print it
        a = lp.aggregate([rec("2026-12-21T10:00:00Z", req_bytes=10,
                              body_sha256="c" * 64,
                              hits={"exact:1dd2416490a8": 1})])
        text = "\n".join(lp.digest_text(
            a, None, None,
            {"up": True, "routes_ok": 1, "routes_total": 1,
             "canary_hit": None, "catalog": 1, "discovered": 0}, 0))
        self.assertIsNone(re.search(r"[0-9a-f]{64}", text),
                          "64-hex digest leaked into the pane")


class TestAuditTail(unittest.TestCase):
    def test_append_poll_and_rotation(self):
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / "redact_audit.jsonl"
            old = Path(t) / "redact_audit.old.jsonl"
            tail = lp.AuditTail(path)
            try:
                # rec A lands and is tailed
                path.write_text(json.dumps(rec("2026-12-21T10:00:00Z")) + "\n")
                self.assertEqual([r["ts"] for r in tail.poll()],
                                 ["2026-12-21T10:00:00Z"])
                # rec B lands and is tailed
                with open(path, "a") as f:
                    f.write(json.dumps(rec("2026-12-21T11:00:00Z")) + "\n")
                self.assertEqual([r["ts"] for r in tail.poll()],
                                 ["2026-12-21T11:00:00Z"])
                # rec D lands but is NOT tailed, then the carrier
                # rotates (rename) and a fresh file takes E
                with open(path, "a") as f:
                    f.write(json.dumps(rec("2026-12-21T12:00:00Z")) + "\n")
                os.replace(path, old)
                path.write_text(json.dumps(rec("2026-12-21T13:00:00Z")) + "\n")
                got = [r["ts"] for r in tail.poll()]
                # D surfaces from the renamed old file, E from the fresh
                self.assertEqual(got, ["2026-12-21T12:00:00Z",
                                       "2026-12-21T13:00:00Z"])
                # steady state on the fresh file
                with open(path, "a") as f:
                    f.write(json.dumps(rec("2026-12-21T14:00:00Z")) + "\n")
                self.assertEqual([r["ts"] for r in tail.poll()],
                                 ["2026-12-21T14:00:00Z"])
            finally:
                tail.close()

    def test_partial_line_held_until_complete(self):
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / "audit.jsonl"
            tail = lp.AuditTail(path)
            try:
                full = json.dumps(rec("2026-12-21T10:00:00Z"))
                with open(path, "wb") as f:
                    f.write(full[:20].encode())     # no newline yet
                self.assertEqual(tail.poll(), [])
                with open(path, "ab") as f:
                    f.write(full[20:].encode() + b"\n")
                self.assertEqual([r["ts"] for r in tail.poll()],
                                 ["2026-12-21T10:00:00Z"])
            finally:
                tail.close()

    def test_start_at_end_is_tail_f_semantics(self):
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / "audit.jsonl"
            tail = lp.AuditTail(path, start_at_end=True)
            try:
                # pre-existing history does NOT replay on the first poll
                path.write_text(
                    json.dumps(rec("2026-12-21T10:00:00Z")) + "\n"
                    + json.dumps(rec("2026-12-21T11:00:00Z")) + "\n")
                self.assertEqual(tail.poll(), [])
                # only records after the start point surface
                with open(path, "a") as f:
                    f.write(json.dumps(rec("2026-12-21T12:00:00Z")) + "\n")
                self.assertEqual([r["ts"] for r in tail.poll()],
                                 ["2026-12-21T12:00:00Z"])
            finally:
                tail.close()

    def test_corrupt_line_skipped_in_tail(self):
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / "audit.jsonl"
            tail = lp.AuditTail(path)
            try:
                with open(path, "a") as f:
                    f.write("{broken\n")
                    f.write(json.dumps(rec("2026-12-21T10:00:00Z")) + "\n")
                self.assertEqual([r["ts"] for r in tail.poll()],
                                 ["2026-12-21T10:00:00Z"])
            finally:
                tail.close()


class _HealthHandler(http.server.BaseHTTPRequestHandler):
    payload = {}

    def do_GET(self):
        body = json.dumps(self.payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):  # silence the test console
        pass


class TestHealthDigest(unittest.TestCase):
    def test_dead_carrier_degrades_named(self):
        lp.HEALTH_URL = "http://127.0.0.1:1/__health"  # nothing listens
        try:
            h = lp.health_digest(timeout=0.5)
        finally:
            lp.HEALTH_URL = "http://127.0.0.1:8130/__health"
        self.assertFalse(h["up"])
        self.assertTrue(h["err"])

    def test_live_carrier_parses(self):
        _HealthHandler.payload = {"routes": {"a": True, "b": False},
                                  "discovered_models": 3,
                                  "catalog_models": 109,
                                  "canary_hit": None}
        srv = http.server.HTTPServer(("127.0.0.1", 0), _HealthHandler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        lp.HEALTH_URL = f"http://127.0.0.1:{srv.server_port}/__health"
        try:
            h = lp.health_digest(timeout=2)
        finally:
            srv.shutdown()
            srv.server_close()
            lp.HEALTH_URL = "http://127.0.0.1:8130/__health"
        self.assertTrue(h["up"])
        self.assertEqual(h["routes_ok"], 1)
        self.assertEqual(h["routes_total"], 2)
        self.assertEqual(h["catalog"], 109)
        self.assertIsNone(h["canary_hit"])


class TestReachDigest(unittest.TestCase):
    def test_buckets_and_top_dead(self):
        with tempfile.TemporaryDirectory() as t:
            lp.REACH = Path(t) / "reach.json"
            try:
                now = 1000.0
                lp.REACH.write_text(json.dumps({
                    "m1": {"ok": True, "code": 200, "ts": now - 5,
                           "dead_streak": 0},
                    "m2": {"ok": None, "code": 503, "ts": now - 60,
                           "dead_streak": 15},
                    "m3": {"ok": None, "code": 429, "ts": now - 10,
                           "dead_streak": 0, "unk_streak": 2}}))
                rd = lp.reach_digest(now=now)
            finally:
                lp.REACH = lp.HERE / "reach.json"
            self.assertEqual(rd["ok"], 1)
            self.assertEqual(rd["dead"], 1)
            self.assertEqual(rd["unknown"], 1)
            self.assertEqual(rd["stalest_age_s"], 60)
            self.assertEqual(rd["top_dead"], ("m2", 15))

    def test_absent_reach_degrades(self):
        with tempfile.TemporaryDirectory() as t:
            lp.REACH = Path(t) / "none.json"
            try:
                self.assertIsNone(lp.reach_digest())
            finally:
                lp.REACH = lp.HERE / "reach.json"


if __name__ == "__main__":
    unittest.main()
