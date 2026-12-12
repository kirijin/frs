> **LEGACY (2026-12-12):** superseded by `frs.sh` as the canonical installer/manager. Kept for Windows/macOS reference until dedicated platform scripts land. Env strategy differs: this doc wires `~/.hermes/.env`; frs.sh uses `~/.config/frs/.env`.

# Stack deployment — redact-proxy + satellites

One carrier (redact-proxy) fronting direct API lanes and protocol
satellites (opencode-free-bridge, gemini-stealth-bridge). Hermes sees ONE
provider: `free-redact` → redact-proxy → everything. Satellites die and
return without config changes (health gate + 7d discovery TTL).

    Hermes ──▶ redact-proxy :8130    scrub + route by model id
                 ├── /opencode    ──▶ opencode-free-bridge :20129  (anonymous, IP-keyed)
                 ├── /gemini-web  ──▶ gemini-stealth-bridge :20133 (identity-bearing)
                 └── /<api-lane>  ──▶ direct free APIs            (scrubbed)

## One-shot deploy (preferred)

    bash deploy/deploy.sh          # full stack; idempotent; gates stop on red

The script: checks prerequisites, attempts linger, checks ports, installs
bun (only if missing), clones + pins + overlays the bridge (fresh/FORCE),
runs the bridge's three mandatory gates (bun test, TLS fingerprint,
gate-drill), installs gsb from a pinned release with SHA256 verification,
creates config.env with a random pool key, stages the carrier, runs the
fleet-order regression, reports per-lane key coverage (names only, never
values), and finishes with `deploy/smoke.py` — one real chat per keyed
lane. Existing installs are left running untouched; `FORCE=1` restages.
Flags: `SKIP_OPENCODE=1`, `SKIP_GSB=1`, `SKIP_CARRIER=1`, `SKIP_SMOKE=1`,
`GSB_VERSION=v0.4.5`.

What the script can NOT do, by design: obtain keys (see "Not scriptable"
below), complete the Google sign-in, and edit your Hermes config.yaml —
machine-specific, hand-checked (see "Hermes wiring").

## Prerequisites

- Linux with a systemd user session; `loginctl enable-linger` for
  headless hosts (the script attempts this, warns if polkit refuses).
- python3, git, curl, openssl, unzip — all userland, no sudo anywhere
  (unzip is needed by the bun.sh installer; install.sh installs it).
- Bun >= 1.4 for the bridge (auto-installed to `~/.bun` if missing; the
  TLS fingerprint gate proves it is the right Bun).
- A Chromium-family browser for `gsb --login` (optional — cookie import
  or the terminal paste fallback work without one).
- Network reachability to github.com, bun.sh, and the lanes (see
  "Network egress" below if your egress is censored).

## Keys — `~/.hermes/.env` only, never in tracked config

- `GOOGLE_API_KEY` — gemini API lane (free tier)
- `OPENCODE_FREE_BRIDGE_KEY` — opencode satellite (any dummy value; the
  bridge accepts anything — set it to silence warnings)
- `GSB_API_KEY` — gsb pool key (script copies it from gsb config.env)
- `CFAI_ID` — Cloudflare account id for the /cfai route (`${CFAI_ID}`
  interpolation; route targets accept `${VAR}`/`$VAR`)
- `CF_WORKERS_API_TOKEN` — Cloudflare Workers AI token
- provider keys: `FREE_AI_API_KEY`, `CEREBRAS_API_KEY`,
  `AI_GATEWAY_API_KEY`, `INCEPTION_API_KEY`, `HERMES_PROVIDER_FREEINFERENCE_*`
Missing keys are not fatal: the carrier serves what it can, the smoke
suite SKIPs those lanes, and satellites self-heal when keys appear.

## Order (what the script automates)

1. **opencode-free-bridge** — clone → pin to the verified base → overlay
   the vendored local patches (`opencode-bridge-overlay/`: gate-filter
   fixes + declared-ctx exposure; upstream has neither) → three gates
   (bun test, TLS fingerprint, gate-drill) → unit with `AUTO_UPDATE=0`
   (the 6-hour self-updater would revert the overlay). Gate:
   `/v1/models` non-empty.
