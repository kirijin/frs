#!/usr/bin/env python3
"""redactproxy.py — local redaction proxy for cloud LLM egress.

One service, many upstreams. Sits between an OpenAI-compatible client and
any provider; every outbound JSON body is scrubbed of known identity
tokens, credential shapes and machine facts before it leaves the box.

Composite provider mode (the reason this exists):
  - catalog.json  — ordered model table: model id -> route + upstream id.
    GET /v1/models serves the union in priority order (context_length
    included — without it Hermes auto-resets sessions on unknown models).
    Ids render as "<id> [<route>]" — chat routing strips the tag before
    lookup; utility models (supplementary class) sort last.
  - Chat POSTs route by model id; the proxy rewrites the model, attaches
    the per-upstream key (from ~/.hermes/.env, name or glob), and on
    failover-status errors hops the chain: same-model alternates first,
    then priority-order models on other routes. 400/422 never fail over
    (payload bugs). Exhausted chain = visible 502.
  - Health thread probes every route (REDACT_HEALTH_INTERVAL); results in
    HEALTH and at GET /__health; unhealthy lanes skipped while alternates
    exist, retried after REDACT_UNHEALTHY_RETRY seconds.
  - Discovery thread merges new model ids from catalog discover_routes
    (per-route substring/exclude filters) into discovered.json every
    REDACT_DISCOVER_INTERVAL; entries expire after REDACT_DISCOVER_TTL.
    Upstream-served context_length/context_window is captured per model
    and refreshed every pass (catalog pins always win), plus normalized
    lane metadata (output caps, modalities, tool support, reasoning,
    moderation flags) via _norm_model.

Redaction contract (by construction, not detection):
  - exact tokens (rules.json + runtime identity facts) -> stable placeholders
  - shape regexes -> [REDACTED-*]
  - runtime facts: home path, whoami, hostname/FQDN, kernel, distro,
    own interface IPs, git identity — computed per machine at startup
  - deterministic: same input -> same output, so upstream prefix caching works

Everything else (semantics) passes untouched. That is the scope; content-class
routing stays a human decision at model-selection time.

Audit: one JSONL line per ATTEMPT — ts, route+path, attempt index, rule hit
counts, request sha256 (of the scrubbed body actually sent), response status.
Never the content itself. (R5: exact-rule hit NAMES are hashed — the ledger
never carries the identity value it redacted. Upstream redirects are
followed only within the lane's own origin; a cross-origin 3xx surfaces to
the client and the credentials stay on this side. R18: the upstream `usage`
object is recorded when the lane reports one, and rolled up per lane per
day into the token ledger — accounting only, never enforced against the
request.)

Env:
  REDACT_UPSTREAM            default upstream (no /prefix path)
  REDACT_LISTEN              default 127.0.0.1:8130
  REDACT_RULES / REDACT_CATALOG / REDACT_ROUTES / REDACT_DOTENV
  REDACT_AUDIT / REDACT_DISCOVERED / REDACT_TOKEN_LEDGER
  REDACT_HEALTH_INTERVAL     default 60
  REDACT_DISCOVER_INTERVAL   default 1800
  REDACT_DISCOVER_TTL        default 604800 (7 days)
  REDACT_UNHEALTHY_RETRY     default 15 (seconds before a dead lane is retried)
  REDACT_CHAIN_DEADLINE      default 360 (max seconds for one client request)
  REDACT_CLIENT_TIMEOUT      default 75 (client-socket seconds: an idle
                             keep-alive connection or a stalled body
                             cannot park a handler thread forever)
  REDACT_DEFAULT_CTX         default 32768 (FLOOR served for models with no
                             reported context anywhere — deliberately small so
                             an unknown can never overstate; real windows come
                             from pins, discovery capture or ctx-probe.py)
                             the failover contract: same-model mirrors
                             only — cross-model hops live only in the
                             hopper pseudo-models
  REDACT_PRUNE_MISSES        default 2 (consecutive successful listing passes
                             without a model before it auto-prunes from the
                             roster; fetch errors never count as misses)
  REDACT_POLICY              lane-level data-policy file (default
                             policy.json in the carrier dir): the
                             provider's published prompt-training stance
                             with provenance, merged into
                             may_train_on_prompts and the privacy filter
  REDACT_PRIVACY_TIER        default 1 — the X-FRS-Privacy client header
                             filters the failover chain to no-train
                             lanes (fail-closed: unverified lanes are
                             excluded); 0 = the header is ignored
  REDACT_PROBE_MAX_TOKENS    default 16 (chat-probe output budget: a 1-token
                             probe false-400s on lanes enforcing a minimum
                             output budget - the LiteLLM health-check
                             finding; billed on generated tokens, EOS stops
                             early, so the real cost stays 1-3 tokens)
  REDACT_UNKNOWN_CAP         default 7200 (cap of the escalating unknown
                             re-check gate)
  REDACT_RETRY_AFTER_CAP     default 7200 (probe Retry-After honor cap)
  REDACT_UNPRUNE_RECHECK     default 1800 (recovery-probe base for pruned
                             positions; doubles per failed attempt)
  REDACT_UNPRUNE_CAP         default 21600 (recovery-probe cap)
  REDACT_USAGE_PARSE_LIMIT   default 1048576 (usage parse skipped above this
                             response size - accounting must not tax the
                             request path)
"""

import hashlib
import json
import os
import re
import secrets
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import platform
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
UPSTREAM = os.environ.get("REDACT_UPSTREAM", "https://freeinference.org").rstrip("/")
LISTEN = os.environ.get("REDACT_LISTEN", "127.0.0.1:8130")
RULES_PATH = Path(os.environ.get("REDACT_RULES", HERE / "rules.json"))
KEYSHAPES_PATH = Path(os.environ.get("REDACT_KEY_SHAPES",
                                     RULES_PATH.parent / "key_shapes.json"))
CANARIES_PATH = Path(os.environ.get("REDACT_CANARIES", HERE / "canaries.json"))
POLICY_PATH = Path(os.environ.get("REDACT_POLICY", HERE / "policy.json"))
# R20 (CGV plan V4 v1, annotation-only federation): a PEER carrier's
# reach verdict dump, refreshed by an external timer (scp over the
# existing SSH trust). Read-only for this carrier — peer verdicts
# ANNOTATE the roster but never drive local serving decisions (the two
# boxes' egress vantages differ; the measured 43% divergence includes
# vantage-legitimate disagreement).
PEER_REACH_PATH = Path(os.environ.get("REDACT_PEER_REACH",
                                      HERE / "peer-reach.json"))


# R19 (CGV plan Task 1.1): lane-level data policies — the provider's
# published prompt-training stance with provenance. The catalog's
# per-entry `trains` field overrides when present; the lane policy fills
# the rest (discovered models carry no policy data of their own).
# Fail-closed by design: a lane with no published policy is "unknown"
# and is EXCLUDED from privacy-filtered chains.
POLICY = {}


def load_policy():
    """(lanes_dict, error) from POLICY_PATH. Only lanes with a boolean
    `trains` value are kept. Never raises: a corrupt file degrades to
    the error string (startup -> empty policies; SIGHUP -> previous
    policies kept, named)."""
    if not POLICY_PATH.exists():
        return {}, None
    try:
        with open(POLICY_PATH, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError) as e:
        return {}, str(e)
    lanes = raw.get("lanes") if isinstance(raw, dict) else None
    if not isinstance(lanes, dict):
        return {}, "policy.json: no 'lanes' object"
    out = {}
    for lane, entry in lanes.items():
        if isinstance(entry, dict) and isinstance(entry.get("trains"), bool):
            out[str(lane)] = entry
    return out, None


def _lane_trains(route):
    """True / False / None (unknown) — the lane's published training
    stance. The catalog's per-entry `trains` wins when present."""
    route = (route or "").lstrip("/")
    entry = POLICY.get(route)
    return entry.get("trains") if isinstance(entry, dict) else None


def _model_trains(mid):
    """True / False / None for a MODEL position: the discovery-captured
    per-entry value wins when present, the lane policy fills the rest.
    THE SAME merge the roster advertises — the filter and the picker
    must never disagree (the R19 review's roster-laundering finding)."""
    route, _um = CATALOG_MODELS.get(mid, (None, None))
    entry = DISCOVERED.get(mid)
    t = entry.get("trains") if isinstance(entry, dict) else None
    if t is None:
        return _lane_trains(route)
    return t


# R19: values that explicitly DECLINE the privacy tier. Any other
# non-empty X-FRS-Privacy value is intent (a client that bothered to
# send the flag means it) — a strict == "1" comparison would silently
# disable the tier on "1 " or "true" (fail-open, the review's finding).
_PRIVACY_OPT_OUT = {"", "0", "false", "off", "no"}


def _privacy_requested(headers):
    """The client's privacy intent, normalized. Requires the tier to be
    enabled (REDACT_PRIVACY_TIER); an explicit opt-out value declines;
    header absence declines."""
    if not PRIVACY_TIER:
        return False
    val = (headers.get("X-FRS-Privacy") or "").strip().lower()
    return bool(val) and val not in _PRIVACY_OPT_OUT


def _privacy_passthrough_blocked(privacy_on, method, route_name):
    """True when a FLAGGED passthrough request may not use the resolved
    lane. Prompt content rides POST bodies only — GETs pass (queries
    are redacted separately). The model-chain path enforces the same
    rule through the chain filter."""
    return bool(privacy_on and method == "POST"
                and _lane_trains(route_name) is not False)


# R20: the peer reach dump (annotation-only federation). Read lazily on
# mtime change — the file refreshes externally (a timer scp); the
# carrier never writes it and never lets it drive serving decisions.
PEER_REACH = {}
_PEER_MTIME = None


def load_peer_reach():
    """(dict, error) — same shape as reach.json. Fail-soft: corrupt or
    absent -> ({}, None) — a broken peer dump must never cost the
    carrier its own verdicts."""
    if not PEER_REACH_PATH.exists():
        return {}, None
    try:
        with open(PEER_REACH_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return {}, "not a dict"
        return {k: v for k, v in raw.items()
                if isinstance(v, dict) and "ts" in v}, None
    except (OSError, ValueError) as e:
        return {}, str(e)


def _peer_entry(mid):
    """The peer's verdict for mid when FRESH (2x the local TTL — the
    peer dump refreshes hourly; stale peer data is worse than none).
    Returns the entry dict or None. Reloads lazily on mtime change."""
    global PEER_REACH, _PEER_MTIME
    try:
        mt = PEER_REACH_PATH.stat().st_mtime
    except OSError:
        return None
    if mt != _PEER_MTIME:
        PEER_REACH, _err = load_peer_reach()
        _PEER_MTIME = mt
    pv = PEER_REACH.get(mid)
    if not isinstance(pv, dict):
        return None
    if time.time() - pv.get("ts", 0) > 2 * REACH_TTL:
        return None
    return pv
AUDIT_PATH = Path(os.environ.get("REDACT_AUDIT", HERE / "redact_audit.jsonl"))
# R18 (token economy): the day-keyed per-lane token rollup (the audit
# ledger holds the per-request history; this is the today view).
TOKEN_LEDGER = Path(os.environ.get("REDACT_TOKEN_LEDGER", HERE / "token_ledger.json"))
ROUTES_PATH = Path(os.environ.get("REDACT_ROUTES", HERE / "routes.json"))
CATALOG_PATH = Path(os.environ.get("REDACT_CATALOG", HERE / "catalog.json"))
DOTENV_PATH = Path(os.environ.get("REDACT_DOTENV", Path.home() / ".hermes/.env"))

HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "host",
    "content-length", "accept-encoding",
}

# Ollama-style probe paths local clients poll against the proxy (H3):
# answered locally with 404, never forwarded upstream.
OLLAMA_PROBES = ("/api/tags", "/api/v1/models", "/api/version", "/api/ps",
                 "/version", "/props", "/v1/props")


def load_key_shapes():
    """Prefix-gated credential shapes generated by gen_key_shapes.py
    (secrets-patterns-db import). Each entry is (prefix, compiled, name);
    redact_text runs a pattern only after its literal prefix is found in
    the string - the ungated 877-pattern variant measured 381ms per 40KB
    tool output, the gated set 0.3ms. Missing file = no extra shapes."""
    try:
        with open(KEYSHAPES_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        out = [(s["prefix"], re.compile(s["re"]), s["name"])
               for s in raw.get("key_shapes", [])]
        return out
    except FileNotFoundError:
        return []               # pre-1.3 install without the generated file
    except (ValueError, KeyError, OSError) as e:
        # a CORRUPT file silently narrowing credential redaction is a named
        # alarm, never a silent fallback (2026-12-15 pre-production audit B2)
        print("redactproxy: key_shapes.json unusable (%s) - imported "
              "credential shapes DISABLED, hand rules still active" % e,
              flush=True)
        return []


KEY_SHAPES = []


def _apply_key_shapes(text, hits):
    n = 0
    for prefix, rx, name in KEY_SHAPES:
        if prefix not in text:
            continue
        text, k = rx.subn("[REDACTED-CRED]", text)
        if k:
            n += k
            hits["keyshape:" + name] = hits.get("keyshape:" + name, 0) + k
    return text, n


def load_rules():
    global KEY_SHAPES
    with open(RULES_PATH, encoding="utf-8") as f:
        raw = json.load(f)
    exact = [(re.compile(r"\b" + re.escape(k) + r"\b", re.IGNORECASE if v.get("ci") else 0), k, v["ph"])
             for k, v in raw.get("exact", {}).items()]
    shapes = []
    for s in raw.get("shapes", []):
        rep = s.get("sub") or s.get("ph")
        if s.get("numbered") and rep.startswith("[") and rep.endswith("]"):
            rep = _numbered_sub(s["name"], rep)
        shapes.append((re.compile(s["re"]), rep, s["name"]))
    KEY_SHAPES = load_key_shapes()
    return exact, shapes


def build_rules():
    """load_rules + the machine runtime identity facts, in one callable so
    startup and SIGHUP reload share a single definition."""
    exact, shapes = load_rules()
    exact = exact + runtime_rules()
    return exact, shapes


# ---------------------------------------------------------------- canaries
# Health-probe canaries (2026-12-15 ecosystem scan, adopt #2): each boot
# mints one synthetic marker that rides ONLY in smoke-probe requests; the
# carrier scans every request body and response for reappearance of ANY
# stored canary. A canary surfacing outside its own probe is evidence a
# lane retained or replayed prompt content - named in the audit line and
# /__health, never silenced. The registry file keeps the last 8 boots so
# a leak that outlives a restart is still visible.

CANARY = ""
CANARY_HISTORY = []          # most recent first: current boot + prior boots
LAST_CANARY_HIT = None       # {"ts", "dir", "route", "which"}


def make_canaries():
    """Mint this boot's canary and roll the registry file (0600)."""
    global CANARY, CANARY_HISTORY
    import secrets as _secrets
    # token_hex(12): 11-char prefix + 24 hex = 35 chars, safely below
    # the long_token floor (40) so the canary survives its own scrubber
    CANARY = "frs-canary-" + _secrets.token_hex(12)
    try:
        prev = json.loads(CANARIES_PATH.read_text(encoding="utf-8"))
        history = [h["canary"] for h in prev.get("history", [])]
    except (OSError, ValueError, KeyError):
        history = []
    CANARY_HISTORY = [CANARY] + [c for c in history if c != CANARY][:7]
    try:
        tmp = CANARIES_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(
            {"history": [{"canary": c,
                          "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                              time.gmtime())}
                         for c in CANARY_HISTORY]}, indent=1))
        os.chmod(tmp, 0o600)
        os.replace(tmp, CANARIES_PATH)
    except OSError:
        pass                    # canaries are best-effort; never break startup
    return CANARY


def scan_canaries(data):
    """The first canary value present in data (bytes or str), or None."""
    if not data:
        return None
    as_bytes = isinstance(data, (bytes, bytearray))
    for c in CANARY_HISTORY:
        needle = c.encode() if as_bytes else c
        if needle in data:
            return c
    return None


def _record_canary_hit(direction, route, which, hits):
    """A stored canary reappeared outside its own probe. Named alarm:
    audit key + /__health field + stdout. The canary is synthetic, so
    naming it in the audit line breaks no content rule."""
    global LAST_CANARY_HIT
    LAST_CANARY_HIT = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                       "dir": direction, "route": route, "canary": which}
    hits["canary_hit"] = hits.get("canary_hit", 0) + 1
    print("redactproxy: CANARY HIT (%s, %s, %s) - a stored probe marker "
          "reappeared outside its own probe; the lane may be retaining or "
          "replaying prompt content" % (direction, route, which), flush=True)


