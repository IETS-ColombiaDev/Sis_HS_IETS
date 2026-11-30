import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import axios from "axios";
import PublicShell from "../components/PublicShell";
import Button from "../components/Button";
import { pageEnabled, usePublicSite } from "../branding/publicSite";
import { t, ts, fmtDate } from "../i18n";
import "./public.css";

export default function PublicFiche() {
  const { id } = useParams();
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);
  const searchOn = pageEnabled(usePublicSite(), "expedientes");

  useEffect(() => {
    setData(null);
    setError("");
    setCopied(false);
    axios
      .get(`/api/public/technologies/${id}`)
      .then((r) => setData(r.data))
      .catch((err) => {
        const detail = err?.response?.data?.detail;
        if (err?.response?.status === 429) setError(t("Demasiadas consultas desde esta dirección. Intente de nuevo en un minuto."));
        else setError(typeof detail === "string" ? ts(detail) : t("Esta ficha no está disponible en la consulta pública."));
      });
  }, [id]);

  useEffect(() => {
    if (data?.title) document.title = `${data.title} · IETS`;
  }, [data?.title]);

  const copyLink = async () => {
    try {
      await navigator.clipboard.writeText(window.location.href);
      setCopied(true);
    } catch {
      setCopied(false);
      window.prompt(t("Copie el enlace de esta ficha:"), window.location.href);
    }
  };

  const labels = data?.field_labels || {};
  const entries = Object.entries(data?.body || {}).filter(([, value]) => String(value || "").trim());
  const meta = data
    ? [
        [t("Clúster"), ts(data.cluster)],
        [t("Tipo de tecnología"), ts(data.tech_type)],
        [t("Fase de desarrollo"), ts(data.phase_label)],
        [t("Horizonte"), ts(data.ttm_band_label)],
        [t("Producto"), ts(data.product_level_label) || t("Ficha")],
        [t("Publicada"), data.published_at ? fmtDate(data.published_at) : ""],
      ]
    : [];

  return (
    <PublicShell
      page="ficha"
      kicker={t("Ficha pública")}
      title={data?.title || (error ? t("Expediente no disponible") : t("Cargando…"))}
      lead={
        data
          ? [data.inn_name, ts(data.cluster), ts(data.ttm_band_label)].filter(Boolean).join(" · ")
          : undefined
      }
    >
      {error && (
        <>
          <p className="public-submit-error" role="alert">{error}</p>
          {searchOn && (
            <p className="public-submit-foot">
              <Link to="/expedientes">{t("Volver al buscador")}</Link>
            </p>
          )}
        </>
      )}

      {data && (
        <article className="iets-dossier is-public">
          <header className="iets-dossier-mast">
            <div className="iets-dossier-brand">IETS</div>
            <div>
              <p className="iets-dossier-kicker">{t("Consulta pública · Escaneo de horizonte")}</p>
              <h2>{data.title}</h2>
              <p className="iets-dossier-sub">
                {[data.commercial_name, data.inn_name && t("DCI {name}", { name: data.inn_name }), data.manufacturer]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
            </div>
          </header>

          <div className="public-fiche-meta pb-meta" data-testid="public-fiche-meta">
            {meta.map(([label, value]) => (
              <div key={label}>
                <b>{label}</b>
                <span>{value || "-"}</span>
              </div>
            ))}
          </div>

          {data.indication && (
            <p className="pb-indication">
              <b>{t("Indicación")}:</b> {data.indication}
            </p>
          )}

          {entries.length > 2 && (
            <nav className="pb-toc" aria-label={t("Contenido de la ficha")}>
              <strong>{t("Contenido de la ficha")}</strong>
              <ol>
                {entries.map(([key]) => (
                  <li key={key}>
                    <a href={`#pb-${key}`}>{ts(labels[key]) || key}</a>
                  </li>
                ))}
                <li>
                  <a href="#pb-ensayos">{t("Ensayos clínicos asociados")}</a>
                </li>
              </ol>
            </nav>
          )}

          {entries.map(([key, value], index) => (
            <article key={key} id={`pb-${key}`} className="iets-dossier-block">
              <h4>
                <span className="iets-dossier-num-inline">{String(index + 1).padStart(2, "0")}</span>
                {ts(labels[key]) || key}
              </h4>
              {String(value)
                .split("\n")
                .filter((p) => p.trim())
                .map((para, i) => (
                  <p key={`${key}-${i}`}>{para}</p>
                ))}
            </article>
          ))}

          <section className="iets-dossier-block" id="pb-ensayos">
            <h4>{t("Ensayos clínicos asociados")}</h4>
            {(data.nct_ids || []).length === 0 ? (
              <p>{t("Sin identificadores NCT registrados.")}</p>
            ) : (
              <ul>
                {data.nct_ids.map((n) => (
                  <li key={n}>
                    <a href={`https://clinicaltrials.gov/study/${encodeURIComponent(n)}`} target="_blank" rel="noreferrer">
                      {n}
                    </a>
                  </li>
                ))}
              </ul>
            )}
          </section>

          {(data.related || []).length > 0 && (
            <section className="iets-dossier-block" data-testid="public-related">
              <h4>{t("Otras fichas del mismo clúster")}</h4>
              <ul className="pb-related">
                {data.related.map((r) => (
                  <li key={r.id}>
                    <Link to={`/expedientes/${r.id}`}>{r.title}</Link>
                    {r.phase_label ? <span> · {ts(r.phase_label)}</span> : null}
                  </li>
                ))}
              </ul>
            </section>
          )}

          <p className="pb-cite">
            {t("Cómo citar: Instituto de Evaluación Tecnológica en Salud (IETS). {titulo}. Escaneo de horizonte, {version}{fecha}.", {
              titulo: data.title,
              version: data.version_label || "",
              fecha: data.published_at ? `, ${fmtDate(data.published_at)}` : "",
            })}
          </p>

          <div className="eval-actions">
            <Button
              variant="secondary"
              onClick={() => window.open(`/api/public/technologies/${id}/export?format=pdf`, "_blank", "noopener")}
            >
              {t("Descargar ficha técnica")}
            </Button>
            <Button
              variant="outline"
              onClick={() => window.open(`/api/public/technologies/${id}/export`, "_blank", "noopener")}
            >
              {t("Ver versión web")}
            </Button>
            <Button variant="outline" onClick={copyLink} data-testid="public-copy-link">
              {copied ? t("Enlace copiado") : t("Copiar enlace")}
            </Button>
            {searchOn && <Link to="/expedientes">{t("Volver al buscador")}</Link>}
          </div>
        </article>
      )}
    </PublicShell>
  );
}
