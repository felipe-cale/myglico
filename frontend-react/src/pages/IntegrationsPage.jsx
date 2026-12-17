import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { fetchIntegrationTokens, revokeIntegrationToken } from "../api";
import ConfirmDialog from "../components/ConfirmDialog";
import StateBlock from "../components/StateBlock";
import { useAuth } from "../contexts/AuthContext";
import useDocumentTitle from "../hooks/useDocumentTitle";

function formatDate(value, locale) {
  if (!value) return null;
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return null;
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium" }).format(parsed);
}

function mapRevokeError(t, error) {
  const detail = error?.detail;
  if (detail === "patient_only") return t("integrations.patientOnly");
  if (detail === "token_not_found") return t("integrations.errors.notFound");
  if (error?.status === 429 || detail === "rate_limited") return t("integrations.errors.rateLimited");
  return t("integrations.errors.revokeFailed");
}

export default function IntegrationsPage() {
  const { t, i18n } = useTranslation();
  const { session } = useAuth();
  useDocumentTitle(t("documentTitle.integrations"));

  const [tokens, setTokens] = useState(null);
  const [loadError, setLoadError] = useState(false);
  const [revokeTarget, setRevokeTarget] = useState(null);
  const [revoking, setRevoking] = useState(false);
  const [revokeError, setRevokeError] = useState("");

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

  async function handleRevoke() {
    if (!revokeTarget) return;
    setRevoking(true);
    setRevokeError("");
    try {
      await revokeIntegrationToken(revokeTarget.id);
      setRevokeTarget(null);
      await load();
    } catch (error) {
      setRevokeError(mapRevokeError(t, error));
    } finally {
      setRevoking(false);
    }
  }

  return (
    <div className="react-page">
      <section className="react-panel react-panel--wide">
        <div className="react-panel__header">
          <div className="react-panel__header-copy">
            <h1>{t("integrations.title")}</h1>
            <p>{t("integrations.intro")}</p>
          </div>
          <Link to="/assistant/whatsapp" className="react-button react-button--ghost">
            {t("integrations.connectNewCta")}
          </Link>
        </div>

        <p className="react-integrations__hint">
          {t("integrations.connectNewHint")}
        </p>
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
                  <span className={`react-status-chip react-status-chip--${token.status}`}>
                    {t(`integrations.status.${token.status}`)}
                  </span>
                </div>
                <div className="react-integrations__item-meta">
                  <span>
                    {t("integrations.list.createdAt", {
                      date: formatDate(token.created_at, i18n.language) || t("common.dash")
                    })}
                  </span>
                  <span>
                    {token.expires_at
                      ? t("integrations.list.expiresAt", {
                          date: formatDate(token.expires_at, i18n.language) || t("common.dash")
                        })
                      : t("integrations.list.noExpiry")}
                  </span>
                  {token.last_used_at ? (
                    <span>
                      {t("integrations.list.lastUsedAt", {
                        date: formatDate(token.last_used_at, i18n.language)
                      })}
                    </span>
                  ) : null}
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
