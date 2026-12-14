# frs — Free-Redacted Stack

<p align="center">
  <img src="assets/frs.svg" width="160" alt="frs logo">
</p>

[Русский](README_RU.md) | [中文](README_ZH.md)

I built frs because free AI models are scattered across a dozen
providers, each wanting its own account, its own key and its own
endpoint — and every request leaks who you are and what machine you
run. frs replaces all of it with one small service on your own
computer that speaks the OpenAI protocol: point any tool at it and you
get a whole fleet of free models, discovered automatically, honestly
labeled (how much context each model really takes, whether it can call
tools), with *failover* that **never** drops your session into a smaller
window than the model you started with. Before anything leaves your
machine, the proxy scrubs your username, home paths, hostname and git
identity into stable placeholders, so upstream caching keeps working.

Native on Linux, Windows and macOS; WSL2 runs the Linux path verbatim.

## Install

Linux and macOS:

    curl -fsSL frs.cache-node.online | sh

One link, two systems: the script dispatches on `uname -s` — Linux
gets the systemd stack, macOS gets launchd plists and its own
installer (**no admin rights** either way). Installs pin to the latest
audited tag, not `main` - a compromised `main` push installs
nothing; `FRS_REF=main` tracks the development branch.

Windows (PowerShell):

    irm frs.cache-node.online | iex

> [!IMPORTANT]
> After installation a custom provider named **Free-Redacted** appears in
> your client's provider list — to make use of frs, pick models from its
> roster. One honesty note about "free": the OpenCode free tier and the
> OVH keyless lane work with zero setup; every other lane wants a key,
> and those are free-tier registrations you make yourself — one env var
> per lane, no payment anywhere, frs ships no credentials.

> [!CAUTION]
> The `gemini-web` lane is identity-bearing: Google sees every prompt you
> route through it. Send only what you'd paste into Gemini's web UI.

The link sniffs the client: curl gets the bash bootstrap, PowerShell
gets the Windows installer.

> [!TIP]
> Re-running the one-liner is the update path: regression gates run
> first, and the previous version is kept for rollback.

Useful flags on the Linux/macOS installer: `--components
carrier,opencode,gsb`, `--clean`, `--agents hermes`, `--dry-run`.


## What you get

    Hermes/any OpenAI client ─▶ redact-proxy :8130   scrub + route by model id
         ├── /opencode   ─▶ opencode-free-bridge :20129 (anonymous, IP-keyed; Linux)
         ├── /gemini-web ─▶ gemini-stealth-bridge :20133 (IDENTITY-BEARING)
         └── /<api-lane> ─▶ direct free APIs (keys in ~/.config/frs/.env)

About 110 models across 17 lanes — OpenRouter, Kilo, NVIDIA NIM,
OVHcloud (keyless, no account), Cerebras, Groq, the Gemini API,
FreeInference and more. Model ids carry their provenance:
`glm-5.3-flash [freeinf] 1M AG-75` — the lane, the context in short
form (measured by probing, captured from the provider, pinned by hand,
or a conservative floor), and an optional tool-calling score. Large
tool outputs in your history collapse to a stub (the newest stays
full) — our own take on the RTK-style token reduction, rebuilt for
this stack; a measured session went from **115 KB to 6.7 KB**. And restarting
the stack never truncates an answer that is still being written. When
availability matters more than model identity, the roster also carries
hopper pseudo-models — `256K-hopper`, `1M-hopper`, `loose-hopper` —
that hop across every lane that fits.

## Companion widget

[quwi](https://github.com/[NAME]/quwi) — a quota widget for KDE
Plasma, Quickshell, Waybar, GNOME Shell and Noctalia — shows the
remaining quotas for the providers frs routes to, right on your desktop
panel.

    curl -fsSL quwi.cache-node.online | sh

## Commands

    frs status | health          units and integrations; per-lane smoke suite
    frs keys list|import         canonical env keys (~/.config/frs/.env, 0600)
    frs cookie [--manual]        gemini-web session capture
    frs check                    updateability, decided by commits (never tags)
    frs update [--force]         gated install with rollback
    frs uninstall [--purge-keys]
    frs agentic                  the tool-calling probe

Windows: the same surface lives in `frsman.py` in the stack folder
(status, health, check --json, update --force, uninstall). macOS: a
notifier fires a native notification every 6 hours when a component
drifts (a marker file when headless).

## Warnings

> [!WARNING]
> `curl | sh` runs code from this repo with your user's rights. The
> fetch is TLS to github.com and the gates run before anything
> activates — but that is the trust model, stated plainly.

> [!NOTE]
> The `opencode` bridge runs natively on Linux only — its TLS gate
> refuses Windows and macOS (measured), so on those systems the lane
> stays absent. On VPN/tunnel hosts, opencode.ai must bypass the
> tunnel or the lane dies.

- Egress decides lane verdicts: a `403/401` on a fresh box is egress
  until proven otherwise. Free lanes change without notice — `frs
  health` is the contract.

## Layout

    install.sh   bootstrap: fetches the tree, dispatches Linux/macOS
    frs          the CLI (Linux)
    stack/       the carrier, templates, smoke, gates, probes, overlays
    deploy/      platform installers (frs-win.ps1, frs-mac.sh) + plans

## Credits & lineage

The carrier and the deployment runbooks come from
[the-pool](https://github.com/[NAME]/the-pool). The OpenCode bridge is
[azrinaldi/opencode-free-bridge](https://github.com/azrinaldi/opencode-free-bridge)
(MIT) with a vendored overlay — gate fixes and declared context
exposure that upstream has neither. The Gemini bridge is
[azrinaldi/gemini-stealth-bridge](https://github.com/azrinaldi/gemini-stealth-bridge)
(MIT). The headroom-compaction layer is our own build, inspired by
the [RTK](https://github.com/rtk-ai/rtk) line of token-reduction tools. Built and maintained with
[Hermes Agent](https://github.com/NousResearch/hermes-agent) under
human direction.

## License

AGPL-3, inherited from the-pool. The vendored bridge overlay and the
gsb binary are MIT (their upstreams).
