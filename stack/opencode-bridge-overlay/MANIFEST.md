# opencode-bridge-overlay — pool-verified local state

Vendored from the live install at `~/.opencode-free-bridge`, commit
`e1e7d04b0ea03565237a51f6659fcc365d294c7e` (`e1e7d04` — declared-ctx exposure), whose base is upstream
`main` at `d34e3429a22f392c90e06884ab6a3d88b057ce75` (`d34e342`).

Purpose: upstream carries neither the gate-filter fixes (`fix(local)`
079cd7f — two upstream filters masquerade as 429 quota) nor the declared
`context_length` exposure in `/v1/models` (e1e7d04) that redact-proxy
discovery relies on for real ctx on opencode lanes.

Apply (deploy.sh does this): clone upstream `--depth 50`, `git checkout
d34e3429a22f392c90e06884ab6a3d88b057ce75` (pin to the verified base), copy these files over the clone, then
run the three mandatory gates — `bun test test/*.test.js`,
`bun transport-fingerprint.js --check`, `bun gate-drill.js`. Gates decide;
an overlay that fails a gate must not ship.

The unit in this folder sets `AUTO_UPDATE=0`: the self-updater would
revert the overlay to vanilla upstream within 6 hours.
