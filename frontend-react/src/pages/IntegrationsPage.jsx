import { useEffect, useRef } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import ConnectedAccessList from "../components/ConnectedAccessList";
import StateBlock from "../components/StateBlock";
import { useAuth } from "../contexts/AuthContext";
import useDocumentTitle from "../hooks/useDocumentTitle";
import useIntegrationTokens from "../hooks/useIntegrationTokens";

export default function IntegrationsPage() {
  const { t } = useTranslation();
  const { session } = useAuth();
  const listHeadingRef = useRef(null);
  const handledRevokeSeqRef = useRef(0);
  useDocumentTitle(t("documentTitle.integrations"));

  const isPatient = Boolean(session?.patient?.id);
  const {
    tokens,
    loadError,
    revokeTarget,
    revoking,
    revokeError,
    lastRevoked,
    load,
    openRevoke,
    closeRevoke,
    handleRevoke
  } = useIntegrationTokens({ enabled: isPatient });

  useEffect(() => {
    if (!lastRevoked?.seq || lastRevoked.seq === handledRevokeSeqRef.current) return;
    handledRevokeSeqRef.current = lastRevoked.seq;
    const frameId = window.requestAnimationFrame(() => {
      listHeadingRef.current?.focus();
    });
    return () => window.cancelAnimationFrame(frameId);
  }, [lastRevoked]);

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

      <span className="react-wa__sr-status" role="status" aria-live="polite">
        {lastRevoked ? t("integrations.revoke.successAnnouncement", { name: lastRevoked.name }) : ""}
      </span>

      <section className="react-panel react-panel--wide">
        <div className="react-panel__header">
          <div className="react-panel__header-copy">
            <h2 ref={listHeadingRef} tabIndex={-1}>{t("integrations.list.title")}</h2>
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
          <ConnectedAccessList
            tokens={tokens}
            showFullMeta
            revokeTarget={revokeTarget}
            revoking={revoking}
            revokeError={revokeError}
            onRevokeRequest={openRevoke}
            onRevokeConfirm={handleRevoke}
            onRevokeCancel={closeRevoke}
          />
        )}
      </section>
    </div>
  );
}
