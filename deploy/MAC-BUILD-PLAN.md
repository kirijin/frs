# frs macOS build plan

Date: 2026-12-14 · Status: PLAN (nothing implemented yet)
Groundwork this builds on (measured or upstream-verified, not assumed):
`deploy/PLATFORMS.md` — the platform matrix; the Windows campaign
(`deploy/WIN-BUILD-PLAN.md`, VM-verified 2026-12-13) established the
pattern this plan mirrors: named-failure installer, portable gates,
state-stamped manager, commit-based updateability, reboot persistence
as the acceptance bar.
Upstream facts: gsb publishes `gsb_{linux,darwin,windows}_{amd64,arm64}`
+ `SHA256SUMS` (verified on the releases page) — macOS is native
territory for the whole stack, unlike Windows. Bun supports darwin
arm64/x64 first-class.

## 0. Decisions locked by the platform facts

- **Service mechanism: launchd user agents
  (`~/Library/LaunchAgents/frs.*.plist`), never SSH children.**
  `launchctl bootstrap gui/$(id -u)` + `kickstart gui/$(id -u)/<label>`;
  removal via `bootout`. This is the macOS equivalent of systemd user
  units — and unlike schtasks, `KeepAlive` closes the crash-restart gap:
  launchd restarts a dead process automatically (throttled to ≥10s
  intervals). Requires an Aqua (logged-in GUI) session for the gui
  domain — a pure-SSH install on a logged-out Mac fails with a named
  message, not silently.
- **Runtime layout: flat at the stack root**, identical to Windows:
  `redactproxy.py`, `rules.json`, `catalog.json`, `routes.json` side by
  side under `~/.redact-proxy/`. Paths are the same profile-relative
  constants (`~/.config/frs/.env`, `~/.gemini-stealth-bridge/`, ports
  8130/20129/20133) — `$HOME` resolves the same way on macOS; no drift.
- **Installer language: bash, compatible with macOS bash 3.2.**
  `/usr/bin/bash` on macOS is GPLv2-era 3.2: no associative arrays, no
  `${var,,}`, no `mapfile`. The Linux installer may use modern bash; the
  mac one targets 3.2 or POSIX sh throughout (measured constraint, not
  taste — macOS will not update bash).
- **TLS trust: certifi + `SSL_CERT_FILE`, set inside the plists via
  `EnvironmentVariables`.** macOS Python does not trust the system key
  chain for urllib any more than Windows does; the certifi requirement
  carries over verbatim. The plist EnvironmentVariables dict is the
  launchd equivalent of the systemd `Environment=` lines.
- **Python: probe, never auto-install silently.** macOS CLT `python3`
  is 3.9 on current macOS — below the 3.11 floor. Probe chain:
  Homebrew `python3.x`, `python.org` framework builds, `pyenv`. If all
  fail: named failure with the exact remedy (`brew install python@3.13`);
  auto-install via brew only when brew exists AND the install is
  interactive — mirroring the Windows `winget` rule.
- **opencode-free-bridge: native first, gate decides. [CLOSED 2026-12-14: the gate REFUSED - see PLATFORMS.md]** Unlike Windows
  (upstream declares it unsupported, WSL2 is the only proven path), Bun
  on macOS is a supported platform. The bridge ships natively in the
  installer ONLY if the TLS fingerprint gate passes on darwin
  (`bun transport-fingerprint.js --check`); if it fails, the component
  is refused with a named message and the refusal recorded in
  PLATFORMS.md. Gate fails closed, same discipline as Windows.
- **Cookie capture: `gsb --login`.** The Windows App-Bound cookie wall
  is a Windows Chrome mechanism; macOS Chrome profile import is
  expected to work [U — verify in Phase 5], but `--login` is the
  documented path either way.
- **The manager is Python, the installer is bash.** One `frsman.py`
  serves Windows and macOS: the command surface (status/health/keys/
  check/update/uninstall) and the `state.json` schema stay identical;
  only the task layer dispatches (`sys.platform` → schtasks vs
  launchctl). No second manager file.

## 1. frs-mac.sh — the installer (bash 3.2-compatible, no deps)

Phases, each with a named-failure message (the Linux/Windows
discipline — every missing prerequisite fails with a message, no
crashes):

1. **Probe**: macOS 13+ (`sw_vers`), arch (`uname -m` → arm64/amd64,
   selects the gsb asset), existing-stack detection
   (`~/.redact-proxy/redactproxy.py`), Aqua-session check for the
   launchctl gui domain, egress probe.
2. **Python**: the probe chain above; gate
   `python -c "import urllib, json"` must pass on the chosen
   interpreter.
