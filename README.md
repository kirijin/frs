# frs — Free-Redacted Stack

<p align="center">
  <img src="assets/frs.svg" width="160" alt="frs logo">
</p>

[README in Russian / Русская версия](README_RU.md)

[README in Chinese / 中文版](README_ZH.md)

For the GitHub share card, upload `assets/frs-social-preview.png` under repo Settings → General → Social preview.

One-command installer/manager for a local free-model access stack:
a scrubbing carrier proxy with failover, two satellite bridges, and
per-model intelligence/tool-calling scores.

Native on Linux and Windows; the Windows path is verified end to end
on a real Windows 11 machine (install, gated update, reboot
persistence). macOS gets a dedicated script in a later release, and
WSL2 runs the Linux path verbatim (systemd inside the distro, proven
for the bridge).

## What this is, in plain words

Lots of AI providers give away free access to good models, but each
one wants its own account, its own API key, its own endpoint, and
every request tells them who you are and what machine you run.

frs replaces all of that with one thing: a small service on your own
computer that exposes a single OpenAI-compatible URL. Point any tool
at it and you get a whole fleet of free models, automatically
discovered, honestly labeled (how much context each model takes, how
well it handles tools), with automatic failover when one provider
dies or rate-limits you.

Failover is context-aware: a fallback never offers your session a
smaller window than the model you started with. A provider that
returns a transient error gets one retry, then the request lands on
a healthy lane. Large tool outputs in your history collapse to a
short stub (the newest output stays full) — on a measured session
that cut a 115 KB request to 6.7 KB. And restarting the stack never
truncates an answer that is still being written.

Before anything leaves your machine, the built-in proxy scrubs it.
Your username, home directory paths, hostname, kernel, IP addresses
and git identity are replaced with placeholders, deterministically,
so upstream caching still works. Two special lanes exist: one bridges
OpenCode's free tier anonymously, and one drives Gemini's web UI with
a real Google session. That one is explicitly not private, and frs
labels it as such everywhere.

In short: free models, one endpoint, failover included, your machine
facts kept home.

## Install

    curl -fsSL https://frs.cache-node.online | sh

Windows (PowerShell):

    irm frs.cache-node.online | iex

The link serves the right bootstrap per client: curl gets the bash
script, PowerShell gets the Windows installer (the carrier + the
Gemini bridge natively; the OpenCode bridge runs under WSL2, where
the TLS gate is proven).

The Windows installer needs no admin rights. It probes for Python
3.11+ in the standard locations, stages the stack into
`%USERPROFILE%\.redact-proxy`, registers two scheduled tasks that
run at logon (the carrier and the Gemini bridge), and imports keys
from a legacy env if one exists. Re-running the one-liner is the
update path: regression gates run first, and the previous version
is kept in `.prev` for rollback.

Options you can pipe through:

- `--components carrier,opencode,gsb` (satellites imply the carrier)
- `--clean` to detect and wipe an existing stack first. Canonical
  env, state, measurement ledger and gsb accounts are preserved via
  backups, and the ledger comes back automatically after a clean
  install.
- `--agents hermes` to integrate an agent's dotenv through an
  append-only marked block. The agent's own keys are never touched,
  and the file is backed up before frs first touches it.
- `--dry-run` to print the plan and touch nothing.

Running `frs` with no arguments opens the interactive menu instead.

Tested on debian 13 and fedora 43 (full stack, systemd), on alpine
3.20 and arch containers (pristine boxes: every missing prerequisite,
from curl up to systemd, fails with a named message instead of a
crash), and on Windows 11 24H2 (install, gated update, reboot
persistence, 98-model roster).

## What you get

    Hermes/any OpenAI client ─▶ redact-proxy :8130   scrub + route by model id
         ├── /opencode   ─▶ opencode-free-bridge :20129 (anonymous, IP-keyed)
         ├── /gemini-web ─▶ gemini-stealth-bridge :20133 (IDENTITY-BEARING)
         └── /<api-lane> ─▶ direct free APIs (keys in ~/.config/frs/.env)

Point any OpenAI-compatible client at `http://127.0.0.1:8130/v1`.
The fleet: about 110 models across 17 lanes (OpenRouter, Kilo, NVIDIA
NIM, OVHcloud — keyless, no account — Cerebras, Groq, the Gemini API,
FreeInference and more). Model ids render as
`glm-5.3-flash [freeinf] 1M AG-75`: lane tag, reported context in
short form, optional score suffixes. Every context number carries its
provenance — measured by probing, captured from the provider, pinned
by hand, or a conservative floor — so you always know which numbers
are claims and which are measurements.

