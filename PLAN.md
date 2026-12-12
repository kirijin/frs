# frs — Free-Redacted Stack: plan & task ledger

One-command installer/manager for the free-model access stack (redact-proxy
carrier + opencode-free-bridge + gemini-stealth-bridge), invocable as:

    curl -fsSL https://raw.githubusercontent.com/kirijin/frs/main/install.sh | bash -s -- install

Entry point `install.sh` (POSIX sh, ~10 lines) bootstraps and executes
`frs.sh` (bash) from the pinned repo ref. Decisions locked by the owner
2026-12-11: public `kirijin/frs` repo (stack moves here from the-pool);
canonical env at `~/.config/frs/.env` with per-agent symlinks + generated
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
- Canonical env: `~/.config/frs/.env` (KEY=VALUE, 0600). Distribution:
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

- [todone] scaffold repo, PLAN.md                    ← this commit
- [todone] move stack from the-pool into frs/stack
- [todone] install.sh bootstrap
- [todone] frs.sh core: state, fetch/verify, step engine, menu
- [todone] frs.sh install (carrier / opencode / gsb) + gates
- [todone] frs.sh adopt (register this host's manual deploy)
- [todone] frs.sh status / health / uninstall / reinstall
- [todone] frs.sh keys / modify / cookie
- [todone] env strategy: canonical env + symlinks + shell snippets
- [todone] agentic-probe.py (4 probes, strict parse, ledger write)
- [todone] aa-fetch.py (v2 models, normalizer, ledger write)
- [todone] redactproxy.py label extension (II-/AG- suffixes)
- [todone] cold-start container proof of `curl … | bash -s -- install` (EXIT:0, 2026-12-11)
- [todone] publish kirijin/frs (public), push
- [todone] the-pool: remove moved stack, repoint Workarounds/README to frs
- [todone] host adopt + full verification battery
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

## Cold-start proof log (2026-12-11)

curl|sh entry → full install in a fresh almalinux9 systemd container, as
`tester` (no root, no pre-existing state). Final run: EXIT:0 — opencode
bridge (clone → overlay → bun test/fingerprint/gate-drill → 11 models),
gsb (SHA256-verified install → config → unit), carrier (compile →
ordering regression → healthy). Bugs the proof caught and fixed:
  - unit dir not created before gsb/opencode unit writes (set -e exit)
  - bun.sh installer needs unzip on minimal systems → replaced with a
    native Bun installer (github zip + python zipfile, no unzip dep)
  - gsb asset name bug: gsb_${arch} vs actual gsb_linux_amd64 → 404
  - almalinux git needs --allowerasing (harness setup note)
Container used loopback HTTP for the entry fetch (pasta host-route
quirk); the published raw.githubusercontent URL replaces it for real.

## Close-out log (2026-12-11, resumed session)

- frs repo created public ([NAME]/frs), main pushed; raw install.sh/frs.sh
  verified 200. Cold-start fixes committed (native bun installer,
  ensure_unit_dir, gsb asset name, probe-script staging, status via
  `systemctl cat`).
- deploy/ brought from the-pool into frs (deploy.sh, DEPLOYMENT,
  PLATFORMS, coldstart proof, win scripts, satellite units).
- the-pool: stack removed (33 files), allowlist dropped, Workarounds
  repointed to frs; manifest regenerated; closure 0 dangling; pushed
  d30eba1.
- Host adopt: state.json = carrier+opencode+gsb; env canonical at
  ~/.config/frs/.env with hermes symlink; health 11 PASS / 0 FAIL /
  2 SKIP (opencode keyless by design, pollinations no key).
- Known limits (by design, not bugs): II absent — AA v2 models list now
  Pro-gated (403 measured live); AG live (deepseek-v4-flash AG-100).
  short-link domain not yet acquired; raw URL is the entry today.

## Correction round (2026-12-12)

- Canonical env renamed: `~/.config/frs/.env` (dotfile). Old `env` path
  references purged from code; `env.sh`/`env.fish` snippets regenerate
  from it (comments/invalid lines filtered — earlier generator exported
  comment lines as garbage).
- Agent .env integration redesigned: APPEND-ONLY marked block
  (`# >>> frs … # <<< frs`), agent's own keys never touched, block
  carries only keys the agent lacks, agent file backed up
  (`*.frs-backup-*`) before first touch; legacy symlink dereferenced to
  a real file on upgrade.
- Carrier unit: REDACT_DOTENV → `%h/.config/frs/.env` (duplicate line
  bug in template fixed).
- omp.sh example removed from all code (install.sh header, PLAN) —
  raw.githubusercontent URL is the entry.
- redactproxy.py save_discovered: now merges with the on-disk ledger
  (field-level, memory wins on conflicts). Root cause of a real bug:
  external ledger writers (agentic-probe, aa-fetch) raced the carrier's
  in-memory snapshot — the next discovery save silently dropped
  externally-added `agentic`/`aa_ii` fields. Regression proof: probe →
  carrier restart → AG-100 suffix survives (was dropped before fix).
- Live incident (not a code bug): gsb acc1 session died (401 rotation
  rejections 20:12-21:15), account file removed + config key rotated
  during the 21:55 window; canonical GSB_API_KEY re-synced to the new
  config key via `frs.sh install --components gsb`. gemini-web lane
  serves 0 models pending `frs.sh cookie` / `gsb --login acc1` — user
  action (browser + Google sign-in).
- status: key count now counts real KEY= lines (was non-blank lines).

## Shellcheck round (2026-12-12, mark-dawn convention adopted)

`shellcheck -S warning frs.sh install.sh` now clean. It caught real bugs:
  - install: `comps` was a string then `comps+=(carrier)` — satellite
    installs wrote a duplicate `carrier` into state.json (arrays now);
  - adopt: `'$comps'` in state_set / ok-message expanded first element
    only (`${comps[*]}` now) — state.json could claim just ["carrier"];
  - dead vars removed (COMPONENTS_ALL, GENERIC_NAMES, unused --yes).
Batteries: bash -n + shellcheck -S warning on both scripts; adopt
re-run live — state ["carrier","opencode","gsb"], message complete.

## Preflight + clean reinstall round (2026-12-12)

- `detect_existing()`: scans for pre-existing stack artifacts (dirs,
  units, gsb binary) — always warns with a per-artifact list.
- `install --clean`: stops+disables+removes units, wipes stack dirs
  and gsb binary. PRESERVES: canonical env, state.json; stashes
  discovered.json/catalog.json/gsb accounts to backups/ (discovered
  restored post-install so AG/ctx labels survive the wipe).
  Without --clean on a tty: interactive [y/N] prompt; non-tty: warn only.
- Host reinstalled THROUGH frs: `install --clean --components
  carrier,opencode,gsb --agents hermes` → EXIT:0. Fresh clone+overlay
  (bun test/fingerprint/gate-drill), gsb v0.4.5 SHA256-verified,
  carrier regression pass, env agents re-applied. Battery: 3/3 units,
  68 models, opencode lane 12, AG-100 restored, health 10 PASS /
  0 FAIL / 2 SKIP. gemini-web: 0 models pending user `frs.sh cookie`.
- Credentials deleted on owner request: `~/.config/frs/env copy`
  (live GSB key extract), `~/Downloads/gemini.google.com.cookies.json`
  (stale session export).
