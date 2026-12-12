import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useAuth } from "../contexts/AuthContext";
import useDocumentTitle from "../hooks/useDocumentTitle";

const INSTALL_GUIDE_URL = "https://raw.githubusercontent.com/felipe-cale/myglico/main/skills/myglico/INSTALL.md";
const CAPABILITY_KEYS = ["photo", "voiceText", "historyReport"];
const EXAMPLE_KEYS = ["photo", "text", "report"];
const STEP_KEYS = ["copyPrompt", "sendToMuse", "signIn", "createToken", "pasteToken"];
const SECURITY_KEYS = ["shownOnce", "minScopes", "confirmBeforeSave", "patientOnly"];
const FAQ_KEYS = ["installFallback", "doctorUse", "hiLo", "units", "expiredOrRevoked"];

function ChevronIcon() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <polyline points="6 9 12 15 18 9" />
    </svg>
  );
}

function ShieldAlertIcon() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
      <line x1="12" y1="8" x2="12" y2="12" />
      <line x1="12" y1="16" x2="12.01" y2="16" />
    </svg>
  );
}

export default function WhatsAppAssistantPage() {
  const { t } = useTranslation();
  const { session } = useAuth();
  const [copied, setCopied] = useState(false);
  const promptInputRef = useRef(null);
  const copyTimeoutRef = useRef(null);
  useDocumentTitle(t("documentTitle.whatsappAssistant"));

  const isPatient = Boolean(session?.patient?.id);
  const glicoEnabled = Boolean(session?.glicoEnabled);
  const promptMessage = t("whatsappAssistant.prompt.message", { url: INSTALL_GUIDE_URL });

  useEffect(() => () => {
    if (copyTimeoutRef.current) {
      window.clearTimeout(copyTimeoutRef.current);
    }
  }, []);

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
    <div className="react-page react-wa-page">
      <header className="react-page-header">
        <h1>{t("whatsappAssistant.title")}</h1>
        <p>{t("whatsappAssistant.subtitle")}</p>
        {isPatient || glicoEnabled ? (
          <div className="react-actions">
            {isPatient ? (
              <Link to="/integrations" className="react-button">
                {t("whatsappAssistant.ctaPrimary")}
              </Link>
            ) : null}
            {glicoEnabled ? (
              <Link to="/glico" className="react-button react-button--ghost">
                {t("whatsappAssistant.ctaSecondaryGlico")}
              </Link>
            ) : null}
          </div>
        ) : null}
      </header>

      {isPatient ? (
        <section className="react-panel react-panel--wide react-wa__prompt-panel" aria-labelledby="wa-prompt-heading">
          <div className="react-panel__header">
            <div className="react-panel__header-copy">
              <h2 id="wa-prompt-heading">{t("whatsappAssistant.prompt.title")}</h2>
              <p>{t("whatsappAssistant.prompt.description")}</p>
            </div>
          </div>

          <div className="react-wa__prompt-box">
            <textarea
              ref={promptInputRef}
              className="react-wa__prompt-input"
              value={promptMessage}
              readOnly
              rows={4}
              aria-label={t("whatsappAssistant.prompt.textareaLabel")}
              onFocus={(event) => event.target.select()}
              onClick={(event) => event.target.select()}
            />
            <div className="react-wa__prompt-actions">
              <button type="button" className="react-button" onClick={copyPrompt}>
                {copied ? t("whatsappAssistant.prompt.copied") : t("whatsappAssistant.prompt.copy")}
              </button>
              <span className="react-wa__prompt-hint">{t("whatsappAssistant.prompt.hint")}</span>
              <span className="react-wa__sr-status" role="status" aria-live="polite">
                {copied ? t("whatsappAssistant.prompt.copiedFeedback") : ""}
              </span>
            </div>
          </div>
        </section>
      ) : (
        <div className="react-wa__notice" role="note">
          <p>{t("whatsappAssistant.patientOnlyNote")}</p>
        </div>
      )}

      <section className="react-panel react-panel--wide" aria-labelledby="wa-what-is-heading">
        <div className="react-panel__header">
          <div className="react-panel__header-copy">
            <h2 id="wa-what-is-heading">{t("whatsappAssistant.whatIs.title")}</h2>
            <p>{t("whatsappAssistant.whatIs.description")}</p>
          </div>
        </div>

        <div className="react-wa__overview-grid">
          <div className="react-wa__capabilities">
            <ul className="react-wa__divider-list">
              {CAPABILITY_KEYS.map((key) => (
                <li key={key} className="react-wa__divider-item">
                  <h3>{t(`whatsappAssistant.whatIs.items.${key}.title`)}</h3>
                  <p>{t(`whatsappAssistant.whatIs.items.${key}.body`)}</p>
                </li>
              ))}
            </ul>
            <p className="react-wa__confirmation-note">{t("whatsappAssistant.whatIs.confirmationNote")}</p>
          </div>

          <div
            className="react-wa__chat"
            role="region"
            aria-label={t("whatsappAssistant.examples.chatAriaLabel")}
          >
            <div className="react-wa__chat-header">
              <strong>{t("whatsappAssistant.examples.title")}</strong>
              <span>{t("whatsappAssistant.examples.description")}</span>
            </div>
            <div className="react-wa__chat-list">
              {EXAMPLE_KEYS.map((key) => (
                <div key={key} className="react-wa__exchange">
                  <span className="react-wa__exchange-tag">
                    {t(`whatsappAssistant.examples.${key}.tag`)}
                  </span>
                  <div className="react-wa__bubble react-wa__bubble--user">
                    <span className="react-wa__bubble-author">{t("whatsappAssistant.examples.userLabel")}</span>
                    <p>{t(`whatsappAssistant.examples.${key}.user`)}</p>
                  </div>
                  <div className="react-wa__bubble react-wa__bubble--assistant">
                    <span className="react-wa__bubble-author">{t("whatsappAssistant.examples.assistantLabel")}</span>
                    <p>{t(`whatsappAssistant.examples.${key}.assistant`)}</p>
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      </section>

      <section className="react-panel react-panel--wide" aria-labelledby="wa-steps-heading">
        <div className="react-panel__header">
          <div className="react-panel__header-copy">
            <h2 id="wa-steps-heading">{t("whatsappAssistant.steps.title")}</h2>
            <p>{t("whatsappAssistant.steps.description")}</p>
          </div>
        </div>

        <ol className="react-wa__steps">
          {STEP_KEYS.map((key, index) => (
            <li key={key} className="react-wa__step">
              <span className="react-wa__step-num" aria-hidden="true">
                {index + 1}
              </span>
              <div className="react-wa__step-body">
                <h3>{t(`whatsappAssistant.steps.items.${key}.title`)}</h3>
                <p>{t(`whatsappAssistant.steps.items.${key}.body`)}</p>
                {key === "createToken" && isPatient ? (
                  <p className="react-wa__step-action">
                    <Link to="/integrations" className="react-button react-button--ghost react-button--compact">
                      {t("whatsappAssistant.steps.openIntegrationsLink")}
                    </Link>
                  </p>
                ) : null}
              </div>
            </li>
          ))}
        </ol>
      </section>

      <section className="react-panel react-panel--wide" aria-labelledby="wa-security-heading">
        <div className="react-panel__header">
          <div className="react-panel__header-copy">
            <h2 id="wa-security-heading">{t("whatsappAssistant.security.title")}</h2>
            <p>{t("whatsappAssistant.security.description")}</p>
          </div>
        </div>

        <div className="react-wa__warning" role="note">
          <span className="react-wa__warning-icon">
            <ShieldAlertIcon />
          </span>
          <div>
            <h3>{t("whatsappAssistant.security.neverShareTitle")}</h3>
            <p>{t("whatsappAssistant.security.neverShareBody")}</p>
          </div>
        </div>

        <ul className="react-wa__divider-list">
          {SECURITY_KEYS.map((key) => (
            <li key={key} className="react-wa__divider-item">
              <h3>{t(`whatsappAssistant.security.items.${key}.title`)}</h3>
              <p>{t(`whatsappAssistant.security.items.${key}.body`)}</p>
            </li>
          ))}
        </ul>
      </section>

      <section className="react-panel react-panel--wide" aria-labelledby="wa-faq-heading">
        <div className="react-panel__header">
          <div className="react-panel__header-copy">
            <h2 id="wa-faq-heading">{t("whatsappAssistant.faq.title")}</h2>
            <p>{t("whatsappAssistant.faq.description")}</p>
          </div>
        </div>

        <div className="react-wa__faq-list">
          {FAQ_KEYS.map((key) => (
            <details key={key} className="react-disclosure react-wa__faq-item">
              <summary>
                <span>{t(`whatsappAssistant.faq.items.${key}.question`)}</span>
                <ChevronIcon />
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
