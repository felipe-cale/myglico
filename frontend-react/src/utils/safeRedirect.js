export function safeNextPath(raw) {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  if (!trimmed.startsWith("/") || trimmed.startsWith("//") || trimmed.startsWith("/\\")) {
    return null;
  }
  if (/[\r\n]/.test(trimmed)) return null;
  try {
    const parsed = new URL(trimmed, "https://myglico.local");
    if (parsed.origin !== "https://myglico.local") return null;
    const normalizedPath = parsed.pathname.replace(/\/+$/, "") || "/";
    const lowerPath = normalizedPath.toLowerCase();
    if (
      !parsed.pathname.startsWith("/") ||
      parsed.pathname.startsWith("//") ||
      lowerPath === "/login" ||
      lowerPath === "/register"
    ) {
      return null;
    }
    return `${parsed.pathname}${parsed.search}${parsed.hash}`;
  } catch {
    return null;
  }
}
