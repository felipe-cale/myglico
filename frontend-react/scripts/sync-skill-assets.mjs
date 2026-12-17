import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const FRONTEND_DIR = path.resolve(__dirname, "..");
const REPO_ROOT = path.resolve(FRONTEND_DIR, "..");
const SKILL_SOURCE_DIR = path.join(REPO_ROOT, "skills", "myglico");
const SKILL_PUBLIC_DIR = path.join(FRONTEND_DIR, "public", "skill");

const SKILL_FILES = [
  "INSTALL.md",
  "SKILL.md",
  "scripts/myglico_mcp.py",
];

function sha256Hex(buffer) {
  return crypto.createHash("sha256").update(buffer).digest("hex");
}

export function syncSkillAssets() {
  fs.mkdirSync(SKILL_PUBLIC_DIR, { recursive: true });

  const filesManifest = {};
  const versionLines = [];

  for (const relPath of SKILL_FILES) {
    const srcPath = path.join(SKILL_SOURCE_DIR, relPath);
    const dstPath = path.join(SKILL_PUBLIC_DIR, relPath);
    const content = fs.readFileSync(srcPath);
    fs.mkdirSync(path.dirname(dstPath), { recursive: true });
    fs.writeFileSync(dstPath, content);

    const hash = sha256Hex(content);
    filesManifest[relPath] = {
      path: `/skill/${relPath}`,
      sha256: hash,
      bytes: content.length,
    };
    versionLines.push(`${relPath}:${hash}`);
  }

  const versionDigest = sha256Hex(Buffer.from(versionLines.join("\n"), "utf-8")).slice(0, 12);
  const manifest = {
    schema_version: 1,
    skill: "myglico",
    version: versionDigest,
    files: filesManifest,
  };

  fs.writeFileSync(
    path.join(SKILL_PUBLIC_DIR, "version.json"),
    `${JSON.stringify(manifest, null, 2)}\n`,
    "utf-8"
  );

  return manifest;
}

if (process.argv[1] && path.resolve(process.argv[1]) === __filename) {
  const manifest = syncSkillAssets();
  console.log(`Synced myglico skill assets (version ${manifest.version})`);
}
