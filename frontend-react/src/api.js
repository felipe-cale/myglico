import { beginRequest, endRequest } from "./loadingStore";

const JSON_HEADERS = {
  Accept: "application/json",
  "Content-Type": "application/json"
};

export const REQUEST_TIMEOUT_MS = 20000;

// Requests the person triggered show the global loading overlay and can be
// cancelled from it; polling and panels with their own inline loading state
// pass { background: true }. Every request gives up after `timeout` ms with
// error.code === "timeout"; a cancelled one rejects with error.code === "aborted".
async function requestJson(path, { background = false, timeout = REQUEST_TIMEOUT_MS, signal: externalSignal, ...options } = {}) {
  const controller = new AbortController();
  let timedOut = false;
  if (externalSignal) {
    if (externalSignal.aborted) controller.abort();
    else externalSignal.addEventListener("abort", () => controller.abort(), { once: true });
  }
  const timer = timeout > 0 ? setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeout) : null;
  if (!background) beginRequest(controller);
  try {
    return await sendJson(path, { ...options, signal: controller.signal });
  } catch (error) {
    if (controller.signal.aborted) {
      const stopped = new Error(`Request ${timedOut ? "timed out" : "cancelled"} ${path}`);
      stopped.code = timedOut ? "timeout" : "aborted";
      stopped.cause = error;
      throw stopped;
    }
    throw error;
  } finally {
    if (timer) clearTimeout(timer);
    if (!background) endRequest(controller);
  }
}

async function sendJson(path, options) {
  const headers = { ...JSON_HEADERS, ...options.headers };
  const response = await fetch(path, {
    credentials: "same-origin",
    ...options,
    headers
  });
  if (!response.ok) {
    if (response.status === 401) {
      const error = new Error("Unauthorized");
      error.status = 401;
      throw error;
    }
    const error = new Error(`Request failed ${path}: ${response.status}`);
    error.status = response.status;
    // Machine-readable code (e.g. "context_changed") for callers that map errors to localized copy; never shown raw.
    const body = await response.json().catch(() => null);
    if (typeof body?.detail === "string") error.detail = body.detail;
    const retryAfter = Number(response.headers.get("Retry-After"));
    if (Number.isFinite(retryAfter) && retryAfter > 0) error.retryAfter = retryAfter;
    throw error;
  }
  if (response.status === 204) return null;
  return response.json();
}

// === AUTH ===
export function registerAccount(payload) {
  return requestJson("/api/auth/register", { method: "POST", body: JSON.stringify(payload) });
}
export function login(email, password) {
  return requestJson("/api/auth/login", { method: "POST", body: JSON.stringify({ email, password }) });
}
export function logout() {
  resetGlicoCsrf();
  resetIntegrationCsrf();
  resetFhirExportCsrf();
  return requestJson("/api/auth/logout", { method: "POST" });
}
export function fetchSession() {
  return requestJson("/api/auth/session", { background: true });
}

// === DOCTORS & LINKS ===
export function searchDoctors(params) {
  const criteria = Object.fromEntries(
    Object.entries(params).filter(([, value]) => String(value ?? "").trim())
  );
  const q = new URLSearchParams(criteria).toString();
  return requestJson(`/api/doctors/search?${q}`);
}
export function fetchDoctorLinks(params = {}) {
  const q = new URLSearchParams(params).toString();
  return requestJson(`/api/doctor-links${q ? `?${q}` : ""}`);
}
export function requestDoctorLink(doctor_short_id) {
  return requestJson("/api/doctor-links", { method: "POST", body: JSON.stringify({ doctor_short_id }) });
}
export function confirmDoctorLink(id, version) {
  return requestJson(`/api/doctor-links/${id}/confirm`, { method: "POST", body: JSON.stringify({ version }) });
}
export function rejectDoctorLink(id, version) {
  return requestJson(`/api/doctor-links/${id}/reject`, { method: "POST", body: JSON.stringify({ version }) });
}
export function cancelDoctorLink(id, version) {
  return requestJson(`/api/doctor-links/${id}/cancel`, { method: "POST", body: JSON.stringify({ version }) });
}
export function revokeDoctorLink(id, payload) {
  return requestJson(`/api/doctor-links/${id}/revoke`, { method: "POST", body: JSON.stringify(payload) });
}

