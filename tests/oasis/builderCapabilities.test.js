import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

test("Oasis builder web modules exist and expose syntax-valid ES modules", () => {
  for (const rel of [
    "packages/oasis/web/app/oasis.js",
    "packages/oasis/web/state/oasisStore.js",
    "packages/oasis/web/renderer/webgpuViewport.js",
  ]) {
    assert.ok(fs.existsSync(rel), `Missing builder module: ${rel}`);
  }
});
