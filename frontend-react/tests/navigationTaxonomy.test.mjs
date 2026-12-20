import test, { before, after } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { Writable } from "node:stream";
import { pathToFileURL } from "node:url";
import * as esbuild from "esbuild";
import React from "react";
import { renderToPipeableStream, renderToStaticMarkup } from "react-dom/server";
import { StaticRouter } from "react-router-dom/server.js";
import { I18nextProvider } from "react-i18next";

const ROOT = path.resolve(import.meta.dirname, "..");

let tmpDir;
let mod;

function resetTestState(overrides = {}) {
  globalThis.__MYGLICO_TEST_STATE__ = {
    session: {
      authenticated: true,
      glicoEnabled: true,
      patient: { id: 42 },
      account: { roles: ["patient"] }
    },
    authLoading: false,
    tokens: [],
    loading: false,
    loadError: false,
    revokeTarget: null,
    revoking: false,
    revokeError: "",
    lastRevoked: null,
    ...overrides
  };
}

before(async () => {
  tmpDir = fs.mkdtempSync(path.join(ROOT, "node_modules", ".tmp-nav-test-"));
  const entryPath = path.join(tmpDir, "entry.js");
  fs.writeFileSync(
    entryPath,
    `
      import "../src/i18n.js";
      export { default as i18n } from "../src/i18n.js";
      export { default as AppShell } from "../src/components/AppShell.jsx";
      export { default as ConnectedAccessList } from "../src/components/ConnectedAccessList.jsx";
      export { default as WhatsAppAssistantPage } from "../src/pages/WhatsAppAssistantPage.jsx";
      export { default as IntegrationsPage } from "../src/pages/IntegrationsPage.jsx";
      export { default as App } from "../src/App.jsx";
    `.replaceAll("../src/", path.join(ROOT, "src") + "/")
  );

  const mockPlugin = {
    name: "myglico-test-mocks",
    setup(build) {
      build.onResolve({ filter: /contexts\/AuthContext(\.jsx)?$/ }, () => ({
        path: "mock-auth",
        namespace: "mock"
      }));
      build.onLoad({ filter: /^mock-auth$/, namespace: "mock" }, () => ({
        contents: `
          import React from "react";
          export function AuthProvider({ children }) {
            return React.createElement(React.Fragment, null, children);
          }
          export function useAuth() {
            const state = globalThis.__MYGLICO_TEST_STATE__ || {};
            return {
              session: state.session,
              loading: Boolean(state.authLoading),
              refreshSession: async () => state.session
            };
          }
        `,
        loader: "js"
      }));

      build.onResolve({ filter: /components\/GlobalLoading(\.jsx)?$/ }, () => ({
        path: "mock-global-loading",
        namespace: "mock"
      }));
      build.onLoad({ filter: /^mock-global-loading$/, namespace: "mock" }, () => ({
        contents: `export default function GlobalLoading() { return null; }`,
        loader: "js"
      }));

      build.onResolve({ filter: /hooks\/useIntegrationTokens(\.js)?$/ }, () => ({
        path: "mock-integration-tokens",
        namespace: "mock"
      }));
      build.onLoad({ filter: /^mock-integration-tokens$/, namespace: "mock" }, () => ({
        contents: `
          export function formatIntegrationDate(value, locale) {
            if (!value) return null;
            const parsed = new Date(value);
            if (Number.isNaN(parsed.getTime())) return null;
            return new Intl.DateTimeFormat(locale, { dateStyle: "medium" }).format(parsed);
          }
          export default function useIntegrationTokens({ enabled = true } = {}) {
            const state = globalThis.__MYGLICO_TEST_STATE__ || {};
            return {
              tokens: enabled ? (state.tokens ?? null) : null,
              loading: enabled ? Boolean(state.loading) : false,
              loadError: enabled ? Boolean(state.loadError) : false,
              revokeTarget: enabled ? (state.revokeTarget ?? null) : null,
              revoking: enabled ? Boolean(state.revoking) : false,
              revokeError: enabled ? (state.revokeError ?? "") : "",
              lastRevoked: enabled ? (state.lastRevoked ?? null) : null,
              load: async () => {},
              openRevoke: () => {},
              closeRevoke: () => {},
              handleRevoke: async () => {}
            };
          }
        `,
        loader: "js"
      }));
    }
  };

  await esbuild.build({
    entryPoints: [entryPath],
    bundle: true,
    splitting: true,
    outdir: tmpDir,
    entryNames: "bundle",
    chunkNames: "chunk-[name]-[hash]",
    format: "esm",
    platform: "node",
    jsx: "automatic",
    external: ["react", "react-dom", "react-router-dom", "i18next", "react-i18next"],
    define: {
      "import.meta.env.BASE_URL": '"/"'
    },
    plugins: [mockPlugin]
  });

  mod = await import(pathToFileURL(path.join(tmpDir, "bundle.js")).href);
});