## Commands

    frs info                  usage guide + warnings
    frs install [--clean]     install components + agent integrations
    frs status                units, env, integrations
    frs health                endpoint checks + per-lane smoke suite
    frs keys list|add|remove  canonical env key management
    frs keys import [FILE]    import keys: no arg = scan generic env
                              locations (API-ish only). With FILE = all
    frs cookie                gemini-web session: the automatic sequence
                              (capture renewal/setup, temp bridge ext,
                              Downloads export, browser DBs, gsb sign-in).
                              frs cookie --manual is the guided fallback
                              that waits for correct input
    frs modify --port N       change carrier port
    frs agentic [--lane L]    AG: self-measured tool-calling probe
    frs aa --refresh          II: Artificial Analysis index fetch
    frs adopt                 register an existing manual deployment
    frs reinstall             uninstall (state kept) + install
    frs uninstall [--purge-keys]
    frs check                 updateability: carrier / opencode bridge / gsb
                              vs upstream, decided by commits (never tags or
                              time); a 6h timer notifies on drift
    frs update                apply updates to components whose policy is
                              "auto" (default: carrier only) — gated install
                              with compile + regression gates and rollback;
                              bridges default to notify-only because both
                              carry local deltas (gate filters, pinned
                              release). Flip per component in
                              ~/.config/frs/update-policy.json
    frs update --force       re-stage the carrier from origin regardless
                              of newness (repair path); other components
                              still follow their policy

### Windows management

    python %USERPROFILE%\.redact-proxy\frsman.py status
                              tasks, endpoints, roster with context
                              provenance (same schema as frs status)
    python %USERPROFILE%\.redact-proxy\frsman.py health
    python %USERPROFILE%\.redact-proxy\frsman.py check --json
                              updateability: origin commit vs the
                              installed stamp, per component
    python %USERPROFILE%\.redact-proxy\frsman.py update --force
    python %USERPROFILE%\.redact-proxy\frsman.py uninstall

A notifier task checks upstream hourly and raises a Windows toast
when a component drifts (a marker file carries the message when the
session is headless). Re-running the install one-liner is always
safe: gates and rollback protect every swap.

## Scores

- **AG** is a self-measured tool-calling probe (4 checks: selection,
  argument fidelity, restraint, result incorporation), run through
  the carrier, so it is lane-accurate: gateways that strip `tools`
  score `tools_supported: false` and show no number.
- **II** is the Artificial Analysis Intelligence Index, fetched on
  each refresh when an `AA_API_KEY` is configured. Attribution is
  required by AA's terms, and lanes without a match show nothing.

The two are measured by different methods and are not comparable.

## Environment strategy

Canonical keys live in `~/.config/frs/.env` (0600). Distribution:
generated `env.sh`/`env.fish` snippets for login shells, and an
append-only block in each agent's dotenv (agent keys win, and the frs
block carries only keys the agent lacks). The carrier reads the
canonical file directly (`REDACT_DOTENV`).

## Status & roadmap

Outlined and designed, not fully polished yet. In the order they land:

- **macOS installer**: a dedicated `frs-mac.sh` (launchd equivalents
  of the three user units). Groundwork: the `deploy/PLATFORMS.md`
  matrix, with the dispatch pattern proven in the mark-dawn installer
  family.
- **AA Intelligence Index (`II-`) lane**: code is ready and gated on
  an API key, but Artificial Analysis currently serves the models
  list to Pro subscriptions only (403 measured). This waits on
  upstream access, not on us.
- **Agent integrations beyond hermes**: the append-only dotenv block
  pattern extends to any agent dir. Only `hermes` is wired today.
- **v1.0 tag**: tagged. `FRS_REF=v1.0.0` pins the audited Linux
  release; the platform installers land as v1.1+ without moving the
  pin.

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
- Free lanes change without notice, so `frs health` is the contract.
- The opencode bridge applies a vendored overlay (gate fixes and
  declared context exposure) with a pinned upstream base. Its three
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

- **[kirijin/the-pool](https://github.com/kirijin/the-pool)**: where
  the carrier (`redact-proxy`), the deployment runbooks, the Windows
  proof and the skills were born and matured (Dec 2026). frs is that
  stack's packaged, installable form, and the carrier's AGPL-3
  license is inherited from there.
- **[azrinaldi/opencode-free-bridge](https://github.com/azrinaldi/opencode-free-bridge)**
  (MIT), the OpenCode free-tier bridge. frs vendors a local overlay
  on top of it: gateway-filter fixes and declared context-window
  exposure (upstream has neither). The overlay's base commit is
  pinned in `stack/opencode-bridge-overlay/MANIFEST.md`.
- **[azrinaldi/gemini-stealth-bridge](https://github.com/azrinaldi/gemini-stealth-bridge)**
  (MIT), the Gemini Web bridge binary frs installs and manages.
- **[Artificial Analysis](https://artificialanalysis.ai/)**: source
  of the Intelligence Index (`II-`) scores. Their methodology, their
  terms, attribution required.
- Cookie-Editor and the
  *Export-cookie-JSON-for-Puppeteer* extension pattern: the cookie
  import path that feeds the gemini-web lane.
- Built and maintained with **[Hermes Agent](https://github.com/NousResearch/hermes-agent)**
  (Nous Research): every audit, test and fix in this repo was
  executed by it under human direction.

## License

AGPL-3, inherited from the-pool where this stack originated. The
vendored bridge overlay and the gsb binary are MIT (their upstreams).
