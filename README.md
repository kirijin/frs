# frs — Free-Redacted Stack

One-command installer/manager for a local free-model access stack:
a scrubbing carrier proxy with failover, two satellite bridges, and
per-model intelligence/tool-calling scores.

Linux only in this release (systemd user units). Windows and macOS
get dedicated scripts in a later release; WSL2 uses this path as-is.

## Install

    curl -fsSL https://raw.githubusercontent.com/kirijin/frs/main/install.sh | bash -s -- install

- `--components carrier,opencode,gsb` — pick components (satellites
  imply the carrier)
- `--clean` — detect and wipe an existing stack first (canonical env,
  state, measurement ledger, gsb accounts preserved via backups;
  the ledger is restored automatically after a clean install)
- `--agents hermes` — integrate an agent's dotenv via an append-only
  marked block (the agent's own keys are never touched; the file is
  backed up before first touch)
- `--dry-run` — print the plan, touch nothing

Without arguments, `frs.sh` opens an interactive menu.

## What you get

    Hermes/any OpenAI client ─▶ redact-proxy :8130   scrub + route by model id
         ├── /opencode   ─▶ opencode-free-bridge :20129 (anonymous, IP-keyed)
         ├── /gemini-web ─▶ gemini-stealth-bridge :20133 (IDENTITY-BEARING)
         └── /<api-lane> ─▶ direct free APIs (keys in ~/.config/frs/.env)

Point any OpenAI-compatible client at `http://127.0.0.1:8130/v1`.
Model ids render as `glm-5.3-flash [freeinf] 1M AG-75` — lane tag,
reported context in short form, optional score suffixes.

## Commands

    frs.sh info                  usage guide + warnings
    frs.sh install [--clean]     install components + agent integrations
    frs.sh status                units, env, integrations
    frs.sh health                endpoint checks + per-lane smoke suite
    frs.sh keys list|add|remove  canonical env key management
    frs.sh cookie                one-time gemini.google.com sign-in (gsb)
    frs.sh modify --port N       change carrier port
    frs.sh agentic [--lane L]    AG: self-measured tool-calling probe
    frs.sh aa --refresh          II: Artificial Analysis index fetch
    frs.sh adopt                 register an existing manual deployment
    frs.sh reinstall             uninstall (state kept) + install
    frs.sh uninstall [--purge-keys]

## Scores

- **AG** — self-measured tool-calling probe (4 checks: selection,
  argument fidelity, restraint, result incorporation), run through
  the carrier, so it is lane-accurate: gateways that strip `tools`
  score `tools_supported: false` and show no number.
- **II** — Artificial Analysis Intelligence Index, fetched per
  refresh when an `AA_API_KEY` is configured; attribution required
  by AA's terms. Unmatched lanes show nothing.

The two are measured by different methods and are not comparable.

## Environment strategy

Canonical keys live in `~/.config/frs/.env` (0600). Distribution:
generated `env.sh`/`env.fish` snippets for login shells, and an
append-only block in each agent's dotenv (agent keys win; the frs
block carries only keys the agent lacks). The carrier reads the
canonical file directly (`REDACT_DOTENV`).

## Warnings

- The `gemini-web` lane is **identity-bearing**: Google sees every
  prompt on it. Route only content you would paste into Gemini web.
- Egress decides lane verdicts: IP-keyed allowances, IP-filtered
  tokens, geo blocks. A 403/401 on a fresh box is egress until
  proven otherwise.
- The opencode lane is keyed to your **egress IP**: on VPN/tunnel
  hosts, `opencode.ai` must bypass the tunnel (route DIRECT, before
  the catch-all) or the allowance is dead. `frs health` verifies
  this differentially (opencode.ai trace vs a generic trace).
- Free lanes change without notice — `frs.sh health` is the contract.
- The opencode bridge applies a vendored overlay (gate fixes +
  declared context exposure) with a pinned upstream base; its three
  gates (bun test, TLS fingerprint, gate-drill) must pass.

## Layout

    install.sh   bootstrap: fetches frs.sh from the pinned ref, execs it
    frs.sh       the CLI (all commands above + interactive menu)
    stack/       runtime sources: carrier proxy, templates, smoke,
                 ordering regression, AG probe, AA fetch, management
                 skill, bridge overlay (vendored fixes, MANIFEST pin)
    deploy/      LEGACY deploy path + Windows reference scripts
    PLAN.md      design decisions + task ledger + audit logs

## License

AGPL-3 — inherited from the-pool where this stack originated.
