import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  createIntegrationToken,
  fetchIntegrationTokens,
  revokeIntegrationToken
} from "../api";
import ConfirmDialog from "../components/ConfirmDialog";
import StateBlock from "../components/StateBlock";
import { useAuth } from "../contexts/AuthContext";
import useDocumentTitle from "../hooks/useDocumentTitle";

const SCOPES = ["glucose:write", "glucose:read", "report:read"];
const EXPIRY_OPTIONS = ["30", "90", "365", "never"];

function formatDate(value, locale) {
  if (!value) return null;
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return null;
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium" }).format(parsed);
}

export default function IntegrationsPage() {
  const { t, i18n } = useTranslation();
  const { session } = useAuth();
  useDocumentTitle(t("documentTitle.integrations"));

  const [tokens, setTokens] = useState(null);
  const [loadError, setLoadError] = useState(false);
  const [name, setName] = useState("");
  const [currentPassword, setCurrentPassword] = useState("");
  const [clientRequestId, setClientRequestId] = useState(() => crypto.randomUUID());
  const [scopes, setScopes] = useState(SCOPES);
  const [expiry, setExpiry] = useState("90");
  const [creating, setCreating] = useState(false);
  const [feedback, setFeedback] = useState(null);
  const [createdToken, setCreatedToken] = useState("");
  const [copied, setCopied] = useState(false);
  const [revokeTarget, setRevokeTarget] = useState(null);
  const [revoking, setRevoking] = useState(false);
  const [revokeError, setRevokeError] = useState("");
  const tokenInputRef = useRef(null);
  const creatingRef = useRef(false);

  const isPatient = Boolean(session?.patient?.id);

  const load = useCallback(async () => {
    setLoadError(false);
    try {
      const data = await fetchIntegrationTokens();
      setTokens(data.tokens || []);
    } catch {
      setLoadError(true);
    }
  }, []);

  useEffect(() => {
    if (isPatient) load();
  }, [isPatient, load]);

  if (!isPatient) {
    return (
      <div className="react-page">
        <section className="react-panel react-panel--wide">
          <h1>{t("integrations.title")}</h1>
          <p>{t("integrations.patientOnly")}</p>
        </section>
      </div>
    );
  }

  const toggleScope = (scope) => (event) => {
    setScopes((current) =>
      event.target.checked ? [...current, scope] : current.filter((item) => item !== scope)
    );
  };

  async function handleCreate(event) {
    event.preventDefault();
    if (creatingRef.current) return;
    setFeedback(null);
    setCreatedToken("");
    setCopied(false);
    if (!name.trim()) {
      setFeedback({ tone: "error", message: t("integrations.errors.nameRequired") });
      return;
    }
    if (!scopes.length) {
      setFeedback({ tone: "error", message: t("integrations.errors.scopeRequired") });
      return;
    }
    if (!currentPassword) {
      setFeedback({ tone: "error", message: t("integrations.errors.passwordRequired") });
      return;
    }
    creatingRef.current = true;
    setCreating(true);
    try {
      const result = await createIntegrationToken({
        name: name.trim(),
        current_password: currentPassword,
        client_request_id: clientRequestId,
        scopes: SCOPES.filter((scope) => scopes.includes(scope)),
        expires_in_days: expiry === "never" ? null : Number(expiry)
      });
      setCreatedToken(result.token);
      setName("");
      setClientRequestId(crypto.randomUUID());
      await load();
    } catch (error) {
      const message = error?.detail === "token_limit_reached"
        ? t("integrations.errors.limitReached")
        : error?.detail === "invalid_current_password"
          ? t("integrations.errors.invalidPassword")
          : error?.detail === "token_already_created"
            ? t("integrations.errors.alreadyCreated")
            : t("integrations.errors.createFailed");
      if (error?.detail === "token_already_created") {
        setClientRequestId(crypto.randomUUID());
        load();
      }
      setFeedback({ tone: "error", message });
    } finally {
      creatingRef.current = false;
      setCurrentPassword("");
      setCreating(false);
    }
  }

  async function copyToken() {
    try {
      await navigator.clipboard.writeText(createdToken);
      setCopied(true);
    } catch {
      tokenInputRef.current?.select();
    }
  }

  async function handleRevoke() {
    if (!revokeTarget) return;
    setRevoking(true);
    setRevokeError("");
    try {
      await revokeIntegrationToken(revokeTarget.id);
      setRevokeTarget(null);
      await load();
    } catch {
      setRevokeError(t("integrations.errors.revokeFailed"));
    } finally {
      setRevoking(false);
    }
  }

  const mcpSnippet = JSON.stringify(
    {
      mcpServers: {
        myglico: {
          url: `${window.location.origin}/api/mcp`,
          headers: { Authorization: "Bearer <token>" }
        }
      }
    },
    null,
    2
  );

  return (
    <div className="react-page">
      <section className="react-panel react-panel--wide">
        <div className="react-panel__header">
          <div className="react-panel__header-copy">
            <h1>{t("integrations.title")}</h1>
            <p>{t("integrations.intro")}</p>
          </div>
        </div>

        <form className="react-form" onSubmit={handleCreate}>
          <div className="react-form__row">
            <label className="react-field">
              <span>{t("integrations.form.name")}</span>
              <input
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder={t("integrations.form.namePlaceholder")}
                maxLength={80}
              />
            </label>
            <label className="react-select-field">
              <span>{t("integrations.form.expiry")}</span>
              <select value={expiry} onChange={(event) => setExpiry(event.target.value)}>
                {EXPIRY_OPTIONS.map((option) => (
                  <option key={option} value={option}>
                    {t(`integrations.form.expiryOptions.${option}`)}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <label className="react-field">
            <span>{t("integrations.form.currentPassword")}</span>
            <input
              type="password"
              value={currentPassword}
              onChange={(event) => setCurrentPassword(event.target.value)}
              autoComplete="current-password"
            />
            <small>{t("integrations.form.currentPasswordHint")}</small>
          </label>

          {expiry === "never" ? (
            <p className="react-form-message is-error" role="alert">
              {t("integrations.form.neverExpiryWarning")}
            </p>
          ) : null}

          <fieldset className="react-integrations__scopes">
            <legend>{t("integrations.form.scopes")}</legend>
            {SCOPES.map((scope) => (
              <label key={scope} className="react-check">
                <input
                  type="checkbox"
                  checked={scopes.includes(scope)}
                  onChange={toggleScope(scope)}
                />
                <span>
                  <code>{scope}</code>
                  {" — "}
                  {t(`integrations.scopes.${scope}`)}
                </span>
              </label>
            ))}
          </fieldset>

          {feedback ? (
            <p className={`react-form-message is-${feedback.tone}`} role="alert">
              {feedback.message}
            </p>
          ) : null}

          <div className="react-form__actions">
            <button type="submit" className="react-button" disabled={creating}>
              {creating ? t("integrations.form.creating") : t("integrations.form.create")}
            </button>
          </div>
        </form>

        {createdToken ? (
          <div className="react-integrations__created" role="status">
            <h2>{t("integrations.created.title")}</h2>
            <p>{t("integrations.created.warning")}</p>
            <div className="react-integrations__token-row">
              <input
                ref={tokenInputRef}
                className="react-integrations__token"
                value={createdToken}
                readOnly
                autoComplete="off"
                aria-label={t("integrations.created.tokenLabel")}
                onFocus={(event) => event.target.select()}
              />
              <button type="button" className="react-button react-button--ghost" onClick={copyToken}>
                {copied ? t("integrations.created.copied") : t("integrations.created.copy")}
              </button>
            </div>
          </div>
        ) : null}

        <div className="react-integrations__mcp">
          <h2>{t("integrations.mcp.title")}</h2>
          <p>{t("integrations.mcp.description")}</p>
          <pre className="react-integrations__snippet">{mcpSnippet}</pre>
        </div>
      </section>

      <section className="react-panel react-panel--wide">
        <div className="react-panel__header">
          <div className="react-panel__header-copy">
            <h2>{t("integrations.list.title")}</h2>
            <p>{t("integrations.list.description")}</p>
          </div>
        </div>

        {loadError ? (
          <StateBlock tone="danger" title={t("integrations.list.loadError")}>
            <button type="button" className="react-button react-button--ghost" onClick={load}>
              {t("common.retry")}
            </button>
          </StateBlock>
        ) : tokens === null ? (
          <p role="status">{t("common.loading")}</p>
        ) : tokens.length === 0 ? (
          <p>{t("integrations.list.empty")}</p>
        ) : (
          <ul className="react-integrations__list">
            {tokens.map((token) => (
              <li key={token.id} className="react-integrations__item">
                <div className="react-integrations__item-main">
                  <strong>{token.name}</strong>
                  <code>{token.token_prefix}…</code>
                  <span className={`react-status-chip react-status-chip--${token.status}`}>
                    {t(`integrations.status.${token.status}`)}
                  </span>
                </div>
                <div className="react-integrations__item-meta">
                  <span>{token.scopes.join(", ")}</span>
                  <span>
                    {t("integrations.list.createdAt", {
                      date: formatDate(token.created_at, i18n.language) || t("common.dash")
                    })}
                  </span>
                  <span>
                    {t("integrations.list.lastUsedAt", {
                      date: formatDate(token.last_used_at, i18n.language) || t("integrations.list.neverUsed")
                    })}
                  </span>
                  <span>
                    {token.expires_at
                      ? t("integrations.list.expiresAt", {
                          date: formatDate(token.expires_at, i18n.language) || t("common.dash")
                        })
                      : t("integrations.list.noExpiry")}
                  </span>
                </div>
                {token.status === "active" ? (
                  <button
                    type="button"
                    className="react-button react-button--danger"
                    onClick={() => {
                      setRevokeError("");
                      setRevokeTarget(token);
                    }}
                  >
                    {t("integrations.list.revoke")}
                  </button>
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </section>

      <ConfirmDialog
        open={Boolean(revokeTarget)}
        title={t("integrations.revoke.title")}
        description={t("integrations.revoke.description", { name: revokeTarget?.name || "" })}
        confirmLabel={revoking ? t("integrations.revoke.revoking") : t("integrations.revoke.confirm")}
        cancelLabel={t("common.cancelWaiting")}
        busy={revoking}
        error={revokeError}
        onConfirm={handleRevoke}
        onCancel={() => setRevokeTarget(null)}
      />
    </div>
  );
}
