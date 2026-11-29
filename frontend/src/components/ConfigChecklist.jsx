import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import api, { apiError } from "../api/client";
import Badge from "./Badge";
import Button from "./Button";
import Icon from "./Icon";
import { fmtDateTime, t, ts } from "../i18n";

const STATUS = {
  critico: { tone: "danger", label: t("Riesgo") },
  aviso: { tone: "warning", label: t("Requiere atención") },
  info: { tone: "viewer", label: t("Informativo") },
  ok: { tone: "ok", label: t("En orden") },
};

/**
 * Revisión de la configuración: un punto por panel, del más grave al que está en orden,
 * con el botón que lleva a donde se arregla. `version` cambia cuando algo se guardó.
 */
export function ConfigChecklist({ onOpenTab, tabLabel, version = 0 }) {
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(null);

  const load = useCallback(async () => {
    setError("");
    try {
      const res = await api.get("/config/checklist");
      setData(res.data);
    } catch (e) {
      setError(apiError(e, t("No se pudo revisar la configuración")));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load, version]);

  if (error) {
    return (
      <div className="cfg-check is-error" role="alert">
        {error}{" "}
        <Button size="sm" variant="ghost" onClick={load}>{t("Reintentar")}</Button>
      </div>
    );
  }
  if (!data) return null;
  const attention = data.attention || 0;
  // Con algo por atender se abre sola; si todo está en orden queda plegada.
  const expanded = open ?? attention > 0;
  const shown = expanded ? data.items : [];

  return (
    <section className={`cfg-check${attention ? " has-attention" : ""}`} data-testid="config-checklist" data-attention={attention}>
      <header className="cfg-check-head">
        <div>
          <strong>{t("Revisión de la configuración")}</strong>
          <span data-testid="config-checklist-summary">
            {attention
              ? t("{n} punto(s) requieren atención de {total} revisados.", { n: attention, total: data.items.length })
              : t("Los {total} puntos revisados están en orden o son informativos.", { total: data.items.length })}
          </span>
        </div>
        <div className="cfg-check-actions">
          <Button size="sm" variant="ghost" onClick={load}>
            <Icon name="refresh" size={14} /> {t("Revisar de nuevo")}
          </Button>
          <Button size="sm" variant="secondary" onClick={() => setOpen(!expanded)} aria-expanded={expanded} data-testid="config-checklist-toggle">
            {expanded ? t("Ocultar") : t("Ver los puntos")}
          </Button>
        </div>
      </header>
      {shown.length > 0 && (
        <ul className="cfg-check-list">
          {shown.map((item) => {
            const meta = STATUS[item.status] || STATUS.info;
            return (
              <li key={item.key} className={`is-${item.status}`} data-testid={`config-check-${item.key}`} data-status={item.status}>
                <Badge tone={meta.tone}>{meta.label}</Badge>
                <div className="cfg-check-text">
                  <strong>{ts(item.label)}</strong>
                  <span>{ts(item.detail)}</span>
                </div>
                {item.tab ? (
                  // El nombre del botón no repite el del panel: así no se confunde con el del menú lateral.
                  <Button size="sm" variant="outline" onClick={() => onOpenTab(item.tab)} title={tabLabel(item.tab)}>
                    {t("Abrir el panel")}
                  </Button>
                ) : item.to ? (
                  <Button size="sm" variant="outline" onClick={() => navigate(item.to)}>
                    {t("Ir a la pantalla")}
                  </Button>
                ) : (
                  <span className="cfg-check-server">{t("Variables del servidor")}</span>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

/** Quién cambió qué en la configuración. Nunca muestra el valor de una llave. */
export function ConfigHistory() {
  const [rows, setRows] = useState(null);
  const [error, setError] = useState("");
  const [q, setQ] = useState("");

  const load = useCallback(async () => {
    setError("");
    try {
      const res = await api.get("/config/history");
      setRows(res.data);
    } catch (e) {
      setError(apiError(e, t("No se pudo cargar el historial de cambios")));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  if (error) return <p className="public-submit-error" role="alert">{error}</p>;
  if (!rows) return <p style={{ fontSize: 13, color: "#64748b" }}>{t("Cargando el historial...")}</p>;
  const needle = q.trim().toLowerCase();
  const shown = needle
    ? rows.filter((r) => `${ts(r.label)} ${r.subject} ${r.detail} ${r.actor}`.toLowerCase().includes(needle))
    : rows;

  return (
    <div className="cfg-history" data-testid="config-history">
      <p className="cfg-history-note">
        {t("Últimos cambios de configuración y de catálogos metodológicos. El valor de las llaves nunca se guarda ni se muestra: solo si se configuró, se reemplazó o se eliminó.")}
      </p>
      <div className="fb-toolbar" style={{ marginBottom: 10 }}>
        <input
          className="filter-input"
          style={{ flex: 1, minWidth: 200 }}
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder={t("Buscar por cambio, parámetro o persona...")}
          aria-label={t("Buscar en el historial de cambios")}
        />
        <Button size="sm" variant="ghost" onClick={load}>
          <Icon name="refresh" size={14} /> {t("Actualizar")}
        </Button>
      </div>
      {shown.length === 0 ? (
        <p style={{ fontSize: 13, color: "#64748b" }}>
          {rows.length ? t("Ningún cambio coincide con la búsqueda.") : t("Todavía no hay cambios registrados.")}
        </p>
      ) : (
        <div style={{ overflowX: "auto" }}>
          <table className="data-table" style={{ width: "100%", fontSize: 13, minWidth: 640 }}>
            <thead>
              <tr>
                <th style={{ textAlign: "left" }}>{t("Fecha")}</th>
                <th style={{ textAlign: "left" }}>{t("Cambio")}</th>
                <th style={{ textAlign: "left" }}>{t("Detalle")}</th>
                <th style={{ textAlign: "left" }}>{t("Quién")}</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((r) => (
                <tr key={r.id}>
                  <td style={{ whiteSpace: "nowrap" }}>{fmtDateTime(r.at)}</td>
                  <td>
                    <strong>{ts(r.label)}</strong>
                    {r.subject ? <div className="cfg-history-subject">{r.subject}</div> : null}
                  </td>
                  <td style={{ overflowWrap: "anywhere", color: "#475569" }}>{r.detail || "-"}</td>
                  <td style={{ overflowWrap: "anywhere" }}>{ts(r.actor)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