after(() => {
  if (tmpDir) fs.rmSync(tmpDir, { recursive: true, force: true });
  delete globalThis.__MYGLICO_TEST_STATE__;
});

function renderWithRouter(element, url = "/dashboard", lang = "pt-BR") {
  mod.i18n.changeLanguage(lang);
  return renderToStaticMarkup(
    React.createElement(
      I18nextProvider,
      { i18n: mod.i18n },
      React.createElement(StaticRouter, { location: url }, element)
    )
  );
}

async function renderStreamWithRouter(element, url = "/dashboard", lang = "pt-BR") {
  mod.i18n.changeLanguage(lang);
  return new Promise((resolve, reject) => {
    const chunks = [];
    const writable = new Writable({
      write(chunk, _enc, cb) {
        chunks.push(Buffer.from(chunk));
        cb();
      }
    });
    const stream = renderToPipeableStream(
      React.createElement(
        I18nextProvider,
        { i18n: mod.i18n },
        React.createElement(StaticRouter, { location: url }, element)
      ),
      {
        onAllReady() {
          stream.pipe(writable);
        },
        onError(error) {
          reject(error);
        }
      }
    );
    writable.on("finish", () => {
      resolve(Buffer.concat(chunks).toString("utf8"));
    });
  });
}

function extractNavLabels(html, navClass) {
  const navMatch = html.match(new RegExp(`<nav class="${navClass}"[^>]*>([\\s\\S]*?)</nav>`));
  assert.ok(navMatch, `Expected <nav class="${navClass}"> in rendered HTML`);
  const links = [...navMatch[1].matchAll(/<a [^>]*>([\s\S]*?)<\/a>/g)];
  return links.map((m) => m[1].replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim());
}

test("patient menu renders new labels in exact flat order on desktop and mobile", () => {
  resetTestState({
    session: {
      authenticated: true,
      glicoEnabled: true,
      patient: { id: 42 },
      account: { roles: ["patient"] }
    }
  });

  const html = renderWithRouter(React.createElement(mod.AppShell, null, React.createElement("div")), "/dashboard", "pt-BR");
  const expected = ["Início", "Minhas leituras", "Assistente Glico", "Muse no WhatsApp", "Meus esclarecimentos"];

  assert.deepEqual(extractNavLabels(html, "react-nav"), expected);
  assert.deepEqual(extractNavLabels(html, "react-drawer__nav"), expected);
  assert.ok(!html.includes("Assistentes conectados"));
});

test("doctor menu renders doctor items only, without patient items", () => {
  resetTestState({
    session: {
      authenticated: true,
      glicoEnabled: true,
      patient: null,
      account: { roles: ["doctor"] }
    }
  });

  const html = renderWithRouter(React.createElement(mod.AppShell, null, React.createElement("div")), "/dashboard", "pt-BR");
  const expected = ["Pacientes", "Assistente Glico", "Questionamentos"];

  assert.deepEqual(extractNavLabels(html, "react-nav"), expected);
  assert.deepEqual(extractNavLabels(html, "react-drawer__nav"), expected);
  assert.ok(!html.includes("Minhas leituras"));
  assert.ok(!html.includes("Muse no WhatsApp"));
  assert.ok(!html.includes("Assistentes conectados"));
});

