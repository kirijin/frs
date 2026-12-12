# frs — Free-Redacted Stack

One-command installer/manager for a local free-model access stack:
a scrubbing carrier proxy with failover, two satellite bridges, and
per-model intelligence/tool-calling scores.

Linux only in this release (systemd user units). Windows and macOS
get dedicated scripts in a later release; WSL2 uses this path as-is.

## What this is, in plain words

Lots of AI providers give away free access to good models — but each
one wants its own account, its own API key, its own endpoint, and
every request tells them who you are and what machine you run.

frs replaces all of that with one thing: a small service on your own
computer that exposes a single OpenAI-compatible URL. Point any tool
at it and you get a whole fleet of free models — automatically
discovered, honestly labeled (how much context each model takes, how
well it handles tools), with automatic failover when one provider
dies or rate-limits you.

Before anything leaves your machine, the built-in proxy scrubs it:
your username, home directory paths, hostname, kernel, IP addresses,
git identity — replaced with placeholders, deterministically, so
upstream caching still works. Two special lanes exist: one bridges
OpenCode's free tier anonymously, and one drives Gemini's web UI with
a real Google session — that one is explicitly not private, and frs
labels it as such everywhere.

In short: free models, one endpoint, failover included, your machine
facts kept home.

## Install

    curl -fsSL https://frs.cache-node.online | sh          # interactive menu
    # menu > install: prompts for components (enter = full stack) and agents
    # non-interactive: pipe args through, e.g.
    #   curl -fsSL https://frs.cache-node.online | sh -s -- install --components carrier,opencode,gsb
    # raw fallback if the short domain is down:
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

Without arguments, `frs` opens an interactive menu.

## What you get

    Hermes/any OpenAI client ─▶ redact-proxy :8130   scrub + route by model id
         ├── /opencode   ─▶ opencode-free-bridge :20129 (anonymous, IP-keyed)
         ├── /gemini-web ─▶ gemini-stealth-bridge :20133 (IDENTITY-BEARING)
         └── /<api-lane> ─▶ direct free APIs (keys in ~/.config/frs/.env)

Point any OpenAI-compatible client at `http://127.0.0.1:8130/v1`.
Model ids render as `glm-5.3-flash [freeinf] 1M AG-75` — lane tag,
reported context in short form, optional score suffixes.

## Commands

    frs info                  usage guide + warnings
    frs install [--clean]     install components + agent integrations
    frs status                units, env, integrations
    frs health                endpoint checks + per-lane smoke suite
    frs keys list|add|remove  canonical env key management
    frs keys import [FILE]    import keys: no arg = scan generic env
                              locations (API-ish only); with FILE = all
    frs cookie                gemini-web session: the automatic sequence
                              (capture renewal/setup, temp bridge ext,
                              Downloads export, browser DBs, gsb sign-in);
                              frs cookie --manual = guided fallback that
                              waits for correct input
    frs modify --port N       change carrier port
    frs agentic [--lane L]    AG: self-measured tool-calling probe
    frs aa --refresh          II: Artificial Analysis index fetch
    frs adopt                 register an existing manual deployment
    frs reinstall             uninstall (state kept) + install
    frs uninstall [--purge-keys]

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

## Status & roadmap (WIP)

Outlined and designed, not fully polished yet — in the order they land:

- **Windows installer** — a dedicated `frs-win.ps1` (schtasks service
  pattern, TLS-certified python, no WSL). Groundwork exists:
  `deploy/PLATFORMS.md` documents the measured win11 deploy; the
  legacy `deploy/setup-win.ps1` carries the partial path.
- **macOS installer** — a dedicated `frs-mac.sh` (launchd equivalents
  of the three user units). Groundwork: `deploy/PLATFORMS.md` matrix;
  the dispatch pattern is proven in the mark-dawn installer family.
- **Cookie renewal UX** — `--capture` / `--renew` work, but the
  capture-profile first-run flow (`--setup` → sign in once → renewals
  without prompts) deserves a smoother guided path.
- **AA Intelligence Index (`II-`) lane** — code is ready and gated on
  an API key, but Artificial Analysis currently serves the models
  list to Pro subscriptions only (403 measured). Waits on upstream
  access, not on us.
- **Agent integrations beyond hermes** — the append-only dotenv block
  pattern extends to any agent dir; only `hermes` is wired today.
- **v1.0 tag** — the installer carries `FRS_VERSION=1.0.0`; a git tag
  lands after the platform installers do, so `FRS_REF=v1.0` becomes
  the pinned production ref.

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
- Free lanes change without notice — `frs health` is the contract.
- The opencode bridge applies a vendored overlay (gate fixes +
  declared context exposure) with a pinned upstream base; its three
  gates (bun test, TLS fingerprint, gate-drill) must pass.

## Layout

    install.sh   bootstrap: fetches the frs CLI from the pinned ref, execs it
    frs          the CLI (all commands above + interactive menu)
    stack/       runtime sources: carrier proxy, templates, smoke,
                 ordering regression, AG probe, AA fetch, management
                 skill, bridge overlay (vendored fixes, MANIFEST pin)
    deploy/      LEGACY deploy path + Windows reference scripts

## Credits & lineage

This stack did not appear from nothing:

- **[kirijin/the-pool](https://github.com/kirijin/the-pool)** — where
  the carrier (`redact-proxy`), the deployment runbooks, the Windows
  proof and the skills were born and matured (Dec 2026). frs is that
  stack's packaged, installable form; the carrier's AGPL-3 license is
  inherited from there.
- **[azrinaldi/opencode-free-bridge](https://github.com/azrinaldi/opencode-free-bridge)**
  (MIT) — the OpenCode free-tier bridge. frs vendors a local overlay
  on top of it: gateway-filter fixes and declared context-window
  exposure (upstream has neither); the overlay's base commit is
  pinned in `stack/opencode-bridge-overlay/MANIFEST.md`.
- **[azrinaldi/gemini-stealth-bridge](https://github.com/azrinaldi/gemini-stealth-bridge)**
  (MIT) — the Gemini Web bridge binary frs installs and manages.
- **[Artificial Analysis](https://artificialanalysis.ai/)** — source
  of the Intelligence Index (`II-`) scores; their methodology, their
  terms, attribution required.
- **Cookie-Editor** and the
  *Export-cookie-JSON-for-Puppeteer* extension pattern — the cookie
  import path that feeds the gemini-web lane.
- Built and maintained with **[Hermes Agent](https://github.com/NousResearch/hermes-agent)**
  (Nous Research) — every audit, test and fix in this repo was
  executed by it under human direction.

## License

AGPL-3 — inherited from the-pool where this stack originated. The
vendored bridge overlay and the gsb binary are MIT (their upstreams).
