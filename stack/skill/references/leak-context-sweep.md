# Leak-context sweep (2026-12-10) — what produced the shape set

Systematic pass over the contexts where personal data appears in agent
payloads, and the shape that covers each. Format: context -> leak -> shape.

## System outputs

- `whoami`, `$USER`, git `user.name` -> exact [USER]/[NAME] (runtime rules
  compute these at startup — no hardcoded names in the shipped rules).
- `uname -a`, `hostname`, FQDN -> exact [KERNEL]/[HOST] (runtime).
- `ip a`, `nmcli` -> interface IPs (runtime exact) + private-range shape.
  Public-range IPs of remote hosts are NOT redacted (they are not yours).
- `/etc/passwd`, `id` -> username exact + home path (runtime).
- `env`, `.env` dumps -> env_value shape (ALL_CAPS=value).
- `lsblk`, `ip link` -> MAC shape.
- `wg show`, ssh configs -> ssh_pubkey shape (covers ed25519/rsa bodies;
  the 40+ char token shape is the backstop — defense in depth by overlap).

## Documents and forms

- RU contextual: ИНН/КПП/СНИЛС/паспорт/полис -> ru_id_contextual
  (keyword-anchored; bare digit patterns collide with timestamps).
- Birthdates -> dob_contextual (keyword-anchored: "дата рождения",
  "date of birth" — bare dd.mm.yyyy collides with file dates).
- RU addresses -> address_house (street kept, house number redacted).
- RU car plates -> plate (Cyrillic + Latin lookalikes, both cases).
- Cards with separators -> card_spaced. LUHN validation needs code, not
  regex — rejected.

## Web content

- URLs with embedded creds -> url_creds.
- Session/token query params -> url_session_params.
- JSON secrets -> json_secret.

## Contacts

- Emails (shape), E.164 + local RU phones, t.me handles.

## Accepted-uncovered (deliberate)

- Semantic content and voice: stylometry defeats any token scrubber
  (SALA, arXiv 2602.23079). Long-form personal prose routes to local or
  paid processor-only tiers — a routing rule, not a regex.
- Names not in the exact list: detection territory (NER) — belongs in an
  offline auditor, never on the hot path.
- Coordinates, wifi SSIDs, seed phrases: no safe regex; seed phrases must
  never be in a payload at all.
- Provider-side metadata: token counts, timing, prefix hashes are inherent
  to being served. Minimize volume; never zero.

## The audit-log blind spot

The audit counts rule HITS — a miss is invisible in it by definition (a
payload with an unmatched identifier produces an ordinary row). Structural
fix when needed: sample scrubbed payloads to a separate file and screen
them offline (NER or decision model) — propose new pattern classes, never
auto-scrub on the hot path.
