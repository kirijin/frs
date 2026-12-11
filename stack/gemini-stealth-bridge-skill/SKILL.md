---
name: gemini-stealth-bridge
description: Use when deploying, repairing or operating the gsb Gemini Web satellite (gsb) for the redact-proxy stack.
category: devops
version: 1.0.0
license: MIT
platforms: [linux]
tags: [circumvention, satellite, gemini, openai-compatible]
---

# gemini-stealth-bridge (gsb)

OpenAI-compatible daemon proxying **Gemini Web** (gemini.google.com) with
Google session cookies — uTLS/HTTP2 browser mimicry, no headless Chrome.
Satellite in the redact-proxy free-model stack: redact-proxy is the carrier,
gsb is the identity-bearing Gemini Web lane (`[gemini-web]` tag — visibly
not private).

Full operating manual: the upstream clone's `AGENTS.md`
(`~/src/gemini-stealth-bridge/AGENTS.md`, 58K chars — statuses, quota model,
error taxonomy). This card covers deploy + the redact-proxy integration.

## Deploy (checksum-verified binary path)

1. Fetch release + `SHA256SUMS` from github.com/azrinaldi/gemini-stealth-bridge,
   `sha256sum --check`, install to `~/.local/bin/gsb` (0755).
2. `~/.gemini-stealth-bridge/config.env` (0600): `BRIDGE_HOST=127.0.0.1`,
   `BRIDGE_PORT=20133`, `BRIDGE_API_KEY=<random hex>`, `BRIDGE_WEB_UI=1`
   for onboarding, then **flip to 0** after onboarding. Validate:
   `gsb --check-config`.
3. Account: `gsb --login acc1` (isolated browser, DBSC disabled by gsb) —
   or cookie import from an already-signed-in browser:
   `gsb --import-cookie acc1 --cookie-file <file>`. Then `gsb --probe` —
   a saved account file is NOT success; quota + models must answer.
4. Unit `gemini-stealth-bridge.service` (`systemctl --user enable --now`),
   verify `curl 127.0.0.1:20133/health`.
5. Wire the carrier (redact-proxy): route `/gemini-web` →
   `http://127.0.0.1:20133` (NO `/v1` suffix — discovery appends
   `/v1/models` itself), `key_env: gemini-web → GSB_API_KEY` (the pool
   key, also in `~/.hermes/.env`), discovery filter excluding the flash
   families the gemini API lane owns (pro-class/4-gen/omni/auto stay here).

## Pitfalls

- **Cookie renewal (measured 2026-12-11).** Chromium profile imports are
  one-shot on this box: DBSC-bound sessions die within hours AND the keyring
  key does not decrypt (flatpak+ungoogled key ambiguity). The renewable
  paths, in order of friction: (1) the **capture profile** — sign in once
  via `gsb-capture-setup` (own user-data-dir, DBSC disabled, basic store),
  then `gsb-capture` renews on demand over CDP with zero manual steps;
  (2) `gsb --login acc1` — always works, needs the browser;
  (3) Firefox cookie-db import (no DBSC). `gsb-renew` chains them:
  probe → capture → login.

- Free accounts advertise exactly ONE model: the Auto router tier
  (`gemini-adapts-to-your-needs`, 1M ctx) — pro/4-gen/omni appear only on
  richer accounts. Never hardcode tiers; resolve via `/v1/models`.
- Imported Chromium cookies may die within hours (Device Bound Session
  Credentials). If the lane 401s, `gsb --login acc1` is the renewable
  path; cookie files are live credentials — delete after import.
- Identity-bearing by design: Google sees every prompt against the
  account. Only for content you would paste into Gemini web anyway.
- `BRIDGE_API_KEY=public` on a non-loopback bind = warning in logs; keep
  the random pool key and the loopback default.
- Account keys (`gsb-<name>`) never fail over — clients use the pool key.
