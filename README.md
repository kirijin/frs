# frs — Free-Redacted Stack

<p align="center">
  <img src="assets/frs.svg" width="160" alt="frs logo">
</p>

[Русский](README_RU.md) | [中文](README_ZH.md)

Free AI models sit scattered across a dozen providers. Each has its
own account, key, and endpoint. Every request leaks who you are.
frs is one small service on your own computer that speaks the OpenAI
protocol. Point any tool at it, and you get a fleet of free models —
discovered automatically, labeled with their provenance. The
*failover* **never** shrinks your session's context window. The proxy scrubs
usernames, home paths, hostnames and git identity into stable
placeholders. Upstream caching keeps working.

Native on Linux, Windows and macOS. WSL2 runs the Linux path verbatim.

## Install

Linux and macOS:

    curl -fsSL frs.cache-node.online | sh

One link, two systems: Linux gets the systemd stack, macOS gets
launchd (**no admin rights** either way). Installs pin to the latest
audited tag, not `main`. A compromised push to `main` installs
nothing. `FRS_REF=main` tracks the development branch.

Windows (PowerShell):

    irm frs.cache-node.online | iex

> [!IMPORTANT]
> After installation a custom provider named **Free-Redacted** appears in
> your client's provider list — to make use of frs, pick models from its
> roster. Built in: the OpenCode free tier and the OVH keyless lane —
> zero setup. Every other lane wants a free-tier key you register
> yourself: one env var per lane, **no payment anywhere**. frs ships no
> credentials.

> [!CAUTION]
> The `gemini-web` lane is identity-bearing: Google sees every prompt you
> route through it. Send only what you'd paste into Gemini's web UI.

The link sniffs the client. curl gets the bash bootstrap. PowerShell
gets the Windows installer.

> [!TIP]
> Re-running the one-liner is the update path. Regression gates run
> first, and the previous version is kept for rollback.

Useful flags on the Linux/macOS installer: `--components
carrier,opencode,gsb`, `--clean`, `--agents hermes`, `--dry-run`.


## What you get

    Hermes/any OpenAI client ─▶ redact-proxy :8130   scrub + route by model id
         ├── /opencode   ─▶ opencode-free-bridge :20129 (anonymous, IP-keyed; Linux)
         ├── /gemini-web ─▶ gemini-stealth-bridge :20133 (IDENTITY-BEARING)
         └── /<api-lane> ─▶ direct free APIs (keys in ~/.config/frs/.env)

About 110 models across 17 lanes — OpenRouter, Kilo, NVIDIA NIM,
OVHcloud (keyless), Cerebras, Groq, the Gemini API, FreeInference and
more. Model ids carry their provenance: `glm-5.3-flash [freeinf] 1M
AG-75` — the lane, the context (measured, captured, pinned, or
floored), an optional tool-calling score. Large tool outputs in your
history collapse to a stub (the newest stays full) — an RTK-style
reduction built for this stack. A measured session went from
**115 KB to 6.7 KB**. Restarting the stack never truncates an answer
still being written. When availability matters more than model
identity, the roster carries hoppers — `256K-hopper`, `1M-hopper`,
`loose-hopper` — which hop across every lane that fits.

Every `/v1/models` row also carries a chat-level **availability**
verdict — `ok`, `dead`, or `unknown` — plus `last_checked`. A prober
asks each model's own lane for a small-budget completion (capped at
16 tokens — some lanes enforce that minimum) on a rotating cadence.
The cycle is one model per lane, so free-tier rate limits
stay intact. The cadence adapts: re-checks double their wait when a
position keeps failing, and the prober honors the lane's `Retry-After`.
`200` = ok. An explicit `404/410` = dead. Anything transient
(`429`/`5xx`/network) = unknown — a rate limit is never a verdict on a
model. Two consecutive dead verdicts remove the position from the
roster and the failover pool. A later live answer restores it. Dead
positions never vanish silently — the removal is logged, and the
`availability` field is what your picker sees before you pick. When a
lane reports token usage, the carrier logs it to the audit trail and
rolls it up per lane per day (`token_ledger.json`). This is
measurement only — never enforced against a request. Rows whose lane
has a published data policy also carry `may_train_on_prompts`. Send
`X-FRS-Privacy: 1` to filter the failover chain to lanes whose
published policy says no-training — fail-closed: lanes without a
published policy are excluded, and a request with no no-train provider
answers a named 502.

<details>
<summary><strong>Supported clients</strong> — the installer registers itself into every one it detects. <code>frs agents scan</code> shows the live matrix</summary>

Auto-registered (config written, backed up, verified):

| Client | Where it lands |
|---|---|
| Hermes Agent | `~/.hermes/config.yaml` provider entry (never switches your active model) |
| OpenCode | `opencode.json` provider + model map |
| pi | `models.json` provider entry |
| Jan | `config.toml` provider entry |
| LibreChat | `librechat.yaml` endpoint |
| dsh (DeepSeek Harness) | `settings.yaml` provider entry |
| Continue | `config.yaml` model entry |
| Anything reading `OPENAI_BASE_URL` | env exports only |

Guided (UI- or state-managed — you enter two fields, we print exactly which):
Zed (JSONC — we never round-trip commented configs). Also guided: Cline,
Roo Code, Cursor, Windsurf, OpenHands, LM Studio, Cherry Studio,
Msty, AnythingLLM, Kilo Code.

Not compatible (wire format, not config): Codex CLI (Responses API
only), Claude Code (Anthropic wire), Gemini CLI (Google wire).

</details>

The registration is marked, idempotent, and verified. `frs
uninstall` removes every block it wrote.

## Companion widget

