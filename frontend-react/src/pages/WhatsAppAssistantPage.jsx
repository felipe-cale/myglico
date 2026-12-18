import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useAuth } from "../contexts/AuthContext";
import useDocumentTitle from "../hooks/useDocumentTitle";
import useIntegrationTokens from "../hooks/useIntegrationTokens";
import ConnectedAccessList from "../components/ConnectedAccessList";
import StateBlock from "../components/StateBlock";
import { CameraIcon, MicIcon } from "../components/GlicoIcons";
import { ChartLineIcon, CheckIcon, ChevronDownIcon, CopyIcon } from "../components/Icons";
import { buildSkillInstallUrl } from "../utils/skillUrl";
import { preferredScrollBehavior } from "../hooks/usePrefersReducedMotion";

const assetUrl = (path) => `${import.meta.env.BASE_URL}${path}`;
const STEP_KEYS = ["copyPrompt", "sendToMuse", "followMuse"];
const CAPABILITY_KEYS = ["photo", "voiceText", "history", "report"];
const EXAMPLE_KEYS = ["photo", "text", "report"];
const SECURITY_KEYS = ["confirmBeforeSave", "patientOnly", "disconnectAnytime"];
const FAQ_KEYS = ["doctorUse", "hiLo", "units", "installFallback"];

function ShieldIcon() {
  return (
    <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" strokeWidth="1.85" strokeLinecap="round" strokeLinejoin="round">
      <path d="M12 3.5l7 2.6v5.4c0 4.3-2.9 7.6-7 9-4.1-1.4-7-4.7-7-9V6.1z" />
      <path d="M9 12l2.1 2.1L15.2 10" />
    </svg>
  );
}

function PdfIcon() {
  return (
    <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" strokeWidth="1.85" strokeLinecap="round" strokeLinejoin="round">
      <path d="M7 3.5h7l4 4V19a1.5 1.5 0 0 1-1.5 1.5h-9A1.5 1.5 0 0 1 6 19V5A1.5 1.5 0 0 1 7 3.5z" />
      <path d="M14 3.5V8h4M9 13h6M9 16.5h4" />
    </svg>
  );
}

function ShieldAlertIcon() {
  return (
    <svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" strokeWidth="1.85" strokeLinecap="round" strokeLinejoin="round">
      <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
      <line x1="12" y1="8" x2="12" y2="12" />
      <line x1="12" y1="16" x2="12.01" y2="16" />
    </svg>
  );
}

function CapabilityIcon({ itemKey }) {
  if (itemKey === "photo") return <CameraIcon size={20} />;
  if (itemKey === "voiceText") return <MicIcon size={20} />;
  if (itemKey === "history") return <ChartLineIcon size={20} />;
  return <PdfIcon />;
}

