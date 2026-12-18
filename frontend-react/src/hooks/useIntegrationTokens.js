import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { fetchIntegrationTokens, revokeIntegrationToken } from "../api";
import {
  createInitialIntegrationTokensState,
  createIntegrationTokensController
} from "./integrationTokensLogic";

export function formatIntegrationDate(value, locale) {
  if (!value) return null;
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return null;
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium" }).format(parsed);
}

export function mapIntegrationRevokeError(t, error) {
  const detail = error?.detail;
  if (detail === "patient_only") return t("integrations.patientOnly");
  if (detail === "token_not_found") return t("integrations.errors.notFound");
  if (error?.status === 429 || detail === "rate_limited") return t("integrations.errors.rateLimited");
  return t("integrations.errors.revokeFailed");
}

export default function useIntegrationTokens({ enabled = true } = {}) {
  const { t } = useTranslation();
  const tRef = useRef(t);
  tRef.current = t;

  const [state, setState] = useState(() => createInitialIntegrationTokensState(enabled));
  const controllerRef = useRef(null);

  if (!controllerRef.current) {
    controllerRef.current = createIntegrationTokensController({
      fetchTokens: fetchIntegrationTokens,
      revokeToken: revokeIntegrationToken,
      mapError: (error) => mapIntegrationRevokeError(tRef.current, error),
      initialEnabled: enabled,
      onStateChange: setState
    });
  }

  useEffect(() => {
    const controller = controllerRef.current;
    controller.mount();
    return () => {
      controller.dispose();
    };
  }, []);

  useEffect(() => {
    controllerRef.current.setEnabled(enabled);
  }, [enabled]);

  return {
    ...state,
    load: controllerRef.current.load,
    openRevoke: controllerRef.current.openRevoke,
    closeRevoke: controllerRef.current.closeRevoke,
    handleRevoke: controllerRef.current.handleRevoke
  };
}