3. **TLS trust**: `pip install --user certifi`; resolve the cacert
   path; the env var goes into both the shell rc hint and the plists.
4. **Fetch the stack**: the same codeload tarball at the pinned ref the
   other installers use (`$ARCH`-independent), `tar` expand to
   `~/.redact-proxy/` — flat staging, templates to the root, the
   scripts next to it.
5. **Gates (the portable subset — pure stdlib, identical to Linux and
   Windows)**: `py_compile` on every .py; `test_ordering.py`,
   `test_failover_guard.py`, `test_compaction.py`, the scrub selftest —
   REDSRC pointed at the staged root. A gate failure aborts before any
   plist is written.
6. **env_init**: `~/.config/frs/.env` (0600, `chmod`), the same
   key-scan-then-import discipline; the state stamp
   (`resolved_commit`/`repo`/`ref` — the triple frsman check needs,
   the lesson from the Windows campaign).
7. **launchd plists**: `frs.carrier.plist` and `frs.gsb.plist` in
   `~/Library/LaunchAgents/` — Label, ProgramArguments (the python
   path + the script), RunAtLoad, KeepAlive, EnvironmentVariables
   (REDACT_DOTENV, REDACT_LISTEN, SSL_CERT_FILE, REDACT_COMPACT_*),
   the standard-out/err paths under `~/.redact-proxy/logs/`.
   `launchctl bootstrap gui/$UID` each; gate: `launchctl print` finds
   the label AND the /__health endpoint answers.
8. **Keys**: the same import/scan as the other platforms;
   GSB_API_KEY synced from gsb's config.env.
9. **Smoke**: the per-lane suite (scripts/smoke.py) — the same verdict
   discipline (403/401 reports egress-first).

Deviations from the other installers, all forced by the OS:
- launchd plists instead of systemd units / schtasks tasks; the plist
  Write into `~/Library/LaunchAgents/` is the only file outside the
  profile.
- bash 3.2 compatibility shapes the whole script (no modern bashisms).
- Gatekeeper: curl-downloaded binaries carry no quarantine xattr (only
  browser downloads do); the installer still runs
  `xattr -d com.apple.quarantine` defensively on the gsb binary and
  `shasum -a 256` against SHA256SUMS — the Get-FileHash equivalent.

## 2. frsman.py — the multi-platform manager

Already shipped for Windows; the macOS work is the launchd task layer:
- `status` — `launchctl print gui/$UID/<label>` parsed to
  registered/running + endpoint health (the same output shapes).
- `update [--force]` — the tarball swap with the gates, then
  `bootout` + `bootstrap` + `kickstart` (launchd keeps serving the OLD
  process until bootout, the same graceful-ish window as systemd; the
  drain handler still protects in-flight requests).
- `uninstall [--purge-keys]` — bootout both labels, rm the plists, the
  stack dir, the state.
- `check` / `health` / `keys` — zero platform deltas (the state stamp
  and endpoints are OS-neutral).
The `sys.platform` dispatch lives in the task layer only; the command
surface and `state.json` stay byte-identical across the three OSes.

## 3. The updateability notifier (the launchd timer + osascript)

- `frs.version-check.plist` with `StartInterval` 3600 (hourly), running
  the same check logic via frsman.py; the 6h notify cadence enforced by
  the marker-state inside (the Windows contract carried over).
- Notification: `osascript -e 'display notification "..." with title
  "Free-Redacted Stack"'` — native, zero dependencies, the exact
  WinRT-toast equivalent. macOS 13+ may require a one-time notification
  permission grant for the osascript host process [U — Phase 5].
- Headless/SSH: the same `update-available.json` marker contract as
  Linux and Windows; the task logs it.

## 4. The bridges

- **gsb**: native. Download `gsb_darwin_<arch>` from the pinned
  release, verify against `SHA256SUMS`, the defensive xattr strip,
  config.env with the random pool key, the plist, the health probe —
  the exact Windows installer flow with curl+shasum instead of
  Invoke-WebRequest+Get-FileHash.
- **opencode bridge**: native candidate. The installer probes bun
  (`brew install bun` hint when absent, auto-install only if brew
  exists and interactive); if the TLS fingerprint gate passes on
  darwin, the bridge is staged and a third plist
  (`frs.opencode.plist`) is written. If the gate fails: named refusal,
  the measurement recorded, the lane absent — the carrier routes
  everything else. The gate decides, not optimism.

## 5. The test vehicle: GitHub Actions macos runners (no local VM)