export default function WhatsAppAssistantPage() {
  const { t } = useTranslation();
  const { session } = useAuth();
  const [copied, setCopied] = useState(false);
  const promptInputRef = useRef(null);
  const promptHeadingRef = useRef(null);
  const connectedHeadingRef = useRef(null);
  const copyTimeoutRef = useRef(null);
  const handledRevokeSeqRef = useRef(0);
  useDocumentTitle(t("documentTitle.whatsappAssistant"));

  const isPatient = Boolean(session?.patient?.id);
  const glicoEnabled = Boolean(session?.glicoEnabled);
  const {
    tokens,
    loading,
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
  const activeTokens = (tokens || []).filter((token) => token.status === "active");
  const hasActiveAccess = isPatient && activeTokens.length > 0;
  const isTokensLoading = isPatient && !loadError && (loading || tokens === null);
  const installGuideUrl = buildSkillInstallUrl(
    typeof window !== "undefined" ? window.location.origin : ""
  );
  const promptMessage = t("whatsappAssistant.prompt.message", { url: installGuideUrl });

  useEffect(() => () => {
    if (copyTimeoutRef.current) {
      window.clearTimeout(copyTimeoutRef.current);
    }
  }, []);

  useEffect(() => {
    if (!lastRevoked?.seq || lastRevoked.seq === handledRevokeSeqRef.current) return;
    handledRevokeSeqRef.current = lastRevoked.seq;
    const frameId = window.requestAnimationFrame(() => {
      connectedHeadingRef.current?.focus();
    });
    return () => window.cancelAnimationFrame(frameId);
  }, [lastRevoked]);

  function scrollToSection(event, sectionId, headingRef) {
    event.preventDefault();
    const target = document.getElementById(sectionId);
    target?.scrollIntoView({ behavior: preferredScrollBehavior(), block: "start" });
    if (typeof window !== "undefined" && window.history?.replaceState) {
      window.history.replaceState(null, "", `#${sectionId}`);
    }
    window.requestAnimationFrame(() => {
      headingRef.current?.focus({ preventScroll: true });
    });
  }

  async function copyPrompt() {
    try {
      await navigator.clipboard.writeText(promptMessage);
      setCopied(true);
      if (copyTimeoutRef.current) {
        window.clearTimeout(copyTimeoutRef.current);
      }
      copyTimeoutRef.current = window.setTimeout(() => {
        setCopied(false);
      }, 2600);
    } catch {
      setCopied(false);
      promptInputRef.current?.focus();
      promptInputRef.current?.select();
    }
  }

  return (
    <div className="react-page lp wa-page">
      <section className="wa-hero" aria-labelledby="wa-hero-heading">
        <div className="wa-hero__copy">
          <h1 id="wa-hero-heading">{t("whatsappAssistant.title")}</h1>
          <p className="wa-hero__body">{t("whatsappAssistant.subtitle")}</p>
          {hasActiveAccess ? (
            <p className="wa-hero__status">
              <CheckIcon size={16} />
              <span>{t("whatsappAssistant.connectedAccess.heroBadge")}</span>
            </p>
          ) : null}
          {isPatient ? (
            <div className="lp-actions lp-actions--on-dark">
              <a
                href="#wa-start"
                className="lp-button lp-button--primary"
                onClick={(event) => scrollToSection(event, "wa-start", promptHeadingRef)}
              >
                {t("whatsappAssistant.heroCta")}
              </a>
              <a
                href="#wa-connected"
                className="lp-button lp-button--secondary"
                onClick={(event) => scrollToSection(event, "wa-connected", connectedHeadingRef)}
              >
                {t("whatsappAssistant.connectedAccess.heroCta")}
              </a>
            </div>
          ) : null}
          <p className="wa-hero__note">
            <ShieldIcon />
            <span>{t("whatsappAssistant.heroNote")}</span>
          </p>
        </div>

        <div className="wa-hero__art">
          <img
            className="wa-hero__image"
            src={assetUrl("img/glico-muse-parceria.svg")}
            alt={t("whatsappAssistant.heroImageAlt")}
            width="1000"
            height="667"
            loading="eager"
            fetchPriority="high"
            decoding="async"
          />
        </div>
      </section>

      <span className="react-wa__sr-status" role="status" aria-live="polite">
        {lastRevoked ? t("integrations.revoke.successAnnouncement", { name: lastRevoked.name }) : ""}
      </span>

      {isPatient ? (
        <section
          id="wa-connected"
          className={`lp-feature wa-connected${isTokensLoading ? " wa-connected--loading" : ""}`}
          aria-labelledby="wa-connected-heading"
          aria-busy={isTokensLoading ? "true" : undefined}
        >
          <div className="wa-section-head">
            <h2 id="wa-connected-heading" ref={connectedHeadingRef} tabIndex={-1}>
              {t("whatsappAssistant.connectedAccess.title")}
            </h2>
            {hasActiveAccess ? (
              <p>{t("whatsappAssistant.connectedAccess.description")}</p>
            ) : null}
          </div>
          {loadError ? (
            <StateBlock tone="danger" title={t("integrations.list.loadError")}>
              <button type="button" className="react-button react-button--ghost" onClick={load}>
                {t("common.retry")}
              </button>
            </StateBlock>
          ) : isTokensLoading ? (
            <p className="wa-connected__status" role="status">
              {t("whatsappAssistant.connectedAccess.loading")}
            </p>
          ) : hasActiveAccess ? (
            <ConnectedAccessList
              tokens={activeTokens}
              showFullMeta={false}
              revokeTarget={revokeTarget}
              revoking={revoking}
              revokeError={revokeError}
              onRevokeRequest={openRevoke}
              onRevokeConfirm={handleRevoke}
              onRevokeCancel={closeRevoke}
            />
          ) : (
            <StateBlock
              tone="neutral"
              title={t("whatsappAssistant.connectedAccess.emptyTitle")}
              description={t("whatsappAssistant.connectedAccess.emptyDescription")}
            >
              <a
                href="#wa-start"
                className="react-button react-button--ghost"
                onClick={(event) => scrollToSection(event, "wa-start", promptHeadingRef)}
              >
                {t("whatsappAssistant.connectedAccess.emptyCta")}
              </a>
            </StateBlock>
          )}
        </section>
      ) : null}

      {isPatient ? (
        <section id="wa-start" className="lp-feature wa-start" aria-labelledby="wa-prompt-heading">
          <div className="wa-section-head">
            <h2 id="wa-prompt-heading" ref={promptHeadingRef} tabIndex={-1}>
              {t("whatsappAssistant.prompt.title")}
            </h2>
            <p>{t("whatsappAssistant.prompt.description")}</p>
          </div>

          <ol className="wa-steps">
            {STEP_KEYS.map((key, index) => (
              <li key={key} className="wa-step">
                <span className="wa-step__num" aria-hidden="true">
                  {index + 1}
                </span>
                <div className="wa-step__body">
                  <h3>{t(`whatsappAssistant.steps.items.${key}.title`)}</h3>
                  <p>{t(`whatsappAssistant.steps.items.${key}.body`)}</p>
                </div>
              </li>
            ))}
          </ol>

          <div className="wa-prompt-box">
            <textarea
              ref={promptInputRef}
              className="wa-prompt-input"
              value={promptMessage}
              readOnly
              rows={3}
              aria-label={t("whatsappAssistant.prompt.textareaLabel")}
              onFocus={(event) => event.target.select()}
              onClick={(event) => event.target.select()}
            />
            <div className="wa-prompt-actions">
              <button type="button" className="lp-button lp-button--primary wa-copy-btn" onClick={copyPrompt}>
                {copied ? <CheckIcon size={18} /> : <CopyIcon size={18} />}
                <span>{copied ? t("whatsappAssistant.prompt.copied") : t("whatsappAssistant.prompt.copy")}</span>
              </button>
              <span className="wa-prompt-hint">{t("whatsappAssistant.prompt.hint")}</span>
              <span className="react-wa__sr-status" role="status" aria-live="polite">
                {copied ? t("whatsappAssistant.prompt.copiedFeedback") : ""}
              </span>
            </div>
            <p className="wa-reassurance">{t("whatsappAssistant.prompt.reassurance")}</p>
          </div>
        </section>
      ) : (
        <div className="wa-notice" role="note">
          <p>{t("whatsappAssistant.patientOnlyNote")}</p>
        </div>
      )}

      <section className="lp-feature lp-feature--glico wa-showcase" aria-labelledby="wa-what-is-heading">
        <div className="lp-feature__copy">
          <h2 id="wa-what-is-heading">{t("whatsappAssistant.whatIs.title")}</h2>
          <p>{t("whatsappAssistant.whatIs.description")}</p>

          <ul className="wa-capabilities">
            {CAPABILITY_KEYS.map((key) => (
              <li key={key} className="wa-capability">
                <span className="wa-capability__icon" aria-hidden="true">
                  <CapabilityIcon itemKey={key} />
                </span>
                <div>
                  <h3>{t(`whatsappAssistant.whatIs.items.${key}.title`)}</h3>
                  <p>{t(`whatsappAssistant.whatIs.items.${key}.body`)}</p>
                </div>
              </li>
            ))}
          </ul>

          <p className="wa-confirmation-note">
            <CheckIcon size={18} />
            <span>{t("whatsappAssistant.whatIs.confirmationNote")}</span>
          </p>
        </div>

        <div className="wa-chat" role="region" aria-label={t("whatsappAssistant.examples.chatAriaLabel")}>
          <div className="wa-chat__header">
            <h3>{t("whatsappAssistant.examples.title")}</h3>
            <p>{t("whatsappAssistant.examples.description")}</p>
          </div>
          <div className="wa-chat__list">
            {EXAMPLE_KEYS.map((key) => (
              <div key={key} className="wa-exchange">
                <span className="wa-exchange__tag">{t(`whatsappAssistant.examples.${key}.tag`)}</span>
                <div className="wa-bubble wa-bubble--user">
                  <span className="wa-bubble__author">{t("whatsappAssistant.examples.userLabel")}</span>
                  <p>{t(`whatsappAssistant.examples.${key}.user`)}</p>
                </div>
                <div className="wa-bubble wa-bubble--assistant">
                  <span className="wa-bubble__author">{t("whatsappAssistant.examples.assistantLabel")}</span>
                  <p>{t(`whatsappAssistant.examples.${key}.assistant`)}</p>
                </div>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="lp-feature wa-security" aria-labelledby="wa-security-heading">
        <div className="wa-security__lead">
          <h2 id="wa-security-heading">{t("whatsappAssistant.security.title")}</h2>
          <p>{t("whatsappAssistant.security.description")}</p>

          <div className="wa-warning" role="note">
            <span className="wa-warning__icon" aria-hidden="true">
              <ShieldAlertIcon />
            </span>
            <div>
              <h3>{t("whatsappAssistant.security.neverShareTitle")}</h3>
              <p>{t("whatsappAssistant.security.neverShareBody")}</p>
            </div>
          </div>
        </div>

        <ul className="wa-security__list">
          {SECURITY_KEYS.map((key) => (
            <li key={key} className="wa-security__item">
              <h3>{t(`whatsappAssistant.security.items.${key}.title`)}</h3>
              <p>{t(`whatsappAssistant.security.items.${key}.body`)}</p>
            </li>
          ))}
        </ul>
      </section>

      <section className="lp-feature wa-faq" aria-labelledby="wa-faq-heading">
        <div className="wa-section-head">
          <h2 id="wa-faq-heading">{t("whatsappAssistant.faq.title")}</h2>
          <p>{t("whatsappAssistant.faq.description")}</p>
        </div>

        <div className="react-wa__faq-list">
          {FAQ_KEYS.map((key) => (
            <details key={key} className="react-disclosure react-wa__faq-item">
              <summary>
                <span>{t(`whatsappAssistant.faq.items.${key}.question`)}</span>
                <ChevronDownIcon size={20} />
              </summary>
              <p className="react-wa__faq-answer">{t(`whatsappAssistant.faq.items.${key}.answer`)}</p>
            </details>
          ))}
        </div>

        {glicoEnabled ? (
          <p className="react-wa__glico-diff">{t("whatsappAssistant.glicoDiffNote")}</p>
        ) : null}
      </section>
    </div>
  );
}