test("menu renders unread messages badge and accessible label when messages_unread > 0", () => {
  resetTestState({
    session: {
      authenticated: true,
      glicoEnabled: true,
      patient: { id: 42 },
      account: { roles: ["patient"] }
    }
  });

  const html = renderWithRouter(
    React.createElement(
      mod.AppShell,
      { initialUnread: { notifications_unread: 0, messages_unread: 3 } },
      React.createElement("div")
    ),
    "/dashboard",
    "pt-BR"
  );

  assert.ok(html.includes('class="react-badge react-badge--count"'));
  assert.ok(html.includes(">3<"));
  assert.ok(html.includes('aria-label="Meus esclarecimentos, 3 mensagens não lidas"'));
});

test("menu hides Assistente Glico without orphan items when glicoEnabled is false", () => {
  resetTestState({
    session: {
      authenticated: true,
      glicoEnabled: false,
      patient: { id: 42 },
      account: { roles: ["patient"] }
    }
  });

  const patientHtml = renderWithRouter(React.createElement(mod.AppShell, null, React.createElement("div")), "/dashboard", "pt-BR");
  assert.deepEqual(extractNavLabels(patientHtml, "react-nav"), [
    "Início",
    "Minhas leituras",
    "Muse no WhatsApp",
    "Meus esclarecimentos"
  ]);

  resetTestState({
    session: {
      authenticated: true,
      glicoEnabled: false,
      patient: null,
      account: { roles: ["doctor"] }
    }
  });

  const doctorHtml = renderWithRouter(React.createElement(mod.AppShell, null, React.createElement("div")), "/dashboard", "pt-BR");
  assert.deepEqual(extractNavLabels(doctorHtml, "react-nav"), ["Pacientes", "Questionamentos"]);
});

test("unauthenticated mobile drawer shows login and register without desktop duplication or visible Menu title", () => {
  resetTestState({
    session: {
      authenticated: false
    }
  });

  const html = renderWithRouter(React.createElement(mod.AppShell, null, React.createElement("div")), "/", "pt-BR");
  assert.deepEqual(extractNavLabels(html, "react-nav"), []);
  assert.deepEqual(extractNavLabels(html, "react-drawer__nav"), ["Entrar", "Criar conta"]);

  const drawerNavMatch = html.match(/<nav class="react-drawer__nav"[^>]*>([\s\S]*?)<\/nav>/);
  assert.ok(drawerNavMatch);
  assert.ok(drawerNavMatch[1].includes('href="/login"'));
  assert.ok(drawerNavMatch[1].includes('href="/register"'));
  assert.ok(drawerNavMatch[1].includes('class="react-button react-button--compact react-button--block"'));
  assert.ok(drawerNavMatch[1].includes('class="react-button react-button--ghost react-button--compact react-button--block"'));
  assert.ok(!drawerNavMatch[1].includes("react-drawer__link"));

  const drawerHeaderMatch = html.match(/<div class="react-drawer__header">([\s\S]*?)<\/div>/);
  assert.ok(drawerHeaderMatch);
  assert.ok(!drawerHeaderMatch[1].includes("<strong>"));
  assert.ok(drawerHeaderMatch[1].includes('class="react-drawer__close"'));
  assert.ok(html.includes('aria-label="Menu"'));

  const loginHtml = renderWithRouter(React.createElement(mod.AppShell, null, React.createElement("div")), "/login", "en-US");
  assert.deepEqual(extractNavLabels(loginHtml, "react-drawer__nav"), ["Sign In", "Create Account"]);
  assert.ok(loginHtml.includes('class="react-button react-button--compact react-button--block active" href="/login"') || loginHtml.includes('href="/login" aria-current="page"'));
});