A macOS VM on the AMD APU host is the OpenCore-on-AMD community path —
fragile, unverifiable, and against the measured-groundwork principle.
Instead:
- **Primary: the `macos-15` GitHub Actions runner (arm64, M-series,
  free on this public repo)** — a workflow that runs the installer
  end to end (the phases, the gates, the smoke), then `launchctl print`
  assertions, frsman check, and the uninstall-then-reinstall cycle.
  Real Apple hardware, pristine, reproducible per PR.
- **x64 spot-check**: the same workflow with `macos-15-large` (Intel)
  or a matrix override once — the gsb amd64 asset + the probe chain
  differ only in the asset selection; one run proves it.
- **A real Mac: NOT AVAILABLE** (the owner has no macOS hardware).
  The CI runner is the only verification vehicle - everything verifiable
  there is verified. The three GUI-edge items stay honestly [U]:
  the reboot persistence (RunAtLoad after shutdown - config correct,
  behavior unobserved), the osascript notification actually appearing
  on screen (the first-fire permission prompt for the osascript host),
  and the gemini-web cookie capture against real Chrome. A mac user
  running the installer exercises them; the docs mark them untested.
  The cookie capture also requires a Google sign-in, which never
  belongs in CI.

## 6. install.sh dispatch (the one-liner serves macOS too)

`curl -fsSL https://frs.cache-node.online | sh` must work on macOS:
- The UA sniff cannot separate macOS from Linux curl (identical UAs) —
  the dispatch happens INSIDE install.sh: `uname -s` = Darwin → exec
  the mac path (the same pinned-ref bootstrap, frs-mac.sh from the
  tarball) instead of the Linux installer.
- The nginx map stays untouched; the served bytes are unchanged; the
  branch is at the script's top.
- `irm | iex` remains the Windows-only surface; `curl | sh` becomes
  Linux+macOS with the OS branch inside.

## 7. The build order

1. `frs-mac.sh` MVP: probe, python, certifi, fetch, gates, env, two
   plists (carrier + gsb), keys, smoke — the CI runner proves it.
2. `frsman.py` launchd layer: status/check first (read-only), then
   update (the bootout/bootstrap/kickstart cycle), then uninstall.
3. The notifier plist + osascript.
4. The opencode native path behind the TLS gate (bun probe, the gate,
   the third plist).
5. install.sh Darwin dispatch + the README/README_RU/README_ZH install
   sections.
6. The real-Mac pass: DROPPED (no hardware). PLATFORMS.md update done;
   the three GUI-edge items ship as documented [U].

## 8. The test matrix

- Pristine runner: every missing prerequisite (python < 3.11, no brew,
  no Aqua session simulated) fails with a named message.
- The gates pass on darwin arm64 (the same portable subset).
- The lane smoke on the runner egress (the GitHub IP ranges are known
  to some providers — the egress-first verdict discipline decides).
- `launchctl print` shows both labels; the endpoints answer on
  8130/20133; a `kickstart -k` restart keeps the state.
- The update: an origin bump → frsman update → the gates → the
  bootout/bootstrap cycle → the new commit stamp.
- The uninstall: bootout + no plists + no stack dir; the keys kept
  unless `--purge-keys`.
- Real Mac only: the reboot persistence, the login-window plist load,
  the osascript notification on screen, the gsb cookie capture.

## 9. Open items [U] (honest unknowns)

- Bun TLS ClientHello on darwin vs the Linux-captured gate baseline —
  the Phase 4 gate decides; expectation pass (supported platform), not
  assumed.
- The gsb darwin binary in practice: published upstream, never executed
  on macOS in this project — the Phase 1 acceptance is its health probe.
- The osascript notification permission flow on macOS 13/14/15 (the
  first-fire prompt host: Script Editor vs launchd context).
- The CLT python version drift across macOS releases (3.9 today; the
  probe chain absorbs whatever comes).
- OVH/NIM lanes: the 2/min OVH anonymous limit is per-IP — a mac behind
  the same egress IP as another frs box shares the budget.
- The AA lane: unchanged (upstream 403 for free keys, waits on access).

## 10. Acceptance criteria

- A pristine macos-15 runner: one `curl | sh` command installs the
  carrier + gsb; the gates pass; the smoke is green (egress permitting);
  `launchctl print` finds both labels; `frsman check` reports current;
  uninstall is clean; reinstall works.
- The opencode bridge is either natively wired (the gate passed) or
  named-refused (the gate failed) — never silently skipped.
- No file outside the profile and `~/Library/LaunchAgents/` is touched;
  no admin rights required; bash 3.2 compatibility holds (the runner's
  default bash is the test).
- A real Mac survives reboot with everything serving, and the
  notification appears on screen.
