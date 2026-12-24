# 1. wrong frs hermes config.yaml providers appendage problem — DONE 2026-12-15

Fixed in stack/agents.py: yaml blocks whose first line names an existing
column-0 key now merge INTO that section (markers stay at column 0);
EOF append only when the key is absent. _parse_ok for yaml now fails on
duplicate top-level keys, so the burned appendage state repairs on the
next `frs agents register` (removes the old block, re-merges correctly).
Verified: test_agents.py merge suite + PyYAML safe_load on the repaired file.

# 2. frs keys — DONE 2026-12-15

Keys live in ~/.config/frs/.env (0600); lane map + agent .env blocks are
separate. Menu fixed in `frs`: keys was choice 6 but never printed; menu
now numbers 1-10 sequentially (install=1, keys=6, agentic=9, reinstall=10),
quit is q (no 0), enter = install with defaults. Keys submenu back = q.
Deployed copies synced + byte-verified (~/.local/bin/frs, agents.py).

# 3. deep doc study of every claimed client — DONE 2026-12-15, fixes SHIPPED 2026-12-20 (R12, v1.3.20)

~/notes/research/frs-clients-doc-study-2026-12-15.md — 21 clients vs
official docs. 16 confirmed. All six actions shipped in R12:
1. LibreChat: endpoints.custom now the documented LIST shape with
   required name; the already-populated-list case regression-tested.
2. Continue: model entries carry name; fresh files get
   name/version/schema via the fresh_prelude field.
3. Codex: tier-2 adapter implemented (config.toml
   model_providers + wire_api=chat); the stale exclusion removed.
4. Jan: demoted to guided (schema undocumented upstream).
5. Zed checklist: FREE_REDACTED_API_KEY env var + keychain guidance.
   OpenHands: the openai/ model prefix.
6. Cursor/Windsurf: marked verify-in-build.

# 4. scrub audit 2026-12-15 — FIXED + shipped (see also item 5 below)

Audit: ~/notes/research/frs-scrub-audit-2026-12-15.md. Fixes shipped:
- D1 vision: redact_json skips data: URIs under payload keys (url/data),
  KEY-SCOPED so text fields can never ride the exemption.
- D2 hashes: long_token exempts exactly-40/64 hex (git SHA-1/SHA-256).
- D3 collapse: numbered stable placeholders ([IP-1]/[UUID-2]...) with a
  per-boot map, cap 512, deterministic within uptime.
- T-c: env_value only scrubs secret-suffixed names; PATH/SHELL debuggable.
- H-b: stack/test_scrub.py conformance suite (seeded defects + 200-iter
  fuzz) added to the staged-tree gate; deployed pair verified green.
Probe result: streaming confirmed buffered (stream=true TTFT == total,
live probe 2026-12-15) - SSE passthrough = open work item.


# 5. ecosystem scan 2026-12-15 — ADOPT items shipped; audit fixes applied

~/notes/research/frs-ecosystem-scan-2026-12-15.md. IMPLEMENTED 2026-12-15
(commits ed1e95c, e8450df): key_shapes.json (107 prefix-gated patterns,
0.28ms/40KB), canary leak detection (per-boot marker, X-FRS-Canary,
CANARY HIT alarm), SIGHUP hot-reload. Short-prefix hand shapes:
sendgrid + twilio in rules.json.

# 6. pre-production audit 2026-12-15 — ALL findings fixed (b077706)

~/notes/research/frs-preproduction-audit-2026-12-15.md. B1/B1b (SIGHUP
dropped hoppers + discovered models — live-probed 109/3 -> 33/0) fixed
via apply_catalog() + empty-fleet refusal; live re-probe 109/3 before
AND after HUP. B2 named key-shape alarms; Q1 header hygiene; Q2
error-body canary scan; Q3 chmod-before-rename; Q4 WITHDRAWN (mask-
rewritten diff view — char-code verified correct); Q5/H5 generator
docstring + dup; H1 canary registry to fixtures + gitignored; H2
test_scrub committed; H3 ci.yml battery = the full five-suite gate.
H4: 3+1 commits await push on the usual close.

# 7. rtk-like token compaction RT41 — SHIPPED 2026-12-24

Research: ~/notes/research/frs-rtk-compaction-2026-12-24.md (companion to
frs-token-economy-2026-12-22.md; rtk develop-branch sources verified).
RT41a normalize (the rtk-proxy chain): ansi strip + CR-redraw collapse +
adjacent-dup dedup on every tool result, pure per content (cache-stable,
the 97.4% cache-read economy), min-512 + never-worse guards, kill switch.
RT41b recall store: full content-addressed copy (0600, TTL + size capped)
before any elision; the marker carries a content-derived tilde path - pure,
fail-open, scrub-safe. Demonstrated live: one 22.7KB ANSI-duped tool output
shed 25,166 bytes to normalize alone (elision never fired); a real 2MB
request elided 53KB into the recall store. Gates 10/10 PASS, deployed
byte-parity, service green. Knobs: REDACT_NORMALIZE, REDACT_NORMALIZE_MIN,
REDACT_RECALL, REDACT_RECALL_TTL_DAYS, REDACT_RECALL_MAX_MB.