// === INVESTIGATIONS ===
export function fetchInvestigations(params = {}) {
  const q = new URLSearchParams(params).toString();
  return requestJson(`/api/investigations?${q}`);
}
export function fetchInvestigationDetail(id, params = {}, { background = false } = {}) {
  const q = new URLSearchParams(params).toString();
  return requestJson(`/api/investigations/${id}${q ? `?${q}` : ""}`, { background });
}
export function createInvestigation(payload) {
  return requestJson("/api/investigations", { method: "POST", body: JSON.stringify(payload) });
}
export function sendInvestigationMessage(id, payload) {
  return requestJson(`/api/investigations/${id}/messages`, { method: "POST", body: JSON.stringify(payload) });
}
export function readInvestigation(id, up_to_sequence) {
  return requestJson(`/api/investigations/${id}/read`, { method: "POST", body: JSON.stringify({ up_to_sequence }), background: true });
}
export function closeInvestigation(id, payload) {
  return requestJson(`/api/investigations/${id}/close`, { method: "POST", body: JSON.stringify(payload) });
}

// === ATYPICAL DAYS ===
export function fetchAtypicalDays(patientId, params = {}) {
  const q = new URLSearchParams(params).toString();
  return requestJson(`/api/patients/${patientId}/atypical-days?${q}`, { background: true });
}
export function fetchAtypicalDayPrompts(patientId, params = {}) {
  const q = new URLSearchParams(params).toString();
  return requestJson(`/api/patients/${patientId}/atypical-day-prompts${q ? `?${q}` : ""}`, { background: true });
}
export function deferAtypicalDayPrompt(indicator_ids) {
  return requestJson("/api/atypical-day-prompts/defer", {
    method: "POST",
    body: JSON.stringify({ indicator_ids: Array.isArray(indicator_ids) ? indicator_ids : [indicator_ids] })
  });
}

// === NOTIFICATIONS ===
export function fetchNotifications(params = {}) {
  const q = new URLSearchParams(params).toString();
  return requestJson(`/api/notifications?${q}`, { background: true });
}
export function readNotification(id) {
  return requestJson(`/api/notifications/${id}/read`, { method: "POST" });
}
export function fetchUnreadSummary() {
  return requestJson("/api/notifications/unread-summary", { background: true });
}

// === LEGACY ===
export function fetchDashboardSummary() {
  return requestJson("/api/dashboard");
}
export function fetchPatients({ page = 1, pageSize = 10, query = "", signal = "all" }, { background = false } = {}) {
  const params = new URLSearchParams();
  params.set("page", String(page));
  params.set("page_size", String(pageSize));
  if (query) params.set("q", query);
  if (signal && signal !== "all") params.set("signal", signal);
  return requestJson(`/api/patients?${params.toString()}`, { background });
}
export function fetchPatientDetail(patientId, {
  startDate, endDate, dates, indicatorPage = 1, indicatorPageSize = 10, eventPage = 1, eventPageSize = 10
} = {}) {
  const params = new URLSearchParams();
  if (startDate) params.set("start_date", startDate);
  if (endDate) params.set("end_date", endDate);
  if (dates?.length) params.set("dates", dates.join(","));
  params.set("indicator_page", String(indicatorPage));
  params.set("indicator_page_size", String(indicatorPageSize));
  params.set("event_page", String(eventPage));
  params.set("event_page_size", String(eventPageSize));
  const suffix = params.toString() ? `?${params.toString()}` : "";
  return requestJson(`/api/patients/${patientId}${suffix}`);
}
export function createManualGlucoseRecord(patientId, payload) {
  return requestJson(`/api/patients/${encodeURIComponent(patientId)}/glucose-records`, {
    method: "POST",
    body: JSON.stringify(payload)
  });
}
export function patientReportPdfUrl(patientId, { startDate, endDate, lang }) {
  if (!patientId || !startDate || !endDate) return null;
  const params = new URLSearchParams({ start_date: startDate, end_date: endDate });
  if (lang) params.set("lang", lang);
  return `/api/patients/${encodeURIComponent(patientId)}/report.pdf?${params.toString()}`;
}

let fhirExportCsrf = null;

export function resetFhirExportCsrf() {
  fhirExportCsrf = null;
}

async function fhirExportCsrfToken(signal) {
  if (!fhirExportCsrf) {
    fhirExportCsrf = (await requestJson("/api/patients/fhir-export/csrf", { background: true, signal })).token;
  }
  return fhirExportCsrf;
}

