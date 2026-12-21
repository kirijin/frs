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
  RT14 Exact-rule hit NAMES are hashed: the audit ledger never carries
      the identity value it redacted ("never the content itself").
  RT15 Upstream redirects are followed only within the lane's own
      origin: a cross-origin 3xx never receives the Authorization the
      carrier attaches, and surfaces to the client instead.
  RT16 Transfer-Encoding requests are refused with a named 400: a
      chunked body was silently dropped and desynced the socket.
  RT17 The handler carries a client-socket timeout (no forever-parked
      threads on idle/stalled connections).
  RT18 Catalog snapshots are taken under the discover lock (request
      threads cannot die on 'dictionary changed size during iteration').
  RT19 Reach annotations read the ORIGINAL mid - a redacted display id
      keeps its availability row.

Runs the proxy module in subprocesses against a synthetic fixture catalog
(REDSRC override for CI, default = the installed carrier), like
test_ordering.py.
"""
import hashlib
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
            {"id": "leakme-token-model", "route": "zeta",
             "upstream_model": "leakme-token-model"},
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
    "rules.json": {"_doc": "fixture",
                   "exact": {"leakme-token": {"ph": "[X]"}},
                   "shapes": []},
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
    # RT19: a redacted display id keeps its availability annotation - the
    # lookup must use the ORIGINAL mid, not the redacted label
    rp.REACH_STATE["leakme-token-model"] = {"ok": True, "code": 200, "ts": _t.time()}
    _rows19 = json.loads(rp.union_models_response())["data"]
    _x19 = [r for r in _rows19 if r["id"].startswith("[X]-model")]
    out["rt19_present"] = bool(_x19)
    out["rt19_availability"] = _x19[0].get("availability") if _x19 else None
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

def _drive(cl, body=b"", method="GET", extra=None):
    h = rp.Handler.__new__(rp.Handler)
    msg = _email.message.Message()
    if cl is not None:
        msg["Content-Length"] = cl
    for k, v in (extra or {}).items():
        msg[k] = v
    h.headers = msg
    h.rfile = _SpyBody(body)
    h.path = "/v1/models"          # served locally — no upstream
    relayed = []
    h._relay = lambda status, payload, hdrs: relayed.append((status, payload))
    sink = _io.StringIO()          # capture the named-refusal print: it is
    with _ctxlib.redirect_stdout(sink):   # evidence, and must not pollute
        h._forward(method)                # the runner's JSON stdout
    return h.rfile.calls, relayed, sink.getvalue()

calls, relayed, named = _drive(str(rp.MAX_REQUEST_BYTES + 1))
out["rt13_cap"] = (calls,
                   relayed[0][0] if relayed else None,
                   json.loads(relayed[0][1])["error"]["type"] if relayed else None,
                   "request body refused" in named)
calls, relayed, named = _drive("-1")     # read(-1) reads until EOF = unbounded
out["rt13_neg"] = (calls, relayed[0][0] if relayed else None,
                   "request body refused" in named)
calls, relayed, named = _drive("garbage")
out["rt13_garbage"] = (calls, relayed[0][0] if relayed else None,
                       "request body refused" in named)
calls, relayed, named = _drive("5", b"hello")
out["rt13_pass"] = (calls, relayed[0][0] if relayed else None, named)

# ---- R5 (2026-12-20): RT14/RT15/RT16/RT17/RT18 --------------------------
# RT14: hit names never carry the identity value itself
hits14 = {}
out["rt14_redacted"] = rp.redact_text("hello leakme-token", hits14)
out["rt14_hit_names"] = sorted(k for k in hits14 if k.startswith("exact:"))
out["rt14_value_absent"] = all("leakme-token" not in k for k in hits14)

# RT16: Transfer-Encoding is refused with a named 400 before any read
calls, relayed, named = _drive(None, method="POST",
                               extra={"Transfer-Encoding": "chunked",
                                      "Content-Type": "application/json"})
out["rt16_te"] = (calls, relayed[0][0] if relayed else None,
                  json.loads(relayed[0][1])["error"]["type"] if relayed else None,
                  "Transfer-Encoding" in named)

# RT17: the handler carries a client-socket timeout (default pinned)
out["rt17_timeout"] = rp.Handler.timeout

# RT18: snapshots are plain lists equivalent to the live table
out["rt18_snapshot"] = (isinstance(rp._catalog_snapshot(), list)
                        and dict(rp._catalog_snapshot())
                        == dict(rp.CATALOG_MODELS.items()))

# RT15: redirects are followed only within the lane origin. Real loopback
# servers: a redirector that 302s wherever X-Redir-To says, and a
# collector that records every hit. The Authorization the carrier
# attaches must NEVER reach the collector on another origin.
import threading as _th, urllib.request as _ur, urllib.error as _ue
from http.server import BaseHTTPRequestHandler as _BH
from http.server import ThreadingHTTPServer as _TH
_hits15 = []
class _Hop(_BH):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def do_GET(self):
        _hits15.append(self.path)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")
class _Redir(_BH):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path == "/local":
            # same-origin redirect target: terminate with a 200 here -
            # urllib re-sends the ORIGINAL headers on the followed
            # request (X-Redir-To included), so a second redirector hop
            # would loop forever
            _hits15.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
            return
        self.send_response(302)
        self.send_header("Location",
                         _rbase + "/local" if self.path == "/near"
                         else self.headers.get("X-Redir-To", ""))
        self.send_header("Content-Length", "0")
        self.end_headers()
    do_POST = do_GET
def _mk(handler):
    s = _TH(("127.0.0.1", 0), handler)
    _th.Thread(target=s.serve_forever, daemon=True).start()
    return s.server_address[1]
_rport, _cport = _mk(_Redir), _mk(_Hop)
_rbase = "http://127.0.0.1:%d" % _rport

def _open15(target, dest):
    r = _ur.Request(target, headers={"User-Agent": "guard-probe",
                                    "X-Redir-To": dest})
    r.add_header("Authorization", "Bearer " + "z" * 6)
    try:
        with rp._OPENER.open(r, timeout=5):
            return "followed"
    except _ue.HTTPError as e:
        return "httperror:%d" % e.code
    except Exception as e:
        return "err:%s" % type(e).__name__

_collect15 = "http://127.0.0.1:%d/collect" % _cport
_n = len(_hits15)
out["rt15_cross"] = _open15(_rbase + "/away", _collect15)
out["rt15_cross_hits"] = len(_hits15) - _n      # the other origin is NOT reached
_n = len(_hits15)
out["rt15_same"] = _open15(_rbase + "/near", _rbase + "/local")
out["rt15_same_hits"] = len(_hits15) - _n       # the same origin follows

# RT15 end-to-end through _forward: a chat POST to the hostile lane with
# a configured lane key - the 302 surfaces to the client, the collector
# on the other origin stays silent.
rp.ROUTE_KEYS["lane1"] = "sk-test-" + "0f0f"
rp.ROUTES["/lane1"] = _rbase
rp.ROUTES["lane1"] = _rbase
_body15 = json.dumps({"model": "m1",
                      "messages": [{"role": "user", "content": "hi"}]}).encode()
_h15 = rp.Handler.__new__(rp.Handler)
_m15 = _email.message.Message()
_m15["Content-Type"] = "application/json"
_m15["Content-Length"] = str(len(_body15))
_h15.headers = _m15
_h15.rfile = _SpyBody(_body15)
_h15.path = "/lane1/v1/chat/completions"
# the redirect target rides a request header; _outbound_headers passes
# it through, so the hostile lane knows where to 302
_h15.headers["X-Redir-To"] = _collect15
_relayed15 = []
_h15._relay = lambda s, p, hh: _relayed15.append((s, p))
_n = len(_hits15)
_sink15 = _io.StringIO()
with _ctxlib.redirect_stdout(_sink15):
    _h15._forward("POST")
out["rt15_fwd"] = (_relayed15[0][0] if _relayed15 else None,
                   len(_hits15) - _n)

# RT22: a hostile upstream id containing " [" stays selectable - the
# roster tag is the LAST bracket group (rsplit), not the first
rp.CATALOG_MODELS["weird [mid"] = ("lane1", "weird [mid")
rp.DISCOVERED["weird [mid"] = {"route": "lane1", "ts": 0.0}
_body22 = json.dumps({"model": "weird [mid [lane1]",
                      "messages": [{"role": "user", "content": "hi"}]}).encode()
_h22 = rp.Handler.__new__(rp.Handler)
_m22 = _email.message.Message()
_m22["Content-Type"] = "application/json"
_m22["Content-Length"] = str(len(_body22))
_h22.headers = _m22
_h22.rfile = _SpyBody(_body22)
_h22.path = "/lane1/v1/chat/completions"
_h22.headers["X-Redir-To"] = _collect15
_relayed22 = []
_h22._relay = lambda s, p, hh: _relayed22.append((s, p))
_sink22 = _io.StringIO()
with _ctxlib.redirect_stdout(_sink22):
    _h22._forward("POST")
out["rt22_label"] = [_relayed22[0][0] if _relayed22 else None]
out["rt22_rsplit"] = "weird [mid [lane1]".rsplit(" [", 1)[0]
# discriminator: the audit line names the model the chain actually
# resolved - the first-split mutant lands on the default chain with
# model=None yet relays the same 302 from the same lane
try:
    _a22 = json.loads(open(os.environ["REDACT_AUDIT"]).read()
                      .strip().splitlines()[-1])
    out["rt22_model"] = _a22.get("model")
except Exception as e:
    out["rt22_model"] = "audit-read-fail:%s" % type(e).__name__

# RT34 (R10): the relay contract END-TO-END with the REAL CarrierServer
# and a REAL client. The RT15/RT22 drives mock _relay - which is how the
# list/dict mismatch hid for five rounds: every forwarded response died
# mid-write (success swallowed into a glued 200+502 stream, error reset
# bare). A forwarded 200 must arrive complete and parseable; a
# forwarded error must arrive with its body.
import socket as _socket
import subprocess as _subprocess
import threading as _th2
from http.server import BaseHTTPRequestHandler as _BH2
from http.server import ThreadingHTTPServer as _TH2
_up_recv = {"len": 0, "body": b""}
class _Up(_BH2):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        _up_recv["body"] = self.rfile.read(n) if n else b""
        _up_recv["len"] = len(_up_recv["body"])
        data = b'{"choices":[{"message":{"content":"stub-ok"},"finish_reason":"stop"}]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers(); self.wfile.write(data)
    def do_DELETE(self):
        self.send_response(409)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "20")
        self.end_headers(); self.wfile.write(b'{"e":"conflict-xyz-00"}')
_upsrv = _TH2(("127.0.0.1", 0), _Up)
_th2.Thread(target=_upsrv.serve_forever, daemon=True).start()
_up_port = _upsrv.server_address[1]
rp.ROUTES["/up"] = "http://127.0.0.1:%d" % _up_port
rp.ROUTES["up"] = "http://127.0.0.1:%d" % _up_port
rp.CATALOG_MODELS["up-model"] = ("up", "up-model")
_cs = rp.CarrierServer(("127.0.0.1", 0), rp.Handler)
_th2.Thread(target=_cs.serve_forever, daemon=True).start()
_cs_port = _cs.server_address[1]
def _client34(raw, timeout=10):
    s = _socket.create_connection(("127.0.0.1", _cs_port), timeout=timeout)
    s.sendall(raw); s.settimeout(timeout)
    buf = b""
    while True:
        d = s.recv(65536)
        if not d: break
        buf += d
    s.close()
    return buf
_upbody = json.dumps({"model": "up-model",
                      "messages": [{"role": "user", "content": "hi"}]}).encode()
_r34a = _client34(b"POST /up/v1/chat/completions HTTP/1.1\r\nHost: x\r\n"
                  b"Connection: close\r\n"
                  b"Content-Type: application/json\r\nContent-Length: %d\r\n\r\n%s"
                  % (len(_upbody), _upbody))
out["rt34_200"] = [_r34a.split(b"\r\n")[0].decode(errors="replace"),
                   b"stub-ok" in _r34a]
_r34b = _client34(b"DELETE /up/v1/models/x HTTP/1.1\r\nHost: x\r\n"
                  b"Connection: close\r\n\r\n")
out["rt34_err"] = [_r34b.split(b"\r\n")[0].decode(errors="replace"),
                   b"conflict-xyz" in _r34b]

# RT36 (R14): SSE passthrough. A stub upstream sends three SSE events
# with 0.4s sleeps between them; a real client through the REAL
# CarrierServer must see the first event at ~t0 (TTFT) and the full
# stream by ~t0+0.9 - under the buffered pre-R14 code TTFT == total.
import time as _time36
class _Sse(_BH2):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n: self.rfile.read(n)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for i in range(1, 4):
            ev = ('data: {"event": %d}\n\n' % i).encode()
            self.wfile.write(("%x\r\n" % len(ev)).encode() + ev + b"\r\n")
            self.wfile.flush()
            if i < 3:
                time.sleep(0.4)
        done = b"data: [DONE]\n\n"
        self.wfile.write(("%x\r\n" % len(done)).encode() + done + b"\r\n")
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()
_ssesrv = _TH2(("127.0.0.1", 0), _Sse)
_th2.Thread(target=_ssesrv.serve_forever, daemon=True).start()
_sse_port = _ssesrv.server_address[1]
rp.ROUTES["/sse"] = "http://127.0.0.1:%d" % _sse_port
rp.ROUTES["sse"] = "http://127.0.0.1:%d" % _sse_port
rp.CATALOG_MODELS["sse-model"] = ("sse", "sse-model")
_csse = rp.CarrierServer(("127.0.0.1", 0), rp.Handler)
_th2.Thread(target=_csse.serve_forever, daemon=True).start()
_csse_port = _csse.server_address[1]
def _client_sse(timeout=15):
    s = _socket.create_connection(("127.0.0.1", _csse_port), timeout=timeout)
    s.sendall(b"POST /sse/v1/chat/completions HTTP/1.1\r\nHost: x\r\n"
              b"Connection: close\r\nContent-Type: application/json\r\n"
              b"Content-Length: %d\r\n\r\n%s"
              % (len(_ssebody), _ssebody))
    s.settimeout(timeout)
    events, t_first, t_last = [], None, None
    buf = b""
    try:
        while True:
            d = s.recv(65536)
            if not d: break
            now = _time36.monotonic()
            if t_first is None and (b"event" in d or b"data:" in d):
                t_first = now
            t_last = now
            buf += d
    except _socket.timeout:
        pass
    s.close()
    return buf, (t_first, t_last)
_ssebody = json.dumps({"model": "sse-model", "stream": True,
                       "messages": [{"role": "user", "content": "hi"}]}).encode()
_t0sse = _time36.monotonic()
_cap36 = _io.StringIO()
with _ctxlib.redirect_stdout(_cap36):
    _ssebuf, (_tf, _tl) = _client_sse()
    for _ in range(20):                # the journal line lands in _cap36
        if "stream ended" in _cap36.getvalue():
            break
        time.sleep(0.1)
_ttft = (_tf - _t0sse) if _tf else None
_total = (_tl - _t0sse) if _tl else None
out["rt36_ttft"] = [round(_ttft, 2) if _ttft is not None else None,
                    round(_total, 2) if _total is not None else None]
out["rt36_stream_complete"] = (b'"event": 3' in _ssebuf
                               and b"data: [DONE]" in _ssebuf)
out["rt36_status"] = _ssebuf.split(b"\r\n")[0].decode(errors="replace")
out["rt36_end_named"] = "stream ended" in _cap36.getvalue()
# the buffered fallback: a stream=true request answered by a NON-SSE
# response stays on the buffered path (complete JSON, Content-Length)
class _NoSse(_BH2):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n: self.rfile.read(n)
        data = b'{"choices":[{"message":{"content":"buffered"},"finish_reason":"stop"}]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers(); self.wfile.write(data)
_nossesrv = _TH2(("127.0.0.1", 0), _NoSse)
_th2.Thread(target=_nossesrv.serve_forever, daemon=True).start()
rp.ROUTES["/nosses"] = "http://127.0.0.1:%d" % _nossesrv.server_address[1]
rp.ROUTES["nosses"] = rp.ROUTES["/nosses"]
rp.CATALOG_MODELS["nosse-model"] = ("nosses", "nosse-model")
_nbody = json.dumps({"model": "nosse-model", "stream": True,
                     "messages": [{"role": "user", "content": "hi"}]}).encode()
_rnosse = _client34(b"POST /nosses/v1/chat/completions HTTP/1.1\r\nHost: x\r\n"
                    b"Connection: close\r\nContent-Type: application/json\r\n"
                    b"Content-Length: %d\r\n\r\n%s" % (len(_nbody), _nbody))
out["rt36_buffered_fallback"] = [
    _rnosse.split(b"\r\n")[0].decode(errors="replace"),
    b"buffered" in _rnosse and b"Content-Length:" in _rnosse]

# RT36b (R15): the stream-END contract. The journal names WHY the stream
# ended and the audit carries the streamed byte count. Two cases:
# (a) the client aborts mid-stream - named, and the carrier SURVIVES;
# (b) the upstream closes early - "[DONE] never sent" is named and
#     stream_bytes lands in the audit.
class _SseAbort(_BH2):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n: self.rfile.read(n)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for i in range(1, 11):        # enough post-close writes to hit EPIPE
            ev = ('data: {"tick": %d}\n\n' % i).encode()
            self.wfile.write(("%x\r\n" % len(ev)).encode() + ev + b"\r\n")
            self.wfile.flush()
            time.sleep(0.1)
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()
_abortsrv = _TH2(("127.0.0.1", 0), _SseAbort)
_th2.Thread(target=_abortsrv.serve_forever, daemon=True).start()
rp.ROUTES["/abort"] = "http://127.0.0.1:%d" % _abortsrv.server_address[1]
rp.ROUTES["abort"] = rp.ROUTES["/abort"]
rp.CATALOG_MODELS["abort-model"] = ("abort", "abort-model")
_abbody = json.dumps({"model": "abort-model", "stream": True,
                      "messages": [{"role": "user", "content": "hi"}]}).encode()
_cap = _io.StringIO()
with _ctxlib.redirect_stdout(_cap):
    s = _socket.create_connection(("127.0.0.1", _csse_port), timeout=10)
    s.sendall(b"POST /abort/v1/chat/completions HTTP/1.1\r\nHost: x\r\n"
              b"Connection: close\r\nContent-Type: application/json\r\n"
              b"Content-Length: %d\r\n\r\n%s" % (len(_abbody), _abbody))
    s.settimeout(5)
    first = b""
    try:
        while b"data:" not in first:
            d = s.recv(4096)
            if not d: break
            first += d
    except _socket.timeout:
        pass
    s.close()                          # the client leaves mid-stream
    for _ in range(30):                # the journal line lands in _cap
        if "client disconnected" in _cap.getvalue():
            break
        time.sleep(0.1)
_abort_named = "client disconnected" in _cap.getvalue()
_alive = _client34(b"GET /v1/models HTTP/1.1\r\nHost: x\r\n"
                   b"Connection: close\r\n\r\n")
out["rt36b_abort"] = [_abort_named,
                      _alive.split(b"\r\n")[0].decode(errors="replace")]

class _SseShort(_BH2):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n: self.rfile.read(n)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        ev = b'data: {"partial": true}\n\n'
        self.wfile.write(("%x\r\n" % len(ev)).encode() + ev + b"\r\n")
        self.wfile.flush()
        # NO [DONE], NO terminating chunk: the upstream just closes
_shortsrv = _TH2(("127.0.0.1", 0), _SseShort)
_th2.Thread(target=_shortsrv.serve_forever, daemon=True).start()
rp.ROUTES["/short"] = "http://127.0.0.1:%d" % _shortsrv.server_address[1]
rp.ROUTES["short"] = rp.ROUTES["/short"]
rp.CATALOG_MODELS["short-model"] = ("short", "short-model")
_shbody = json.dumps({"model": "short-model", "stream": True,
                      "messages": [{"role": "user", "content": "hi"}]}).encode()
_cap2 = _io.StringIO()
with _ctxlib.redirect_stdout(_cap2):
    _shbuf = _client34(b"POST /short/v1/chat/completions HTTP/1.1\r\nHost: x\r\n"
                       b"Connection: close\r\nContent-Type: application/json\r\n"
                       b"Content-Length: %d\r\n\r\n%s" % (len(_shbody), _shbody))
    for _ in range(20):                # the journal line lands in _cap2
        if "stream ended" in _cap2.getvalue():
            break
        time.sleep(0.1)
_short_named = ("upstream closed" in _cap2.getvalue()
                and "[DONE] never sent" in _cap2.getvalue())
_last_audit = json.loads(open(os.environ["REDACT_AUDIT"]).read()
                         .strip().splitlines()[-1])
out["rt36b_short"] = [_short_named,
                      b"partial" in _shbuf,
                      _last_audit.get("hits", {}).get("stream_bytes")]

# RT37 (R15): the request re-serialization must not expand non-ASCII -
# json.dumps' default ensure_ascii=True escapes cyrillic to 6-byte
# \uXXXX sequences (2.82x measured) - a russian-heavy session crossed
# the upstream's 32MiB cap (the user-visible 413 on compaction). The
# request path now serializes UTF-8: the upstream receives the body at
# its original size, cyrillic intact.
_rutext = "Проверка контекста — сессия с русским текстом и выводами инструмента. " * 2000
_rubody = json.dumps({"model": "up-model", "stream": False,
                      "messages": [{"role": "user", "content": _rutext}]},
                     ensure_ascii=False).encode("utf-8")
_client34(b"POST /up/v1/chat/completions HTTP/1.1\r\nHost: x\r\n"
          b"Connection: close\r\nContent-Type: application/json\r\n"
          b"Content-Length: %d\r\n\r\n%s" % (len(_rubody), _rubody))
_ratio = round(_up_recv["len"] / len(_rubody), 2)
_out_decoded = _up_recv["body"].decode("utf-8", errors="replace")
out["rt37"] = [_up_recv["len"], len(_rubody), _ratio,
               "Проверка контекста" in _out_decoded]

# RT38 (R16): a garbage env value must not kill the carrier at boot -
# the F1 class (the corrupt-ENV boot-kill). The boot with the plausible
# operator typo survives, names the rejection, and applies the default.
_bootenv = dict(os.environ)
_bootenv["REDACT_MAX_REQUEST"] = "64MB"    # the plausible typo: a unit suffix
_boot = _subprocess.run([sys.executable, "-c",
    "import sys, os; sys.path.insert(0, os.environ['REDSRC']);"
    "import redactproxy as rp; print(rp.MAX_REQUEST_BYTES)"],
    capture_output=True, text=True, env=_bootenv, timeout=120)
_boot_out = _boot.stdout.strip().splitlines()
out["rt38_boot"] = [_boot.returncode,
                    any("is not an integer" in l for l in _boot_out),
                    _boot_out[-1] if _boot_out else ""]

# RT37b: the client-facing roster carries UTF-8 ids (the consistency
# sweep - the escaped \\uXXXX form would be invisible garbage to any
# client that displays raw bytes)
_cyr_id = "модель-кириллица"
rp.CATALOG_MODELS[_cyr_id] = ("sse", _cyr_id)
_roster = _client34(b"GET /v1/models HTTP/1.1\r\nHost: x\r\n"
                    b"Connection: close\r\n\r\n")
out["rt37b_roster"] = [_cyr_id.encode("utf-8") in _roster,
                       b"\\u043c" not in _roster]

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

    # ---- RT19: redacted display id keeps its availability row ----
    check("RT19 redacted id present on roster", g["rt19_present"], True)
    check("RT19 redacted id availability via original mid",
          g["rt19_availability"], "ok")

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

    # ---- R5: RT14 hashed hit names, RT15 origin-scoped redirects,
    # RT16 named Transfer-Encoding refusal, RT17 client timeout,
    # RT18 locked catalog snapshots ----
    rt14_expected = "exact:" + hashlib.sha256(b"leakme-token").hexdigest()[:12]
    check("RT14 exact rule still redacts", g["rt14_redacted"], "hello [X]")
    check("RT14 hit name is the value hash", g["rt14_hit_names"], [rt14_expected])
    check("RT14 hit names carry no identity value", g["rt14_value_absent"], True)
    check("RT16 TE: no read, named 400 refusal", g["rt16_te"],
          [[], 400, "redactproxy_unsupported_framing", True])
    check("RT17 handler client-socket timeout pinned", g["rt17_timeout"], 75)
    check("RT18 snapshot is a locked list copy", g["rt18_snapshot"], True)
    check("RT15 cross-origin 3xx refused", g["rt15_cross"], "httperror:302")
    check("RT15 cross-origin target never reached", g["rt15_cross_hits"], 0)
    check("RT15 same-origin redirect follows", g["rt15_same"], "followed")
    check("RT15 same-origin target hit once", g["rt15_same_hits"], 1)
    check("RT15 via carrier: 302 surfaces to the client, key stays local",
          g["rt15_fwd"], [302, 0])
    check("RT22 hostile bracket id stays selectable (tag is the last group)",
          g["rt22_label"], [302])
    check("RT22 rsplit keeps the full mid", g["rt22_rsplit"], "weird [mid")
    check("RT22 chain resolved to the full mid, not the default", 
          g["rt22_model"], "weird [mid")
    check("RT34 forwarded 200 arrives complete (real relay)",
          g["rt34_200"], ["HTTP/1.1 200 OK", True])
    check("RT34 forwarded error arrives with its body (real relay)",
          g["rt34_err"], ["HTTP/1.1 409 Conflict", True])
    # RT36: the SSE passthrough - TTFT is the first upstream event, not
    # the total; the stream arrives complete; a non-SSE answer to a
    # stream request stays on the buffered path
    check("RT36 SSE TTFT passthrough", g["rt36_ttft"][0] is not None
          and g["rt36_ttft"][0] < 0.3
          and g["rt36_ttft"][1] > g["rt36_ttft"][0] + 0.4, True)
    check("RT36 stream arrives complete", g["rt36_stream_complete"], True)
    check("RT36 stream status", g["rt36_status"], "HTTP/1.1 200 OK")
    check("RT36 stream-end journal line captured",
          g["rt36_end_named"], True)
    check("RT36 non-SSE stream request stays buffered",
          g["rt36_buffered_fallback"], ["HTTP/1.1 200 OK", True])
    check("RT36b client abort named in the journal",
          g["rt36b_abort"][0], True)
    check("RT36b carrier survives the abort",
          g["rt36b_abort"][1], "HTTP/1.1 200 OK")
    check("RT36b upstream-close named ([DONE] never sent)",
          g["rt36b_short"][0], True)
    check("RT36b partial stream delivered", g["rt36b_short"][1], True)
    check("RT36b stream_bytes audited",
          isinstance(g["rt36b_short"][2], int)
          and g["rt36b_short"][2] > 0, True)
    # RT37: no non-ASCII expansion - the upstream receives UTF-8 at the
    # original size (the ensure_ascii mutant expands ~2.8x and is caught
    # by the ratio bound); the cyrillic content survives the scrub
    check("RT37 cyrillic body size ratio (no expansion)",
          g["rt37"][2] < 1.5, True)
    check("RT37 cyrillic content survives", g["rt37"][3], True)
    check("RT38 garbage env boot survives", g["rt38_boot"][0], 0)
    check("RT38 garbage env rejection named in the journal",
          g["rt38_boot"][1], True)
    check("RT38 default applied", g["rt38_boot"][2], "67108864")
    check("RT37b roster carries UTF-8 ids", g["rt37b_roster"][0], True)
    check("RT37b roster carries no \\u escapes", g["rt37b_roster"][1], True)

if fails:
    print("GUARD FAIL")
    for f in fails:
        print("  ", f)
    sys.exit(1)
print("GUARD PASS: real-model mirrors-only chains, hopper tiers (256K/1M/loose),")
print("prune, roster, mirror-ctx, 413, ctx_source, RT13 body cap, RT14 hashed")
print("hit names, RT15 origin-scoped redirects, RT16 TE refusal, RT17 timeout,")
print("RT18 locked snapshots, RT19 redacted-mid annotations — all as contracted")
