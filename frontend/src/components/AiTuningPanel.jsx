import { useCallback, useEffect, useState } from "react";
import api, { apiError } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { Card, SectionTitle } from "./Card";
import Button from "./Button";
import { Input, Select } from "./Field";
import { LoadingBlock } from "./Spinner";
import { PERM } from "../constants/methodology";
import { aiEnabled } from "../ai/status";
import { t, ts } from "../i18n";

const MODES = {
  otras_escrituras: t("Solo títulos en otra escritura (japonés, chino, coreano, cirílico, árabe…)"),
  todo: t("Todo lo que no esté en el idioma de la interfaz"),
  apagada: t("No traducir"),
};

/** Qué tan creativa es cada temperatura, en palabras. */
function tempWord(value) {
  if (value <= 0.2) return t("precisa");
  if (value <= 0.6) return t("equilibrada");
  if (value <= 1) return t("creativa");
  return t("muy creativa");
}

/**
 * Ajustes finos de la IA: qué usos están encendidos, la temperatura de cada uno,
 * tokens por respuesta, tiempo de espera, diversidad y traducción de títulos.
 * Un uso apagado funciona como sin IA: cada pantalla usa sus reglas o su respaldo.
 */
export default function AiTuningPanel({ toast }) {
  const { can, status, refreshStatus } = useAuth();
  const [data, setData] = useState(null);
  const [draft, setDraft] = useState(null);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    try {
      const { data: res } = await api.get("/config/ai-tuning");
      setData(res);
      setDraft(JSON.parse(JSON.stringify(res)));
    } catch (e) {
      toast.error(apiError(e, t("No se pudieron cargar los ajustes de IA")));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  if (!can(PERM.CONFIG_MANAGE)) return null;
  if (!draft) return <LoadingBlock label={t("Cargando ajustes de IA…")} />;

  const [tMin, tMax] = data.limits.temperature;
  const setFeature = (key, patch) =>
    setDraft((d) => ({ ...d, features: { ...d.features, [key]: { ...d.features[key], ...patch } } }));
  const dirty = JSON.stringify(draft) !== JSON.stringify(data);

  const save = async (reset = false) => {
    setSaving(true);
    try {
      const { data: res } = reset
        ? await api.post("/config/ai-tuning/reset")
        : await api.put("/config/ai-tuning", {
            features: draft.features,
            max_output_tokens: Number(draft.max_output_tokens),
            timeout_s: Number(draft.timeout_s),
            top_p: Number(draft.top_p),
            translation_mode: draft.translation_mode,
          });
      setData(res);
      setDraft(JSON.parse(JSON.stringify(res)));
      refreshStatus?.();
      toast.success(reset ? t("Ajustes de IA restaurados") : t("Ajustes de IA guardados"));
    } catch (e) {
      toast.error(apiError(e, t("No se pudieron guardar los ajustes de IA")));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="ai-tuning" data-testid="ai-tuning-panel">
      {!aiEnabled(status) && (
        <p className="ai-tuning-warn">
          {t("La IA no está conectada: estos ajustes se aplicarán cuando configure el proveedor en «Integración con IA».")}
        </p>
      )}
      <Card padding={16}>
        <SectionTitle>{t("Dónde se usa la IA")}</SectionTitle>
        <p className="ai-tuning-help">
          {t("Apague un uso y esa función responde sin IA (reglas, buscador local o el respaldo de cada pantalla). La temperatura dice qué tan creativa es la respuesta: baja para extraer y clasificar, más alta para redactar.")}
        </p>
        <div className="ai-tuning-table" role="table">
          {data.catalog.map((item) => {
            const value = draft.features[item.key];
            return (
              <div key={item.key} className={`ai-tuning-row${value.enabled ? "" : " is-off"}`} role="row" data-testid={`ai-tuning-${item.key}`}>
                <label className="ai-tuning-switch">
                  <input
                    type="checkbox"
                    checked={value.enabled}
                    onChange={(e) => setFeature(item.key, { enabled: e.target.checked })}
                    data-testid={`ai-tuning-enabled-${item.key}`}
                  />
                  <span>
                    <strong>{ts(item.label)}</strong>
                    <small>{ts(item.help)}</small>
                  </span>
                </label>
                <div className="ai-tuning-temp">
                  <input
                    type="range"
                    min={tMin}
                    max={tMax}
                    step={0.05}
                    value={value.temperature}
                    disabled={!value.enabled}
                    onChange={(e) => setFeature(item.key, { temperature: Number(e.target.value) })}
                    aria-label={t("Temperatura de {name}", { name: ts(item.label) })}
                    data-testid={`ai-tuning-temp-${item.key}`}
                  />
                  <span className="ai-tuning-temp-value">
                    {Number(value.temperature).toFixed(2)} · {tempWord(value.temperature)}
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      </Card>

      <Card padding={16} style={{ marginTop: 12 }}>
        <SectionTitle>{t("Límites y traducción")}</SectionTitle>
        <div className="form-grid-3">
          <Input
            id="ai-max-tokens"
            type="number"
            label={t("Tokens máximos por respuesta")}
            help={t("Tope común; la vigilancia usa el suyo (Prompts de vigilancia).")}
            min={data.limits.max_output_tokens[0]}
            max={data.limits.max_output_tokens[1]}
            value={draft.max_output_tokens}
            onChange={(e) => setDraft({ ...draft, max_output_tokens: e.target.value })}
          />
          <Input
            id="ai-timeout"
            type="number"
            label={t("Tiempo de espera (segundos)")}
            help={t("Para las llamadas que no fijan uno propio.")}
            min={data.limits.timeout_s[0]}
            max={data.limits.timeout_s[1]}
            value={draft.timeout_s}
            onChange={(e) => setDraft({ ...draft, timeout_s: e.target.value })}
          />
          <Input
            id="ai-top-p"
            type="number"
            step="0.05"
            label={t("Diversidad (top-p)")}
            help={t("1 = la del proveedor. Más bajo, respuestas más previsibles.")}
            min={data.limits.top_p[0]}
            max={data.limits.top_p[1]}
            value={draft.top_p}
            onChange={(e) => setDraft({ ...draft, top_p: e.target.value })}
          />
        </div>
        <Select
          id="ai-translation-mode"
          label={t("Traducción de títulos en la bandeja y las señales")}
          help={t("Cada título se traduce una vez con la IA y se guarda; el original queda visible.")}
          value={draft.translation_mode}
          onChange={(e) => setDraft({ ...draft, translation_mode: e.target.value })}
        >
          {data.translation_modes.map((mode) => (
            <option key={mode} value={mode}>
              {MODES[mode] || mode}
            </option>
          ))}
        </Select>
        <div className="ai-tuning-actions">
          <Button variant="ghost" onClick={() => save(true)} disabled={saving}>
            {t("Restaurar valores de fábrica")}
          </Button>
          <Button onClick={() => save(false)} loading={saving} disabled={!dirty} data-testid="ai-tuning-save">
            {t("Guardar ajustes")}
          </Button>
        </div>
      </Card>
    </div>
  );
}