function parseAttachmentFilename(disposition, fallback) {
  if (!disposition) return fallback;
  const match = /filename="?([A-Za-z0-9._-]+)"?/i.exec(disposition);
  return match?.[1] || fallback;
}

export async function exportFhirReport(
  patientId,
  { startDate, endDate, identifierType, identifierValue, cnsUse = null, confirmed, signal: externalSignal }
) {
  const controller = new AbortController();
  let timedOut = false;
  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) controller.abort();
    else externalSignal.addEventListener("abort", onExternalAbort, { once: true });
  }
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, REQUEST_TIMEOUT_MS);

  const send = async () => {
    const token = await fhirExportCsrfToken(controller.signal);
    const body = {
      start_date: startDate,
      end_date: endDate,
      identifier_type: identifierType,
      identifier_value: identifierValue,
      confirmed: Boolean(confirmed),
      ...(identifierType === "cns" ? { cns_use: cnsUse } : {})
    };
    return fetch(`/api/patients/${encodeURIComponent(patientId)}/report.fhir.json`, {
      method: "POST",
      credentials: "same-origin",
      signal: controller.signal,
      headers: {
        Accept: "application/fhir+json, application/json",
        "Content-Type": "application/json",
        "X-MyGlico-CSRF": token
      },
      body: JSON.stringify(body)
    });
  };

  try {
    let response = await send();
    if (response.status === 403) {
      const cloned = await response.clone().json().catch(() => null);
      if (cloned?.detail === "csrf_failed") {
        fhirExportCsrf = null;
        response = await send();
      }
    }
    if (!response.ok) {
      const error = new Error(`FHIR export failed: ${response.status}`);
      error.status = response.status;
      const body = await response.json().catch(() => null);
      if (typeof body?.detail === "string") error.detail = body.detail;
      const retryAfter = Number(response.headers.get("Retry-After"));
      if (Number.isFinite(retryAfter) && retryAfter > 0) error.retryAfter = retryAfter;
      throw error;
    }

    const contentType = (response.headers.get("Content-Type") || "").toLowerCase();
    if (!contentType.includes("fhir+json") && !contentType.includes("application/json")) {
      const error = new Error("Unexpected FHIR response content type");
      error.status = 502;
      throw error;
    }

    const blob = await response.blob();
    if (controller.signal.aborted) {
      const stopped = new Error("FHIR export cancelled");
      stopped.code = timedOut ? "timeout" : "aborted";
      throw stopped;
    }

    const fallbackName = `myglico-fhir-${startDate}-${endDate}.json`;
    const filename = parseAttachmentFilename(response.headers.get("Content-Disposition"), fallbackName);
    const objectUrl = URL.createObjectURL(blob);
    try {
      const link = document.createElement("a");
      link.href = objectUrl;
      link.download = filename;
      link.rel = "noopener";
      document.body.appendChild(link);
      link.click();
      link.remove();
    } finally {
      setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
    }
    return { filename };
  } catch (error) {
    if (controller.signal.aborted && error?.code !== "timeout" && error?.code !== "aborted") {
      const stopped = new Error(`Request ${timedOut ? "timed out" : "cancelled"}`);
      stopped.code = timedOut ? "timeout" : "aborted";
      stopped.cause = error;
      throw stopped;
    }
    throw error;
  } finally {
    clearTimeout(timer);
    if (externalSignal) externalSignal.removeEventListener("abort", onExternalAbort);
  }
}

// === GLICO ASSISTANT ===
// Every Glico call is inline (background): the page shows its own busy and error states, and media uploads have their own cancel button.
const GLICO_BACKGROUND = { background: true };
let glicoCsrf = null;

export function resetGlicoCsrf() {
  glicoCsrf = null;
}

export function fetchGlicoCapabilities(locale) {
  const query = new URLSearchParams({ locale });
  return requestJson(`/api/glico/capabilities?${query}`, GLICO_BACKGROUND);
}

async function glicoCsrfToken() {
  if (!glicoCsrf) glicoCsrf = (await requestJson("/api/glico/csrf", GLICO_BACKGROUND)).token;
  return glicoCsrf;
}

