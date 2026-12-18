import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { activateConnectCode, fetchConnectStatus, logout } from "../api";
import { useAuth } from "../contexts/AuthContext";
import useDocumentTitle from "../hooks/useDocumentTitle";
import { CheckIcon } from "../components/Icons";

const assetUrl = (path) => `${import.meta.env.BASE_URL}${path}`;

function mapActivateError(t, error) {
  const detail = error?.detail;
  if (detail === "patient_only") {
    return t("connect.errors.doctorAccount");
  }
  if (detail === "token_limit_reached") {
    return t("connect.errors.limitReached");
  }
  if (detail === "expired_activation_code") {
    return t("connect.errors.expired");
  }
  if (detail === "activation_code_already_used") {
    return t("connect.errors.alreadyUsed");
  }
  if (detail === "invalid_activation_code") {
    return t("connect.errors.invalid");
  }
  if (error?.status === 429 || detail === "rate_limited") {
    return t("connect.errors.rateLimited");
  }
  return t("connect.errors.generic");
}

export default function ConnectAssistantPage() {
  const { t } = useTranslation();
  const { session, refreshSession, loading: authLoading } = useAuth();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const code = searchParams.get("code") || "";
  useDocumentTitle(t("documentTitle.connect"));

  const [statusData, setStatusData] = useState(null);
  const [loadingStatus, setLoadingStatus] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [activateError, setActivateError] = useState("");
  const [activated, setActivated] = useState(false);
  const submittingRef = useRef(false);
  const isAuthenticatedRef = useRef(Boolean(session?.authenticated));
  isAuthenticatedRef.current = Boolean(session?.authenticated);
  const refreshSessionRef = useRef(refreshSession);
  refreshSessionRef.current = refreshSession;

  const loadStatus = useCallback(async () => {
    if (!code) {
      setStatusData({ valid: false, status: "invalid", authenticated: isAuthenticatedRef.current });
      setLoadingStatus(false);
      return;
    }
    setLoadingStatus(true);
    setLoadFailed(false);
    try {
      const data = await fetchConnectStatus(code);
      if (data?.authenticated === false && isAuthenticatedRef.current) {
        await refreshSessionRef.current();
      }
      setStatusData(data);
    } catch {
      setLoadFailed(true);
    } finally {
      setLoadingStatus(false);
    }
  }, [code]);

  useEffect(() => {
    if (!authLoading) {
      loadStatus();
    }
  }, [authLoading, loadStatus]);

  async function handleActivate() {
    if (submittingRef.current || !code) return;
    submittingRef.current = true;
    setSubmitting(true);
    setActivateError("");
    try {
      await activateConnectCode(code);
      setActivated(true);
      window.history.replaceState(window.history.state, "", window.location.pathname);
    } catch (error) {
      if (error?.status === 401) {
        setStatusData({ valid: true, status: "needs_login", authenticated: false });
        setActivateError(t("connect.errors.sessionExpired"));
        await refreshSessionRef.current();
      } else {
        setActivateError(mapActivateError(t, error));
      }
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  }

  async function handleSwitchAccount() {
    try {
      await logout();
    } catch {
      // ignore if session already ended
    }
    await refreshSession();
    navigate(loginUrl);
  }

  const nextTarget = `/connect?code=${encodeURIComponent(code)}`;
  const loginUrl = `/login?next=${encodeURIComponent(nextTarget)}`;
  const registerUrl = `/register?next=${encodeURIComponent(nextTarget)}`;

  const status = statusData?.status;
  const isLoading = authLoading || loadingStatus;

  return (
    <div className="react-page lp wa-page">
      <section className="wa-hero" aria-labelledby="connect-hero-heading">
        <div className="wa-hero__copy">
          <h1 id="connect-hero-heading">{t("connect.title")}</h1>
          <p className="wa-hero__body">{t("connect.subtitle")}</p>
        </div>
        <div className="wa-hero__art">
          <img
            className="wa-hero__image"
            src={assetUrl("img/glico-muse-parceria.svg")}
            alt={t("whatsappAssistant.heroImageAlt")}
            width="1000"
            height="667"
            loading="eager"
            decoding="async"
          />
        </div>
      </section>

      <section className="lp-feature wa-start" aria-live="polite">
        {isLoading ? (
          <div className="react-panel" aria-busy="true">
            <p>{t("connect.loading")}</p>
          </div>
        ) : loadFailed ? (
          <div className="react-panel">
            <h2>{t("connect.loadErrorTitle")}</h2>
            <p>{t("connect.loadErrorBody")}</p>
            <div className="lp-actions">
              <button type="button" className="lp-button lp-button--primary" onClick={loadStatus}>
                {t("connect.retry")}
              </button>
            </div>
          </div>
        ) : activated ? (
          <div className="react-panel">
            <div className="react-panel__header">
              <div className="react-panel__header-copy">
                <h2>{t("connect.success.title")}</h2>
                <p>{t("connect.success.body")}</p>
              </div>
            </div>
            <p className="wa-reassurance">{t("connect.success.nextStep")}</p>
            <div className="lp-actions">
              <Link to="/assistant/whatsapp" className="lp-button lp-button--secondary">
                {t("connect.success.manageLink")}
              </Link>
              <Link to="/dashboard" className="lp-button lp-button--primary">
                {t("connect.success.dashboardLink")}
              </Link>
            </div>
          </div>
        ) : status === "invalid" || status === "expired" || status === "already_used" ? (
          <div className="react-panel">
            <h2>
              {status === "expired"
                ? t("connect.invalid.expiredTitle")
                : status === "already_used"
                  ? t("connect.invalid.usedTitle")
                  : t("connect.invalid.invalidTitle")}
            </h2>
            <p>
              {status === "expired"
                ? t("connect.invalid.expiredBody")
                : status === "already_used"
                  ? t("connect.invalid.usedBody")
                  : t("connect.invalid.invalidBody")}
            </p>
            <div className="lp-actions">
              <Link to="/assistant/whatsapp" className="lp-button lp-button--secondary">
                {t("connect.invalid.assistantPageLink")}
              </Link>
            </div>
          </div>
        ) : status === "needs_login" ? (
          <div className="react-panel">
            <h2>{t("connect.loginRequired.title")}</h2>
            <p>{t("connect.loginRequired.body")}</p>
            {activateError && (
              <p className="react-form-message is-error" role="alert">
                {activateError}
              </p>
            )}
            <div className="lp-actions">
              <Link to={loginUrl} className="lp-button lp-button--primary">
                {t("connect.loginRequired.loginButton")}
              </Link>
              <Link to={registerUrl} className="lp-button lp-button--secondary">
                {t("connect.loginRequired.registerButton")}
              </Link>
            </div>
          </div>
        ) : status === "doctor_not_allowed" ? (
          <div className="react-panel">
            <h2>{t("connect.blocked.title")}</h2>
            <p>{t("connect.errors.doctorAccount")}</p>
            <div className="lp-actions">
              <button
                type="button"
                className="lp-button lp-button--primary"
                onClick={handleSwitchAccount}
              >
                {t("connect.blocked.switchAccount")}
              </button>
              <Link to="/dashboard" className="lp-button lp-button--secondary">
                {t("connect.success.dashboardLink")}
              </Link>
            </div>
          </div>
        ) : (
          <div className="react-panel">
            <div className="react-panel__header">
              <div className="react-panel__header-copy">
                <h2>
                  {statusData?.patient_name
                    ? t("connect.ready.titleWithName", { name: statusData.patient_name })
                    : t("connect.ready.title")}
                </h2>
                <p>{t("connect.ready.intro")}</p>
              </div>
            </div>

            <ul className="wa-capabilities">
              <li className="wa-capability">
                <CheckIcon size={18} />
                <span>{t("connect.ready.canWrite")}</span>
              </li>
              <li className="wa-capability">
                <CheckIcon size={18} />
                <span>{t("connect.ready.canRead")}</span>
              </li>
              <li className="wa-capability">
                <CheckIcon size={18} />
                <span>{t("connect.ready.canReport")}</span>
              </li>
            </ul>

            <p className="wa-reassurance">{t("connect.ready.validityNote")}</p>

            <p className="react-form-message is-error" role="note">
              {t("connect.ready.phishingWarning")}
            </p>

            {activateError && (
              <p className="react-form-message is-error" role="alert">
                {activateError}
              </p>
            )}

            <div className="lp-actions">
              <button
                type="button"
                className="lp-button lp-button--primary"
                onClick={handleActivate}
                disabled={submitting}
                aria-busy={submitting}
              >
                {submitting ? t("connect.ready.connecting") : t("connect.ready.connectButton")}
              </button>
            </div>
          </div>
        )}
      </section>
    </div>
  );
}
