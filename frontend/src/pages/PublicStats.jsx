import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import axios from "axios";
import PublicShell from "../components/PublicShell";
import { pageEnabled, usePublicSite } from "../branding/publicSite";
import { t, ts, fmtDate } from "../i18n";
import "./public.css";

/** Lista con barra proporcional; cada fila lleva al buscador ya filtrado. */
function Bars({ rows, testid }) {
  const max = Math.max(1, ...rows.map((r) => r.value || 0));
  return (
    <ul className="public-cluster-list" data-testid={testid}>
      {rows.map((row) => {
        const inner = (
          <>
            <span>{row.label}</span>
            <strong>{row.value}</strong>
          </>
        );
        return (
          <li key={row.key} style={{ "--share": `${Math.round(((row.value || 0) / max) * 100)}%` }}>
            {row.to ? (
              <Link className="pb-bar-link" to={row.to} title={t("Ver estas fichas en el buscador")}>
                {inner}
              </Link>
            ) : (
              inner
            )}
          </li>
        );
      })}
    </ul>
  );
}

export default function PublicStats() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const site = usePublicSite();
  const searchOn = pageEnabled(site, "expedientes");
  const ficheOn = pageEnabled(site, "ficha");

  useEffect(() => {
    document.title = `${t("Transparencia")} · IETS`;
  }, []);

  useEffect(() => {
    setError("");
    axios
      .get("/api/public/strategy/stats")
      .then((r) => setData(r.data))
      .catch((err) =>
        setError(
          err?.response?.status === 429
            ? t("Demasiadas consultas desde esta dirección. Intente de nuevo en un minuto.")
            : t("No se pudieron cargar las estadísticas públicas.")
        )
      );
  }, [attempt]);

  const clusters = (data?.by_cluster || []).map((r) => ({
    key: r.label,
    label: ts(r.label),
    value: r.value,
    to: r.id && searchOn ? `/expedientes?cluster_id=${r.id}` : "",
  }));
  const types = (data?.by_type || []).map((r) => ({
    key: r.label,
    label: ts(r.label),
    value: r.value,
    to: r.id && searchOn ? `/expedientes?tech_type_id=${r.id}` : "",
  }));
  const phases = (data?.by_phase || []).map((r) => ({
    key: r.code,
    label: ts(r.label),
    value: r.value,
    to: searchOn ? `/expedientes?phase=${r.code}` : "",
  }));
  const years = (data?.by_year || []).map((r) => ({
    key: String(r.year),
    label: String(r.year),
    value: r.value,
    to: searchOn ? `/expedientes?year=${r.year}` : "",
  }));

  return (
    <PublicShell
      page="transparencia"
      kicker={t("Transparencia")}
      title={t("Estadísticas agregadas del escaneo")}
      lead={t("Conteo público de tecnologías ya publicadas. Esta vista no expone presupuestos, comparadores ni expedientes confidenciales.")}
    >
      {error && (
        <p className="public-submit-error" role="alert">
          {error}{" "}
          <button type="button" className="public-filters-clear" onClick={() => setAttempt((n) => n + 1)}>
            {t("Reintentar")}
          </button>
        </p>
      )}
      {!data && !error && <p className="public-submit-lead">{t("Cargando estadísticas…")}</p>}
      {data && (
        <>
          <div className="public-kpis">
            <div>
              <b>{data.published}</b>
              <span>{t("Tecnologías publicadas")}</span>
            </div>
            <div>
              <b>{data.cycles}</b>
              <span>{t("Ciclos formales")}</span>
            </div>
            {data.last_published_at && (
              <div>
                <b className="is-date">{fmtDate(data.last_published_at)}</b>
                <span>{t("Última publicación")}</span>
              </div>
            )}
          </div>

          <h2 className="public-section">{t("Distribución por clúster")}</h2>
          {clusters.length === 0 ? (
            <p className="public-submit-lead">{t("Aún no hay fichas publicadas clasificadas.")}</p>
          ) : (
            <Bars rows={clusters} testid="public-by-cluster" />
          )}

          {phases.length > 0 && (
            <>
              <h2 className="public-section">{t("Distribución por fase de desarrollo")}</h2>
              <Bars rows={phases} testid="public-by-phase" />
            </>
          )}
          {types.length > 0 && (
            <>
              <h2 className="public-section">{t("Distribución por tipo de tecnología")}</h2>
              <Bars rows={types} testid="public-by-type" />
            </>
          )}
          {years.length > 0 && (
            <>
              <h2 className="public-section">{t("Fichas publicadas por año")}</h2>
              <Bars rows={years} testid="public-by-year" />
            </>
          )}

          {ficheOn && (data.recent || []).length > 0 && (
            <>
              <h2 className="public-section">{t("Últimas fichas publicadas")}</h2>
              <ul className="public-fiche-list" data-testid="public-recent">
                {data.recent.map((item) => (
                  <li key={item.id}>
                    <Link to={`/expedientes/${item.id}`}>
                      <strong>{item.title}</strong>
                      <span>
                        {[ts(item.cluster), ts(item.phase_label), item.published_at ? fmtDate(item.published_at) : ""]
                          .filter(Boolean)
                          .join(" · ")}
                      </span>
                    </Link>
                  </li>
                ))}
              </ul>
            </>
          )}

          {searchOn && (
            <>
              <p className="pb-hint">{t("Cada barra lleva al buscador con ese filtro aplicado.")}</p>
              <p className="public-submit-foot">
                <Link to="/expedientes">{t("Consultar expedientes")}</Link>
              </p>
            </>
          )}
        </>
      )}
    </PublicShell>
  );
}
