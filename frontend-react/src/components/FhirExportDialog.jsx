import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import CloseIcon from "./CloseIcon";
import useBodyScrollLock from "../hooks/useBodyScrollLock";
import useFocusTrap from "../hooks/useFocusTrap";
import { exportFhirReport } from "../api";
import {
  computeFormattedCaret,
  deleteAroundSeparator,
  formatIdentifier,
  normalizeIdentifierDigits,
  validateIdentifier
} from "../utils/fhirIdentifiers";

function formatDisplayDate(isoDate, locale) {
  if (!isoDate) return "";
  const [year, month, day] = String(isoDate).split("-").map(Number);
  if (!year || !month || !day) return isoDate;
  return new Intl.DateTimeFormat(locale || "pt-BR", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    timeZone: "UTC"
  }).format(new Date(Date.UTC(year, month - 1, day)));
}

const IDENTIFIER_ERROR_DETAILS = new Set([
  "fhir_invalid_cpf",
  "fhir_invalid_cns",
  "fhir_invalid_cns_use",
  "fhir_cns_use_not_allowed"
]);

function mapFhirExportError(error, t, isPatientMode = false) {
  if (error?.code === "aborted") return "";
  if (error?.code === "timeout") return t("fhirExport.errors.timeout");
  const detail = error?.detail;
  if (detail === "fhir_invalid_cpf") return t("fhirExport.errors.invalidCpf");
  if (detail === "fhir_invalid_cns") return t("fhirExport.errors.invalidCns");
  if (detail === "fhir_invalid_cns_use") return t("fhirExport.errors.invalidCnsUse");
  if (detail === "fhir_cns_use_not_allowed") return t("fhirExport.errors.genericValidation");
  if (detail === "fhir_confirmation_required") return t("fhirExport.errors.confirmationRequired");
  if (detail === "fhir_no_eligible_readings") return t("fhirExport.errors.noEligibleReadings");
  if (detail === "fhir_export_too_large") return t("fhirExport.errors.tooLarge");
  if (detail === "fhir_invalid_period") return t("fhirExport.errors.invalidPeriod");
  if (
    detail === "fhir_inconsistent_reading_origin"
    || detail === "fhir_inconsistent_reading_context"
    || detail === "fhir_inconsistent_reading_value"
    || detail === "fhir_inconsistent_patient"
    || detail === "fhir_ineligible_dataset_source"
  ) {
    return t("fhirExport.errors.inconsistentData");
  }
  if (error?.status === 401) return t("fhirExport.errors.unauthorized");
  if (error?.status === 403) return t("fhirExport.errors.forbidden");
  if (error?.status === 404) {
    return t(isPatientMode ? "fhirExport.errors.patientNotFound" : "fhirExport.errors.notFound");
  }
  if (error?.status === 413) return t("fhirExport.errors.tooLarge");
  if (error?.status === 429) return t("fhirExport.errors.rateLimited");
  if (error?.status === 422) return t("fhirExport.errors.genericValidation");
  return t("fhirExport.errors.generic");
}

