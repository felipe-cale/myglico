import test, { before, after } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import * as esbuild from "esbuild";
import {
  createIntegrationTokensController,
  markTokenRevoked
} from "../src/hooks/integrationTokensLogic.js";

const ROOT = path.resolve(import.meta.dirname, "..");

let tmpDir;
let hookMod;

before(async () => {
  tmpDir = fs.mkdtempSync(path.join(ROOT, "node_modules", ".tmp-tokens-test-"));
  const entryPath = path.join(tmpDir, "entry.js");
  fs.writeFileSync(
    entryPath,
    `
      export {
        default as useIntegrationTokens,
        formatIntegrationDate,
        mapIntegrationRevokeError
      } from "${path.join(ROOT, "src", "hooks", "useIntegrationTokens.js")}";
    `
  );

  const mockPlugin = {
    name: "integration-tokens-test-mocks",
    setup(build) {
      build.onResolve({ filter: /^react$/ }, () => ({ path: "mock-react", namespace: "mock" }));
      build.onResolve({ filter: /^react-i18next$/ }, () => ({ path: "mock-i18n", namespace: "mock" }));
      build.onResolve({ filter: /\.\.\/api$/ }, () => ({ path: "mock-api", namespace: "mock" }));

      build.onLoad({ filter: /^mock-react$/, namespace: "mock" }, () => ({
        contents: `
          export function useState(init) {
            return globalThis.__TOKEN_HOOK_HARNESS__.useState(init);
          }
          export function useRef(init) {
            return globalThis.__TOKEN_HOOK_HARNESS__.useRef(init);
          }
          export function useEffect(fn, deps) {
            return globalThis.__TOKEN_HOOK_HARNESS__.useEffect(fn, deps);
          }
        `,
        loader: "js"
      }));

      build.onLoad({ filter: /^mock-i18n$/, namespace: "mock" }, () => ({
        contents: `
          export function useTranslation() {
            return { t: (key) => key };
          }
        `,
        loader: "js"
      }));

      build.onLoad({ filter: /^mock-api$/, namespace: "mock" }, () => ({
        contents: `
          export function fetchIntegrationTokens(...args) {
            return globalThis.__TOKEN_HOOK_HARNESS__.fetchIntegrationTokens(...args);
          }
          export function revokeIntegrationToken(...args) {
            return globalThis.__TOKEN_HOOK_HARNESS__.revokeIntegrationToken(...args);
          }
        `,
        loader: "js"
      }));
    }
  };

  const outFile = path.join(tmpDir, "bundle.mjs");
  await esbuild.build({
    entryPoints: [entryPath],
    outfile: outFile,
    bundle: true,
    format: "esm",
    platform: "node",
    plugins: [mockPlugin]
  });

  hookMod = await import(pathToFileURL(outFile).href);
});