test("WhatsApp page without active access renders hero access link, empty connected section, and start prompt", () => {
  resetTestState({
    session: {
      authenticated: true,
      glicoEnabled: true,
      patient: { id: 42 },
      account: { roles: ["patient"] }
    },
    tokens: []
  });

  const html = renderWithRouter(React.createElement(mod.WhatsAppAssistantPage), "/assistant/whatsapp", "pt-BR");
  assert.ok(html.includes('href="#wa-start"'), "Hero CTA points to starter prompt");
  assert.ok(html.includes('href="#wa-connected"'), "Hero secondary CTA points to connected access section");
  assert.ok(html.includes("Meus acessos conectados"), "Hero secondary CTA uses layperson label");
  assert.ok(html.includes('id="wa-connected"'), "Destination #wa-connected section exists when empty");
  assert.ok(html.includes("Nenhum acesso conectado no momento"), "Empty state title is rendered");
  assert.ok(html.includes("Conectar pelo WhatsApp"), "Empty state includes path to connect");
  assert.ok(html.includes('id="wa-start"'), "Commercial starter prompt section renders");
});

test("WhatsApp page renders loading state with aria-busy and keeps hero access CTA before tokens arrive", () => {
  resetTestState({
    tokens: null,
    loading: true,
    loadError: false
  });

  const html = renderWithRouter(React.createElement(mod.WhatsAppAssistantPage), "/assistant/whatsapp", "pt-BR");
  assert.ok(html.includes('href="#wa-connected"'), "Loading must not hide hero access CTA");
  assert.ok(html.includes("Meus acessos conectados"));
  assert.ok(html.includes('id="wa-connected"'));
  assert.ok(html.includes('aria-busy="true"'));
  assert.ok(html.includes("Verificando acessos conectados"));
});

test("WhatsApp page renders error state with retry button when loadError is true", () => {
  resetTestState({
    tokens: null,
    loading: false,
    loadError: true
  });

  const html = renderWithRouter(React.createElement(mod.WhatsAppAssistantPage), "/assistant/whatsapp", "pt-BR");
  assert.ok(html.includes('href="#wa-connected"'));
  assert.ok(html.includes('id="wa-connected"'));
  assert.ok(html.includes("Não foi possível carregar seus assistentes conectados."));
  assert.ok(html.includes("Tentar novamente"));
});

test("WhatsApp page with active access renders hero signal, both hero CTAs, aria-label and card above wa-start", () => {
  resetTestState({
    session: {
      authenticated: true,
      glicoEnabled: true,
      patient: { id: 42 },
      account: { roles: ["patient"] }
    },
    tokens: [
      {
        id: "tok-1",
        name: "Muse WhatsApp",
        status: "active",
        created_at: "2026-12-01T10:00:00Z",
        expires_at: "2027-03-01T10:00:00Z"
      },
      {
        id: "tok-2",
        name: "Old Assistant",
        status: "revoked",
        created_at: "2026-10-01T10:00:00Z",
        expires_at: "2027-01-01T10:00:00Z"
      }
    ]
  });

  const html = renderWithRouter(React.createElement(mod.WhatsAppAssistantPage), "/assistant/whatsapp", "pt-BR");
  const connectedIdx = html.indexOf('id="wa-connected"');
  const startIdx = html.indexOf('id="wa-start"');

  assert.ok(connectedIdx !== -1, "Expected id=wa-connected section");
  assert.ok(startIdx !== -1, "Expected wa-start section");
  assert.ok(connectedIdx < startIdx, "Acessos conectados should appear above wa-start");
  assert.ok(!html.includes("wa-hero__status"), "Hero status pill should not be rendered");
  assert.ok(html.includes('href="#wa-start"'), "Hero primary CTA should point to #wa-start");
  assert.ok(html.includes('href="#wa-connected"'), "Hero secondary CTA should point to #wa-connected");
  assert.ok(html.includes("Meus acessos conectados"));
  assert.ok(html.includes("Muse WhatsApp"));
  assert.ok(html.includes("Vale até"));
  assert.ok(html.includes('aria-label="Desconectar Muse WhatsApp"'));
  assert.ok(!html.includes("Old Assistant"), "Revoked tokens should not appear in active card");
});

