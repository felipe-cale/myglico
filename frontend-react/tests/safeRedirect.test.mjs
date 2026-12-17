import test from "node:test";
import assert from "node:assert/strict";
import { safeNextPath } from "../src/utils/safeRedirect.js";

test("safeNextPath rejects open redirects and auth loops", () => {
  assert.equal(safeNextPath("//evil.com"), null);
  assert.equal(safeNextPath("/.//evil.com"), null);
  assert.equal(safeNextPath("/\\evil.com"), null);
  assert.equal(safeNextPath("https://evil.com"), null);
  assert.equal(safeNextPath("/login"), null);
  assert.equal(safeNextPath("/Login"), null);
  assert.equal(safeNextPath("/login/"), null);
  assert.equal(safeNextPath("/login/?next=/dashboard"), null);
  assert.equal(safeNextPath("/register"), null);
  assert.equal(safeNextPath("/REGISTER/"), null);
  assert.equal(safeNextPath("/register/"), null);
  assert.equal(safeNextPath("/register/?next=/connect"), null);
});

test("safeNextPath allows safe internal paths with query", () => {
  assert.equal(safeNextPath("/connect?code=x"), "/connect?code=x");
  assert.equal(safeNextPath("/dashboard"), "/dashboard");
});
