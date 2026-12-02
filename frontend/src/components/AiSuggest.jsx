import { useState } from "react";
import api, { AI_TIMEOUT, apiError } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { aiFeature } from "../ai/status";
import Button from "./Button";
import Icon from "./Icon";
import { t, ts } from "../i18n";
import "./ai-suggest.css";

const ORIGIN_TONE = { ia: "is-ia", modelo: "is-modelo", reglas: "is-reglas" };

/**
 * Botón «Sugerir con IA» para un formulario.
 *
 * Pide al servidor propuestas para los campos (`entity`, `values`) y las muestra
 * una por una con su razón y de dónde salen: el modelo de IA, el modelo del
 * sistema (lo aprendido de lo que el equipo ya guardó) o las reglas. Nada se
 * guarda solo: `onApply(field, value)` pone el valor en el formulario y la
 * persona guarda como siempre (`onApply` recibe además `display`, si lo hay). Cada aplicar o descartar vuelve al servidor: de
 * ahí aprende el sistema a quién creerle. Si la propuesta trae `display`, se
 * muestra ese texto en lugar del valor (p. ej. el vínculo de una nota).
 */
export default function AiSuggest({ entity, entityId = null, values, fields, onApply, formatValue, disabled = false, compact = false }) {
  const { status } = useAuth();
  const aiOn = aiFeature(status, "suggest");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [done, setDone] = useState({});

  const ask = async () => {
    setBusy(true);
    setError("");
    setDone({});
    try {
      const { data } = await api.post("/assist/suggest", { entity, entity_id: entityId, values, fields }, { timeout: AI_TIMEOUT });
      setResult(data);
    } catch (e) {
      setResult(null);
      setError(apiError(e, t("No se pudieron pedir sugerencias")));
    } finally {
      setBusy(false);
    }
  };

  const rate = (s, action) => {
    setDone((prev) => ({ ...prev, [s.field]: action }));
    // La valoración no bloquea: si falla, el formulario sigue igual.
    api
      .post("/assist/feedback", { entity, entity_id: entityId, field: s.field, origin: s.origin, action, agreed: (s.agreed || []).length > 1 })
      .catch(() => {});
  };

  const apply = (s) => {
    onApply(s.field, s.value, s.display);
    rate(s, "aplicada");
  };

  const pending = (result?.suggestions || []).filter((s) => !done[s.field]);
  const show = (value, field) => (formatValue ? formatValue(field, value) : value);

  return (
    <div className={`ais${compact ? " is-compact" : ""}`} data-testid={`ai-suggest-${entity}`}>
      <div className="ais-bar">
        <Button type="button" size="sm" variant="outline" className="ais-button" onClick={ask} loading={busy} disabled={disabled} data-testid="ai-suggest-button">
          <Icon name="spark" size={14} /> {aiOn ? t("Sugerir con IA") : t("Sugerir con el modelo del sistema")}
        </Button>
        <span className="ais-hint">
          {aiOn
            ? t("La IA y el modelo del sistema proponen; usted decide qué aplicar.")
            : t("Sin modelo de IA: propone el modelo del sistema, que aprende de lo que el equipo guarda.")}
        </span>
      </div>

      {error && <p className="ais-error" role="alert">{error}</p>}

      {result && (
        <div className="ais-panel" data-testid="ai-suggest-panel">
          <p className="ais-note" data-testid="ai-suggest-note">
            {ts(result.note)}
            {result.ai_error ? ` ${t("Motivo: {motivo}.", { motivo: ts(result.ai_error) })}` : ""}
          </p>
          {pending.length > 1 && (
            <div className="ais-all">
              <Button type="button" size="sm" onClick={() => pending.forEach(apply)} data-testid="ai-suggest-apply-all">
                {t("Aplicar las {n}", { n: pending.length })}
              </Button>
              <Button type="button" size="sm" variant="ghost" onClick={() => setResult(null)}>
                {t("Cerrar")}
              </Button>
            </div>
          )}
          <ul className="ais-list">
            {(result.suggestions || []).map((s) => (
              <li key={s.field} className={done[s.field] ? `is-${done[s.field]}` : ""} data-testid={`ai-suggest-item-${s.field}`}>
                <div className="ais-item-head">
                  <strong>{ts(s.label)}</strong>
                  {(s.agreed || []).length > 1 ? (
                    <span className="ais-origin is-agreed" title={t("Dos fuentes distintas llegaron al mismo valor.")}>
                      {t("Coinciden: {lista}", { lista: s.agreed.map((name) => ts(name)).join(" + ") })}
                    </span>
                  ) : (
                    <span className={`ais-origin ${ORIGIN_TONE[s.origin] || ""}`}>{ts(s.origin_label)}</span>
                  )}
                  {s.learned_preference && (
                    <span className="ais-origin is-learned" title={t("En este campo el equipo ha aplicado más las propuestas de esta fuente.")}>
                      {t("Preferido por lo aprendido")}
                    </span>
                  )}
                  {!s.fills_empty && <span className="ais-origin is-change">{t("Cambiaría lo escrito")}</span>}
                </div>
                <p className="ais-value">{s.display ? ts(s.display) : show(s.value, s.field)}</p>
                {!s.fills_empty && s.current ? <p className="ais-current">{t("Ahora dice: {valor}", { valor: show(s.current, s.field) })}</p> : null}
                <p className="ais-reason">{ts(s.reason)}</p>
                {(s.alternatives || []).map((alt) => (
                  <p key={alt.origin} className="ais-alt">
                    {t("{fuente} propone otra cosa: {valor}", { fuente: ts(alt.label), valor: show(alt.value, s.field) })}{" "}
                    <button type="button" className="ais-link" onClick={() => apply({ ...s, value: alt.value, origin: alt.origin, agreed: [], display: undefined })} disabled={Boolean(done[s.field])}>
                      {t("Usar esta")}
                    </button>
                  </p>
                ))}
                {done[s.field] ? (
                  <span className="ais-done">{done[s.field] === "aplicada" ? t("Aplicada: revise y guarde.") : t("Descartada.")}</span>
                ) : (
                  <div className="ais-actions">
                    <Button type="button" size="sm" onClick={() => apply(s)} data-testid={`ai-suggest-apply-${s.field}`}>
                      {t("Aplicar")}
                    </Button>
                    <Button type="button" size="sm" variant="ghost" onClick={() => rate(s, "descartada")} data-testid={`ai-suggest-dismiss-${s.field}`}>
                      {t("Descartar")}
                    </Button>
                  </div>
                )}
              </li>
            ))}
          </ul>
          <p className="ais-learn">{t("Lo que aplica o descarta le enseña al sistema a quién creerle en cada campo.")}</p>
        </div>
      )}
    </div>
  );
}
