import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import {
  computeFormattedCaret,
  deleteAroundSeparator,
  formatCns,
  formatCpf,
  formatIdentifier,
  normalizeIdentifierDigits,
  validateCns,
  validateCpf,
  validateIdentifier
} from "../src/utils/fhirIdentifiers.js";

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

test("formatCpf formats progressively, preserves leading zeros, strips non-digits, and truncates to 11 digits", () => {
  assert.equal(formatCpf(""), "");
  assert.equal(formatCpf("0"), "0");
  assert.equal(formatCpf("012"), "012");
  assert.equal(formatCpf("0123"), "012.3");
  assert.equal(formatCpf("012345"), "012.345");
  assert.equal(formatCpf("0123456"), "012.345.6");
  assert.equal(formatCpf("012345678"), "012.345.678");
  assert.equal(formatCpf("0123456789"), "012.345.678-9");
  assert.equal(formatCpf("01234567890"), "012.345.678-90");
  assert.equal(formatCpf("  012.345.678-90abc999  "), "012.345.678-90");
  assert.equal(formatIdentifier("cpf", "00000000000123"), "000.000.000-00");
});

test("formatCns groups progressively as 000 0000 0000 0000, strips non-digits, and truncates to 15 digits", () => {
  assert.equal(formatCns(""), "");
  assert.equal(formatCns("700"), "700");
  assert.equal(formatCns("7000"), "700 0");
  assert.equal(formatCns("7000000"), "700 0000");
  assert.equal(formatCns("70000000"), "700 0000 0");
  assert.equal(formatCns("70000000000"), "700 0000 0000");
  assert.equal(formatCns("700000000000"), "700 0000 0000 0");
  assert.equal(formatCns("700000000000005"), "700 0000 0000 0005");
  assert.equal(formatCns("700-0000.0000/0005xyz999"), "700 0000 0000 0005");
  assert.equal(formatIdentifier("cns", "001000000000007999"), "001 0000 0000 0007");
});

test("computeFormattedCaret keeps caret aligned with digits during typing, deletion, and pasting", () => {
  assert.equal(computeFormattedCaret("5299", "529.9", 4), 5);
  assert.equal(computeFormattedCaret("529.", "529", 3), 3);
  assert.equal(computeFormattedCaret("5219.982.247-25", "521.998.224-72", 3), 3);
  assert.equal(computeFormattedCaret("  529.982.247-25 ", "529.982.247-25", 17), 14);
  assert.equal(computeFormattedCaret("529.9x82", "529.982", 6), 5);
  assert.equal(computeFormattedCaret("", "", 0), 0);
});

test("deleteAroundSeparator deletes nearest digit across CPF and CNS separators without jumping caret", () => {
  // CPF Backspace immediately after '.' or '-'
  assert.deepEqual(
    deleteAroundSeparator("cpf", "529.982.247-25", 4, "backward"),
    { value: "529.822.472-5", caret: 2 }
  );
  assert.deepEqual(
    deleteAroundSeparator("cpf", "529.982.247-25", 12, "backward"),
    { value: "529.982.242-5", caret: 10 }
  );

  // CPF Delete immediately before '.' or '-'
  assert.deepEqual(
    deleteAroundSeparator("cpf", "529.982.247-25", 3, "forward"),
    { value: "529.822.472-5", caret: 3 }
  );
  assert.deepEqual(
    deleteAroundSeparator("cpf", "529.982.247-25", 11, "forward"),
    { value: "529.982.247-5", caret: 11 }
  );

  // CNS Backspace and Delete around space separator, preserving leading zero
  assert.deepEqual(
    deleteAroundSeparator("cns", "001 0000 0000 0007", 4, "backward"),
    { value: "000 0000 0000 007", caret: 2 }
  );
  assert.deepEqual(
    deleteAroundSeparator("cns", "700 0000 0000 0005", 3, "forward"),
    { value: "700 0000 0000 005", caret: 3 }
  );

  // Non-separator positions and boundaries return null
  assert.equal(deleteAroundSeparator("cpf", "529.982.247-25", 0, "backward"), null);
  assert.equal(deleteAroundSeparator("cpf", "529.982.247-25", 2, "backward"), null);
  assert.equal(deleteAroundSeparator("cpf", "529.982.247-25", 14, "forward"), null);
  assert.equal(deleteAroundSeparator("cpf", "529.982.247-25", 2, "forward"), null);
});

test("validateCpf accepts valid CPFs (masked or raw, including leading zero) and rejects invalid, repeated, or incomplete CPFs", () => {
  assert.equal(validateCpf("52998224725"), true);
  assert.equal(validateCpf("529.982.247-25"), true);
  assert.equal(validateCpf("01234567890"), true);
  assert.equal(validateCpf("01234567891"), false);
  assert.equal(validateCpf("98765432101"), false);
  assert.equal(validateCpf("00000000000"), false);
  assert.equal(validateCpf("111.111.111-11"), false);
  assert.equal(validateCpf("5299822472"), false);
  assert.equal(validateCpf("529982247250"), false);
  assert.equal(validateIdentifier("cpf", "529.982.247-25"), true);
});

test("validateCns mirrors official MS/DATASUS rules for 1/2 (including 000/001) and 7/8/9", () => {
  // Leading 1/2: standard 000 suffix, dv==11 -> 0, and dv==10 -> 001 suffix
  assert.equal(validateCns("100000000000007"), true);
  assert.equal(validateCns("100 0000 0000 0007"), true);
  assert.equal(validateCns("160000000000000"), true);
  assert.equal(validateCns("200000000030018"), true);
  assert.equal(validateCns("200000000030008"), false);

  // Leading 7/8/9: CadSUS mod 11 rule
  assert.equal(validateCns("700000000000005"), true);
  assert.equal(validateCns("800 0000 0000 0001"), true);
  assert.equal(validateCns("900000000000008"), true);
  assert.equal(validateCns("700000000000006"), false);

  // Invalid leading digit, repeated digits, incomplete, excess
  assert.equal(validateCns("300000000000000"), false);
  assert.equal(validateCns("000000000000000"), false);
  assert.equal(validateCns("777777777777777"), false);
  assert.equal(validateCns("70000000000000"), false);
  assert.equal(validateCns("7000000000000051"), false);
  assert.equal(normalizeIdentifierDigits("001 0000-0000.0007", 15), "001000000000007");
  assert.equal(validateIdentifier("cns", "700 0000 0000 0005"), true);
});
