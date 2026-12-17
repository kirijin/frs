---
name: redact-proxy
description: "Use when deploying or extending the local redaction proxy for cloud LLM egress."
category: devops
version: 1.1.2
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [devops, privacy, redaction, proxy, systemd, egress]
    related_skills: [opencode-free-bridge, searxng-setup]
---

# Redact Proxy

Local redaction proxy for cloud LLM egress: one stdlib-only service, many
upstreams. Every outbound OpenAI-compatible request is scrubbed of known
identity tokens, credential shapes and machine facts before it leaves the
box; chat requests route by model id across all configured free lanes with
per-request failover.

## When to Use

- Deploy the proxy so free-tier LLM traffic carries no identity tokens,
  credential shapes or machine facts.
- Add a provider lane or model to the composite catalog.
- Debug scrubbing, failover or audit-log behaviour.

Not for: blocking provider-side metadata (impossible — minimize instead),
or content-class routing policy (a human decision at model-selection time).

## Design contract

Detection-based redaction can never be complete; this proxy does not try.
By construction it guarantees: exact identity tokens, credential shapes and
machine facts never arrive at any provider; every attempt is audited;
failover is visible. It does NOT scrub semantics — voice, style and
unpublished prose pass through, so sensitive workloads route to local
models or paid processor-only tiers by policy, not by regex.

Deterministic rewriting (same input -> same output) keeps upstream prefix
caching working. The rules double as the pseudonym map: nothing to seize,
nothing to leak.

## Files

- `scripts/redactproxy.py` — the proxy. stdlib only, any python3.
- `templates/rules.json` — shape regexes; `exact` section ships EMPTY.
- `templates/catalog.json` — composite model table (priority order =
  picker order), key_env resolution, discovery config.
- `templates/routes.json` — path prefix -> upstream. A target ending in
  `/v1` marks a STRIP_V1 lane: the client's `/v1` prefix is stripped
  per hop instead of forwarded (lanes that serve the API without it).
- `templates/redact-proxy.service` — systemd user unit.
- `references/leak-context-sweep.md` — the leak-context sweep that produced
  the shape set, with the accepted-uncovered list.

Roster honesty: every `/v1/models` row carries `availability`
(`ok`/`dead`/`unknown`) and `last_checked` from a per-model chat
prober (one model per lane per cycle; 200=ok, 404/410=dead,
transient=unknown). Two consecutive dead verdicts prune the position
(roster + failover pool); a live answer restores it.

## Deploy

    cp scripts/redactproxy.py ~/.redact-proxy/
    cp templates/{rules,catalog,routes}.json ~/.redact-proxy/
    cp templates/redact-proxy.service ~/.config/systemd/user/
    systemctl --user daemon-reload
    systemctl --user enable --now redact-proxy

Then add exact personal tokens to `rules.json` `exact` (names, handles,
emails — NEVER commit that file with real values to a public repo) and a
provider block in the agent config:

    providers.free-redact.base_url = http://127.0.0.1:8130/v1
    providers.free-redact.api_key  = local-redact

`/model` inside it picks any catalog model; the proxy routes by model id
and attaches the right upstream key itself.

## Semantics

- Chat POST: parse -> redact (once) -> route by model id from
  `catalog.json` -> attach the upstream key -> on 401/403/408/413/429/5xx
  or network error hop the chain (same-model alternates, then priority
  models on other routes, max 3, deadline-capped at 360s). 400/422 never
  fail over — payload bugs are not lane problems.
- Health thread probes every route every 60s; results at GET /__health;
  dead lanes skipped while alternates exist, retried after 15s.
- Discovery thread merges new model ids from `discover_routes` (per-route
  filters keep paid tiers out) every 30 min; entries expire after 7 days.
  Upstream-served context fields (`context_length`/`context_window`) are
  captured per model and refreshed each pass — catalog pins always win.
- key_env values may be exact env names or globs (`*GROQ*API_KEY`) —
  provider-generated custom env names carry per-install hex ids.
- GET /v1/models serves `context_length` per model — without it agents
  default unknown models to a tiny context and reset sessions before
  sending anything. Ids render as `<id> [<route>]` (chat routing strips
  the tag); utility models (the `supplementary` block in catalog.json —
  ASR/TTS/embeddings/safety-guard class) sort after every chat model.
  Normalized lane metadata (max_completion_tokens, modalities, tools,
  reasoning_efforts, is_moderated, may_train_on_prompts) is served when
  the lane reports it; failover skips known no-tool fallback lanes for
  tool-bearing requests. Catalog ctx pins belong ONLY on lanes discovery
  cannot cover — a pin on a covered lane freezes a stale value.
- Audit: one JSONL line per ATTEMPT with sha256 of the scrubbed body
  actually sent, under a rotation lock. Auto-rotates at 512 KB.
- Query strings on GET/DELETE are redacted with the same rules before
  forwarding (the JSON-body redaction alone misses them). Ollama-style
  probe paths (/api/tags, /version, /props, ...) are answered locally
  with 404 and never reach upstream. Discovery failures log one stderr
  line naming the route instead of failing silently.

## Verify

    curl http://127.0.0.1:8130/v1/models     # union catalog, priority order
    curl http://127.0.0.1:8130/__health      # per-route booleans
    tail redact_audit.jsonl                  # per-attempt hits + body sha256

Run one real request per newly added lane and confirm its audit row shows
the expected rule hits before trusting the lane.

## Pitfalls

- `key_env` values may be exact env names or fnmatch globs
  (`*GROQ*OPENAI*API_KEY`) — provider-generated custom env names carry
  per-install hex ids. Resolution: exact wins, else first sorted match.
- freeinf-class WAFs 403 the default python-urllib User-Agent — health
  and discovery probes must send a custom User-Agent or healthy lanes
  report falsely dead.
- Shape ordering matters: url_creds runs BEFORE email, or
  `user:pass@host` gets its password mislabeled `[EMAIL]` and the
  username leaks.
- IPv4 alternation needs per-branch octet counts — a shared
  `(?:...)(?:\.\d{1,3}){3}` under-matches `192.168.1.53` (leaves `.53`).
- Contextual id rules (ИНН, паспорт, дата рождения) anchor on keywords —
  bare digit patterns collide with timestamps and dates and mangle logs.
- Upstream base paths matter: freeinf needs `/v1` in its effective URL;
  local bridges must not get a doubled `/v1`. Probe the chain before
  trusting a route.
- Runtime identity rules use hyphen-safe lookarounds,
  `(?<![\w-])... (?![\w-])`, not `\b`: `\b` splits `user-research` into
  `[USER]-research` (breaking skill and file paths), and values like
  `#1 SMP ...` break `\b` and silently stop matching.
- The audit log counts only rule HITS — a miss is invisible in it by
  definition. An offline sampled-payload screen (NER or decision model)
  is the structural fix; keep it OFF the request path.

## Known-uncovered, accepted

Semantic content and voice (stylometry — routing decision), names not in
the exact list, coordinates, wifi SSIDs, crypto seed phrases, LUHN card
validation, bank/IBAN. Add exact tokens locally as they surface.
