# frs — Free-Redacted Stack: plan & task ledger

One-command installer/manager for the free-model access stack (redact-proxy
carrier + opencode-free-bridge + gemini-stealth-bridge), invocable as:

    curl -fsSL https://omp.sh/install | bash -s -- install

Entry point `install.sh` (POSIX sh, ~10 lines) bootstraps and executes
`frs.sh` (bash) from the pinned repo ref. Decisions locked by the owner
2026-12-11: public `kirijin/frs` repo (stack moves here from the-pool);
canonical env at `~/.config/frs/env` with per-agent symlinks + generated
shell snippets (NOT `~/.hermes/.env`); interactive menu when invoked with
no arguments; Linux-only this run; dedicated win/macos scripts later.

## Architecture

- `install.sh` — bootstrap: fetch `frs.sh` from the pinned ref, verify
  non-empty, `exec bash frs.sh "$@"`. Tiny, POSIX, no logic.
- `frs.sh` — the CLI. Reads `~/.config/frs/state.json` (installed
  components, versions, ports, integrations). All commands state-driven;
  idempotent; `--dry-run` supported.
- `stack/` — runtime sources distributed by the repo: `redactproxy.py`,
  `templates/`, `smoke.py`, `test_ordering.py`, `agentic-probe.py`,
  `aa-fetch.py`, `skill/` (management skill installed into agent profiles),
  `opencode-bridge-overlay/` (vendored gate fixes + ctx exposure),
  `gemini-stealth-bridge/SKILL.md`, `opencode-free-bridge/` skill.
- Canonical env: `~/.config/frs/env` (KEY=VALUE, 0600). Distribution:
  (a) symlink as `<agent>/.env` for agents that read dotenv
      (Hermes: `~/.hermes/.env` → canonical; existing real file is merged
      into canonical then replaced by the symlink, original backed up),
  (b) generated `~/.config/frs/env.sh` (POSIX exports) — one line in
      .bashrc/.zshrc: `[ -f ~/.config/frs/env.sh ] && . ~/.config/frs/env.sh`,
  (c) generated `~/.config/frs/env.fish` when fish exists.
  The carrier reads the canonical file directly (REDACT_DOTENV).
- Service mechanism: systemd user units + linger (Linux this run).
- Scheduled-task equivalents (Windows schtasks / macOS launchd): separate
  per-platform scripts, out of scope this run.

## Command surface

    frs.sh                     interactive menu (no args)
    info                       usage guide + warnings + attribution
    install [--components carrier,opencode,gsb] [--agents hermes,...]
           [--ref REF] [--yes]
    modify --port N | --listen A | --route <prefix> --target <url>
    keys list | keys add K=V | keys remove NAME
    cookie [--setup|--login]   browser sign-in / capture-profile setup
    status                     units, ports, versions, ledger ages
    health                     smoke suite + endpoint health + key coverage
    reinstall [--components …] uninstall --keep-state + install
    uninstall [--keep-keys] [--purge]
    adopt                      register an existing manual deployment
    agentic [--lane L|--all]   AG probe fetcher → ledger
    aa --refresh               AA Intelligence Index fetcher → ledger
    --dry-run                  print the plan, touch nothing

## Scoring design (decided)

- Two independent bridges, either may be absent:
  - **II** — Artificial Analysis Intelligence Index. One
    `GET /api/v2/language/models` per refresh (free tier: 100 req/24h,
    whole fleet in one response). Name-normalizer maps AA ids → local ids;
    unmatched lanes get nothing. Ledger TTL 30d; index version stored.
    Agentic/Coding Indexes are DISCONTINUED upstream (always null) — not used.
  - **AG** — self-measured tool-calling probe (our replacement): 4 probes
    (selection / argument fidelity / restraint / result incorporation),
    temperature 0, randomized parameters, strict `tool_calls` parsing,
    AG = passed/total. Runs through the carrier per lane → lane-accurate
    (free gateways that strip `tools` score AG-0, which is the truth).
    On-demand only; never on refresh pings.
- Display in /v1/models: `model [route] 1M II-62 AG-75` — suffixes
  independent, absent when unmeasured. Nulls never render as zero.
- Lanes 400-ing on the `tools` parameter → `tools_supported: false`
  (no AG number). Distinct from unmeasured.

## TODO / TODONE

- [todo] scaffold repo, PLAN.md                    ← this commit
- [todo] move stack from the-pool into frs/stack
- [todo] install.sh bootstrap
- [todo] frs.sh core: state, fetch/verify, step engine, menu
- [todo] frs.sh install (carrier / opencode / gsb) + gates
- [todo] frs.sh adopt (register this host's manual deploy)
- [todo] frs.sh status / health / uninstall / reinstall
- [todo] frs.sh keys / modify / cookie
- [todo] env strategy: canonical env + symlinks + shell snippets
- [todo] agentic-probe.py (4 probes, strict parse, ledger write)
- [todo] aa-fetch.py (v2 models, normalizer, ledger write)
- [todo] redactproxy.py label extension (II-/AG- suffixes)
- [todo] cold-start container proof of `curl … | bash -s -- install`
- [todo] publish kirijin/frs (public), push
- [todo] the-pool: remove moved stack, repoint Workarounds/README to frs
- [todo] host adopt + full verification battery
- [todone] design decisions locked (repo path a, env hybrid, menu, linux v1)
- [todone] component portability matrix + windows proof (PLATFORMS.md, in the-pool history)
- [todone] cold-start harness pattern proven with deploy.sh (reuse for frs.sh)

## Warnings baked into `info`

- gemini-web is identity-bearing (Google sees prompts on that lane).
- Egress determines lane verdicts: IP-keyed allowances, IP-filtered tokens,
  geo blocks — a 403/401 from a fresh box is egress until proven otherwise.
- Scores: II is Artificial Analysis' methodology (attribution required);
  AG is self-measured on this machine — the two are not comparable.
- Free lanes change without notice; the smoke suite is the contract.

## Out of scope this run

- macOS launchd + Windows schtasks/registry variants (dedicated scripts
  after Linux success). WSL2 inherits the Linux path unchanged.
- Key acquisition automation (user-side registrations).