test("WhatsApp page for unauthenticated visitor renders commercial page without access button or connected section", () => {
  resetTestState({
    session: null,
    tokens: []
  });

  const html = renderWithRouter(React.createElement(mod.WhatsAppAssistantPage), "/assistant/whatsapp", "pt-BR");
  assert.ok(!html.includes('href="#wa-connected"'), "Visitor must not see connected access button");
  assert.ok(!html.includes("Meus acessos conectados"), "Visitor must not see connected access label");
  assert.ok(!html.includes('id="wa-connected"'), "Visitor must not see connected access section");
  assert.ok(!html.includes('href="#wa-start"'), "Visitor must not see patient-only hero CTA");
  assert.ok(html.includes("wa-showcase"), "Commercial showcase remains visible");
});

test("WhatsApp page for doctor renders patient-only notice without access button, connected section or start prompt", () => {
  resetTestState({
    session: {
      authenticated: true,
      glicoEnabled: true,
      patient: null,
      account: { roles: ["doctor"] }
    },
    tokens: [
      { id: "tok-1", name: "Muse WhatsApp", status: "active" }
    ]
  });

  const html = renderWithRouter(React.createElement(mod.WhatsAppAssistantPage), "/assistant/whatsapp", "pt-BR");
  assert.ok(html.includes("disponível apenas para contas de paciente"));
  assert.ok(!html.includes('href="#wa-connected"'));
  assert.ok(!html.includes("Meus acessos conectados"));
  assert.ok(!html.includes('id="wa-connected"'));
  assert.ok(!html.includes('id="wa-start"'));
  assert.ok(!html.includes('href="#wa-start"'));
});

test("WhatsApp page renders connected access CTA and destination anchor in all three locales", () => {
  resetTestState({
    session: {
      authenticated: true,
      glicoEnabled: true,
      patient: { id: 42 },
      account: { roles: ["patient"] }
    },
    tokens: []
  });

  const expectedByLocale = {
    "pt-BR": "Meus acessos conectados",
    "en-US": "My connected access",
    es: "Mis accesos conectados"
  };

  for (const [locale, label] of Object.entries(expectedByLocale)) {
    const html = renderWithRouter(React.createElement(mod.WhatsAppAssistantPage), "/assistant/whatsapp", locale);
    assert.ok(html.includes(label), `Expected "${label}" in ${locale}`);
    assert.ok(html.includes('href="#wa-connected"'), `Expected #wa-connected link in ${locale}`);
    assert.ok(html.includes('id="wa-connected"'), `Expected #wa-connected anchor target in ${locale}`);
  }
});

test("ConnectedAccessList renders revocation ConfirmDialog and locks controls while revoking", () => {
  const token = {
    id: "tok-1",
    name: "Muse WhatsApp",
    status: "active",
    created_at: "2026-12-01T10:00:00Z",
    expires_at: "2027-03-01T10:00:00Z"
  };

  const openHtml = renderWithRouter(
    React.createElement(mod.ConnectedAccessList, {
      tokens: [token],
      revokeTarget: token,
      revoking: false,
      revokeError: "",
      onRevokeRequest: () => {},
      onRevokeConfirm: () => {},
      onRevokeCancel: () => {}
    }),
    "/assistant/whatsapp",
    "pt-BR"
  );
  assert.ok(openHtml.includes('role="dialog"'));
  assert.ok(openHtml.includes("Desconectar assistente"));
  assert.ok(openHtml.includes("Muse WhatsApp"));

  const busyHtml = renderWithRouter(
    React.createElement(mod.ConnectedAccessList, {
      tokens: [token],
      revokeTarget: token,
      revoking: true,
      revokeError: "",
      onRevokeRequest: () => {},
      onRevokeConfirm: () => {},
      onRevokeCancel: () => {}
    }),
    "/assistant/whatsapp",
    "pt-BR"
  );
  assert.ok(busyHtml.includes("Desconectando…"));
  assert.match(busyHtml, /<button[^>]*class="react-dialog__close"[^>]*disabled=""/);
  assert.match(busyHtml, /<button[^>]*class="react-button react-button--ghost"[^>]*disabled=""/);
  assert.match(busyHtml, /<button[^>]*class="react-button react-button--danger-solid"[^>]*disabled=""/);
});

