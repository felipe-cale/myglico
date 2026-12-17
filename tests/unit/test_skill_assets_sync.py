from __future__ import annotations

import hashlib
import json
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = REPO_ROOT / "skills" / "myglico"
PUBLIC_SKILL_DIR = REPO_ROOT / "frontend-react" / "public" / "skill"
DIST_SKILL_DIR = REPO_ROOT / "frontend-react" / "dist" / "skill"
SKILL_FILES = ("INSTALL.md", "SKILL.md", "scripts/myglico_mcp.py")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_published_skill_assets_match_source_byte_for_byte():
    manifest_path = PUBLIC_SKILL_DIR / "version.json"
    assert manifest_path.is_file(), "frontend-react/public/skill/version.json is missing; run npm run sync:skill"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["skill"] == "myglico"
    assert manifest["schema_version"] == 1

    for rel_path in SKILL_FILES:
        src = SKILL_DIR / rel_path
        pub = PUBLIC_SKILL_DIR / rel_path
        assert src.is_file(), f"Missing source skill file: {src}"
        assert pub.is_file(), f"Missing published skill asset: {pub}"
        src_bytes = src.read_bytes()
        pub_bytes = pub.read_bytes()
        assert pub_bytes == src_bytes, f"Published asset {pub} diverged from {src}"

        entry = manifest["files"][rel_path]
        assert entry["path"] == f"/skill/{rel_path}"
        assert entry["bytes"] == len(src_bytes)
        assert entry["sha256"] == _sha256_bytes(src_bytes)

        if DIST_SKILL_DIR.is_dir():
            dist_file = DIST_SKILL_DIR / rel_path
            assert dist_file.is_file(), f"Missing built skill asset: {dist_file}"
            assert dist_file.read_bytes() == src_bytes


def test_vercel_rewrites_do_not_intercept_skill_assets():
    vercel_cfg = json.loads((REPO_ROOT / "vercel.json").read_text(encoding="utf-8"))
    rewrites = vercel_cfg.get("rewrites") or []
    spa_fallback = [r for r in rewrites if r.get("destination") == "/index.html"]
    assert spa_fallback, "Expected SPA fallback rewrite in vercel.json"
    assert "skill/" in spa_fallback[0]["source"]

    headers_rules = vercel_cfg.get("headers") or []
    skill_rules = [r for r in headers_rules if r.get("source") == "/skill/(.*)"]
    assert skill_rules, "Expected /skill/(.*) headers rule in vercel.json"
    header_map = {h["key"]: h["value"] for h in skill_rules[0]["headers"]}
    assert header_map["Cache-Control"] == "public, max-age=0, must-revalidate"
    assert header_map["X-Content-Type-Options"] == "nosniff"


def test_skill_docs_and_ui_have_no_github_links_or_integrations_redirect():
    install_text = (SKILL_DIR / "INSTALL.md").read_text(encoding="utf-8")
    skill_text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    wa_page = (REPO_ROOT / "frontend-react" / "src" / "pages" / "WhatsAppAssistantPage.jsx").read_text(
        encoding="utf-8"
    )

    for label, text in (("INSTALL.md", install_text), ("SKILL.md", skill_text), ("WhatsAppAssistantPage.jsx", wa_page)):
        assert "raw.githubusercontent.com" not in text, f"Found raw.githubusercontent.com in {label}"
        assert "github.com/felipe-cale" not in text, f"Found personal GitHub link in {label}"

    for label, text in (("INSTALL.md", install_text), ("SKILL.md", skill_text)):
        assert "/integrations" not in text, f"Skill doc {label} should not send users to /integrations"
        assert "—" not in text, f"Skill doc {label} should not contain em dashes"

    for locale in ("pt-BR.json", "en-US.json", "es.json"):
        locale_text = (REPO_ROOT / "frontend-react" / "src" / "locales" / locale).read_text(
            encoding="utf-8"
        )
        assert "raw.githubusercontent.com" not in locale_text
        assert "github.com/felipe-cale" not in locale_text
