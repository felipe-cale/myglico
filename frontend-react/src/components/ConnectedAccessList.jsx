import { useTranslation } from "react-i18next";
import ConfirmDialog from "./ConfirmDialog";
import { formatIntegrationDate } from "../hooks/useIntegrationTokens";

export default function ConnectedAccessList({
  tokens,
  showFullMeta = true,
  revokeTarget,
  revoking,
  revokeError,
  onRevokeRequest,
  onRevokeConfirm,
  onRevokeCancel
}) {
  const { t, i18n } = useTranslation();

  return (
    <>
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
              {showFullMeta ? (
                <span>
                  {t("integrations.list.createdAt", {
                    date: formatIntegrationDate(token.created_at, i18n.language) || t("common.dash")
                  })}
                </span>
              ) : null}
              <span>
                {token.expires_at
                  ? t("integrations.list.expiresAt", {
                      date: formatIntegrationDate(token.expires_at, i18n.language) || t("common.dash")
                    })
                  : t("integrations.list.noExpiry")}
              </span>
              {showFullMeta && token.last_used_at ? (
                <span>
                  {t("integrations.list.lastUsedAt", {
                    date: formatIntegrationDate(token.last_used_at, i18n.language)
                  })}
                </span>
              ) : null}
            </div>
            {token.status === "active" ? (
              <button
                type="button"
                className="react-button react-button--danger"
                aria-label={t("integrations.list.revokeAria", { name: token.name })}
                onClick={() => onRevokeRequest(token)}
              >
                {t("integrations.list.revoke")}
              </button>
            ) : null}
          </li>
        ))}
      </ul>

      <ConfirmDialog
        open={Boolean(revokeTarget)}
        title={t("integrations.revoke.title")}
        description={t("integrations.revoke.description", { name: revokeTarget?.name || "" })}
        confirmLabel={revoking ? t("integrations.revoke.revoking") : t("integrations.revoke.confirm")}
        cancelLabel={t("common.cancelWaiting")}
        busy={revoking}
        error={revokeError}
        onConfirm={onRevokeConfirm}
        onCancel={onRevokeCancel}
      />
    </>
  );
}
