export const SKILL_INSTALL_PATH = "/skill/INSTALL.md";

export function buildSkillInstallUrl(origin) {
  const cleanOrigin = typeof origin === "string" ? origin.trim().replace(/\/+$/, "") : "";
  return cleanOrigin ? `${cleanOrigin}${SKILL_INSTALL_PATH}` : SKILL_INSTALL_PATH;
}
