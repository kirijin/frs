> **LEGACY (2026-12-12):** superseded by `frs` as the canonical installer/manager. Kept for Windows/macOS reference until dedicated platform scripts land. Env strategy differs: this doc wires `~/.hermes/.env`; frs uses `~/.config/frs/.env`.

# Platform deployment paths — Windows and macOS

Theoretical deployment paths for the free-model access stack outside Linux.
Anchored in upstream statements (bridge install.sh: "Supported: Linux
(systemd) and macOS (launchd). Windows is not supported; use WSL";
gsb releases darwin_amd64/arm64 + windows_amd64/arm64.exe) plus the
components' actual code (redact-proxy is pure Python stdlib; gsb is a
static Go binary; the bridge is Bun + zero deps).

## Component portability matrix

- **redact-proxy** — pure Python stdlib (urllib, sqlite3, fnmatch, pathlib).
  Cross-platform natively; needs a service wrapper per OS. `${VAR}` route
  interpolation, redaction rules, discovery, failover: identical behavior.
  `runtime_rules()` reads /etc/os-release on Linux only (guarded).
- **opencode-free-bridge** — Bun + zero-dep JS. macOS: supported upstream
  (launchd agent via install.sh). Windows: upstream says NO — the gate
  baseline was captured against Linux Bun's ClientHello; use WSL2.
- **gemini-stealth-bridge** — static Go binaries for darwin (amd64/arm64)
  and windows (amd64/arm64.exe). Natively cross-platform; `--login` opens
  Chrome/Chromium/Brave/Edge on both.

## macOS (darwin)

1. **Bun** — `curl -fsSL https://bun.sh/install | bash` (or Homebrew).
   Gate: `bun transport-fingerprint.js --check` must pass — the baseline is
   OS-agnostic (single ciphers/extensions set), so macOS Bun 1.4+ is
   expected to match; the gate decides, not the theory.
2. **opencode-free-bridge** — clone + `bash install.sh` (it has darwin
   branches: installs a `~/Library/LaunchAgents/com.opencode-free-bridge.plist`
   agent with logs under `~/Library/Logs`, retires legacy units). Apply the
   pool overlay + `AUTO_UPDATE=0` the same way (the plist's
   `EnvironmentVariables` dict). Gates identical.
3. **gemini-stealth-bridge** — download `gsb_darwin_<arch>`, SHA256SUMS
   verify, install to `~/.local/bin/gsb` (or /usr/local/bin). config.env at
   `~/.gemini-stealth-bridge/` (0600). Service: a LaunchDaemon/LaunchAgent
   plist with `RunAtLoad` + `KeepAlive`. Cookie capture: `gsb --login` finds
   Chrome/Chromium/Brave/Edge; macOS Keychain prompts once per credential
   item on first read (gsb AGENTS documents this).
4. **redact-proxy** — stage code + templates as on Linux; service = launchd
   agent plist (`RunAtLoad` + `KeepAlive`, `ProgramArguments` with
   `/usr/bin/python3 <path>/redactproxy.py`, `EnvironmentVariables` for
   REDACT_LISTEN/REDACT_UPSTREAM). dotenv path `~/.hermes/.env` unchanged.
5. **Hermes wiring** — identical YAML; provider `custom:free-redact`.

macOS gotchas: launchd does NOT expand `%h` — plists carry absolute paths
or `PATH`-based lookups; Gatekeeper may quarantine downloaded binaries
(`xattr -d com.apple.quarantine gsb`); Keychain access prompts need one
interactive approval.

## Windows

Upstream bridge statement is explicit: use WSL. Two paths:

1. **WSL2 (recommended — full parity).** Enable systemd in the distro
   (`/etc/wsl.conf`: `[boot] systemd=true`, then `wsl --shutdown`), follow
   the Linux deploy verbatim inside WSL. User units work (lingering
   included); Hermes-on-Windows reaches the stack at the WSL IP
   (`localhost:8130` works — WSL2 localhost forwarding). All gates,
   discovery, and the smoke suite behave identically. This is the only
   path where the TLS-fingerprint gate is proven, because it runs the same
   Linux Bun.
