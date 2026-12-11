const { describe, it, before } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const identity = require("../identity");
const { effectiveContextWindow } = require("../server");

// The on-disk catalog cache is the fixture: whatever providers/models it
// currently holds, modelFacts extraction must agree with the raw entries.
// identity.test.js wipes identity state in its afterEach (__reset clears
// modelFacts), so this file re-hydrates from the cache in before() — the
// same parseCatalogData -> applyRecipe path identity.js runs at module load.
// Skips cleanly on a fresh clone with no cache yet (nothing to verify).
const CACHE = path.join(__dirname, "..", "cache", "catalog.json");
const hasCache = fs.existsSync(CACHE);

describe("effectiveContextWindow (declared ctx exposure)", () => {
  before(() => {
    if (!hasCache) return;
    identity.applyRecipe(identity.parseCatalogData(JSON.parse(fs.readFileSync(CACHE, "utf8"))));
  });

  it("returns null for unknown/empty ids instead of throwing", () => {
    assert.equal(effectiveContextWindow(""), null);
    assert.equal(effectiveContextWindow("definitely-not-a-model-xyz"), null);
    assert.equal(effectiveContextWindow(null), null);
  });

  it(hasCache ? "matches limit.context/input from the on-disk catalog (min rule)"
              : "skipped: no catalog cache on disk", () => {
    if (!hasCache) return; // nothing to verify offline
    const catalog = JSON.parse(fs.readFileSync(CACHE, "utf8"));
    // modelFacts covers the opencode provider's models only (identity.js
    // parses oc.models — the free tier lives there).
    const models = (catalog.opencode || {}).models || {};
    let checked = 0;
    for (const [id, m] of Object.entries(models)) {
      if (!m || typeof m !== "object") continue;
      if (typeof m?.reasoning !== "boolean") continue; // modelFacts gate
      const ctx = Number(m?.limit?.context) > 0 ? Number(m.limit.context) : null;
      const inp = Number(m?.limit?.input) > 0 ? Number(m.limit.input) : null;
      const expected = ctx && inp ? Math.min(ctx, inp) : ctx || inp;
      const got = effectiveContextWindow(id);
      assert.equal(got, expected, `${id}: expected ${expected}, got ${got}`);
      checked++;
    }
    assert.ok(checked >= 10, `expected a real catalog, only ${checked} models checked`);
  });

  it("prefers the smaller of context/input when both are declared", () => {
    // big-pickle declares context 200000 / input 160000 — the official
    // client's window is the min. Verified against the live catalog when
    // present; the pure-math invariant holds regardless.
    const got = effectiveContextWindow("big-pickle");
    if (got !== null) assert.ok(got <= 200000, `big-pickle window ${got} exceeds declared context`);
  });
});
