# frs Windows build plan

Date: 2026-12-13 · Status: PLAN (nothing implemented yet)
Groundwork this builds on (measured, not assumed):
`deploy/PLATFORMS.md` — native Win11 VM proof 2026-12-11 (carrier + gsb,
11/11 keyed lanes green, bridge excluded), the schtasks service pattern,
the certifi/SSL_CERT_FILE requirement, the runtime_rules generic-username
fix (shipped upstream in the carrier since), the App-Bound cookie wall.
Legacy partial: `deploy/setup-win.ps1` (gsb + carrier, pre-frs paths).

## 0. Decisions locked by the measured groundwork

- **Service mechanism: scheduled tasks (`schtasks /sc onlogon`), never
  SSH children.** Processes started from an SSH session die when it
  closes; tasks survive. `/end` the task before re-deploying (a running
  instance makes `/run` a silent no-op). This is the Windows equivalent
  of systemd user units — with one gap: no automatic restart on crash
  (see Phase 3 for the watchdog answer).
- **Runtime layout: flat at the stack root.** `redactproxy.py`,
  `rules.json`, `catalog.json`, `routes.json` side by side under
  `%USERPROFILE%\.redact-proxy\` (templates/ stays the repo-side source
  only — same split as Linux).
- **Paths** (profile-relative, no drift from the Linux constants):
  keys `%USERPROFILE%\.config\frs\.env`, stack `%USERPROFILE%\.redact-proxy\`,
  gsb `%USERPROFILE%\.gemini-stealth-bridge\`, ports 8130/20129/20133.
- **TLS trust: certifi + `SSL_CERT_FILE` via `setx`** — Windows Python
  does not trust the system store for urllib and VM root stores go stale;
  without it discovery 403s on some lanes (measured).
- **opencode-free-bridge: WSL2 only.** Upstream is explicit (Windows
  unsupported); Bun-on-Windows ClientHello vs the Linux-captured gate
  baseline is unproven and the gate fails closed. The native experiment
  is a separate spike (Phase 5), not part of the installer.
- **Cookie capture: `gsb --login` only.** Windows Chrome App-Bound v20
  blocks profile imports; a copied gsb account file works and skips
  sign-in (proven).
- **The manager runs, bash does not.** The Linux `frs` CLI is bash;
  the Windows runtime management is a small Python CLI (`frsman.py`),
  pure stdlib, using the same command names. The installer itself is
  PowerShell (`frs-win.ps1`).

## 1. frs-win.ps1 — the installer (PowerShell 5.1+, no deps)

Phases, each with a named-failure message (the Linux installer's
discipline — every missing prerequisite fails with a message, no crashes):

1. **Probe**: Windows 10/11 + arch (amd64/arm64), existing-stack
   detection (`%USERPROFILE%\.redact-proxy\redactproxy.py`), admin check
   (not required — per-user tasks and per-user paths only), egress probe.
2. **Python**: locate a 3.11+ python (the meas ured path
   `%LOCALAPPDATA%\Programs\Python\Python3xx\python.exe`, `py -3`,
   or `winget install Python.Python.3.12` when absent and interactive).
   Gate: `python -c "import urllib, json"` must pass.
3. **TLS trust**: `pip install certifi` (user), `setx SSL_CERT_FILE
   <certifi\cacert.pem>` — measured requirement, not optional.
4. **Fetch the stack**: the tarball from the pinned ref (the same
   codeload URL the Linux installer uses), expand-archive to
   `%USERPROFILE%\.redact-proxy\` — flat staging: redactproxy.py +
   templates\*.json to the root, the scripts next to it.
5. **Gates (the portable subset — all pure stdlib, identical to Linux)**:
   `py_compile` on every .py; `test_ordering.py`, `test_failover_guard.py`,
   `test_compaction.py`, the scrub selftest — run with REDSRC pointing at
   the staged root. A gate failure aborts before any task registration.
6. **env_init**: `%USERPROFILE%\.config\frs\.env` (0600-equivalent via
   ACL: `icacls /inheritance:r /grant:r "$env:USERNAME:F"`), the same
   key-scan-then-import discipline as Linux (API-ish keys from the
   generic env locations).
7. **Tasks**: `schtasks /create /tn frs-carrier /tr "<python> <root>\redactproxy.py" /sc onlogon /f`
   (+ `/rn` start), the same for gsb when selected. Gate: `/query` must
   succeed; the health probe (the /__health endpoint) decides "installed".
8. **Keys**: the same import/scan as Linux, into the canonical .env;
   GSB_API_KEY synced from gsb's config.env.
9. **Smoke**: the per-lane suite (scripts\smoke.py) — the 11/11 standard
   from the VM proof; a lane failing 403/401 reports egress-first (the
   same verdict discipline).

Deviations from the Linux installer, all forced by the OS:
- schtasks instead of systemd units; the notifier instead of the timer.
- No gsb `--login` automation inside the installer (it is interactive by
  nature — the installer prints the one-liner and exits).
- The opencode bridge component is REFUSED with a named message on
  native Windows (pointing at the WSL2 path), not silently skipped.

## 2. frsman.py — the runtime manager (Python, replaces the bash CLI)

Commands (same names, same output shapes as the Linux `frs`):
- `status` — task states + endpoint health.
- `health` — the per-lane smoke suite.
- `keys list|import` — the canonical .env management.
- `check` — updateability: the origin commit vs the installed stamp
  (same semantics as Linux: commits, never tags or time).
- `update [--force]` — fetch the origin tarball, stage, run the gates,
  swap, `/end` + `/run` the tasks (the drain caveat: a swap kills
  in-flight requests on Windows — there is no graceful drain for
  schtasks; document it, or schedule the swap at logon).
- `uninstall [--purge-keys]`.
Implemented against the same state file schema (`state.json`) so the
Linux and Windows installs stay mentally identical.

## 3. The updateability notifier (the Windows "6h timer + toast")

- Scheduled task `frs-version-check` (hourly or on-unlock), running the
  same check logic (origin commit vs the installed stamp) via frsman.py.
- Notification: the raw WinRT toast from PowerShell 5.1 — no BurntToast
  dependency:
  `[Windows.UI.Notifications.ToastNotificationManager]` with a ToastGeneric
  binding; the app id `Microsoft.Windows.PowerShell` (works without
  registration). Title "Free-Redacted Stack", body per the Linux wording.
- **Toast action buttons (the Update button): deferred to v1.1.** The
  WinRT action model needs a protocol/COM activation surface; a plain
  PS 5.1 toast is display-only. The v1 flow: the toast says "run
  `frsman update`", or the task re-fires hourly until updated.
- Headless/SSH hosts: no toast surface — the check writes
  `update-available.json` (the same marker contract as Linux) and the
  task logs it.

## 4. The bridges

- **gsb**: native, proven in the VM proof. Installer phase: download
  gsb_windows_<arch>.exe + Get-FileHash verify (the legacy script's
  logic, kept), config.env with the random pool key, the scheduled
  task, the health probe. The cookie wall: `--login` only; a copied
  account file skips sign-in (proven) — the installer prints both paths.
- **opencode bridge**: two documented paths, one installer flag:
  - `--opencode-wsl`: detects WSL2, enables systemd in the distro,
    runs the Linux installer INSIDE the distro verbatim (the only path
    where the TLS gate is proven), wires localhost forwarding. The
    carrier then routes /opencode at the WSL endpoint — same ports,
    zero drift.
  - Native: refused with the named message (the TLS baseline is
    unproven; the gate fails closed).

## 5. The native opencode-bridge spike (separate, not in the installer)

The one open experiment: does Windows Bun 1.4+ reproduce the Linux
ClientHello baseline? The gate itself decides (`bun
transport-fingerprint.js --check` on Windows). If it passes, the bridge
becomes native-wireable and Phase 4's WSL path becomes optional. If it
fails, WSL2 remains the only path and the spike is closed with the
measurement recorded in PLATFORMS.md.

## 6. The build order

1. `frs-win.ps1` MVP: carrier + gsb, tasks, keys, smoke (the VM proof
   covers ~80% of this; the deltas are the frs paths, certifi, the gate
   suite, and the named-failure discipline).
2. `frsman.py`: status/health/keys/check (read-only first).
3. The notifier task + the toast.
4. `frsman update` (the tarball swap with the task /end-/run cycle).
5. The WSL2 opencode path (`--opencode-wsl`).
6. The native bridge spike (kill-switch: the TLS gate).

## 7. The test matrix (Win11 VM, the same one as the proof)

- Cold start on a pristine box (the alpine/arch equivalent: every
  missing prerequisite fails with a named message).
- Reboot persistence: the tasks auto-start, the endpoints answer.
- Re-deploy: `/end` before `/run` (the silent-no-op rule), the .prev
  rollback equivalent (the staged .new swap).
- The lane smoke: 11/11 keyed lanes green.
- The ladder behavior on Windows: a 400/429 flap → retry + hop (the
  ctx-guard is OS-neutral; verify one live flap).
- The toast on a locked desktop: the marker-file fallback.
- The update: an origin bump → frsman update → the gates → the task
  cycle → the new commit stamp.

## 8. Open items [U] (honest unknowns)

- Windows Bun ClientHello vs the Linux baseline — the Phase 5 spike.
- Toast delivery on devices with focused-assist/quiet-hours policies.
- `schtasks` task limits on Windows Home (the onlogon trigger works on
  Pro/VM-Proof; Home is expected but unmeasured).
- OVH/NIM lanes: identical HTTP, but the 2/min OVH anonymous limit is
  per-IP — a Windows box behind the same egress IP as the Linux box
  shares the budget (irrelevant for separate machines).
- The AA lane: unchanged (upstream 403 for free keys, waits on access).

## 9. Acceptance criteria

- A pristine Win11 VM: one PowerShell command installs the carrier +
  gsb; the smoke is 11/11; a reboot keeps everything up; `frsman check`
  reports current; a forced origin bump flows through frsman update
  with the gates and lands running.
- The bridge refusal is named (not silent) on native Windows.
- No file outside the profile is touched; no admin required.
