/** Estado unificado de la IA. El proveedor (MiniMax, Gemini u otro) lo dice el servidor. */
import { t } from "../i18n";

const KNOWN = { minimax: "MiniMax", gemini: "Google Gemini" };

export function aiEnabled(status) {
  return Boolean(status?.ai_enabled ?? status?.gemini_enabled);
}

export function aiModel(status) {
  return status?.ai_model || status?.gemini_model || "";
}

export function aiProvider(status) {
  return status?.ai_provider || (status?.gemini_enabled ? "gemini" : "");
}

/** Nombre visible del proveedor elegido; cadena vacía si no hay ninguno activo. */
export function aiProviderName(status) {
  if (!aiEnabled(status)) return "";
  return status?.ai_provider_name || KNOWN[aiProvider(status)] || "";
}

/** "Modelo de IA: proveedor · modelo", según lo que esté seleccionado. */
export function aiLabel(status) {
  if (!aiEnabled(status)) return t("IA sin configurar");
  const detail = [aiProviderName(status), aiModel(status) || t("modelo automático")].filter(Boolean).join(" · ");
  return detail ? t("Modelo de IA: {detalle}", { detalle: detail }) : t("Modelo de IA");
}

/**
 * Hay IA y ese uso está encendido (Configuración › Ajustes de la IA).
 * Usos: chat, nav, suggest, writing, scan, analytics, translation.
 */
export function aiFeature(status, name) {
  return aiEnabled(status) && status?.ai_features?.[name] !== false;
}