def reload_config():
    """SIGHUP: re-read routes, rules (+ key shapes, + runtime identity
    facts) and the catalog, fail-closed - on any error the previous
    configuration stays active and the error is named. Entity maps are
    NOT touched, so numbered placeholders survive a reload."""
    global EXACT, SHAPES, KEY_SHAPES, ROUTES, CATALOG_MODELS, ROUTE_KEYS, \
        DISCOVER_ROUTES, DISCOVER_FILTER, CATALOG_CTX, SUPP_IDS, SUPP_PATTERNS, \
        POLICY
    try:
        new_routes = load_routes()
        new_exact, new_shapes = build_rules()
        (new_models, new_keys, new_dr, new_df, new_ctx,
         new_si, new_sp) = load_catalog()
        new_policy, policy_err = load_policy()
        if not POLICY_PATH.exists() and POLICY:
            # R19 review F6: a vanished file must not silently replace a
            # valid policy with an empty set — that would 502 every
            # flagged request with no named reason. Refuse only when the
            # reload would LOSE classifications; a policy-less
            # environment reloads normally (nothing to lose).
            policy_err = "policy file is missing - previous policies kept"
    except Exception as e:
        return False, str(e)
    if policy_err:
        # fail-closed: a corrupt policy file keeps the previous policies
        # (named) — a broken data-policy file must not silently widen the
        # privacy filter's lane set mid-flight.
        return False, "policy: " + policy_err + " - previous policies kept"
    if not new_models and CATALOG_MODELS:
        # load_catalog returns an empty table for a MISSING or empty
        # catalog file (its no-crash-at-startup design) - a reload that
        # would empty the fleet is a broken state, not a configuration:
        # keep the previous one (2026-12-15 pre-production audit, B1b).
        return False, ("reload would empty the fleet (catalog file "
                       "missing or empty?) - previous config kept")
    ROUTES = new_routes
    EXACT, SHAPES = new_exact, new_shapes
    POLICY = new_policy
    apply_catalog(new_models, new_keys, new_dr, new_df, new_ctx,
                  new_si, new_sp)
    return True, "%d rules + %d key shapes, %d models" % (
        len(EXACT), len(KEY_SHAPES), len(CATALOG_MODELS))


def apply_catalog(models, keys, dr, df, ctx, si, sp):
    """Bind a freshly loaded catalog and re-apply EVERY module-level
    post-load injection. Shared by startup and SIGHUP reload - the first
    reload dropped the hoppers and the discovered-model merge (2026-12-15
    pre-production audit B1, live-probed: roster 109/3 hoppers -> 33/0)
    and corrupted prune accounting (the `mid in CATALOG_MODELS` dedup
    guard stopped holding)."""
    global CATALOG_MODELS, ROUTE_KEYS, DISCOVER_ROUTES, DISCOVER_FILTER, \
        CATALOG_CTX, SUPP_IDS, SUPP_PATTERNS
    # RT18: the rebind + re-merge is one locked transaction - snapshot
    # readers (_catalog_snapshot) must never observe the new table
    # mid-build (a hopper request in that window would forward to the
    # default upstream with the hopper id untouched).
    with _DISCOVER_LOCK:
        CATALOG_MODELS = models
        ROUTE_KEYS = keys
        DISCOVER_ROUTES, DISCOVER_FILTER = dr, df
        CATALOG_CTX, SUPP_IDS, SUPP_PATTERNS = ctx, si, sp
        for _h in HOPPERS:
            CATALOG_MODELS[_h] = ("hop", _h)   # synthetic: route marker "hop"
        # re-merge the live discovery ledger: load_catalog() returns only the
        # curated table, and prune_route() relies on CATALOG_MODELS containing
        # every discovered id (the dedup guard against double-counted misses)
        for mid, entry in DISCOVERED.items():
            route = entry.get("route") if isinstance(entry, dict) else entry
            if route in ROUTES:
                CATALOG_MODELS.setdefault(mid, (route, mid))
    return len(CATALOG_MODELS)


# Numbered entity placeholders (2026-12-15 scrub audit, D3): all uuids
# collapsing to one [UUID] let the model conflate distinct entities and
# answer confidently wrong. Each numbered rule keeps a per-boot value ->
# index map, so [IP-1] and [IP-2] stay distinguishable while the
# placeholder remains deterministic within uptime (restart renumbers —
# a restart also invalidates upstream prefix caches anyway). The map is
# capped; beyond it new values fall back to the unnumbered placeholder.
_ENTITY_MAPS = {}
_ENTITY_LOCK = threading.Lock()
_ENTITY_CAP = 512
# Shared locks (defined early: apply_catalog's module-level first call at
# import time runs before the audit/persistence section below).
_AUDIT_LOCK = threading.Lock()
_DISCOVER_LOCK = threading.Lock()


def _catalog_snapshot():
    """RT18 (R5 2026-12-20): CATALOG_MODELS mutates in place (discovery
    inserts new ids, SIGHUP apply_catalog rebinds and re-merges). A bare
    .items() iteration on a request thread races the insert and dies with
    'dictionary changed size during iteration' - the client sees a bare
    connection reset. Mutators and snapshot readers share _DISCOVER_LOCK.
    Snapshot, release, then act on the copy: never hold this lock while
    calling anything that takes it itself (save_discovered,
    save_prune_state) - it is not reentrant."""
    with _DISCOVER_LOCK:
        return list(CATALOG_MODELS.items())


def _numbered_sub(name, ph):
    base = ph[:-1]                       # "[IP]" -> "[IP"

    def _sub(m):
        val = m.group(0)
        with _ENTITY_LOCK:
            mp = _ENTITY_MAPS.setdefault(name, {})
            idx = mp.get(val)
            if idx is None:
                if len(mp) >= _ENTITY_CAP:
                    return ph            # cap: collapse again past the cap
                idx = len(mp) + 1
                mp[val] = idx
        return "%s-%d]" % (base, idx)

    return _sub


def runtime_rules():
    """Machine identity facts computed at startup: whoami, home, hostname/FQDN,
    kernel release + version, distro id/version/pretty name. These join the
    exact rules, so $whoami/$uname/$lsb_release-style strings get scrubbed
    wherever they appear in tool output — on any machine, no hardcoded names."""
    import getpass
    vals = []
    # Generic account names must NOT become scrub patterns: on a box whose
    # username is "user" (or admin/system/tester), the identity rule would
    # rewrite every OpenAI "role":"user" in every request and 400 the fleet.
    # Distinctive names (pavel, lxxpro) are the useful case; generic ones are
    # skipped as false-positive factories.
    generic_names = {"user", "admin", "administrator", "system", "root",
                     "default", "tester", "guest", "oem"}
    user = os.environ.get("USER") or getpass.getuser()
    if user and user.lower() not in generic_names:
        vals.append((user, "[USER]"))
    fqdn = socket.getfqdn()
    if fqdn and len(fqdn) > 3 and fqdn.lower() not in {"localhost", "localhost.localdomain"}:
        vals.append((fqdn, "[HOST]"))
    try:
        rel = platform.release()
        # Windows release() is "11"/"10": a bare ordinal would rewrite every
        # standalone number in every body. Real kernel releases carry dots.
        if rel and len(rel) >= 3 and "." in rel:
            vals.append((rel, "[KERNEL]"))
        ver = platform.version()
        if ver and ver != rel:
            vals.append((ver, "[KERNEL]"))
    except Exception:
        pass
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            k, _, v = line.partition("=")
            v = v.strip().strip('"')
            if k == "PRETTY_NAME" and v:
                vals.append((v, "[DISTRO]"))
            elif k == "ID" and v:
                vals.append((v, "[DISTRO_ID]"))
            elif k == "VERSION_ID" and v:
                vals.append((v, "[DISTRO_VER]"))
    except OSError:
        pass
    # interface IPs of this host (resolved from hostname): v4 + v6, skip loopback
    try:
        for info in socket.getaddrinfo(HOSTNAME, None):
            ip = info[4][0]
            if ip and not ip.startswith(("127.", "::1")) and len(ip) > 2:
                vals.append((ip, "[IP]"))
    except socket.gaierror:
        pass
    # global git identity (the leak class found in the 2026-12-09 audit)
    try:
        import subprocess
        for arg, ph in (("user.name", "[NAME]"), ("user.email", "[EMAIL]")):
            r = subprocess.run(["git", "config", "--global", arg],
                               capture_output=True, text=True, timeout=3)
            v = r.stdout.strip()
            if v and len(v) > 2 and v.lower() not in generic_names:
                vals.append((v, ph))
    except Exception:
        pass
    # dedup by value (getaddrinfo returns each address per family/flags)
    seen, uniq = set(), []
    for v, ph in vals:
        if isinstance(v, str) and len(v) > 2 and v not in seen:
            seen.add(v)
            uniq.append((v, ph))
    # Do not split hyphenated path/name components: a plain \w boundary
    # turns `<user>-research` into `[USER]-research` and breaks skill/file
    # paths the model needs to read.
    return [(re.compile(r"(?<![\w-])" + re.escape(v) + r"(?![\w-])"), v, ph)
            for v, ph in uniq]


def _clean_env_value(v):
    """RT25: one dotenv dialect for every parser in the stack. An
    UNQUOTED value drops a ' # comment' tail and surrounding quotes; a
    quoted value keeps its body verbatim (a '#' inside quotes is data,
    not a comment)."""
    v = v.strip()
    if len(v) >= 2 and v[:1] in ('"', "'") and v[-1:] == v[:1]:
        return v[1:-1]
    return v.split(" #", 1)[0].strip()


def load_dotenv():
    env = {}
    if DOTENV_PATH.exists():
        for line in DOTENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                env.setdefault(k.strip(), _clean_env_value(v))
    return env


_ENVVAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def _expand_env(text, dotenv):
    """Route targets may reference install-specific values: ${NAME}/$NAME
    resolves from os.environ, then the dotenv file — machine-specific ids
    (account ids etc.) stay out of the tracked config; the template carries
    the reference, the install carries the value. Unknown names stay literal
    with one startup warning: the proxy never fails to serve because one
    route cannot resolve."""
    missing = []

    def sub(m):
        name = m.group(1) or m.group(2)
        v = os.environ.get(name)
        if v is None:
            v = dotenv.get(name)
        if not v:
            missing.append(name)
            return m.group(0)
        return v

    out = _ENVVAR_RE.sub(sub, text)
    if missing:
        print(f"redactproxy: route vars unset ({', '.join(sorted(set(missing)))}) "
              f"— looked in os.environ and {DOTENV_PATH}; affected requests "
              f"will fail upstream", flush=True)
    return out


STRIP_V1 = set()  # route names whose upstream serves no /v1: the client's /v1 prefix
                  # is stripped (pollinations-style lanes)


