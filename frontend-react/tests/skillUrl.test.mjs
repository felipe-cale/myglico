import test from "node:test";
import assert from "node:assert/strict";
import { buildSkillInstallUrl, SKILL_INSTALL_PATH } from "../src/utils/skillUrl.js";

test("buildSkillInstallUrl derives install URL from current origin", () => {
  assert.equal(
    buildSkillInstallUrl("https://myglico.vercel.app"),
    "https://myglico.vercel.app/skill/INSTALL.md"
  );
  assert.equal(
    buildSkillInstallUrl("https://preview.example.com/"),
    "https://preview.example.com/skill/INSTALL.md"
  );
  assert.equal(
    buildSkillInstallUrl("http://localhost:8000"),
    "http://localhost:8000/skill/INSTALL.md"
  );
});

test("buildSkillInstallUrl falls back to relative path when origin is empty", () => {
  assert.equal(buildSkillInstallUrl(""), SKILL_INSTALL_PATH);
  assert.equal(buildSkillInstallUrl(undefined), SKILL_INSTALL_PATH);
  assert.equal(buildSkillInstallUrl(null), SKILL_INSTALL_PATH);
});