2. **gemini-stealth-bridge** — pinned release + SHA256SUMS verify →
   `~/.local/bin/gsb`; config.env (loopback 20133, random pool key, 0600,
   UI on for onboarding — flip `BRIDGE_WEB_UI=0` after); account via
   `--login` or cookie import; `gsb --probe`. Gate: `/health` ≥ 1 account.
3. **redact-proxy** — templates + code → `~/.redact-proxy`; compile +
   fleet-order regression; unit; discovery warm-up poll. Gate:
   `/__health` and a non-empty alphabetical roster.
4. **Hermes wiring** — manual (below).

## Hermes wiring (manual — your config is machine-specific)

    providers:
      free-redact:
        name: Free-Redacted
        base_url: http://127.0.0.1:8130/v1
        api_key: <any non-empty string; the proxy replaces it per lane>
    model:
      default: <a model id from /v1/models>
      provider: custom:free-redact

- ONE provider. Never point provider blocks at satellites directly —
  that bypasses scrubbing and failover.
- Re-point `auxiliary.*` tasks to `free-redact` (bare id; the resolver
  strips an optional `custom:` prefix). Aux tasks gain failover they
  never had on pinned lanes.
- The model picker caches listings for 1h: `rm
  ~/.hermes/provider_models_cache.json` once after first deploy so ctx
  suffixes and new ids appear.
- The proxy REPLACES the client's Authorization header per lane
  (`ROUTE_KEYS`) — the client must SEND one; Hermes always does.

## Not scriptable — read before trusting the stack

- **Network egress is the silent killer.** GitHub was unreachable from
  one egress tested (DNS + resets); Cloudflare tokens can be IP-filtered;
  the opencode allowance is keyed per egress IP and datacenter/VPN IP
  buckets are typically drained. If a lane 403/401s from a fresh box but
  worked from another, suspect egress first: route the affected domain
  direct (or through a clean relay) and re-probe. Verify exit IP
  differentially: `curl -s https://opencode.ai/cdn-cgi/trace | grep ^ip=`.
- **Upstream drift.** Gemini's web tier renames tiers without notice; the
  bridge's gate changes constantly (its 43KB changelog is the diagnosis
  library); gsb releases move. The script pins gsb (`GSB_VERSION`) and
  bridges to the vendored overlay, but upstream IS the product — re-run
  `deploy/smoke.py` after any upstream change or `git pull`.
- **Identity-bearing lane.** gemini-web authenticates as your Google
  account: Google sees every prompt. Use it for content you would paste
  into Gemini web anyway; a dedicated account if risk-averse. First
  sign-in from a new IP may trip Google security — expected, approve once.
- **Cookie hygiene.** Imported cookies are live credentials: delete the
  file after `--import-cookie`. DBSC (recent Chrome/Edge/Brave) can make
  exported cookies die within hours — `gsb --login` is the renewable
  path. Never commit accounts/, session-cache.json, or cookie files.
- **Keys acquisition** (granted obvious; ordered by value per minute):
  Cerebras free key (no card), Google AI Studio key, gsb needs only a
  Google account. Lanes needing balance or cards are deliberately not
  wired — 402 is outside failover statuses on purpose.

## Failure modes worth knowing

- cfai health flag reads FALSE by artifact (upstream 405s the GET
  listing) — chat is proven; pinned primaries bypass the health gate.
- gsb free accounts advertise one model (Auto router tier, 1M ctx);
  pro/4-gen/omni appear only on richer accounts. Never hardcode ids.
- Discovery appends `/v1/models` to route targets — never put a `/v1`
  suffix in routes.json.
- Quota-dead lanes (402) are deliberately OUTSIDE failover statuses:
  wiring one surfaces its error instead of hopping lanes.
- `GSB_API_KEY` must equal `BRIDGE_API_KEY` in gsb's config.env — a
  restored or hand-copied `.env` can desync from a freshly generated
  config.env and the gemini-web lane 401s on discovery AND chat. Re-copy
  the key from config.env into `.env`, restart the carrier.
- Discovery ordering: the carrier's boot discovery pass may race a
  still-loading satellite (gemini-web 401s, lane absent from the roster
  for up to 30 min). Restarting the carrier re-triggers discovery
  immediately.
- opencode `403 X-OpenCode-Gate: ip-abuse` is terminal for that egress —
  change egress or wait; do not reinstall or edit headers.
- Empty chat content usually means a thinking budget, not a fault —
  raise max_tokens (gemini-class needs ~400).