[quwi](https://github.com/[NAME]/quwi) — a quota widget for KDE
Plasma, Quickshell, Waybar, GNOME Shell, Noctalia and Omarchy. It shows the
remaining quotas for the providers frs routes to, right on your desktop
panel.

    curl -fsSL quwi.cache-node.online | sh

## Commands

    frs status | health          units and integrations; per-lane smoke suite
    frs stats [--follow]         audit-window digest; --follow tails it live
    frs keys list|import         canonical env keys (~/.config/frs/.env, 0600)
    frs cookie [--manual]        gemini-web session capture
    frs check                    updateability, decided by commits (never tags)
    frs update [--force]         gated install with rollback
    frs uninstall                total: agents, units, dirs; keys backed up first
    frs agentic                  the tool-calling probe

Windows: the same surface lives in `frsman.py` in the stack folder
(status, health, check --json, update --force, uninstall). macOS: a
notifier fires a native notification every 6 hours when a component
drifts (a marker file when headless).

## Statistics and logs

`frs stats` prints the digest of the audit window: requests, statuses,
failover depth, redaction counts, compaction savings, token usage, and
lane availability. The carrier rotates the ledger at 512 KB, so the
digest states its window extent and never claims lifetime totals.
`frs stats --follow` tails the ledger live and interleaves the carrier's
journald events. The audit line carries no content — only counts, sizes,
and hashes. Menu option 12 opens the same digest.

## Warnings

> [!WARNING]
> `curl | sh` runs code from this repo with your user's rights. The
> fetch uses TLS to github.com. Installs pin to a **signed tag**. gpg
> verifies the signature. The signing key's fingerprint is recorded on
> first install — later fetches refuse a different key. The gates run
> before anything activates. That is the trust model, stated plainly.
> Stated exception: the **Windows** installer (`frs-win.ps1`) has no
> gpg on a stock Windows box. It fetches the pinned tag over TLS and
> verifies the gsb download's SHA256, but does not verify the tag
> signature. `frsman update` on Windows behaves the same (named skip).
> Linux and macOS fetches verify signatures on install AND update.

> [!NOTE]
> The `opencode` bridge runs natively on Linux only — its TLS gate
> refuses Windows and macOS (measured), so on those systems the lane
> stays absent. On VPN/tunnel hosts, opencode.ai must bypass the
> tunnel or the lane dies.

- Egress decides lane verdicts. A `403/401` on a fresh box is egress
  until proven otherwise. Free lanes change without notice — `frs
  health` is the contract.

## Layout

    install.sh   bootstrap: fetches the tree, dispatches Linux/macOS
    frs          the CLI (Linux)
    stack/       the carrier, templates, smoke, gates, probes, overlays
    deploy/      platform installers (frs-win.ps1, frs-mac.sh) + plans

<details>
<summary><strong>Credits & lineage</strong> — what frs borrows, adapts and builds on</summary>

**Lineage**

The carrier and the deployment runbooks come from
[the-pool](https://github.com/[NAME]/the-pool).

**Bridges**

The OpenCode bridge is
[azrinaldi/opencode-free-bridge](https://github.com/azrinaldi/opencode-free-bridge)
(MIT) with a vendored overlay — gate fixes and declared context exposure
that upstream has neither. The Gemini bridge is
[azrinaldi/gemini-stealth-bridge](https://github.com/azrinaldi/gemini-stealth-bridge)
(MIT).

**Privacy & redaction techniques**

The scrubber's design borrows from the open privacy-engineering
ecosystem, with the borrowings named:

- **Microsoft Presidio** — the numbered pseudonyms (`[IP-1]`, `[UUID-2]`:
  stable per-value identifiers so distinct entities stay distinguishable)
  follow Presidio's pseudonymization design. The
  anonymize-then-restore operator pairing is what the client-side map
  endpoint is modeled on. The by-construction-over-detection stance is
  Presidio's too.
- **secrets-patterns-db**
  ([mazen160/secrets-patterns-db](https://github.com/mazen160/secrets-patterns-db))
  — the credential-shape catalog behind `stack/templates/key_shapes.json`:
  1600+ ReDoS-tested, confidence-tagged regexes, imported through a
  curated prefix-gated filter. CC BY-SA 4.0. The Trufflehog-derived
  subset is AGPL, matching frs's AGPL-3.
- **LiteLLM guardrails** — the per-class redaction scope model (entity
  classes toggled per profile, pre-call/post-call modes) that the
  redaction-profile design follows.
- **Canary tokens** — the leak-detection canaries in `frs health` borrow
  the canary-token practice, applied to AI services at field scale by
  Dragos's 2026 study of ~2M canary-bearing prompts.

**Compaction**

The headroom-compaction layer is our own build, inspired by the
[RTK](https://github.com/rtk-ai/rtk) line of token-reduction tools.
RT41 reimplements the normalize half of rtk's proxy: every tool result
gets an ansi-strip, progress-redraw collapse and adjacent-duplicate
dedup pass before the 16k elision looks at it. Each stage is a pure
function of the content, so a re-sent history normalizes to the same
bytes every turn and the upstream prompt cache keeps hitting. Before
any elision the full content lands in a local recall store
(`~/.redact-proxy/recall/`, 0600, TTL- and size-capped), and the
elision marker names the copy - nothing is dropped, recovery is a file
read or the re-run. Every stage has a kill switch: `REDACT_NORMALIZE`,
`REDACT_RECALL` and friends; a store failure changes no wire bytes.

**Built with**

Built and maintained with
[Hermes Agent](https://github.com/NousResearch/hermes-agent) under
human direction.

</details>

## License

AGPL-3, inherited from the-pool. The vendored bridge overlay and the
gsb binary are MIT (their upstreams).
