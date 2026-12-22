import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const LOCALES_DIR = path.resolve("src/locales");
const LOCALES = ["pt-BR", "en-US", "es"];

function flattenKeys(obj, prefix = "") {
  const keys = [];
  for (const [k, v] of Object.entries(obj)) {
    const next = prefix ? `${prefix}.${k}` : k;
    if (v && typeof v === "object" && !Array.isArray(v)) {
      keys.push(...flattenKeys(v, next));
    } else {
      keys.push([next, v]);
    }
  }
  return keys;
}

test("fhirExport locale keys match across pt-BR, en-US, and es with no em-dashes", () => {
  const catalogs = Object.fromEntries(
    LOCALES.map((loc) => [loc, JSON.parse(fs.readFileSync(path.join(LOCALES_DIR, `${loc}.json`), "utf-8"))])
  );
  const baseEntries = flattenKeys(catalogs["pt-BR"].fhirExport);
  assert.ok(baseEntries.length > 20);
  const baseKeys = baseEntries.map(([k]) => k).sort();

  for (const loc of LOCALES) {
    const entries = flattenKeys(catalogs[loc].fhirExport);
    assert.deepEqual(
      entries.map(([k]) => k).sort(),
      baseKeys,
      `Key mismatch in ${loc}`
    );
    for (const [key, val] of entries) {
      assert.equal(typeof val, "string", `Expected string for ${loc}.${key}`);
      assert.ok(!val.includes("\u2014"), `Em-dash found in ${loc}.fhirExport.${key}`);
    }
  }
});