// The CSRF token is bound to the session cookie. A rejected token (new login, rotated session) is refetched and the
// request is retried once; csrf_failed is refused before anything executes, so the retry cannot duplicate an effect.
async function glicoMutation(path, payload, { method = "POST", signal } = {}) {
  const send = async () => requestJson(path, {
    ...GLICO_BACKGROUND,
    method,
    signal,
    headers: { "X-MyGlico-CSRF": await glicoCsrfToken() },
    body: JSON.stringify(payload)
  });
  try {
    return await send();
  } catch (error) {
    if (error?.status === 403 && error.detail === "csrf_failed") {
      resetGlicoCsrf();
      return send();
    }
    throw error;
  }
}

export function createGlicoConversation(locale, client_request_id) {
  return glicoMutation("/api/glico/conversations", { locale, client_request_id });
}

export function createGlicoCollaborationProposal(conversationId, payload) {
  return glicoMutation(`/api/glico/conversations/${encodeURIComponent(conversationId)}/collaboration-proposals`, payload);
}

export function fetchGlicoConversation(id) {
  return requestJson(`/api/glico/conversations/${encodeURIComponent(id)}`, GLICO_BACKGROUND);
}

export function updateGlicoContext(id, payload) {
  return glicoMutation(`/api/glico/conversations/${encodeURIComponent(id)}/context`, payload, { method: "PATCH" });
}

export function sendGlicoMessage(id, payload, { signal } = {}) {
  return glicoMutation(`/api/glico/conversations/${encodeURIComponent(id)}/messages`, payload, { signal });
}

export function editGlicoProposal(id, payload) {
  return glicoMutation(`/api/glico/proposals/${encodeURIComponent(id)}`, payload, { method: "PATCH" });
}

export function confirmGlicoProposal(id, payload) {
  return glicoMutation(`/api/glico/proposals/${encodeURIComponent(id)}/confirm`, payload);
}

export function cancelGlicoProposal(id, version) {
  return glicoMutation(`/api/glico/proposals/${encodeURIComponent(id)}/cancel`, { version });
}

// Photo/audio go as one raw application/octet-stream body (never multipart). The gateway reads the context and the
// request id from headers; the media is not echoed back and the caller drops its reference once this settles.
export async function extractGlicoMedia(id, kind, blob, { contextVersion, clientRequestId, signal }) {
  const send = async () => requestJson(`/api/glico/conversations/${encodeURIComponent(id)}/extract/${kind}`, {
    ...GLICO_BACKGROUND,
    timeout: kind === "audio" ? 55000 : 45000,
    method: "POST",
    signal,
    headers: {
      "Content-Type": "application/octet-stream",
      "X-MyGlico-CSRF": await glicoCsrfToken(),
      "X-Glico-Context-Version": String(contextVersion),
      "X-Glico-Request-Id": clientRequestId
    },
    body: blob
  });
  try {
    return await send();
  } catch (error) {
    if (error?.status === 403 && error.detail === "csrf_failed") {
      resetGlicoCsrf();
      return send();
    }
    throw error;
  }
}

// === INTEGRATION TOKENS ===
// Personal tokens for agents/MCP clients; managed with the browser session
// plus the same CSRF scheme as Glico. The plaintext token is returned once.
let integrationCsrf = null;

export function resetIntegrationCsrf() {
  integrationCsrf = null;
}

async function integrationCsrfToken() {
  if (!integrationCsrf) {
    integrationCsrf = (await requestJson("/api/integration/csrf", { background: true })).token;
  }
  return integrationCsrf;
}

async function integrationMutation(path, payload = {}) {
  const send = async () => requestJson(path, {
    method: "POST",
    headers: { "X-MyGlico-CSRF": await integrationCsrfToken() },
    body: JSON.stringify(payload)
  });
  try {
    return await send();
  } catch (error) {
    if (error?.status === 403 && error.detail === "csrf_failed") {
      resetIntegrationCsrf();
      return send();
    }
    throw error;
  }
}

export function fetchIntegrationTokens() {
  return requestJson("/api/integration/tokens", { background: true });
}
export function createIntegrationToken(payload) {
  return integrationMutation("/api/integration/tokens", payload);
}
export function revokeIntegrationToken(id) {
  return integrationMutation(`/api/integration/tokens/${encodeURIComponent(id)}/revoke`);
}
export function fetchConnectStatus(code) {
  return requestJson(`/api/integration/connect/status?code=${encodeURIComponent(code || "")}`, { background: true });
}
export function activateConnectCode(code) {
  return integrationMutation("/api/integration/connect/activate", { code });
}