def load_routes():
    """path-prefix -> upstream origin (+base path). Default route: '' -> REDACT_UPSTREAM.
    Targets may use ${VAR}/$VAR for install-specific segments (see _expand_env).
    A trailing '/v1' on a target means the lane serves the OpenAI API WITHOUT the
    /v1 segment: the client's /v1/... prefix is stripped instead of forwarded,
    so /pollinations/v1/chat/completions lands on <target>/chat/completions."""
    routes = {"": UPSTREAM}
    STRIP_V1.clear()
    if ROUTES_PATH.exists():
        with open(ROUTES_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        dotenv = load_dotenv()
        for prefix, target in raw.items():
            if prefix.startswith("_"):
                continue  # doc keys are not routes
            target = _expand_env(target, dotenv).rstrip("/")
            strip = target.endswith("/v1")
            if strip:
                target = target[:-3]
                STRIP_V1.add(prefix.lstrip("/"))
            routes[prefix.rstrip("/")] = target   # prefix form: /freeinf
            routes[prefix.lstrip("/")] = target   # name form:  freeinf (catalog refs)
    return routes


ROUTES = load_routes()
HOME = os.path.expanduser("~")
HOSTNAME = socket.gethostname()
EXACT, SHAPES = build_rules()


def load_catalog():
    """Ordered model table: id -> (route, upstream_model). Plus discover config.

    key_env values may be exact env names or glob patterns (`*GROQ*API_KEY`)
    resolved against the dotenv — provider-derived names like
    HERMES_CUSTOM_API_GROQ_COM_<hex>_API_KEY differ per install."""
    if not CATALOG_PATH.exists():
        # 7-tuple to match the unpack at module level (B1: a 5-tuple here
        # crashed startup with ValueError instead of serving an empty catalog)
        return {}, {}, [], {}, {}, set(), []
    with open(CATALOG_PATH, encoding="utf-8") as f:
        cat = json.load(f)
    dotenv = load_dotenv()
    models, keys = {}, {}
    for entry in cat.get("models", []):
        models[entry["id"]] = (entry["route"], entry.get("upstream_model") or entry["id"])
    for route, env_name in cat.get("key_env", {}).items():
        keys[route] = dotenv.get(resolve_key_env(env_name, dotenv), "")
    ctx = {entry["id"]: entry["context_length"] for entry in cat.get("models", [])
           if entry.get("context_length")}
    supp = cat.get("supplementary", {})
    return (models, keys, list(cat.get("discover_routes", [])),
            dict(cat.get("discover_filter", {})), ctx,
            set(supp.get("ids", [])), list(supp.get("patterns", [])))


def resolve_key_env(env_name, dotenv):
    """Exact env name wins; otherwise fnmatch pattern (`*POE*API_KEY`).
    Deterministic: first match in sorted key order."""
    import fnmatch
    if env_name in dotenv:
        return env_name
    if any(c in env_name for c in "*?["):
        for k in sorted(dotenv):
            if fnmatch.fnmatch(k, env_name):
                return k
    return env_name


(CATALOG_MODELS, ROUTE_KEYS, DISCOVER_ROUTES, DISCOVER_FILTER,
 CATALOG_CTX, SUPP_IDS, SUPP_PATTERNS) = load_catalog()
# R19: lane data policies load at startup; a corrupt file degrades to
# EMPTY policies (every lane "unknown" — the fail-closed direction for
# the privacy filter: flagged traffic goes nowhere until the operator
# fixes the file). The notice prints in main() — import time must stay
# SILENT (the test harnesses read stdout as JSON).
POLICY, _policy_boot_err = load_policy()
if _policy_boot_err:
    _POLICY_BOOT_NOTE = ("policy load failed (%s) - lane policies empty,"
                         " the privacy filter will refuse flagged traffic"
                         % _policy_boot_err)
elif not POLICY_PATH.exists():
    _POLICY_BOOT_NOTE = ("no policy file at %s - all lanes unclassified,"
                         " the privacy filter will refuse flagged traffic"
                         % POLICY_PATH)
else:
    _POLICY_BOOT_NOTE = None
# Served for models with NO reported context anywhere. This is a FLOOR, not
# a guess: it must be small enough that no real chat model in the fleet
# serves less — overstating an unknown window builds sessions the upstream
# truncates mid-flight (the 2026-12-13 qwen-3-30b incident: served 262144,
# real 40960). Real windows come from catalog pins, discovery capture, or
# ctx-probe.py measurement; /v1/models rows carry ctx_source to tell them
# apart. Override only with evidence.
def _env_int(name, default):
    """RT38 (R16): a garbage env value must not kill the carrier at boot -
    the F1 class (the corrupt-file boot-kill was fixed; the corrupt-ENV
    was not). A valid integer is honored (any value, including 0 or
    negative - the operator's explicit choice); anything else falls back
    to the default with a named journal line."""
    raw = os.environ.get(name, "")
    try:
        return int(raw)
    except (TypeError, ValueError):
        if raw:
            print("redactproxy: %s=%r is not an integer - using the "
                  "default %s" % (name, raw, default), flush=True)
        return default


DEFAULT_CTX = _env_int("REDACT_DEFAULT_CTX", 32768)
# Headroom compaction (the RTK class, custom-built): large tool outputs in
# the request HISTORY collapse to head+tail with an elision marker. The
# LAST tool message is exempt (the model reads the newest output in full).
# Deterministic (same content -> same stub) so upstream prompt caching
# stays valid; recall = the agent re-running the command, which also
# sidesteps the reacquisition trap from our agent-token-reducers study.
COMPACT_THRESHOLD = _env_int("REDACT_COMPACT_THRESHOLD", 16384)
COMPACT_HEAD = _env_int("REDACT_COMPACT_HEAD", 4096)
COMPACT_TAIL = _env_int("REDACT_COMPACT_TAIL", 2048)
# RT20 (R6 2026-12-20): a shape regex with unbounded quantifiers is
# quadratic on hostile text - measured: the email shape takes 3.4s on
# 80KB of class-character filler and grows with the square, so a
# drive-by body could pin a carrier thread for minutes per request.
# Texts beyond one chunk scan in bounded windows with a fixed overlap;
# matches that start inside the window commit, the tail re-scans with
# the next window. Deterministic: same text -> same windows -> same
# output. Matches longer than chunk+overlap are not guaranteed - real
# credential values are far shorter.
SHAPE_CHUNK = _env_int("REDACT_SHAPE_CHUNK", 4096)
SHAPE_OVERLAP = 1024
# RT39 (R16): the emergency compaction - when the serialized request
# body still exceeds BODY_COMPACT_AT after the role-scoped pass, every
# message (except the system role and the last KEEP_TAIL) has its
# oversized string contents compacted head+tail regardless of shape.
# The rescue for the sessions the shaped pass cannot see.
BODY_COMPACT_AT = _env_int("REDACT_BODY_COMPACT_AT", 4194304)
EMERGENCY_MIN = 32768
EMERGENCY_HEAD = 16384
EMERGENCY_TAIL = 4096
EMERGENCY_KEEP_TAIL = 1
# R18: usage parse skipped above this response size (accounting must not
# tax the request path; the SSE scan is size-free).
USAGE_PARSE_LIMIT = _env_int("REDACT_USAGE_PARSE_LIMIT", 1 << 20)
# R19 (CGV plan Task 1.1): the privacy tier master switch. 1 (default) =
# the X-FRS-Privacy client header is honored; 0 = the header is ignored
# entirely (kill switch).
PRIVACY_TIER = _env_int("REDACT_PRIVACY_TIER", 1)
# RT41 (2026-12-24): the rtk-proxy normalize class, reimplemented for the
# OpenAI wire. The chain (ansi -> progress -> dedup) strips bytes no reader
# ever sees - escape sequences, transient CR-redraw frames, runs of
# identical adjacent lines - from every tool result BEFORE the 16k elision
# looks at it. Each stage is a pure function of the string's own content:
# the same history normalizes to the same bytes every turn, so the upstream
# prompt cache keeps hitting (the measured box runs 97.4% of prompt tokens
# as cache-reads - determinism is the load-bearing property, the same
# contract rtk enforces as error E010 at its proxy layer). RT41b: before
# any elision the full content lands content-addressed in the recall store
# (0600 files, TTL + size capped) and the marker names the tilde recall
# path - nothing is dropped, recovery is a file read or the re-run. Every
# knob is env-tunable; a store failure never changes wire bytes.
NORMALIZE = _env_int("REDACT_NORMALIZE", 1)
NORMALIZE_MIN = _env_int("REDACT_NORMALIZE_MIN", 512)
RECALL = _env_int("REDACT_RECALL", 1)
RECALL_TTL_DAYS = _env_int("REDACT_RECALL_TTL_DAYS", 7)
RECALL_MAX_MB = _env_int("REDACT_RECALL_MAX_MB", 256)
RECALL_DIR = Path(os.environ.get("REDACT_RECALL_DIR")
                  or (Path(os.path.dirname(os.path.abspath(__file__))) / "recall"))


def _shape_subn(rx, rep, text):
    """RT20: bounded-window shape scan. Same contract as rx.subn for
    texts up to chunk+overlap (the common case, byte-identical);
    beyond it the scan is linear in the text length instead of
    quadratic in the worst case."""
    L = len(text)
    window = SHAPE_CHUNK + SHAPE_OVERLAP
    if L <= window:
        return rx.subn(rep, text)
    out = []
    n_total = 0
    pos = 0
    while pos < L:
        seg = text[pos:pos + window]
        cut = min(len(seg), SHAPE_CHUNK)
        pieces = []
        idx = 0
        cnt = 0
        broke = False
        for m in rx.finditer(seg):
            if m.start() >= cut:
                broke = True     # starts at/after the commit line: the
                break            # next window owns it
            pieces.append(seg[idx:m.start()])
            pieces.append(rep(m) if callable(rep) else m.expand(rep))
            idx = m.end()
            cnt += 1
        pieces.append(seg[idx:cut])
        out.append("".join(pieces))
        n_total += cnt
        pos += max(idx, cut)
    return "".join(out), n_total


def is_supplementary(mid):
    """Utility class (ASR/TTS/embeddings/safety-guard): sorts last in /v1/models."""
    return mid in SUPP_IDS or any(p in mid for p in SUPP_PATTERNS)


def _model_ctx(m):
    """First positive integer among upstream context fields; None if absent."""
    for f in ("context_length", "context_window", "max_context_length"):
        v = m.get(f)
        if isinstance(v, int) and v > 0:
            return v
    return None


def _norm_model(m):
    """Normalized discovery record from an upstream model object.
    Per-lane field-name differences map here; absent facts -> key omitted.
    tools is stored as a verdict ONLY when the lane serves a features or
    parameters list (its absence there is evidence, not silence)."""
    out = {}
    ctx = _model_ctx(m)
    if ctx:
        out["ctx"] = ctx
    for f in ("max_completion_tokens", "max_output_tokens", "max_output_length"):
        v = m.get(f)
        if isinstance(v, int) and v > 0:
            out["max_out"] = v
            break
    tp = m.get("top_provider")
    if isinstance(tp, dict):
        # some lanes expose the serving window only inside top_provider
        if not out.get("ctx") and isinstance(tp.get("context_length"), int) \
                and tp["context_length"] > 0:
            out["ctx"] = tp["context_length"]
        if not out.get("max_out") and isinstance(tp.get("max_completion_tokens"), int) \
                and tp["max_completion_tokens"] > 0:
            out["max_out"] = tp["max_completion_tokens"]
        if isinstance(tp.get("is_moderated"), bool):
            out["moderated"] = tp["is_moderated"]
    arch = m.get("architecture")
    mod_in = m.get("input_modalities")
    mod_out = m.get("output_modalities")
    if not isinstance(mod_in, list) and isinstance(arch, dict):
        mod_in = arch.get("input_modalities")
    if not isinstance(mod_out, list) and isinstance(arch, dict):
        mod_out = arch.get("output_modalities")
    if mod_in:
        out["modality_in"] = mod_in
    if mod_out:
        out["modality_out"] = mod_out
    feats = m.get("supported_features")
    params = m.get("supported_parameters")
    if isinstance(feats, list) and feats:
        out["tools"] = "tools" in feats
    elif isinstance(params, list) and params:
        out["tools"] = "tools" in params
    r = m.get("reasoning")
    if isinstance(r, dict) and isinstance(r.get("supported_efforts"), list) and r["supported_efforts"]:
        out["reasoning"] = r["supported_efforts"]
    if isinstance(m.get("mayTrainOnYourPrompts"), bool):
        out["trains"] = m["mayTrainOnYourPrompts"]
    if m.get("isFree") is True:
        out["free"] = True
    return out


def _chain_skip(mid, attempt, req_has_tools, chain_len):
    """Skip reason for a failover candidate, or None. Only fallback
    attempts (attempt > 1) are filtered — the user's pinned primary is
    always tried. Requires a known-False tools verdict and a remaining
    candidate; never skips into a guaranteed 502."""
    if attempt <= 1 or not req_has_tools:
        return None
    if mid is None or chain_len <= attempt:
        return None
    entry = DISCOVERED.get(mid)
    if isinstance(entry, dict) and entry.get("tools") is False:
        return "no_tools"
    return None

def _served_ctx(mid, um=None):
    """The ctx a client was TOLD for this model: catalog pin > this id's
    discovery capture > the upstream id's capture (mirror pins share a live
    upstream id, so they inherit its live window) > DEFAULT_CTX. The failover
    guard compares SERVED values — the contract is 'the window you were shown
    never shrinks', and the client can only know what we served."""
    v = CATALOG_CTX.get(mid)
    if v:
        return v
    e = DISCOVERED.get(mid)
    if isinstance(e, dict) and e.get("ctx"):
        return e["ctx"]
    if um and um != mid:
        e = DISCOVERED.get(um)
        if isinstance(e, dict) and e.get("ctx"):
            return e["ctx"]
    return DEFAULT_CTX


HEALTH = {}       # route -> bool (last probe result)
DISCOVERED = {}   # auto-populated model id -> route (lower priority than catalog)
DISCOVER_PATH = Path(os.environ.get("REDACT_DISCOVERED", HERE / "discovered.json"))
HOPPER_FLOORS = {"256K-hopper": 262144, "1M-hopper": 1048576}
HOPPERS = tuple(HOPPER_FLOORS) + ("loose-hopper",)
apply_catalog(CATALOG_MODELS, ROUTE_KEYS, DISCOVER_ROUTES, DISCOVER_FILTER,
              CATALOG_CTX, SUPP_IDS, SUPP_PATTERNS)
HEALTH_INTERVAL = _env_int("REDACT_HEALTH_INTERVAL", 60)
DISCOVER_INTERVAL = _env_int("REDACT_DISCOVER_INTERVAL", 1800)
DISCOVER_TTL = _env_int("REDACT_DISCOVER_TTL", 604800)
UNHEALTHY_RETRY = _env_int("REDACT_UNHEALTHY_RETRY", 15)
CHAIN_DEADLINE = _env_int("REDACT_CHAIN_DEADLINE", 360)
# 413 deliberately absent: a too-large payload cannot shrink by hopping to
# another lane — it joins 400/422 in the "payload bugs never fail over" family.
FAILOVER_STATUSES = {401, 403, 408, 429, 500, 502, 503, 504}
# Failover contract (see build_failover_chain): real models chain to
# same-model mirrors on other lanes only — the model identity is the
# contract, cross-model hops do not exist outside the hopper
# pseudo-models (256K-hopper, 1M-hopper, loose-hopper), which are the
# only place model hopping happens and are strictly opt-in by
# selecting the pseudo-model.
# lane's listing for PRUNE_MISS_LIMIT CONSECUTIVE successful passes stops
# rendering and stops serving (a pruned primary answers a local 404 — it
# never hops, because its lane cannot serve it anyway). Only successful
# listings count; a fetch error is no evidence and never prunes.
PRUNE_MISS_LIMIT = _env_int("REDACT_PRUNE_MISSES", 2)
# upstream response caps: a hostile or broken lane must not be able to
# OOM the carrier through an unbounded read() (2026-12-15 BMad audit T3).
# 64MB covers any legitimate completion; error bodies are capped tighter.
MAX_RESPONSE_BYTES = _env_int("REDACT_MAX_RESPONSE", 67108864)
MAX_ERROR_BYTES = 1 << 20
# RT13 (R4 2026-12-20): the CLIENT body read had no cap — the T3 audit
# bounded the upstream read but not the client side. rfile.read(-1)
# (a negative Content-Length) reads until EOF and a huge positive length
# reads GBs into RAM; a drive-by page can reach loopback (the RT1 class).
MAX_REQUEST_BYTES = _env_int("REDACT_MAX_REQUEST", 67108864)
PRUNE_STATE_PATH = Path(os.environ.get("REDACT_PRUNE_STATE",
                                       HERE / "prune_state.json"))
PRUNED_ACTIVE = set()   # mids currently suppressed (rebuilt atomically on save)
PRUNE_STATE = {}        # {"models": {mid: {"missing": n}}, "lanes": {route: max_rows}}


def save_discovered():
    """Persist, pruning expired entries (Q6: the stale catalog no longer
    grows monotonically — anything older than DISCOVER_TTL is dropped).
    Merges with the on-disk ledger first: external writers (agentic-probe,
    the enrichment passes add fields (agentic) between discovery passes, and a
    blind memory-dump used to silently drop them (field-level merge, memory
    wins on conflicts)."""
    global DISCOVERED
    now = time.time()
    disk = {}
    try:
        with open(DISCOVER_PATH, encoding="utf-8") as f:
            disk = json.load(f)
        if not isinstance(disk, dict):
            disk = {}
    except Exception:
        disk = {}
    merged = {}
    for src in (disk, DISCOVERED):
        for mid, entry in src.items():
            ts = entry.get("ts", now) if isinstance(entry, dict) else now
            if now - ts > DISCOVER_TTL:
                continue
            if mid in merged and isinstance(merged[mid], dict) and isinstance(entry, dict):
                merged[mid] = {**merged[mid], **entry}
            else:
                merged[mid] = entry
    # Q2: rebind (atomic pointer swap) instead of clear+update — request
    # threads never observe an empty/partial dict mid-save. Single in-process
    # writer (discovery_loop), so no mutation can land on an orphaned dict.
    # Q1: tmp + os.replace — a concurrent external read (agentic-probe,
    # the enrichment passes can never see truncated JSON.
    with _DISCOVER_LOCK:
        tmp = DISCOVER_PATH.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(merged, f, indent=1)
        os.replace(tmp, DISCOVER_PATH)
    DISCOVERED = merged


def load_prune_state():
    load_reach()
    """Restore auto-prune counters. Corrupt/absent file -> empty state:
    pruning merely restarts its miss-counting (fail-safe direction)."""
    global PRUNE_STATE, PRUNED_ACTIVE
    if not PRUNE_STATE_PATH.exists():
        return
    try:
        with open(PRUNE_STATE_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            PRUNE_STATE = raw
            PRUNED_ACTIVE = {mid for mid, st in raw.get("models", {}).items()
                             if isinstance(st, dict)
                             and st.get("missing", 0) >= PRUNE_MISS_LIMIT}
    except (OSError, ValueError):
        PRUNE_STATE, PRUNED_ACTIVE = {}, set()


def save_prune_state():
    """Atomic pointer swap (Q1/Q2 pattern): external readers can never see a
    truncated file, request threads never see a partial PRUNED_ACTIVE."""
    global PRUNED_ACTIVE
    with _DISCOVER_LOCK:
        PRUNED_ACTIVE = {mid for mid, st in PRUNE_STATE.get("models", {}).items()
                         if isinstance(st, dict)
                         and (st.get("missing", 0) >= PRUNE_MISS_LIMIT
                              or st.get("chat_dead", 0) >= REACH_DEAD_STREAK)}
        tmp = PRUNE_STATE_PATH.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(PRUNE_STATE, f, indent=1)
        os.replace(tmp, PRUNE_STATE_PATH)


def prune_route(route, raw_ids, row_count):
    """Auto-remove unavailable models (fleet honesty). Called ONLY after a
    successful listing fetch for this route; a miss requires the lane to have
    answered 200 and plainly not listed the id. A response far smaller than
    the largest previously seen for this lane is treated as truncation
    (pagination/filters upstream) and skips pruning entirely — a paginating
    upstream must never mass-prune the fleet."""
    lanes = PRUNE_STATE.setdefault("lanes", {})
    prev_max = lanes.get(route, 0)
    lanes[route] = max(prev_max, row_count)
    if row_count and prev_max and row_count < prev_max * 0.5:
        return
    changed = False
    models = PRUNE_STATE.setdefault("models", {})
    # catalog pins on this route: count misses; at the limit suppress.
    # An aliased pin (upstream_model differs from the display id) is SERVED
    # when its UPSTREAM id is listed — the display id exists only here.
    for mid, (rt, um) in _catalog_snapshot():
        if rt != route:
            continue
        st = models.setdefault(mid, {"missing": 0})
        served = mid in raw_ids or (um and um != mid and um in raw_ids)
        if served:
            if st.get("missing"):
                st["missing"] = 0
                changed = True
        else:
            st["missing"] = st.get("missing", 0) + 1
            changed = True
    # discovered ids on this route: at the limit drop from the ledger
    # outright (faster than the 7d TTL; rediscovery re-adds on sight).
    # mids that are ALSO catalog pins are counted by the pin loop above —
    # counting them here too would double every miss and halve the limit.
    popped = []
    for mid, entry in list(DISCOVERED.items()):
        if not isinstance(entry, dict) or entry.get("route") != route:
            continue
        if mid in CATALOG_MODELS:
            continue
        st = models.setdefault(mid, {"missing": 0})
        if mid in raw_ids:
            if st.get("missing"):
                st["missing"] = 0
                changed = True
        else:
            st["missing"] = st.get("missing", 0) + 1
            changed = True
            if st["missing"] >= PRUNE_MISS_LIMIT:
                if DISCOVERED.pop(mid, None) is not None:
                    popped.append(mid)
    if popped:
        # purge from the on-disk ledger too: save_discovered's field-level
        # merge (disk first, memory wins) would otherwise resurrect popped
        # entries on the next sighting-save elsewhere in the loop
        with _DISCOVER_LOCK:
            try:
                with open(DISCOVER_PATH, encoding="utf-8") as f:
                    disk = json.load(f)
                if isinstance(disk, dict):
                    for mid in popped:
                        disk.pop(mid, None)
                    tmp = DISCOVER_PATH.with_suffix(".json.tmp")
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump(disk, f, indent=1)
                    os.replace(tmp, DISCOVER_PATH)
            except (OSError, ValueError):
                pass  # ledger purging is best-effort; memory state is truth
    active = {mid for mid, st in models.items()
              if isinstance(st, dict) and st.get("missing", 0) >= PRUNE_MISS_LIMIT}
    if active != PRUNED_ACTIVE:
        changed = True
    if changed:
        save_prune_state()   # also rebinds PRUNED_ACTIVE atomically


# ------------------------------------------------------------- reach (per-model chat probe)
# A1-precision follow-up: the roster lists what lanes CLAIM to serve; this
# prober checks what actually answers at chat level. Verdicts are cached
# (REACH_TTL), annotated into /v1/models, and dead models sink to the
# roster tail. Conservative classification: 200 = ok, 404/410 = the
# upstream says the model does not exist (dead), everything else
# (429/5xx/transport) = unknown - transient lane trouble is not a
# verdict on the model. One model per lane per cycle respects the
# tightest free-lane rate limits.
REACH_PATH = Path(os.environ.get("REDACT_REACH", HERE / "reach.json"))
REACH_TTL = _env_int("REDACT_REACH_TTL", 6 * 3600)
REACH_BATCH = _env_int("REDACT_REACH_BATCH", 6)
# consecutive 404/410 chat verdicts before the position is pruned from the
# fleet (the same conservatism as the listing-based PRUNE_MISS_LIMIT)
REACH_DEAD_STREAK = _env_int("REDACT_REACH_DEAD_STREAK", 2)
# a model with a dead streak re-verifies on this cadence so the prune fires
# in minutes, not after a full REACH_TTL of waiting for staleness
REACH_DEAD_RECHECK = _env_int("REDACT_REACH_DEAD_RECHECK", 300)
REACH_STATE = {}            # mid -> {"ok": bool|None, "code": int, "ts": float}
_REACH_LOCK = threading.Lock()
# S4: a transport-level failure (code 0: timeout/reset/refused) means the
# LANE is unreachable - probing more models on it just burns the cycle.
# Suspend the lane's model probes for a cooldown; any later success clears
# it. In-memory on purpose: a restart re-probes anyway.
LANE_SUSPEND = {}           # route -> until_ts (monotonic-style: time.time based)
LANE_SUSPEND_S = _env_int("REDACT_LANE_SUSPEND_S", 900)
# S1: a transient/unknown verdict is the middle band - the lane was having
# a moment. Re-verify soon (30 min) instead of letting the annotation sit
# unknown for the full 6h TTL.
REACH_UNKNOWN_RECHECK = _env_int("REDACT_REACH_UNKNOWN_RECHECK", 1800)
# R18 (token economy): the unknown band escalates like the dead band - a
# position that stays non-verifiable (rate-limited, permanently-400ing,
# lane outage) settles instead of re-probing every 30 minutes forever.
REACH_UNKNOWN_CAP = _env_int("REDACT_REACH_UNKNOWN_CAP", 7200)
# R18: the probe output budget. A 1-token probe false-400s on lanes that
# enforce a minimum output budget (the LiteLLM health-check finding,
# 2026-03: OpenAI GPT-5 family enforces min 16 for max_completion_tokens).
# Billed on GENERATED tokens - the model stops at EOS after 1-3 tokens, so
# the real cost stays ~1-3 output tokens per probe.
PROBE_MAX_TOKENS = _env_int("REDACT_PROBE_MAX_TOKENS", 16)
# R18: when a probe (or a passive request) gets a Retry-After, the NEXT
# re-check waits for it (capped) - probing a rate-limited lane burns
# request quota and can keep the limit window hot.
RETRY_AFTER_CAP = _env_int("REDACT_RETRY_AFTER_CAP", 7200)
# R18: pruned positions get one recovery probe per cycle today - with a
# dozen corpses that is MORE probes than active dead-suspects spend under
# the S2 cap. The recovery path escalates the same way: base 30 min,
# doubling per failed attempt, capped at 6h.
REACH_UNPRUNE_RECHECK = _env_int("REDACT_REACH_UNPRUNE_RECHECK", 1800)
REACH_UNPRUNE_CAP = _env_int("REDACT_REACH_UNPRUNE_CAP", 6 * 3600)


def load_reach():
    """Restore verdicts; corrupt/absent file -> empty (probes restart)."""
    global REACH_STATE
    if not REACH_PATH.exists():
        return
    try:
        with open(REACH_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            REACH_STATE = {k: v for k, v in raw.items()
                           if isinstance(v, dict) and "ts" in v}
    except (OSError, ValueError):
        REACH_STATE = {}


def save_reach():
    """Atomic pointer swap (the Q1/Q2 pattern): a concurrent reader of
    /v1/models never sees a truncated reach ledger."""
    with _REACH_LOCK:
        tmp = REACH_PATH.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(REACH_STATE, f)
        os.replace(tmp, REACH_PATH)


def _probe_body(um_or_mid):
    """The probe payload: nonce for uniqueness (S8), the small output
    budget floor for lanes enforcing a minimum (R18). Pure function of
    its argument plus the nonce - testable without network."""
    return json.dumps({"model": um_or_mid, "max_tokens": PROBE_MAX_TOKENS,
                       "messages": [{"role": "user",
                                     "content": "OK %s" % secrets.token_hex(3)}]}).encode()


def _retry_after_s(headers):
    """Retry-After -> seconds (int form; the HTTP-date form too), capped
    by RETRY_AFTER_CAP. None when absent or unsensible. Accounting and
    pacing only - never raises into the probe path."""
    try:
        v = headers.get("Retry-After")
    except Exception:
        return None
    if not v:
        return None
    try:
        return max(0, min(int(str(v).strip()), RETRY_AFTER_CAP))
    except (ValueError, TypeError):
        pass
    try:
        import email.utils
        from datetime import datetime, timezone
        dt = email.utils.parsedate_to_datetime(str(v).strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (dt - datetime.now(timezone.utc)).total_seconds()
        return max(0, min(int(delta), RETRY_AFTER_CAP))
    except Exception:
        return None


def _probe_model_chat(mid):
    """A minimal chat request direct to the model's own lane (no failover
    - the verdict is about THIS model on ITS lane).
    Returns (HTTP code, retry_after_seconds|None), (0, None) on transport
    error, (None, None) when the position has no route."""
    route_um = CATALOG_MODELS.get(mid)
    if not route_um:
        return None, None
    route, um = route_um
    if route not in ROUTES or route == "hop":
        return None, None
    base = ROUTES[route]
    # S8: nonce the content — identical payloads are a bot fingerprint AND
    # get edge-cached (the pollinations trap served a cached 200 for a
    # model that 400s), so a nonce makes every probe unique.
    body = _probe_body(um or mid)
    # one URL-shape authority: _hop_rest strips the client's /v1 exactly
    # for the lanes that serve the API without it
    req = urllib.request.Request(base.rstrip("/") + _hop_rest(route, "/v1/chat/completions"),
                                 data=body, headers={
        "Content-Type": "application/json",
        "User-Agent": "redactproxy-health/1.0"})
    key = ROUTE_KEYS.get(route, "")
    if key:
        req.add_header("Authorization", "Bearer " + key)
    try:
        with _OPENER.open(req, timeout=25) as r:
            return r.status, _retry_after_s(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, _retry_after_s(e.headers)
    except Exception:
        return 0, None


def _dead_gate(streak):
    """S2: escalating dead re-check cadence (the Envoy ejection-time shape):
    each consecutive dead verification doubles the wait, capped at 1h. A
    200 resets the streak, which resets the cadence to the base — flappers
    recover to fast probing, corpses settle into an hourly confirmation."""
    over = max(0, streak - REACH_DEAD_STREAK)
    return min(REACH_DEAD_RECHECK * (2 ** over), 3600)


def _unknown_gate(streak):
    """R18: the same escalation shape for the UNKNOWN band (429/5xx/
    transport/permanent-400). Each consecutive non-verifying check doubles
    the wait from the 30-min base, capped. A 200 or a real verdict resets
    the streak; a position that cannot be verified settles instead of
    re-probing every 30 minutes forever."""
    if streak <= 1:
        return REACH_UNKNOWN_RECHECK
    return min(REACH_UNKNOWN_RECHECK * (2 ** (streak - 1)), REACH_UNKNOWN_CAP)


def _unprune_gate(n):
    """R18: recovery-probe cadence for PRUNED positions. They are out of
    service - the base is 30 min, doubling per failed attempt, capped at
    6h (a corpse gets ~4 confirmation probes a day instead of ~110)."""
    return min(REACH_UNPRUNE_RECHECK * (2 ** n), REACH_UNPRUNE_CAP)


def _passive_verdict(mid, code):
    """S3: real traffic is free evidence — record its outcome into the same
    verdict store, tagged passive. The Envoy pairing rule: passive evidence
    ejects, active probes un-eject. Classification boundary: 200 refreshes
    ok; 404/410 accrue the dead streak (the upstream says the model does
    not exist); **auth/quota codes (401/403/429) are LANE trouble, not
    model evidence** — a lane-key hiccup must not prune a working model,
    so they record unknown; other codes (500/502/503/504/transport) also
    stay unknown. The _apply_reach_verdict contract carries persistence."""
    if not mid or mid not in CATALOG_MODELS:
        return
    if code in (401, 403, 429):
        code = 0   # lane-trouble class: recorded unknown, never a dead strike
    if _apply_reach_verdict(mid, code):
        # the request path has no save loop of its own - persist here or the
        # passive verdict lives in memory until the next reach-cycle save
        save_reach()


def _apply_reach_verdict(mid, code, ra_until=None):
    """Record the verdict, prune on a dead streak, un-prune on a live one.
    R18: also books the unknown escalation streak (reset by any real
    verdict, grown by every non-verifying one) and an optional
    Retry-After cool-down (recorded only for non-200s - a 200 IS the
    lane speaking). Returns True when the prune state changed (caller
    persists + audits)."""
    with _REACH_LOCK:
        prev = REACH_STATE.get(mid, {})
        if code == 200:
            ok, streak = True, 0
        elif code in (404, 410):
            ok, streak = False, prev.get("dead_streak", 0) + 1
        else:
            ok, streak = None, prev.get("dead_streak", 0)
        entry = {"ok": ok, "code": code, "ts": time.time(),
                 "dead_streak": streak,
                 "unk_streak": prev.get("unk_streak", 0) + (1 if ok is None else 0),
                 "unprune_n": prev.get("unprune_n", 0)}
        if ok is True:
            entry["unk_streak"] = 0
            entry["unprune_n"] = 0
        elif ok is False:
            entry["unk_streak"] = 0
        if ra_until and ok is not True:
            entry["ra_until"] = ra_until
        REACH_STATE[mid] = entry
    changed = False
    with _DISCOVER_LOCK:
        st = PRUNE_STATE.setdefault("models", {}).setdefault(mid, {})
        if ok is False and streak >= REACH_DEAD_STREAK:
            if not st.get("chat_dead"):
                st["chat_dead"] = streak
                changed = True
        elif ok is True and (st.get("chat_dead") or st.get("missing")):
            st.pop("chat_dead", None)
            st["missing"] = 0
            changed = True
    if changed:
        save_prune_state()   # rebinds PRUNED_ACTIVE atomically
    return changed


def reach_loop():
    """Probe the stalest model per lane each cycle; the verdicts age out
    at REACH_TTL so every model is re-checked roughly once per TTL.
    The cycle body is exception-guarded: an unexpected error logs and
    retries next cycle instead of silently killing the prober (a dead
    thread here froze the whole availability picture once)."""
    while True:
        try:
            _reach_cycle()
        except Exception as e:
            print(f"redactproxy: reach cycle error: {e}", flush=True)
        time.sleep(max(HEALTH_INTERVAL, 30))


def _reach_cycle():
    now = time.time()
    cands = [mid for mid, (route, _um) in _catalog_snapshot()
             if route != "hop" and mid not in PRUNED_ACTIVE
             and route in ROUTES]
    cands.sort(key=lambda m: (0 if REACH_STATE.get(m, {}).get("dead_streak", 0) > 0 else 1,
                              REACH_STATE.get(m, {}).get("ts", 0)))
    lanes_this_cycle = set()
    probed = 0
    for mid in cands:
        if probed >= REACH_BATCH:
            break
        route, _um = CATALOG_MODELS[mid]
        if route in lanes_this_cycle:
            continue          # one model per lane per cycle: the free-lane limits
        if time.time() < LANE_SUSPEND.get(route, 0):
            continue          # S4: the lane just transport-failed - cooldown
        entry = REACH_STATE.get(mid, {})
        dead_suspect = entry.get("dead_streak", 0) > 0
        if not dead_suspect and not _lane_up(route):
            continue          # the lane is down - the lane health owns that verdict
        if now < entry.get("ra_until", 0):
            continue          # R18: the lane advertised a cool-down - respect it
        if dead_suspect:
            gate = _dead_gate(entry.get("dead_streak", 0))
        elif entry.get("ok") is None and entry.get("ts", 0):
            gate = _unknown_gate(entry.get("unk_streak", 0))   # S1, escalating (R18)
        else:
            gate = REACH_TTL
        if now - entry.get("ts", 0) < gate:
            continue          # the verdict is fresh (the dead re-verify faster)
        code, ra = _probe_model_chat(mid)
        if code is None:
            continue
        if code == 0:
            # S4: transport failure - suspend the lane, skip its siblings
            LANE_SUSPEND[route] = time.time() + LANE_SUSPEND_S
            print(f"redactproxy: reach suspended lane {route!r} for "
                  f"{LANE_SUSPEND_S}s (transport failure)", flush=True)
        else:
            LANE_SUSPEND.pop(route, None)   # the lane answered - clear it
        lanes_this_cycle.add(route)
        probed += 1
        ra_until = (time.time() + ra) if (ra and code in (429, 503)) else None
        if _apply_reach_verdict(mid, code, ra_until=ra_until):
            # the reach events go to the journal, not the request-audit
            # ledger (audit() is the request path: upstream_path, hits,
            # req_len, status - a wrong-shape call here killed this
            # thread once already; keep the thread alive)
            print(f"redactproxy: reach pruned {mid!r} (chat {code}, "
                  f"streak {REACH_DEAD_STREAK})", flush=True)
    # the stale-position recovery: one pruned model per cycle, stalest
    # verdict first; a chat 200 un-prunes (the model came back).
    # R18: the recovery probe is GATED (the _unprune_gate escalation) -
    # out-of-service positions stop probing every cycle.
    pruned = sorted(m for m in PRUNED_ACTIVE if m in CATALOG_MODELS)
    if pruned:
        pruned.sort(key=lambda m: REACH_STATE.get(m, {}).get("ts", 0))
        mid = pruned[0]
        entry = REACH_STATE.get(mid, {})
        route, _um = CATALOG_MODELS[mid]
        if route in ROUTES and _lane_up(route):
            if time.time() - entry.get("ts", 0) >= _unprune_gate(entry.get("unprune_n", 0)):
                code, ra = _probe_model_chat(mid)
                if code is not None:
                    ra_until = (time.time() + ra) if (ra and code in (429, 503)) else None
                    _apply_reach_verdict(mid, code, ra_until=ra_until)
                    if code != 200:
                        with _REACH_LOCK:
                            cur = REACH_STATE.get(mid)
                            if cur is not None:
                                cur["unprune_n"] = entry.get("unprune_n", 0) + 1
                    else:
                        print(f"redactproxy: reach unpruned {mid!r} "
                              f"(chat {code} - live again)", flush=True)
                    save_reach()
    if probed:
        save_reach()


def reach_summary():
    """Counts for /__health and frs health: the fresh-verdict buckets."""
    now = time.time()
    ok = dead = unknown = 0
    for mid, v in REACH_STATE.items():
        if mid in PRUNED_ACTIVE or mid not in CATALOG_MODELS:
            continue
        if now - v.get("ts", 0) > REACH_TTL:
            continue
        if v.get("ok") is True:
            ok += 1
        elif v.get("ok") is False:
            dead += 1
        else:
            unknown += 1
    return {"ok": ok, "dead": dead, "unknown": unknown}



def load_discovered():
    """Load auto-populated models; drop entries older than DISCOVER_TTL.
    Accepts the legacy {id: route} form (treated as fresh) and the current
    {id: {route, ts}} form. Corrupt/absent file -> empty state: the
    carrier boots degraded (discovery re-populates on sight), never dead
    - the same contract load_reach/load_prune_state honor."""
    global DISCOVERED
    if not DISCOVER_PATH.exists():
        return
    try:
        with open(DISCOVER_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return
    except (OSError, ValueError):
        return
    now = time.time()
    for mid, entry in raw.items():
        route, ts = (entry, now) if isinstance(entry, str) else (entry.get("route"), entry.get("ts", now))
        if route in ROUTES and now - ts <= DISCOVER_TTL:
            mid = _safe_mid(mid)
            DISCOVERED[mid] = entry if isinstance(entry, dict) else {"route": route, "ts": now}
            CATALOG_MODELS.setdefault(mid, (route, mid))


def _probe_route(name):
    try:
        # one URL-shape authority: _hop_rest strips /v1 exactly for the
        # lanes that serve the listing without it
        req = urllib.request.Request(
            ROUTES[name].rstrip("/") + _hop_rest(name, "/v1/models"))
        # freeinf 403s the default python-urllib User-Agent — always send one
        req.add_header("User-Agent", "redactproxy-health/1.0")
        key = ROUTE_KEYS.get(name, "")
        if key:
            req.add_header("Authorization", "Bearer " + key)
        # 15s: the 8s default timed out lanes that serve chat fine behind
        # VPN egress / slow free-tier frontends (groq measured: chat 200,
        # 8s GET probe timeout -> falsely DOWN)
        with _OPENER.open(req, timeout=15) as r:
            return r.status == 200
    except Exception:
        return False


def _lane_reach_ok(lane):
    """Chat-level evidence from the reach prober: if ANY model on this lane
    answered 200 recently, the lane is UP regardless of the GET probe -
    several lanes 403/401 a bare models GET while serving chat fine."""
    now = time.time()
    for mid, (route, _um) in _catalog_snapshot():
        if route != lane:
            continue
        v = REACH_STATE.get(mid)
        if v and v.get("ok") is True and now - v.get("ts", 0) < REACH_TTL:
            return True
    return False


def _lane_up(lane):
    """True unless the lane is known-dead and the mark is fresh
    (UNHEALTHY_RETRY seconds). Missing entry = assumed up; a stale False
    retries the lane instead of stranding it.
    The reach prober's chat-level evidence overrides the GET probe: a lane
    whose models answer chat 200 is UP even when the models GET 403s."""
    if _lane_reach_ok(lane):
        return True
    entry = HEALTH.get(lane)
    if entry is None:
        return True
    ok, ts = entry
    if ok:
        return True
    return (time.monotonic() - ts) > UNHEALTHY_RETRY


def health_loop():
    while True:
        names = set()
        for mid, (route, _) in list(CATALOG_MODELS.items()):  # snapshot (Q2)
            names.add(route)
        for prefix in ROUTES:
            if prefix.startswith("/"):
                names.add(prefix.lstrip("/"))
        for name in names:
            if name in ROUTES:
                HEALTH[name] = (_probe_route(name), time.monotonic())
        time.sleep(HEALTH_INTERVAL)


def discovery_loop():
    """Auto-discover & populate: merge new model ids from discover_routes.

    Per-route filter (DISCOVER_FILTER: route -> substring, e.g. ':free')
    keeps paid tiers out of aggregated catalogs like openrouter's."""
    while True:
        for route in DISCOVER_ROUTES:
            now = time.time()
            try:
                req = urllib.request.Request(
                    ROUTES[route].rstrip("/") + _hop_rest(route, "/v1/models"))
                key = ROUTE_KEYS.get(route, "")
                if key:
                    req.add_header("Authorization", "Bearer " + key)
                # groq-class WAFs 403 the default python-urllib UA — always send one
                req.add_header("User-Agent", "redactproxy-discovery/1.0")
                with _OPENER.open(req, timeout=15) as r:
                    data = json.loads(r.read()).get("data", [])
                want = DISCOVER_FILTER.get(route)
                if isinstance(want, dict):
                    contains = want.get("contains")
                    strip_prefix = want.get("strip_prefix", "")
                    exclude = want.get("exclude", [])
                else:
                    contains, strip_prefix, exclude = want, "", []
                raw_ids = set()   # pre-filter id set, for auto-prune evidence
                seen = False
                for m in data:
                    mid = (m.get("id") or "").strip()
                    if not mid:
                        continue
                    if strip_prefix and mid.startswith(strip_prefix):
                        mid = mid[len(strip_prefix):]
                    raw_ids.add(mid)
                    if contains and contains not in mid:
                        continue
                    if any(x in mid for x in exclude):
                        continue
                    seen = True
                    mid = _safe_mid(mid)
                    norm = _norm_model(m)
                    entry = DISCOVERED.get(mid)
                    if entry is None:
                        DISCOVERED[mid] = {"route": route, "ts": now, **norm}
                        # RT18: the insert races request-thread snapshots
                        with _DISCOVER_LOCK:
                            if mid not in CATALOG_MODELS:
                                CATALOG_MODELS[mid] = (route, mid)
                    elif isinstance(entry, dict) and entry.get("route") == route:
                        entry["ts"] = now  # sighting refreshes the 7d TTL
                        for k, v in norm.items():
                            if entry.get(k) != v:
                                entry[k] = v
                # a nim-specific chat prober lived here (nim-reach.json, 24h
                # TTL, drop-on-miss); the reach prober subsumes it — every
                # discovered id lands in CATALOG_MODELS and gets chat-level
                # verdicts (2x 404 prunes, 200 restores) with one verdict
                # store instead of two divergent ones.
                if seen:
                    save_discovered()
                # auto-prune runs on EVERY successful listing, filtered or not:
                # a lane that stops serving a model is evidence even when the
                # discover filter would have hidden it from the roster.
                prune_route(route, raw_ids, len(data))
            except Exception as e:
                # discovery is best-effort; never break serving — but say why
                # (Q1: a silent except deletes the feature with no trace)
                print(f"redactproxy: discovery pass failed on {route}: {e}",
                      flush=True)
        time.sleep(DISCOVER_INTERVAL)


def _fmt_ctx(n):
    """Short human context size: 131072 -> '131K', 1048576 -> '1M', 4194304 -> '4.2M'."""
    if n >= 1_000_000:
        s = f"{n / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return s + "M"
    return f"{round(n / 1_000)}K"


def union_models_response():
    """OpenAI-style /v1/models body: curated catalog, then discovery merges.
    Order: supplementary last, then model id, then provider (alphabetical) —
    this is BOTH the picker order and the failover-chain order. context_length:
    catalog pin > upstream-served (discovery capture) > DEFAULT_CTX. Display id
    carries the lane tag "[route]" plus the REPORTED context in short form —
    DEFAULT_CTX is served in the field but never shown in the label, since it
    is a fallback, not a reported number."""
    rows = []
    for mid, (route, um) in _catalog_snapshot():
        if mid in PRUNED_ACTIVE:
            continue  # auto-pruned: its lane no longer lists it
        entry = DISCOVERED.get(mid)
        if not isinstance(entry, dict):
            entry = {}
        # served ctx must resolve EXACTLY like the guard's _served_ctx:
        # pin > own capture > shared-upstream capture (mirror pins inherit
        # the live window of the upstream id they alias) > DEFAULT floor.
        # ctx_source tells machine readers whether the number is MEASURED
        # (pin/captured/inherited) or a conservative floor (default) — a
        # guess must never masquerade as a report.
        reported = CATALOG_CTX.get(mid) or entry.get("ctx")
        if not reported and um and um != mid:
            ue = DISCOVERED.get(um)
            reported = ue.get("ctx") if isinstance(ue, dict) else None
        if CATALOG_CTX.get(mid):
            src = "pin"
        elif entry.get("ctx"):
            src = "captured"
        elif reported:
            src = "inherited"
        else:
            src = "default"
        ctx = reported or DEFAULT_CTX
        dead = 1 if REACH_STATE.get(mid, {}).get('ok') is False else 0
        rows.append((is_supplementary(mid), dead, mid, route, ctx, entry, reported, src))
    rows.sort(key=lambda r: (r[0], r[1], r[2].lower(), r[3].lower()))
    data = []
    for supp, dead, mid, route, ctx, entry, reported, src in rows:
        # RT19 (R5 2026-12-20): reach annotations read the ORIGINAL mid -
        # the display id is redacted below and must not become the lookup
        # key (a redacted id silently lost its availability annotation)
        rv = REACH_STATE.get(mid)
        if rv and time.time() - rv.get("ts", 0) < REACH_TTL:
            row_availability = ("ok" if rv.get("ok") is True else
                                "dead" if rv.get("ok") is False else "unknown")
            last_checked, avail_age = int(rv["ts"]), int(time.time() - rv["ts"])
        else:
            row_availability = last_checked = avail_age = None
        mid = redact_text(mid, {})   # upstream ids are untrusted: an identity string in an id must not reach the client
        label = f"{mid} [{route}]"
        if reported:
            label += f" {_fmt_ctx(reported)}"
        ii, ag = entry.get("aa_ii"), entry.get("agentic")
        if ii is not None:
            label += f" II-{ii}"
        if ag is not None:
            label += f" AG-{ag}"
        row = {"id": label, "object": "model", "owned_by": route, "availability": row_availability,
               "last_checked": last_checked,
               "availability_age_s": avail_age,
               "context_length": ctx, "ctx_source": src}
        # R20 (V4 v1, annotation-only): the peer carrier's fresh verdict
        # surfaces to the picker — it never drives serving decisions.
        pv = _peer_entry(mid)
        if pv is not None:
            row["peer_availability"] = ("ok" if pv.get("ok") is True else
                                        "dead" if pv.get("ok") is False
                                        else "unknown")
            row["peer_age_s"] = int(time.time() - pv.get("ts", 0))
        if entry.get("max_out"):
            row["max_completion_tokens"] = entry["max_out"]
        if entry.get("modality_in"):
            row["input_modalities"] = entry["modality_in"]
        if entry.get("modality_out"):
            row["output_modalities"] = entry["modality_out"]
        if entry.get("tools") is not None:
            row["tools"] = entry["tools"]
        if entry.get("reasoning"):
            row["reasoning_efforts"] = entry["reasoning"]
        if entry.get("moderated") is not None:
            row["is_moderated"] = entry["moderated"]
        trains = entry.get("trains")
        if trains is None:
            # R19: _model_trains is the SAME merge the chain filter
            # enforces — the roster and the picker must never disagree.
            trains = _model_trains(mid)
        if trains is not None:
            row["may_train_on_prompts"] = trains
        data.append(row)
    return json.dumps({"object": "list", "data": data}, ensure_ascii=False).encode()


# RT41a: the escape grammar of the normalize chain, compiled once. Every
# alternative is a bounded run of explicit classes - no nested quantifiers,
# so the RT20 quadratic class cannot arise on hostile text.
_ANSI_RE = re.compile(
    r"\x1b\[[0-9;:?]*[ -/]*[@-~]"          # CSI: ESC [ params, final byte
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC: ESC ] payload, BEL or ST
    r"|\x1b[@-Z\\-_]"                      # the remaining 2-byte ESC escapes
)


def strip_ansi(text):
    """RT41a: ANSI escape sequences out. A terminal renders none of these
    bytes; the model never needed them. Pure; no-ESC fast path."""
    if "\x1b" not in text:
        return text
    return _ANSI_RE.sub("", text)


def collapse_progress(text):
    """RT41a: CR-redraw frames collapse to the last non-empty segment per
    line - what a terminal would have shown. CRLF becomes LF. Lossy by
    design (rtk labels its own progress layer the same way): the
    overwritten frames are gone; recovery is the recall copy or the
    re-run. Pure; no-CR fast path."""
    if "\r" not in text:
        return text
    had_nl = text.endswith("\n")
    lines = text[:-1].split("\n") if had_nl else text.split("\n")
    out = []
    for line in lines:
        if "\r" in line:
            keep = ""
            for seg in line.split("\r"):
                if seg:
                    keep = seg
            out.append(keep)
        else:
            out.append(line)
    return "\n".join(out) + ("\n" if had_nl else "")


def dedup_lines(text):
    """RT41a: runs of >=3 identical ADJACENT non-blank lines collapse to
    the line plus an [xN] count marker - content kept once, exact count,
    ordering kept (the rtk contract; cross-distance dedup would destroy
    structure and is deliberately not done; blank runs exempt). Pure;
    idempotent on its own output."""
    if "\n" not in text:
        return text
    had_nl = text.endswith("\n")
    lines = text[:-1].split("\n") if had_nl else text.split("\n")
    out = []
    i = 0
    changed = False
    while i < len(lines):
        line = lines[i]
        run = 1
        while i + run < len(lines) and lines[i + run] == line:
            run += 1
        if run >= 3 and line.strip():
            out.append(line)
            out.append(f"[x{run}]")
            changed = True
        else:
            out.extend(lines[i:i + run])
        i += run
    if not changed:
        return text
    return "\n".join(out) + ("\n" if had_nl else "")


def normalize_tool_text(text):
    """RT41a: the normalize chain (ansi -> progress -> dedup) with the rtk
    guards: outputs under NORMALIZE_MIN are never touched, and a result
    that is not strictly smaller loses to the original (never-worse).
    Pure function of the content: the same text normalizes to the same
    bytes on every turn, so upstream prompt caching keeps hitting."""
    if NORMALIZE <= 0 or len(text) < NORMALIZE_MIN:
        return text
    out = dedup_lines(collapse_progress(strip_ansi(text)))
    if len(out) < len(text):
        return out
    return text


def normalize_tool_history(obj):
    """RT41a: normalize every tool result (str content and list text
    parts) in the request history. Non-tool roles stay untouched (the rtk
    daemon refuses to transform assistant/tool_use parts for the same
    reason). The LAST tool message is exempt from ELISION only - normalize
    still applies to it. Pure per content. Returns (messages_normalized,
    bytes_saved)."""
    if NORMALIZE <= 0:
        return 0, 0
    msgs = obj.get("messages") if isinstance(obj, dict) else None
    if not isinstance(msgs, list):
        return 0, 0
    n, saved = 0, 0
    for m in msgs:
        if not isinstance(m, dict) or m.get("role") != "tool":
            continue
        c = m.get("content")
        if isinstance(c, str):
            o = normalize_tool_text(c)
            if o is not c:
                m["content"] = o
                n += 1
                saved += len(c) - len(o)
        elif isinstance(c, list):
            for part in c:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    t = part["text"]
                    o = normalize_tool_text(t)
                    if o is not t:
                        part["text"] = o
                        n += 1
                        saved += len(t) - len(o)
    return n, saved


def store_recall(text, digest):
    """RT41b: best-effort content-addressed full copy before elision.
    0600 file inside the deployed dir; pruned on write (TTL, then size
    cap). Any failure returns False and changes nothing else - the elision
    marker never depends on this success (fail-open, fail-proof)."""
    try:
        data = text.encode("utf-8", "surrogatepass")
        RECALL_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = RECALL_DIR / (digest + ".txt")
        if not path.exists():
            # thread-unique: two carrier threads storing the same content
            # (same digest, same PID) must not share the tmp path - a
            # truncating open would punch zero holes into the other's write
            # and publish a corrupt copy (measured: 104/320 race rounds).
            tmp = RECALL_DIR / f"{digest}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.chmod(tmp, 0o600)
            tmp.replace(path)
            _prune_recall_store()
        return True
    except Exception:
        return False


def _prune_recall_store():
    """Bound the recall store: drop files past the TTL, then oldest-first
    until under the size cap. Best-effort; a prune failure costs nothing
    (the store grows until the next successful write)."""
    try:
        cutoff = time.time() - max(0, RECALL_TTL_DAYS) * 86400
        cap = max(0, RECALL_MAX_MB) * 1024 * 1024
        entries = []
        total = 0
        for p in RECALL_DIR.iterdir():
            if p.suffix != ".txt":
                try:
                    p.unlink()
                except OSError:
                    pass
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            if st.st_mtime < cutoff:
                try:
                    p.unlink()
                except OSError:
                    pass
                continue
            entries.append((st.st_mtime, st.st_size, p))
            total += st.st_size
        if total > cap:
            entries.sort()
            for _mt, size, p in entries:
                if total <= cap:
                    break
                try:
                    p.unlink()
                    total -= size
                except OSError:
                    pass
    except OSError:
        pass


def _recall_clause(text):
    """RT41b: the recovery clause of an elision marker. PURE: the digest
    is a function of the content only - never of whether the store write
    succeeded - so the marker (and the cached prefix it lives in) stays
    byte-identical across turns even when the store degrades or is
    disabled. The tilde path matches the house scrub (home paths ship as
    ~) and resolves for any local agent. The call also writes the recall
    copy, best-effort. With the store off, the clause degrades to the
    pre-RT41 wording."""
    if RECALL > 0:
        digest = hashlib.sha256(
            text.encode("utf-8", "surrogatepass")).hexdigest()[:16]
        store_recall(text, digest)
        return (f"full copy: ~/.redact-proxy/recall/{digest}.txt "
                "(best-effort) or re-run the command")
    return "re-run the command if you need the full output"


def compact_tool_history(obj):
    """Deterministic head+tail compaction of large tool outputs in the
    request HISTORY (the RTK class, custom-tailored). The LAST tool message
    is exempt — the model reads the newest output in full. Pure function of
    the content, so the same history compacts identically every turn and
    upstream prompt caching stays valid. Recall is the agent re-running the
    command (the agentic loop), which sidesteps the reacquisition trap.
    Returns (messages_compacted, bytes_saved)."""
    if COMPACT_THRESHOLD <= 0:
        return 0, 0
    msgs = obj.get("messages") if isinstance(obj, dict) else None
    if not isinstance(msgs, list):
        return 0, 0
    last_tool = max((i for i, m in enumerate(msgs)
                     if isinstance(m, dict) and m.get("role") == "tool"), default=-1)
    n_comp, saved = 0, 0
    for i, m in enumerate(msgs):
        if i == last_tool or not isinstance(m, dict) or m.get("role") != "tool":
            continue
        c = m.get("content")
        if not isinstance(c, str) or len(c) <= COMPACT_THRESHOLD:
            continue
        skip = len(c) - COMPACT_HEAD - COMPACT_TAIL
        if skip <= 0:
            continue
        clause = _recall_clause(c)
        m["content"] = (c[:COMPACT_HEAD]
                        + f"\n[... {skip} characters elided by deterministic compaction; "
                          f"{clause} ...]\n"
                        + c[-COMPACT_TAIL:])
        n_comp += 1
        saved += skip
    return n_comp, saved


def compact_oversized_history(obj):
    """RT39 (R16): the shape-agnostic emergency compaction. The role-
    scoped pass above covers the OpenAI tool wire; a user session rode
    63MB of long opaque runs in shapes it never touches (the content
    arrays, the non-tool roles) and bricked: every request - including
    the compaction retry - exceeded the upstream's 32MiB cap. When the
    serialized body still exceeds BODY_COMPACT_AT after the shaped pass,
    this walks EVERY message except the system role and the last
    KEEP_TAIL messages and compacts any string content over
    EMERGENCY_MIN - head+tail, the same deterministic stub style.
    Returns (messages_compacted, bytes_saved)."""
    msgs = obj.get("messages") if isinstance(obj, dict) else None
    if not isinstance(msgs, list):
        return 0, 0
    n, saved = 0, 0
    for i, m in enumerate(msgs):
        if not isinstance(m, dict) or m.get("role") == "system":
            continue
        if i >= len(msgs) - EMERGENCY_KEEP_TAIL:
            continue   # the live tail stays whole
        c = m.get("content")
        if isinstance(c, str) and len(c) > EMERGENCY_MIN:
            skip = len(c) - EMERGENCY_HEAD - EMERGENCY_TAIL
            if skip > 0:
                clause = _recall_clause(c)
                m["content"] = (c[:EMERGENCY_HEAD]
                    + f"\n[... {skip} characters elided by emergency compaction (oversized request); "
                      f"{clause} ...]\n"
                    + c[-EMERGENCY_TAIL:])
                n += 1
                saved += skip
        elif isinstance(c, list):
            for part in c:
                if (isinstance(part, dict) and isinstance(part.get("text"), str)
                        and len(part["text"]) > EMERGENCY_MIN):
                    t = part["text"]
                    skip = len(t) - EMERGENCY_HEAD - EMERGENCY_TAIL
                    if skip > 0:
                        clause = _recall_clause(t)
                        part["text"] = (t[:EMERGENCY_HEAD]
                            + f"\n[... {skip} characters elided by emergency compaction (oversized request); "
                              f"{clause} ...]\n"
                            + t[-EMERGENCY_TAIL:])
                        n += 1
                        saved += skip
    return n, saved


def _request_tokens(obj):
    """Conservative prompt-size estimate: the JSON chars / 3 overestimates
    on dense ASCII and underestimates on CJK — the fail-safe direction is
    to OVERESTIMATE, so /3 (not /4)."""
    try:
        return max(1, len(json.dumps(obj).encode()) // 3)
    except Exception:
        return 1 << 30


def _fleet_sort_key(kv):
    """Deterministic fleet order for the chains and the roster:
    supplementary last, then the model id, then the route - one
    definition for both the hopper pools and the mirror scan."""
    mid, (route, _um) = kv
    return (is_supplementary(mid), mid.lower(), route.lower())


def build_failover_chain(obj, hits, privacy=False):
    """Failover chain. Returns (chain, primary_mid).

    Real models: primary + same-model mirrors on other lanes. NO model
    hopping — choosing a model is a contract; the mirror tier hops to
    the SAME model on other providers only. Mirrors are guarded on
    SERVED ctx (a stale pin on a mirror lane must not silently shrink
    the window).

    R19 privacy tier: with privacy=True the chain keeps only lanes whose
    published policy says no-training (policy.json, `_lane_trains`);
    lanes with no published policy are excluded (fail-closed — an
    unverified lane must not silently receive flagged traffic). A chain
    emptied by the filter sets hits["privacy_no_lane"]; the caller
    answers a named 502 instead of falling through to the default
    upstream.

    Hopper pseudo-models (256K-hopper, 1M-hopper, loose-hopper) are the
    ONLY place model hopping exists: their chain is the fleet pool
    filtered by a ctx floor (the exact tier for the numbered hoppers,
    the request's own size for loose-hopper), excluding pruned models,
    supplementary entries and the hoppers themselves. Each hop may land
    on a different model — that is the hopper's documented price, chosen
    by selecting the pseudo-model. The privacy filter narrows the pool
    the same way.

    A pruned primary yields ([], mid) — the caller answers a local 404.
    """
    chain = []
    primary_mid = None
    if not (isinstance(obj, dict) and obj.get("model") in CATALOG_MODELS):
        return chain, primary_mid
    mid = obj["model"]
    primary_mid = mid
    if mid in PRUNED_ACTIVE:
        return chain, primary_mid
    route, um = CATALOG_MODELS[mid]

    if route == "hop":
        floor = HOPPER_FLOORS.get(mid)   # None = loose: the request must fit
        need = max(floor or 0, _request_tokens(obj))
        fleet = sorted(_catalog_snapshot(), key=_fleet_sort_key)
        dropped = 0
        for m2, (r2, u2) in fleet:
            if r2 == "hop" or m2 in PRUNED_ACTIVE or is_supplementary(m2):
                continue
            if not u2:
                continue
            if privacy and _model_trains(m2) is not False:
                dropped += 1
                continue
            if floor and _served_ctx(m2, u2) < floor:
                continue
            chain.append((m2, r2, u2))
        if privacy:
            hits["privacy_filtered"] = hits.get("privacy_filtered", 0) + dropped
            if not chain:
                hits["privacy_no_lane"] = True
        hits["hopper_pool"] = len(chain)
        return chain, primary_mid

    # real model: primary + same-model mirrors only. R19: the primary
    # keeps its place only when its own position passes the filter.
    if privacy and _model_trains(mid) is not False:
        hits["privacy_no_lane"] = True
        hits["privacy_filtered"] = hits.get("privacy_filtered", 0) + 1
        return chain, primary_mid
    chain.append((mid, route, um))

    prim_ctx = _served_ctx(mid, um)
    fleet = sorted(_catalog_snapshot(), key=_fleet_sort_key)
    for m2, (r2, u2) in fleet:
        if m2 == mid or r2 == route or m2 in PRUNED_ACTIVE:
            continue
        if privacy and _model_trains(m2) is not False:
            hits["privacy_filtered"] = hits.get("privacy_filtered", 0) + 1
            continue
        if u2 == um and _served_ctx(m2, u2) >= prim_ctx:
            chain.append((m2, r2, u2))
    hits["catalog_route"] = hits.get("catalog_route", 0) + 1
    return chain, primary_mid


def resolve_upstream(path):
    """('/openrouter/v1/models') -> ('https://openrouter.ai/api', '/v1/models', 'openrouter').
    Longest prefix wins; no prefix -> default upstream, path unchanged.
    The rest is returned RAW: the /v1 strip is applied PER HOP by
    _hop_rest, because a failover chain visits lanes with different API
    shapes (a STRIP_V1 primary must not hand its stripped rest to a
    /v1 lane - the hop URL was wrong by exactly the API prefix)."""
    best, rest, name = UPSTREAM, path, "default"
    for prefix in sorted(ROUTES, key=len, reverse=True):
        if prefix and (path == prefix or path.startswith(prefix + "/")):
            best, rest, name = ROUTES[prefix], path[len(prefix):] or "/", prefix.lstrip("/")
            break
    return best, rest, name


def _hop_rest(route, rest):
    """The per-lane API path: STRIP_V1 lanes (routes.json targets ending
    in /v1) serve the OpenAI API without the /v1 segment, so the client's
    /v1 prefix is removed for THEM only and kept for every other lane."""
    if route in STRIP_V1 and rest.startswith("/v1"):
        return rest[3:] or "/"
    return rest


def redact_text(text, hits):
    if not text:
        return text
    # runtime facts first (portable: computed per machine, never stored)
    if HOME and HOME in text:
        text = text.replace(HOME, "~")
        hits["home_path"] = hits.get("home_path", 0) + 1
    if HOSTNAME and len(HOSTNAME) > 3 and HOSTNAME in text:
        text = text.replace(HOSTNAME, "[HOST]")
        hits["hostname"] = hits.get("hostname", 0) + 1
    for rx, original, ph in EXACT:
        n = len(rx.findall(text))
        if n:
            text = rx.sub(ph, text)
            # RT14 (R5 2026-12-20): the exact-rule name IS the identity
            # token - writing it verbatim put the very value being
            # redacted into the audit ledger, breaking the "never the
            # content itself" contract. Hit names carry a hash of the
            # value: which-rule-fired stays distinguishable, the value
            # never leaves the redaction layer.
            name = "exact:" + hashlib.sha256(
                original.encode("utf-8")).hexdigest()[:12]
            hits[name] = hits.get(name, 0) + n
    for rx, sub, name in SHAPES:
        text, n = _shape_subn(rx, sub, text)
        if n:
            hits["shape:" + name] = hits.get("shape:" + name, 0) + n
    if KEY_SHAPES:
        text, n = _apply_key_shapes(text, hits)
        if n:
            hits["key_shapes"] = hits.get("key_shapes", 0) + n
    return text


def redact_json(obj, hits, key=None):
    """Walk any JSON structure; redact every string value. Values under
    payload-carrying keys (url/data) that are whole data: URIs are
    skipped: binary payloads carry no identity facts, and the shape
    rules would splice [TOKEN] into the base64 (2026-12-15 scrub audit,
    D1). The skip is KEY-SCOPED on purpose: a text field that merely
    starts with 'data:' is still scrubbed, so appended prose can never
    ride a payload's exemption."""
    if isinstance(obj, dict):
        return {k: redact_json(v, hits, key=k) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_json(v, hits, key=key) for v in obj]
    if isinstance(obj, str):
        if (key in ("url", "data") and obj.startswith("data:")
                and len(obj) > 256):
            return obj
        return redact_text(obj, hits)
    return obj


def audit(upstream_path, hits, req_len, status, body=b"", attempt=1, model="", usage=None):
    """One JSONL line per ATTEMPT: ts, route+path, attempt index, rule hit
    counts, sha256 of the scrubbed body actually sent, response status,
    the model id (the per-model latency forensics). Never the content
    itself. (R18: the upstream `usage` object rides the line when the
    lane reports one, and rolls up into the per-day per-lane token
    ledger.) Rotation + write under one lock (B3)."""
    try:
        with _AUDIT_LOCK:
            if AUDIT_PATH.exists() and AUDIT_PATH.stat().st_size > 512 * 1024:
                AUDIT_PATH.replace(AUDIT_PATH.with_suffix(".old.jsonl"))
            rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   "upstream": upstream_path, "attempt": attempt, "hits": hits,
                   "req_bytes": req_len, "status": status, "model": model,
                   "body_sha256": hashlib.sha256(body).hexdigest()}
            if usage:
                rec["usage"] = usage
            with open(AUDIT_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if usage:
                _ledger_add(upstream_path, usage)
    except OSError:
        pass  # audit is best-effort; never break the request


def _clean_usage(u):
    """Int-valued fields of an upstream usage object only (bool is an int
    subclass - excluded; nested detail dicts dropped). None when nothing
    usable survives: a usage row must always be real numbers."""
    if not isinstance(u, dict):
        return None
    out = {k: v for k, v in u.items()
           if isinstance(v, int) and not isinstance(v, bool)}
    return out or None


def _usage_of(payload):
    """Best-effort usage extraction from a non-stream JSON response body.
    None on garbage, oversize (USAGE_PARSE_LIMIT - accounting must not
    tax the request path) or anything unexpected. Never raises."""
    if not payload or len(payload) > USAGE_PARSE_LIMIT:
        return None
    try:
        return _clean_usage(json.loads(payload).get("usage"))
    except Exception:
        return None


def _usage_from_line(line):
    """SSE variant: one data: line -> usage dict. Per the OpenAI spec the
    usage chunk arrives last and only with stream_options.include_usage;
    non-conforming lanes may always send it - last one wins. [DONE] and
    non-JSON lines yield None. Never raises."""
    try:
        s = line.decode("utf-8", errors="ignore").strip()
        if s.startswith("data:"):
            s = s[5:].strip()
        if not s or s == "[DONE]":
            return None
        return _clean_usage(json.loads(s).get("usage"))
    except Exception:
        return None


def _ledger_add(upstream_path, usage):
    """The shrewdness meter: a day-keyed per-lane token rollup written
    under the audit lock right after the audit line. Atomic replace,
    best-effort. Today only - history lives in the audit ledger."""
    try:
        day = time.strftime("%Y-%m-%d", time.gmtime())
        data = {"day": day, "lanes": {}}
        try:
            with open(TOKEN_LEDGER, encoding="utf-8") as f:
                raw = json.load(f)
            if (isinstance(raw, dict) and raw.get("day") == day
                    and isinstance(raw.get("lanes"), dict)):
                data["lanes"] = raw["lanes"]
        except (OSError, ValueError):
            pass
        lane = str(upstream_path).lstrip("/").split("/", 1)[0] or "default"
        agg = data["lanes"].setdefault(
            lane, {"prompt": 0, "completion": 0, "requests": 0})
        agg["prompt"] += int(usage.get("prompt_tokens", 0) or 0)
        agg["completion"] += int(usage.get("completion_tokens", 0) or 0)
        agg["requests"] += 1
        tmp = TOKEN_LEDGER.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, TOKEN_LEDGER)
    except OSError:
        pass


# RT15 (R5 2026-12-20): urllib follows redirects and RE-SENDS the
# Authorization header to the redirect target — a lane-controlled 30x
# handed the lane key to whatever host the Location pointed at
# (wire-proven: a collector on another origin received "Bearer ..." for
# a key the carrier had attached). Credentials never leave the machine
# through this proxy, so a redirect is followed only within the lane's
# own origin (same host+port, same scheme or an http->https upgrade);
# anything else surfaces to the client as the terminal 3xx.
class _LaneOriginRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            old = urllib.request.urlsplit(req.full_url)
            new = urllib.request.urlsplit(newurl)
        except ValueError:
            raise urllib.error.HTTPError(newurl, code, msg, headers, fp)
        oport = old.port or (443 if old.scheme == "https" else 80)
        nport = new.port or (443 if new.scheme == "https" else 80)
        upgrade = (old.scheme, new.scheme) == ("http", "https")
        if not ((old.hostname or "") == (new.hostname or "")
                and oport == nport
                and (old.scheme == new.scheme or upgrade)):
            raise urllib.error.HTTPError(
                newurl, code,
                "redactproxy: cross-origin redirect refused (" + msg + ")",
                headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_LaneOriginRedirect())


def _outbound_headers(client_headers, route, mid):
    """Headers for the upstream request — header-level identity scrub to
    match the body contract: User-Agent neutralized, forwarding/cookie
    families dropped (nothing local about the client should traverse),
    Authorization swapped for the lane key when one is configured."""
    out = []
    for k, v in client_headers:
        lk = k.lower()
        if lk in HOP_HEADERS:
            continue
        if lk == "user-agent":
            out.append(("User-Agent", "redactproxy/1.0"))
            continue
        if lk == "cookie" or lk.startswith("x-forwarded-") \
                or lk in ("forwarded", "x-real-ip", "x-frs-canary",
                          "x-frs-privacy"):
            continue
        if lk == "authorization":
            # the lane key wins whenever configured - an auth-less local client
            # must still reach keyed upstreams (the NIM 401 lesson). ROUTE_KEYS
            # is keyed by lane name ('nim'), the route arrives as '/nim'.
            # RED-TEAM R1 (RT4a): with NO lane key configured the client's own
            # credential used to ride to the upstream verbatim - a paid key
            # handed to a free public upstream. It is dropped instead: the
            # client's credentials never leave the machine through this proxy.
            if mid and ROUTE_KEYS.get(route.lstrip("/"), ""):
                out.append((k, "Bearer " + ROUTE_KEYS[route.lstrip("/")]))
            continue
        out.append((k, v))   # every other header passes through
    if mid and ROUTE_KEYS.get(route.lstrip("/"), ""):
        if not any(k.lower() == "authorization" for k, _ in out):
            out.append(("Authorization", "Bearer " + ROUTE_KEYS[route.lstrip("/")]))
    return out


# Upstream response headers are the upstream's identity surface, not the
# client's contract - the credential/cookie families never relay (RED-TEAM
# R1, RT4b: e.headers reached the client verbatim on both relay paths).
RESP_DROP_HEADERS = {"set-cookie", "www-authenticate", "authorization",
                     "proxy-authenticate", "proxy-authorization"}


def _scrub_relay_headers(headers):
    out = []
    for k, v in dict(headers).items():
        lk = k.lower()
        if lk in RESP_DROP_HEADERS or lk in HOP_HEADERS or lk == "content-encoding":
            continue
        out.append((k, v))
    return out


# RED-TEAM R3 (RT9): model ids arrive from upstream listings and reach
# client-facing response headers (X-Redact-Failover, the roster). A hostile
# id carrying CR/LF is a response-splitting payload - control characters
# are stripped at ingestion and again at the header sink.
_UNSAFE_HDR = re.compile(r"[\x00-\x1f\x7f]")


def _safe_mid(mid):
    if not isinstance(mid, str):
        return mid
    return _UNSAFE_HDR.sub("", mid)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    # RT17 (R5 2026-12-20): with no socket timeout a connect-that-sends-
    # nothing or a declared Content-Length that never arrives parked a
    # handler thread forever - unbounded parked threads are a local DoS.
    # The timeout binds reads on the CLIENT socket only; the upstream
    # call blocks in urlopen, not on this socket, so a long completion
    # is unaffected.
    timeout = _env_int("REDACT_CLIENT_TIMEOUT", 75)

    def log_message(self, fmt, *args):  # silence default stderr logging
        pass

    def _forward(self, method):
        if self.headers.get("Transfer-Encoding"):
            # RT16 (R5 2026-12-20): the carrier consumes Content-Length
            # bodies only. A chunked body was silently dropped (the
            # upstream saw Content-Length: 0) and the unread framing
            # bytes desynced the keep-alive socket into a 400 on the
            # next parse. RFC 9110: refuse with 400 and close.
            self.close_connection = True
            print("redactproxy: request refused (Transfer-Encoding "
                  "unsupported) - named 400", flush=True)
            msg = json.dumps({"error": {"message":
                "redactproxy: Transfer-Encoding requests are not "
                "supported; send Content-Length",
                "type": "redactproxy_unsupported_framing"}}).encode()
            self._relay(400, msg, {"Content-Type": "application/json"})
            return
        raw_cl = self.headers.get("Content-Length")
        try:
            length = int(raw_cl or 0)
        except (TypeError, ValueError):
            length = -1
        if length < 0 or length > MAX_REQUEST_BYTES:
            # RT13: a hostile or broken client must not OOM the carrier
            # through an unbounded read(); the refusal is named, never silent
            print(f"redactproxy: request body refused (Content-Length "
                  f"{raw_cl!r} vs cap {MAX_REQUEST_BYTES}) - named 413",
                  flush=True)
            self.close_connection = True  # unread body bytes poison keep-alive
            msg = json.dumps({"error": {"message":
                "redactproxy: request body invalid or over the "
                f"{MAX_REQUEST_BYTES // (1 << 20)}MB cap",
                "type": "redactproxy_request_too_large"}}).encode()
            self._relay(413, msg, {"Content-Type": "application/json"})
            return
        body = self.rfile.read(length) if length else b""
        path = self.path
        hits = {}
        if "?" in path:
            # Q3: query strings would otherwise reach the upstream unredacted
            # (redaction ran only on the JSON body)
            qbase, _, query = path.partition("?")
            path = qbase + "?" + redact_text(query, hits)
        upstream_base, rest, route_name = resolve_upstream(path)
        # composite catalog: serve the union model list ourselves
        if method == "GET" and path.rstrip("/") in ("/v1/models", "/models"):
            payload = union_models_response()
            self._relay(200, payload, {"Content-Type": "application/json"})
            audit(path, {"catalog": len(CATALOG_MODELS)}, 0, 200)
            return
        if method == "GET" and path.rstrip("/") == "/__health":
            payload = json.dumps({"routes": {k: bool(v[0] or _lane_reach_ok(k))
                                              for k, v in HEALTH.items()},
                                  "discovered_models": len(DISCOVERED),
                                  "catalog_models": len(CATALOG_MODELS),
                                  "canary_hit": LAST_CANARY_HIT,
                                  "reach": reach_summary()}).encode()
            self._relay(200, payload, {"Content-Type": "application/json"})
            return
        if method == "GET" and path.partition("?")[0].rstrip("/") in OLLAMA_PROBES:
            # H3: local clients polling Ollama-style endpoints — answer locally
            # instead of burning an upstream round-trip per path (was 367
            # forwarded 404s in ~12h)
            msg = json.dumps({"error": {"message":
                    "redactproxy: Ollama-style probe path not served",
                    "type": "redactproxy_not_found"}}).encode()
            self._relay(404, msg, {"Content-Type": "application/json"})
            audit(path, {"short_circuit": path.partition("?")[0]}, 0, 404)
            return
        # canary discipline (ecosystem scan #2): smoke probes carry their
        # own marker via X-FRS-Canary - that response echoing it back is the
        # expected round-trip, not a leak. Every OTHER request and response
        # is scanned: a canary outside its own probe means a lane retained
        # or replayed prompt content.
        carries_canary = self.headers.get("X-FRS-Canary") == "1"
        # composite catalog mode: route by model id, rewrite model, attach upstream key
        obj = None
        if body and (self.headers.get("Content-Type", "").startswith("application/json")):
            try:
                obj = json.loads(body)
            except (ValueError, UnicodeDecodeError):
                obj = None
        if obj is not None:
            n_norm, nb = normalize_tool_history(obj)
            if n_norm:
                hits["normalize_tool_outputs"] = hits.get("normalize_tool_outputs", 0) + n_norm
                hits["normalize_bytes_saved"] = hits.get("normalize_bytes_saved", 0) + nb
            n_comp, saved = compact_tool_history(obj)
            if n_comp:
                hits["compacted_tool_outputs"] = hits.get("compacted_tool_outputs", 0) + n_comp
                hits["compacted_bytes_saved"] = hits.get("compacted_bytes_saved", 0) + saved
            # RT40 (R16): the emergency pass BEFORE the heavy scrub - the
            # oversized bodies shrink first so the scrub runs on the
            # compacted text (the 63MB-body scrub = ~10+ min of CPU
            # otherwise; the user-visible hang). The trigger is the cheap
            # content-size sum - COUNTING THE LIST TEXT PARTS (RT40b: a
            # bare len(m["content"]) on a content-array message counts
            # the PART COUNT, not the bytes - the 1.4MB list-part strings
            # were invisible to the trigger and the emergency skipped).
            _content_sum = 0
            for m in obj.get("messages", []):
                if not isinstance(m, dict):
                    continue
                c = m.get("content")
                if isinstance(c, str):
                    _content_sum += len(c)
                elif isinstance(c, list):
                    for part in c:
                        if isinstance(part, dict) and isinstance(part.get("text"), str):
                            _content_sum += len(part["text"])
            # RT39 (R17): re-enabled AFTER the RT40b scrub fix - the
            # measured multiplication (the 38MB forwarded body, ~1346
            # notes per message) was the scrub's overlap duplication, not
            # the compaction; with the scan byte-faithful the compacted
            # stubs survive (the measured 5.4MB -> 69KB flow, 3 notes).
            if _content_sum > BODY_COMPACT_AT:
                e_n, e_saved = compact_oversized_history(obj)
                if e_n:
                    hits["emergency_compacted"] = e_n
                    hits["emergency_bytes_saved"] = e_saved
            obj = redact_json(obj, hits)   # the scrub on the compacted text
            if isinstance(obj.get("model"), str) and " [" in obj["model"]:
                # display tag "[route]" served in /v1/models — strip for
                # lookup. RT22 (R6→R7): the tag is the LAST bracket group,
                # so a hostile upstream id CONTAINING " [" must not break
                # the round-trip (first-split made such ids unselectable)
                obj["model"] = obj["model"].rsplit(" [", 1)[0]
            body = json.dumps(obj, ensure_ascii=False).encode()
        if body and not carries_canary:
            hit = scan_canaries(body)
            if hit:
                _record_canary_hit("request", route_name, hit, hits)
        # failover chain: primary model, then same-model mirrors on other
        # lanes (see build_failover_chain). 400/413/422 never
        # fail over (payload bugs); 401/403/429/5xx/network do.
        # R19: the privacy tier filters the chain to no-train lanes when
        # the client flags the request (X-FRS-Privacy) and the feature
        # is enabled (REDACT_PRIVACY_TIER, default 1). A header present
        # while the tier is OFF is audited (the review's finding: the
        # disable must not be silent).
        privacy_on = _privacy_requested(self.headers)
        if not privacy_on and self.headers.get("X-FRS-Privacy"):
            hits["privacy_tier_off"] = 1
        chain, primary_mid = build_failover_chain(obj, hits,
                                                  privacy=bool(privacy_on))
        if primary_mid is not None and primary_mid in PRUNED_ACTIVE:
            msg = json.dumps({"error": {"message":
                    "redactproxy: model '" + primary_mid + "' was auto-pruned"
                    " — its lane no longer lists it. Re-pick a model from"
                    " /v1/models.",
                    "type": "redactproxy_pruned_model"}}, ensure_ascii=False).encode()
            self._relay(404, msg, {"Content-Type": "application/json"})
            audit("pruned:" + primary_mid, {"pruned": 1}, 0, 404)
            return
        if privacy_on and not chain:
            # R19: with the flag on, an EMPTY chain has two meanings and
            # both must never fall through to the default upstream:
            # (a) the filter dropped every lane of a known model —
            #     no no-train provider hosts it;
            # (b) passthrough mode (unknown model / non-JSON body) —
            #     allowed ONLY when the resolved lane itself publishes
            #     no-training; POST carries the prompt content, GETs pass
            #     (queries are redacted separately).
            if hits.get("privacy_no_lane") or _privacy_passthrough_blocked(
                    privacy_on, method, route_name):
                if hits.get("privacy_no_lane"):
                    who = str(primary_mid)
                    why = ("no no-train provider hosts '" + who
                           + "' (X-FRS-Privacy). Re-pick a model from"
                           " /v1/models: rows carry may_train_on_prompts.")
                else:
                    who = route_name or "the default upstream"
                    why = ("the lane '" + who
                           + "' has no published no-training policy"
                             " (X-FRS-Privacy). Use a model chain from"
                             " /v1/models.")
                msg = json.dumps({"error": {"message":
                        "redactproxy: privacy tier — " + why,
                        "type": "redactproxy_privacy_no_lane"}},
                        ensure_ascii=False).encode()
                self._relay(502, msg, {"Content-Type": "application/json"})
                audit("privacy:" + (str(primary_mid) or route_name or "default"),
                      hits, 0, 502)
                return
        if not chain:
            chain = [(None, upstream_base, None)]
        deadline = time.monotonic() + CHAIN_DEADLINE
        last_status, last_err = None, None
        req_has_tools = bool(isinstance(obj, dict) and obj.get("tools"))
        # lane-transient 400s (measured 2026-12-13: kilo flapped 400 on sizes
        # it served minutes later) must not kill the workflow: each lane gets
        # ONE same-lane retry, then the normal chain continues. 413/422 stay
        # hard (payload facts). Genuine payload-400s now cost one retry + a
        # hop per lane before the 502 — bounded and predictable.
        retried_400 = set()
        queue = list(chain)   # mutable: 400-retry re-queues the same lane once
        idx = 0
        attempt = 0
        while idx < len(queue):
            mid, route, um = queue[idx]
            idx += 1
            attempt += 1
            hop_rest = _hop_rest(route, rest)
            if attempt > 1 and (not _lane_up(route) or time.monotonic() > deadline):
                audit(f"{route}{hop_rest}", {"skipped": "dead_lane_or_deadline"},
                      0, 0, b"", attempt, model=mid)
                continue  # skip known-dead lane / deadline hit while alternatives exist
            skip = _chain_skip(mid, attempt, req_has_tools, len(queue))
            if skip:
                audit(f"{route}{hop_rest}", {"skipped": skip}, 0, 0, b"", attempt, model=mid)
                continue
            send_obj = dict(obj) if (isinstance(obj, dict) and mid) else None
            if send_obj is not None and um:
                send_obj["model"] = um
            b2 = json.dumps(send_obj, ensure_ascii=False).encode() if send_obj is not None else body
            base = ROUTES.get(route, route)  # name -> target; URLs pass through
            if not base.startswith(("http://", "https://")):
                # RT33 (R10): a catalog route with no routes.json entry
                # built a RELATIVE url - urllib raised a bare ValueError
                # OUTSIDE the try below and the handler thread died with
                # a connection reset, bypassing the 502 contract. A
                # schemeless target is a dead lane: name it and fail over.
                audit(f"{route}{hop_rest}", {"skipped": "no_route_target"},
                      0, 0, b"", attempt, model=mid)
                last_status, last_err = 0, \
                    "route %r has no target in routes.json" % route
                continue
            url = base.rstrip("/") + hop_rest
            req = urllib.request.Request(url, data=b2 or None, method=method)
            try:
                for k, v in _outbound_headers(self.headers.items(), route, mid):
                    req.add_header(k, v)
                with _OPENER.open(req, timeout=300) as resp:
                    status = resp.status
                    ctype = resp.headers.get("Content-Type", "")
                    if (isinstance(obj, dict) and obj.get("stream") is True
                            and "event-stream" in ctype):
                        # RT36 (R14): SSE passthrough - stream the upstream
                        # events as they arrive. stream=true TTFT becomes
                        # the first upstream event instead of the full
                        # response. Lines are read whole (SSE events are
                        # \n-delimited) so the canary scan never straddles
                        # a boundary. No Content-Length: the response is
                        # close-delimited. Once the stream starts, its fate
                        # is sealed - a mid-stream upstream failure
                        # truncates (named), never fails over (the client
                        # already holds the headers).
                        rhdrs = dict(resp.headers)
                        if attempt > 1 and primary_mid:
                            rhdrs["X-Redact-Failover"] = f"{_safe_mid(primary_mid)} -> {_safe_mid(mid or route)}"
                        self.send_response(status)
                        for k, v in _scrub_relay_headers(rhdrs):
                            if k.lower() in HOP_HEADERS or k.lower() == "content-encoding":
                                continue
                            self.send_header(k, v)
                        self.send_header("Connection", "close")
                        self.close_connection = True
                        self.end_headers()
                        total, stream_cut = 0, False
                        su = None   # R18: the SSE usage chunk (last one wins)
                        done_seen, ended = False, "upstream closed"
                        try:
                            while True:
                                line = resp.readline(65536)
                                if not line:
                                    break
                                total += len(line)
                                if total > MAX_RESPONSE_BYTES:
                                    print("redactproxy: streamed response "
                                          f"exceeded {MAX_RESPONSE_BYTES} "
                                          "bytes - stream cut (named "
                                          "over-limit)", flush=True)
                                    stream_cut, ended = True, "over-limit cut"
                                    break
                                if b'"usage"' in line:
                                    u2 = _usage_from_line(line)
                                    if u2:
                                        su = u2
                                if b"[DONE]" in line:
                                    done_seen = True
                                if not carries_canary:
                                    hit = scan_canaries(line)
                                    if hit:
                                        _record_canary_hit("response", route,
                                                           hit, hits)
                                self.wfile.write(line)
                                self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError):
                            # the client left mid-stream - the normal abort
                            # for interactive consumers, not a fault
                            ended = "client disconnected"
                        except Exception as e:
                            print("redactproxy: stream interrupted after "
                                  f"{total} bytes ({type(e).__name__})",
                                  flush=True)
                            ended = "interrupted"
                        if stream_cut:
                            hits["stream_over_limit"] = 1
                        hits["stream_bytes"] = total
                        print("redactproxy: stream ended (%s%s) after %d "
                              "bytes" % (ended, "" if done_seen else
                                         ", [DONE] never sent", total),
                              flush=True)
                        audit(route + hop_rest, hits, len(b2), status, b2,
                              attempt, model=mid, usage=su)
                        _passive_verdict(mid, status)   # S3: real traffic = evidence
                        last_status, last_err = status, None
                        return   # the stream is committed - no failover
                    payload = resp.read(MAX_RESPONSE_BYTES + 1)
                    if len(payload) > MAX_RESPONSE_BYTES:
                        print("redactproxy: lane response exceeded "
                              f"{MAX_RESPONSE_BYTES} bytes - refused "
                              "(named over-limit, not a crash)", flush=True)
                        msg = json.dumps({"error": {"message":
                            "redactproxy: upstream response exceeded the "
                            f"{MAX_RESPONSE_BYTES // (1 << 20)}MB safety cap",
                            "type": "redactproxy_response_too_large"}}).encode()
                        self._relay(502, msg, {"Content-Type": "application/json"})
                        audit(route + hop_rest, {"over_limit": 1}, len(b2), 502,
                              b2, attempt, model=mid)
                        return
                    status = resp.status
                    if not carries_canary:
                        hit = scan_canaries(payload)
                        if hit:
                            _record_canary_hit("response", route, hit, hits)
                    rhdrs = dict(resp.headers)
                    if attempt > 1 and primary_mid:
                        # hop visibility: the client must be able to tell
                        # that the answering model is not the requested one
                        rhdrs["X-Redact-Failover"] = f"{_safe_mid(primary_mid)} -> {_safe_mid(mid or route)}"
                    self._relay(status, payload, _scrub_relay_headers(rhdrs))
                    audit(route + hop_rest, hits, len(b2), status, b2,
                          attempt, model=mid, usage=_usage_of(payload))
                    _passive_verdict(mid, status)   # S3: real traffic = free evidence
                    last_status, last_err = status, None
                    break
            except urllib.error.HTTPError as e:
                audit(route + hop_rest, hits, len(b2), e.code, b2, attempt, model=mid)
                _passive_verdict(mid, e.code)       # S3: a named upstream error is evidence
                if e.code == 400 and isinstance(mid, str) and route not in retried_400:
                    retried_400.add(route)
                    queue.insert(idx, (mid, route, um))   # same lane once more
                    time.sleep(0.5)
                    last_status, last_err = e.code, str(e)
                    continue
                if e.code not in FAILOVER_STATUSES and e.code != 400:
                    err_body = e.read(MAX_ERROR_BYTES)
                    if not carries_canary:
                        hit = scan_canaries(err_body)
                        if hit:
                            _record_canary_hit("response", route, hit, hits)
                    self._relay(e.code, err_body, _scrub_relay_headers(e.headers))
                    return
                last_status, last_err = e.code, str(e)
                continue  # fail over
            except Exception as e:
                audit(route + hop_rest, hits, len(b2), 502, b2, attempt, model=mid)
                last_status, last_err = 502, str(e)
                if mid:
                    HEALTH[route] = (False, time.monotonic())
                continue  # fail over on network errors
        else:
            if primary_mid:
                # same-model-only: every provider hosting this model is in a
                # flap window. The actionable answer is a model/provider
                # change by hand, not a silent hop to a different model.
                msg = json.dumps({"error": {"message":
                        f"redactproxy: '{primary_mid}' is unavailable on all "
                        f"its providers right now (last: {last_status} "
                        f"{last_err}). Pick a different model from /v1/models "
                        f"or retry in a few minutes.",
                        "type": "redactproxy_upstream_error"}},
                        ensure_ascii=False).encode()
            else:
                msg = json.dumps({"error": {"message":
                        f"redactproxy: all {len(chain)} failover lanes exhausted "
                        f"(last: {last_status} {last_err})",
                        "type": "redactproxy_upstream_error"}}).encode()
            self._relay(502, msg, {"Content-Type": "application/json"})
            audit(route_name + rest, hits, len(body), 502, body, model=mid)

    def _relay(self, status, payload, headers):
        self.send_response(status)
        # RT34 (R10): the two forwarded-response call sites pass the LIST
        # from _scrub_relay_headers while the local paths pass a dict -
        # .items() on the list raised AttributeError and killed the
        # handler mid-write on EVERY forwarded response (success crashes
        # were swallowed by the failover except: the client got a glued
        # 200+502 stream audited as 502; error crashes reset the
        # connection). Normalize both shapes.
        items = headers.items() if isinstance(headers, dict) else headers
        for k, v in items:
            if k.lower() in HOP_HEADERS or k.lower() == "content-encoding":
                continue
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        self._forward("POST")

    def do_GET(self):
        self._forward("GET")

    def do_DELETE(self):
        self._forward("DELETE")


class CarrierServer(ThreadingHTTPServer):
    """daemon_threads=False: the graceful drain (server_close) must WAIT for
    in-flight handler threads. The stock ThreadingHTTPServer sets
    daemon_threads=True, and socketserver's thread registry skips daemon
    threads — so interpreter exit killed mid-flight responses at SIGTERM
    (measured 2026-12-13: RemoteDisconnected despite the drain handler)."""
    daemon_threads = False


def main():
    host, _, port = LISTEN.rpartition(":")
    make_canaries()
    # RT14: ledger lines written before the hashed hit names may carry
    # identity values - the file is local history, not world-readable
    # material.
    try:
        if AUDIT_PATH.exists():
            os.chmod(AUDIT_PATH, 0o600)
    except OSError:
        pass
    load_discovered()
    load_prune_state()
    if _POLICY_BOOT_NOTE:
        # R19: the policy notice lives here, not at import time — the
        # module must import silently (test harnesses read stdout).
        print("redactproxy: " + _POLICY_BOOT_NOTE, flush=True)
    threading.Thread(target=health_loop, daemon=True).start()
    if DISCOVER_ROUTES:
        threading.Thread(target=discovery_loop, daemon=True).start()
    threading.Thread(target=reach_loop, daemon=True).start()
    srv = CarrierServer((host or "127.0.0.1", int(port)), Handler)
    print(f"redactproxy: {LISTEN} -> {UPSTREAM} "
          f"({len(EXACT)} exact rules, {len(SHAPES)} shapes, "
          f"{len(CATALOG_MODELS)} models, discover={DISCOVER_ROUTES})", flush=True)

    def _drain(signum, _frame):
        # graceful drain on SIGTERM/SIGINT (systemd stop/restart): stop the
        # accept loop, then let server_close() join the handler threads —
        # in-flight model requests finish on the old process instead of
        # dying with ECONNRESET (shutdown() must NOT run on the
        # serve_forever thread — it waits on that loop's event — so it is
        # called from a side thread)
        print(f"redactproxy: signal {signum} — draining in-flight requests",
              flush=True)
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _drain)
    signal.signal(signal.SIGINT, _drain)
    if hasattr(signal, "SIGHUP"):
        reload_event = threading.Event()

        def _hup(_signum, _frame):
            reload_event.set()

        def _reloader():
            while reload_event.wait():
                reload_event.clear()
                ok, detail = reload_config()
                print("redactproxy: SIGHUP reload %s (%s)"
                      % ("ok" if ok else "FAILED - previous config kept",
                         detail), flush=True)

        signal.signal(signal.SIGHUP, _hup)
        threading.Thread(target=_reloader, daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)
    # drain complete: close the listener; block_on_close joins the
    # non-daemon handler threads so responses in flight are written out
    srv.server_close()
    sys.exit(0)


if __name__ == "__main__":
    main()