export default function FhirExportDialog({
  open,
  mode = "doctor",
  patientId,
  patientName,
  startDate,
  endDate,
  onClose,
  onSuccess
}) {
  const { t, i18n } = useTranslation();
  const isPatientMode = mode === "patient";
  const titleId = useId();
  const descriptionId = useId();
  const identifierInputId = useId();
  const identifierHintId = useId();
  const errorId = useId();
  const dialogRef = useRef(null);
  const inputRef = useRef(null);
  const confirmRef = useRef(null);
  const errorRef = useRef(null);
  const abortRef = useRef(null);
  const pendingCaretRef = useRef(null);

  const [identifierType, setIdentifierType] = useState("cpf");
  const [cnsUse, setCnsUse] = useState("official");
  const [identifierValue, setIdentifierValue] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [errorField, setErrorField] = useState(null);
  const [errorSeq, setErrorSeq] = useState(0);
  const [caretSyncTick, setCaretSyncTick] = useState(0);

  const resetFormState = () => {
    abortRef.current?.abort();
    abortRef.current = null;
    pendingCaretRef.current = null;
    setIdentifierType("cpf");
    setCnsUse("official");
    setIdentifierValue("");
    setConfirmed(false);
    setBusy(false);
    setError("");
    setErrorField(null);
  };

  const handleIdentifierTypeChange = (nextType) => {
    pendingCaretRef.current = null;
    setIdentifierType(nextType);
    setIdentifierValue("");
    setError("");
    setErrorField(null);
  };

  useEffect(() => {
    if (!open) {
      resetFormState();
    }
  }, [open]);

  useEffect(() => {
    resetFormState();
  }, [patientId, startDate, endDate]);

  useEffect(() => () => {
    abortRef.current?.abort();
  }, []);

  useLayoutEffect(() => {
    const nextCaret = pendingCaretRef.current;
    if (nextCaret === null) return;
    pendingCaretRef.current = null;
    const input = inputRef.current;
    if (!input || document.activeElement !== input) return;
    try {
      input.setSelectionRange(nextCaret, nextCaret);
    } catch {
      // Ignore selection errors on unsupported input states.
    }
  }, [identifierValue, caretSyncTick]);

  useEffect(() => {
    if (!open || busy || !error) return;
    const target = errorField === "identifier"
      ? inputRef.current
      : errorField === "confirmation"
        ? confirmRef.current
        : errorRef.current;
    if (target) {
      target.focus();
      target.scrollIntoView({ block: "nearest", behavior: "instant" });
    }
    errorRef.current?.scrollIntoView({ block: "nearest", behavior: "instant" });
  }, [open, busy, error, errorField, errorSeq]);

  const handleClose = () => {
    resetFormState();
    onClose();
  };

  useFocusTrap(open, dialogRef, {
    initialFocusRef: inputRef,
    onEscape: handleClose
  });
  useBodyScrollLock(open);

  if (!open) return null;

  const periodText = startDate && endDate
    ? t("fhirExport.dialog.periodValue", {
        start: formatDisplayDate(startDate, i18n.language),
        end: formatDisplayDate(endDate, i18n.language)
      })
    : "";

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (busy || !patientId || !startDate || !endDate) return;

    const normalizedDigits = normalizeIdentifierDigits(identifierValue);
    if (!normalizedDigits) {
      setError(
        identifierType === "cpf"
          ? t(isPatientMode ? "fhirExport.errors.patientCpfRequired" : "fhirExport.errors.cpfRequired")
          : t(isPatientMode ? "fhirExport.errors.patientCnsRequired" : "fhirExport.errors.cnsRequired")
      );
      setErrorField("identifier");
      setErrorSeq((n) => n + 1);
      return;
    }
    if (!validateIdentifier(identifierType, normalizedDigits)) {
      setError(
        identifierType === "cpf"
          ? t("fhirExport.errors.invalidCpf")
          : t("fhirExport.errors.invalidCns")
      );
      setErrorField("identifier");
      setErrorSeq((n) => n + 1);
      return;
    }
    if (!confirmed) {
      setError(t("fhirExport.errors.confirmationRequired"));
      setErrorField("confirmation");
      setErrorSeq((n) => n + 1);
      return;
    }

    setError("");
    setErrorField(null);
    setBusy(true);
    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const result = await exportFhirReport(patientId, {
        startDate,
        endDate,
        identifierType,
        identifierValue: normalizedDigits,
        cnsUse: identifierType === "cns" ? cnsUse : null,
        confirmed: true,
        signal: controller.signal
      });
      if (controller.signal.aborted) return;
      resetFormState();
      onSuccess?.(result);
      onClose();
    } catch (reason) {
      if (controller.signal.aborted && reason?.code === "aborted") {
        return;
      }
      setIdentifierValue("");
      setConfirmed(false);
      setBusy(false);
      setError(mapFhirExportError(reason, t, isPatientMode));
      setErrorField(
        IDENTIFIER_ERROR_DETAILS.has(reason?.detail)
          ? "identifier"
          : reason?.detail === "fhir_confirmation_required"
            ? "confirmation"
            : "form"
      );
      setErrorSeq((n) => n + 1);
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
      }
    }
  };

  return (
    <div
      className="react-dialog-backdrop"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) handleClose();
      }}
    >
      <div
        className="react-dialog react-dialog--fhir-export"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descriptionId}
        ref={dialogRef}
      >
        <div className="react-dialog__header">
          <div>
            <h3 id={titleId}>{t(isPatientMode ? "fhirExport.dialog.patientTitle" : "fhirExport.dialog.title")}</h3>
            <p id={descriptionId}>{t(isPatientMode ? "fhirExport.dialog.patientSubtitle" : "fhirExport.dialog.subtitle")}</p>
          </div>
          <button
            type="button"
            className="react-dialog__close"
            onClick={handleClose}
            aria-label={t("common.closeDialog")}
          >
            <CloseIcon />
          </button>
        </div>

        <form className="react-fhir-form-shell" onSubmit={handleSubmit} noValidate>
          <div className="react-dialog__body react-fhir-form">
          <div className="react-fhir-summary">
            {!isPatientMode ? (
              <div className="react-fhir-summary__item">
                <span>{t("fhirExport.dialog.patientLabel")}</span>
                <strong>{patientName || t("fhirExport.dialog.patientFallback")}</strong>
              </div>
            ) : null}
            <div className="react-fhir-summary__item">
              <span>{t("fhirExport.dialog.periodLabel")}</span>
              <strong>{periodText}</strong>
            </div>
          </div>

          <fieldset className="react-fhir-fieldset" disabled={busy}>
            <legend>{t("fhirExport.dialog.identifierTypeLabel")}</legend>
            <div className="react-fhir-segmented" role="radiogroup" aria-label={t("fhirExport.dialog.identifierTypeLabel")}>
              <label className={`react-fhir-segment${identifierType === "cpf" ? " is-selected" : ""}`}>
                <input
                  type="radio"
                  name="fhir-identifier-type"
                  value="cpf"
                  checked={identifierType === "cpf"}
                  onChange={() => handleIdentifierTypeChange("cpf")}
                />
                <span>{t("fhirExport.dialog.typeCpf")}</span>
              </label>
              <label className={`react-fhir-segment${identifierType === "cns" ? " is-selected" : ""}`}>
                <input
                  type="radio"
                  name="fhir-identifier-type"
                  value="cns"
                  checked={identifierType === "cns"}
                  onChange={() => handleIdentifierTypeChange("cns")}
                />
                <span>{t("fhirExport.dialog.typeCns")}</span>
              </label>
            </div>
          </fieldset>

          {identifierType === "cns" ? (
            <fieldset className="react-fhir-fieldset" disabled={busy}>
              <legend>{t("fhirExport.dialog.cnsUseLabel")}</legend>
              <div className="react-fhir-segmented" role="radiogroup" aria-label={t("fhirExport.dialog.cnsUseLabel")}>
                <label className={`react-fhir-segment${cnsUse === "official" ? " is-selected" : ""}`}>
                  <input
                    type="radio"
                    name="fhir-cns-use"
                    value="official"
                    checked={cnsUse === "official"}
                    onChange={() => setCnsUse("official")}
                  />
                  <span>{t("fhirExport.dialog.cnsOfficial")}</span>
                </label>
                <label className={`react-fhir-segment${cnsUse === "temp" ? " is-selected" : ""}`}>
                  <input
                    type="radio"
                    name="fhir-cns-use"
                    value="temp"
                    checked={cnsUse === "temp"}
                    onChange={() => setCnsUse("temp")}
                  />
                  <span>{t("fhirExport.dialog.cnsTemp")}</span>
                </label>
              </div>
            </fieldset>
          ) : null}

          <div className="react-field">
            <label htmlFor={identifierInputId}>
              {identifierType === "cpf"
                ? t(isPatientMode ? "fhirExport.dialog.patientCpfInputLabel" : "fhirExport.dialog.cpfInputLabel")
                : t(isPatientMode ? "fhirExport.dialog.patientCnsInputLabel" : "fhirExport.dialog.cnsInputLabel")}
            </label>
            <input
              id={identifierInputId}
              ref={inputRef}
              type="text"
              inputMode="numeric"
              autoComplete="off"
              autoCorrect="off"
              autoCapitalize="off"
              spellCheck={false}
              value={identifierValue}
              onKeyDown={(event) => {
                if (busy || event.ctrlKey || event.metaKey || event.altKey) return;
                if (event.key !== "Backspace" && event.key !== "Delete") return;
                const { selectionStart, selectionEnd, value } = event.currentTarget;
                if (selectionStart !== selectionEnd || selectionStart === null) return;
                const direction = event.key === "Backspace" ? "backward" : "forward";
                const next = deleteAroundSeparator(identifierType, value, selectionStart, direction);
                if (!next) return;
                event.preventDefault();
                pendingCaretRef.current = next.caret;
                if (next.value === identifierValue) {
                  setCaretSyncTick((n) => n + 1);
                } else {
                  setIdentifierValue(next.value);
                }
                if (error) {
                  setError("");
                  setErrorField(null);
                }
              }}
              onChange={(event) => {
                const rawValue = event.target.value;
                const formatted = formatIdentifier(identifierType, rawValue);
                pendingCaretRef.current = computeFormattedCaret(
                  rawValue,
                  formatted,
                  event.target.selectionStart
                );
                if (formatted === identifierValue) {
                  setCaretSyncTick((n) => n + 1);
                } else {
                  setIdentifierValue(formatted);
                }
                if (error) {
                  setError("");
                  setErrorField(null);
                }
              }}
              placeholder={
                identifierType === "cpf"
                  ? t("fhirExport.dialog.cpfPlaceholder")
                  : t("fhirExport.dialog.cnsPlaceholder")
              }
              aria-describedby={errorField === "identifier" ? `${identifierHintId} ${errorId}` : identifierHintId}
              aria-invalid={errorField === "identifier"}
              disabled={busy}
              required
            />
            <span id={identifierHintId} className="react-field__hint">
              {identifierType === "cpf"
                ? t("fhirExport.dialog.cpfHint")
                : t("fhirExport.dialog.cnsHint")}
            </span>
          </div>

          <div className="react-fhir-notice">
            <p>{t(isPatientMode ? "fhirExport.dialog.patientNotice" : "fhirExport.dialog.notice")}</p>
          </div>

          <label className="react-fhir-checkbox">
            <input
              ref={confirmRef}
              type="checkbox"
              checked={confirmed}
              aria-invalid={errorField === "confirmation"}
              aria-describedby={errorField === "confirmation" ? errorId : undefined}
              onChange={(event) => {
                setConfirmed(event.target.checked);
                if (error) {
                  setError("");
                  setErrorField(null);
                }
              }}
              disabled={busy}
            />
            <span>{t(isPatientMode ? "fhirExport.dialog.patientConfirmLabel" : "fhirExport.dialog.confirmLabel")}</span>
          </label>

          {error ? (
            <p
              id={errorId}
              ref={errorRef}
              tabIndex={-1}
              className="react-form-message is-error"
              role="alert"
            >
              {error}
            </p>
          ) : null}
          </div>

          <div className="react-dialog__actions">
            <button
              type="button"
              className="react-button react-button--ghost"
              onClick={handleClose}
            >
              {t("fhirExport.dialog.cancel")}
            </button>
            <button
              type="submit"
              className="react-button react-button--primary"
              disabled={busy}
            >
              {busy ? t("fhirExport.dialog.exporting") : t(isPatientMode ? "fhirExport.dialog.patientSubmit" : "fhirExport.dialog.submit")}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