test("Integrations route (/integrations) resolves through App router and renders IntegrationsPage", async () => {
  resetTestState({
    session: {
      authenticated: true,
      glicoEnabled: true,
      patient: { id: 42 },
      account: { roles: ["patient"] }
    },
    tokens: [],
    loading: false,
    loadError: false
  });

  const html = await renderStreamWithRouter(React.createElement(mod.App), "/integrations", "pt-BR");
  assert.ok(html.includes("Acessos conectados"), "App router must render IntegrationsPage title");
  assert.ok(html.includes("Seus assistentes"), "App router must render IntegrationsPage list section");

  resetTestState({
    tokens: null,
    loadError: true
  });
  const errorHtml = renderWithRouter(React.createElement(mod.IntegrationsPage), "/integrations", "pt-BR");
  assert.ok(errorHtml.includes("Não foi possível carregar seus assistentes conectados."));
  assert.ok(errorHtml.includes("Tentar novamente"));
});

test("ConnectAssistantPage post-connection link points to Muse on WhatsApp page", () => {
  const source = fs.readFileSync(path.join(ROOT, "src/pages/ConnectAssistantPage.jsx"), "utf8");
  assert.ok(source.includes('to="/assistant/whatsapp"'));
  assert.ok(!source.includes('to="/integrations"'));
});

test("all three locales share identical keys, expected navigation labels, and no token jargon", () => {
  function collectKeys(obj, prefix = "") {
    const out = [];
    for (const [k, v] of Object.entries(obj)) {
      const p = prefix ? `${prefix}.${k}` : k;
      if (v && typeof v === "object" && !Array.isArray(v)) out.push(...collectKeys(v, p));
      else out.push(p);
    }
    return out;
  }

  const pt = JSON.parse(fs.readFileSync(path.join(ROOT, "src/locales/pt-BR.json"), "utf8"));
  const en = JSON.parse(fs.readFileSync(path.join(ROOT, "src/locales/en-US.json"), "utf8"));
  const es = JSON.parse(fs.readFileSync(path.join(ROOT, "src/locales/es.json"), "utf8"));

  assert.deepEqual(collectKeys(pt).sort(), collectKeys(en).sort());
  assert.deepEqual(collectKeys(pt).sort(), collectKeys(es).sort());

  assert.equal(pt.appShell.nav.patientHome, "Início");
  assert.equal(en.appShell.nav.patientHome, "Home");
  assert.equal(es.appShell.nav.patientHome, "Inicio");

  assert.equal(pt.appShell.nav.doctorHome, "Pacientes");
  assert.equal(en.appShell.nav.doctorHome, "Patients");
  assert.equal(es.appShell.nav.doctorHome, "Pacientes");

  assert.equal(pt.appShell.nav.myPanel, "Minhas leituras");
  assert.equal(en.appShell.nav.myPanel, "My readings");
  assert.equal(es.appShell.nav.myPanel, "Mis lecturas");

  assert.equal(pt.appShell.nav.assistant, "Assistente Glico");
  assert.equal(en.appShell.nav.assistant, "Glico Assistant");
  assert.equal(es.appShell.nav.assistant, "Asistente Glico");

  assert.equal(pt.appShell.nav.whatsappAssistant, "Muse no WhatsApp");
  assert.equal(en.appShell.nav.whatsappAssistant, "Muse on WhatsApp");
  assert.equal(es.appShell.nav.whatsappAssistant, "Muse en WhatsApp");

  assert.equal(pt.whatsappAssistant.connectedAccess.title, "Acessos conectados");
  assert.equal(en.whatsappAssistant.connectedAccess.title, "Connected access");
  assert.equal(es.whatsappAssistant.connectedAccess.title, "Accesos conectados");

  assert.equal(pt.whatsappAssistant.connectedAccess.heroCta, "Meus acessos conectados");
  assert.equal(en.whatsappAssistant.connectedAccess.heroCta, "My connected access");
  assert.equal(es.whatsappAssistant.connectedAccess.heroCta, "Mis accesos conectados");

  assert.ok(!/tokens?/i.test(en.connect.errors.limitReached), "en-US limitReached must avoid token jargon");
});