after(() => {
  delete globalThis.__TOKEN_HOOK_HARNESS__;
  if (tmpDir) {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

function createHookRunner(hookFn, { fetchIntegrationTokens, revokeIntegrationToken = async () => {} }) {
  const states = [];
  const refs = [];
  const effects = [];
  let stateIdx = 0;
  let refIdx = 0;
  let effectIdx = 0;
  let currentResult;

  globalThis.__TOKEN_HOOK_HARNESS__ = {
    useState(init) {
      const idx = stateIdx++;
      if (!(idx in states)) {
        states[idx] = typeof init === "function" ? init() : init;
      }
      const setter = (next) => {
        states[idx] = typeof next === "function" ? next(states[idx]) : next;
      };
      return [states[idx], setter];
    },
    useRef(init) {
      const idx = refIdx++;
      if (!(idx in refs)) {
        refs[idx] = { current: init };
      }
      return refs[idx];
    },
    useEffect(fn, deps) {
      const idx = effectIdx++;
      const prev = effects[idx];
      const changed =
        !prev ||
        !deps ||
        !prev.deps ||
        deps.length !== prev.deps.length ||
        deps.some((dep, i) => !Object.is(dep, prev.deps[i]));
      effects[idx] = { fn, deps, changed, cleanup: prev?.cleanup };
    },
    fetchIntegrationTokens,
    revokeIntegrationToken
  };

  function render(props) {
    stateIdx = 0;
    refIdx = 0;
    effectIdx = 0;
    currentResult = hookFn(props);
    for (const effect of effects) {
      if (effect.changed) {
        effect.cleanup?.();
        effect.cleanup = effect.fn();
        effect.changed = false;
      }
    }
    return currentResult;
  }

  function unmount() {
    for (const effect of effects) {
      effect.cleanup?.();
      effect.cleanup = undefined;
    }
  }

  return { render, unmount };
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

test("markTokenRevoked updates only the matching token status to revoked", () => {
  const input = [
    { id: "tok-1", name: "Muse WhatsApp", status: "active" },
    { id: "tok-2", name: "Other", status: "active" }
  ];
  const output = markTokenRevoked(input, "tok-1");
  assert.equal(output[0].status, "revoked");
  assert.equal(output[1].status, "active");
  assert.equal(input[0].status, "active");
});

test("controller loads tokens, handles loadError, and recovers on retry", async () => {
  let shouldFail = true;
  const controller = createIntegrationTokensController({
    fetchTokens: async () => {
      if (shouldFail) throw new Error("network");
      return { tokens: [{ id: "tok-1", name: "Muse WhatsApp", status: "active" }] };
    },
    revokeToken: async () => {},
    mapError: () => "error"
  });

  controller.setEnabled(true);
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(controller.getState().loadError, true);
  assert.equal(controller.getState().loading, false);
  assert.equal(controller.getState().tokens, null);

  shouldFail = false;
  await controller.load();
  assert.equal(controller.getState().loadError, false);
  assert.equal(controller.getState().loading, false);
  assert.equal(controller.getState().tokens.length, 1);
});

test("controller clears state on setEnabled(false) and ignores stale in-flight load", async () => {
  const pendingLoad = deferred();
  const controller = createIntegrationTokensController({
    fetchTokens: () => pendingLoad.promise,
    revokeToken: async () => {},
    mapError: () => "error"
  });

  controller.setEnabled(true);
  assert.equal(controller.getState().loading, true);

  controller.setEnabled(false);
  assert.deepEqual(controller.getState(), {
    tokens: null,
    loading: false,
    loadError: false,
    revokeTarget: null,
    revoking: false,
    revokeError: "",
    lastRevoked: null
  });

  pendingLoad.resolve({ tokens: [{ id: "tok-1", name: "Muse WhatsApp", status: "active" }] });
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(controller.getState().tokens, null);
});

test("controller ignores stale responses after dispose and across overlapping loads", async () => {
  const firstLoad = deferred();
  const secondLoad = deferred();
  let call = 0;

  const controller = createIntegrationTokensController({
    fetchTokens: () => (++call === 1 ? firstLoad.promise : secondLoad.promise),
    revokeToken: async () => {},
    mapError: () => "error"
  });

  controller.setEnabled(true);
  const p2 = controller.load();

  secondLoad.resolve({ tokens: [{ id: "tok-2", name: "Fresh", status: "active" }] });
  await p2;
  firstLoad.resolve({ tokens: [{ id: "tok-1", name: "Stale", status: "active" }] });
  await new Promise((r) => setTimeout(r, 0));

  assert.equal(controller.getState().tokens[0].id, "tok-2");

  const thirdLoad = deferred();
  call = 0;
  const disposedController = createIntegrationTokensController({
    fetchTokens: () => thirdLoad.promise,
    revokeToken: async () => {},
    mapError: () => "error"
  });
  disposedController.setEnabled(true);
  disposedController.dispose();
  thirdLoad.resolve({ tokens: [{ id: "tok-3", name: "After unmount", status: "active" }] });
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(disposedController.getState().tokens, null);
});

test("controller updates tokens locally on revoke even when reload fails, and blocks closeRevoke while revoking", async () => {
  let failReload = false;
  const revokePending = deferred();

  const controller = createIntegrationTokensController({
    fetchTokens: async () => {
      if (failReload) throw new Error("reload failed");
      return { tokens: [{ id: "tok-1", name: "Muse WhatsApp", status: "active" }] };
    },
    revokeToken: () => revokePending.promise,
    mapError: () => "revoke error"
  });

  controller.setEnabled(true);
  await new Promise((r) => setTimeout(r, 0));

  const target = controller.getState().tokens[0];
  controller.openRevoke(target);
  assert.equal(controller.getState().revokeTarget.id, "tok-1");

  failReload = true;
  const revokePromise = controller.handleRevoke();
  assert.equal(controller.getState().revoking, true);

  controller.closeRevoke();
  assert.equal(controller.getState().revokeTarget.id, "tok-1", "closeRevoke must not close modal while revoking");

  revokePending.resolve();
  await revokePromise;

  assert.equal(controller.getState().revoking, false);
  assert.equal(controller.getState().revokeTarget, null);
  assert.equal(controller.getState().tokens[0].status, "revoked");
  assert.equal(controller.getState().lastRevoked.name, "Muse WhatsApp");
  assert.equal(controller.getState().loadError, true);
});

test("useIntegrationTokens separates mount/dispose from enabled effect and clears state when enabled turns false", async () => {
  const pendingLoad = deferred();
  let fetchCalls = 0;

  const runner = createHookRunner(hookMod.useIntegrationTokens, {
    fetchIntegrationTokens: () => {
      fetchCalls += 1;
      if (fetchCalls === 1) {
        return Promise.resolve({
          tokens: [{ id: "tok-1", name: "Muse WhatsApp", status: "active" }]
        });
      }
      return pendingLoad.promise;
    }
  });

  let result = runner.render({ enabled: true });
  assert.equal(result.loading, true);

  await new Promise((r) => setTimeout(r, 0));
  result = runner.render({ enabled: true });
  assert.equal(result.loading, false);
  assert.equal(result.tokens.length, 1);

  result.openRevoke(result.tokens[0]);
  result.load();
  result = runner.render({ enabled: true });
  assert.equal(result.loading, true);
  assert.equal(result.revokeTarget.id, "tok-1");

  runner.render({ enabled: false });
  result = runner.render({ enabled: false });
  assert.equal(result.tokens, null);
  assert.equal(result.loading, false);
  assert.equal(result.loadError, false);
  assert.equal(result.revokeTarget, null);
  assert.equal(result.revokeError, "");
  assert.equal(result.lastRevoked, null);

  pendingLoad.resolve({ tokens: [{ id: "tok-stale", name: "Stale", status: "active" }] });
  await new Promise((r) => setTimeout(r, 0));
  result = runner.render({ enabled: false });
  assert.equal(result.tokens, null);
  assert.equal(result.loading, false);

  runner.unmount();
});

test("controller handles StrictMode dispose -> mount -> setEnabled(true) without leaking stale load", async () => {
  const firstLoad = deferred();
  const secondLoad = deferred();
  let call = 0;

  const controller = createIntegrationTokensController({
    fetchTokens: () => (++call === 1 ? firstLoad.promise : secondLoad.promise),
    revokeToken: async () => {},
    mapError: () => "error"
  });

  controller.mount();
  controller.setEnabled(true);
  assert.equal(controller.getState().loading, true);

  controller.dispose();
  controller.mount();
  controller.setEnabled(true);

  firstLoad.resolve({ tokens: [{ id: "tok-1", name: "Pre-dispose", status: "active" }] });
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(controller.getState().tokens, null);

  secondLoad.resolve({ tokens: [{ id: "tok-2", name: "Post-remount", status: "active" }] });
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(controller.getState().tokens.length, 1);
  assert.equal(controller.getState().tokens[0].id, "tok-2");
  assert.equal(controller.getState().loading, false);
});

test("formatIntegrationDate handles empty, invalid, and valid ISO dates", () => {
  const { formatIntegrationDate } = hookMod;
  assert.equal(formatIntegrationDate(null, "en-US"), null);
  assert.equal(formatIntegrationDate(undefined, "pt-BR"), null);
  assert.equal(formatIntegrationDate("", "es"), null);
  assert.equal(formatIntegrationDate("not-a-date", "en-US"), null);

  const iso = "2026-04-15T12:00:00Z";
  for (const locale of ["pt-BR", "en-US", "es"]) {
    const expected = new Intl.DateTimeFormat(locale, { dateStyle: "medium" }).format(new Date(iso));
    assert.equal(formatIntegrationDate(iso, locale), expected);
  }
});

test("mapIntegrationRevokeError maps known error details and status codes", () => {
  const { mapIntegrationRevokeError } = hookMod;
  const t = (key) => key;

  assert.equal(mapIntegrationRevokeError(t, { detail: "patient_only" }), "integrations.patientOnly");
  assert.equal(mapIntegrationRevokeError(t, { detail: "token_not_found" }), "integrations.errors.notFound");
  assert.equal(mapIntegrationRevokeError(t, { status: 429 }), "integrations.errors.rateLimited");
  assert.equal(mapIntegrationRevokeError(t, { detail: "rate_limited" }), "integrations.errors.rateLimited");
  assert.equal(mapIntegrationRevokeError(t, { detail: "unknown" }), "integrations.errors.revokeFailed");
  assert.equal(mapIntegrationRevokeError(t, null), "integrations.errors.revokeFailed");
});