2. **Native Windows (PROVEN in a Win11 VM, 2026-12-11 — bridge excluded).**
   Smoke on the deployed stack: 11/11 keyed lanes green, 0 failed.
   - gsb: `gsb_windows_amd64.exe` + SHA256SUMS verify (Get-FileHash);
     config.env at `%USERPROFILE%\.gemini-stealth-bridge`; service =
     scheduled task (`schtasks /create /tn gsb-bridge /tr "\"<exe>\" --web"
     /sc onlogon /f`). `--login` works with any Chromium-family browser.
   - redact-proxy: Windows Python 3.12 (NOT on PATH — use the full path);
     service = scheduled task the same way. **Tasks, not sshd children:**
     processes started from an SSH session die when it closes — always
     `schtasks /create` + `/run`, and `/end` the task before re-deploying
     (a running instance makes `/run` a silent no-op).
   - **TLS trust**: Windows Python does not trust the system store for
     urllib by default and a VM's root store goes stale — install certifi
     and set `SSL_CERT_FILE` (user env via setx) or discovery 403/verifies
     fail on some lanes.
   - **redactproxy runtime_rules fix (this proof found it)**: generic OS
     usernames ("user") became scrub patterns and rewrote every OpenAI
     `"role":"user"` → `[USER]`, 400-ing the fleet. Fixed: generic names
     are never scrub patterns.
   - Staging layout: rules/catalog/routes.json at the STACK ROOT next to
     redactproxy.py (templates/ is the pool-side source only).
   - opencode-free-bridge: NOT runnable natively (upstream: unsupported;
     Bun-on-Windows ClientHello vs the Linux-captured baseline is unproven
     and the gate would fail closed). Under WSL it works.
   - Cookie capture: Windows Chrome enforces App-Bound v20 (strongest
     implementation, IElevator2) — profile imports are blocked; `--login`
     (isolated browser, DBSC disabled) is the only renewable path. A gsb
     account file (`acc1.json`) is machine-independent: copying it to a
     Windows deploy works and skips sign-in entirely (proven).

## Container path (proven)

A cold-start on a fresh Linux container is the parity proof for the Linux
path — see `deploy/DEPLOYMENT.md` and the cold-start run log in the pool
history. Windows/macOS theory should be validated the same way:
macOS via a macOS VM/runner, native Windows via a Windows runner — neither
available on this box, hence "theoretical" here.

## Cross-platform constants (do not drift)

- Ports: 8130 carrier, 20129 opencode satellite, 20133 gsb satellite.
- Keys live in `~/.hermes/.env` (Windows: profile-relative equivalent);
  `${VAR}` route interpolation is handled inside redact-proxy, so routes.json
  stays OS-neutral.
- Cookie capture on Windows/macOS Chrome: `--login` only (App-Bound/DBSC);
  the Linux capture-profile trick relies on `--password-store=basic` +
  feature flag, which Windows Chrome does not honor for App-Bound.

## macOS (measured 2026-12-14, GH macos-15 runner, arm64, run 49183145659)

- Installer `deploy/frs-mac.sh` (bash 3.2-compatible): carrier 87 models
  serving, gsb v0.4.5 darwin_arm64 healthy, launchd plists (RunAtLoad +
  KeepAlive), the portable gates pass, frsman status/check/update OK,
  uninstall/reinstall clean.
- **opencode bridge: REFUSED on darwin.** Bun 1.4.5 (bun.sh, user-local),
  upstream pinned to the overlay base d34e3429, overlay applied - then
  `bun test` FAILED and `transport-fingerprint.js --check` FAILED on
  darwin arm64. The ClientHello baseline captured on Linux does not
  reproduce on macOS Bun. The gate failed closed: the bridge is not
  wired, the lane stays absent, the carrier routes everything else.
  The Windows verdict (WSL2-only) extends to macOS: Linux remains the
  only proven ClientHello baseline. A containerized bridge (Docker/
  OrbStack on the mac) is the untested alternative path.
- frsman: the launchd task layer (launchctl print/kickstart/bootout),
  the ref-pinned stamp (a non-sha resolved_commit reports honestly,
  never false-new), the certifi env fallback at import.
