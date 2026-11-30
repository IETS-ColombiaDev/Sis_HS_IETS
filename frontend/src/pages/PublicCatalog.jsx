import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import axios from "axios";
import PublicShell from "../components/PublicShell";
import Button from "../components/Button";
import { t, ts, fmtDate } from "../i18n";
import "./public.css";

const PAGE_SIZE = 20;
const FILTER_KEYS = ["cluster_id", "tech_type_id", "phase", "year"];
const SORTS = [
  ["recientes", t("Publicación más reciente")],
  ["antiguos", t("Publicación más antigua")],
  ["nombre", t("Nombre (A-Z)")],
];

function errorText(err, fallback) {
  if (err?.response?.status === 429) return t("Demasiadas consultas desde esta dirección. Intente de nuevo en un minuto.");
  if (!err?.response) return t("No hay conexión con la plataforma. Revise su red e intente de nuevo.");
  return fallback;
}

/**
 * Consulta publica de expedientes (RF18): busqueda por texto y filtros por
 * cluster, tipologia, fase de desarrollo y ano de publicacion, con paginacion.
 * La busqueda vive en la direccion: se puede compartir y el boton Atras funciona.
 */
export default function PublicCatalog() {
  const [params, setParams] = useSearchParams();
  const q = params.get("q") || "";
  const sort = SORTS.some(([code]) => code === params.get("sort")) ? params.get("sort") : "recientes";
  const page = Math.max(0, (Number(params.get("pagina")) || 1) - 1);
  const filters = useMemo(
    () => Object.fromEntries(FILTER_KEYS.map((key) => [key, params.get(key) || ""])),
    [params]
  );

  const [text, setText] = useState(q);
  const [options, setOptions] = useState(null);
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [stats, setStats] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    document.title = `${t("Expedientes de tecnologías emergentes")} · IETS`;
    axios.get("/api/public/strategy/stats").then((res) => setStats(res.data)).catch(() => {});
    axios.get("/api/public/technologies/filters").then((res) => setOptions(res.data)).catch(() => {});
  }, []);

  useEffect(() => setText(q), [q]);

  const query = useMemo(() => {
    const out = { sort };
    if (q) out.q = q;
    FILTER_KEYS.forEach((key) => {
      if (filters[key]) out[key] = filters[key];
    });
    return out;
  }, [q, sort, filters]);

  useEffect(() => {
    let alive = true;
    setError("");
    setLoading(true);
    axios
      .get("/api/public/technologies", { params: { ...query, limit: PAGE_SIZE, offset: page * PAGE_SIZE } })
      .then((list) => {
        if (!alive) return;
        setItems(list.data);
        const count = Number(list.headers["x-total-count"]);
        setTotal(Number.isFinite(count) ? count : list.data.length);
      })
      .catch((err) => {
        if (!alive) return;
        setItems([]);
        setError(errorText(err, t("No se pudo cargar el catálogo público. Intente de nuevo.")));
      })
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [query, page, attempt]);

  // Cada cambio de criterio vuelve a la primera pagina.
  const update = (changes, { keepPage = false } = {}) => {
    const next = new URLSearchParams(params);
    Object.entries(changes).forEach(([key, value]) => {
      if (value) next.set(key, value);
      else next.delete(key);
    });
    if (!keepPage) next.delete("pagina");
    if (next.get("sort") === "recientes") next.delete("sort");
    setParams(next);
  };

  const goTo = (index) => {
    update({ pagina: index > 0 ? String(index + 1) : "" }, { keepPage: true });
    window.scrollTo({ top: 0 });
  };

  const clear = () => {
    setText("");
    setParams(new URLSearchParams());
  };

  const filtered = Boolean(q) || Object.values(filters).some(Boolean);
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const hasOptions =
    options && (options.clusters.length > 1 || options.tech_types.length > 1 || options.phases.length > 1 || options.years.length > 1);
  const exportUrl = `/api/public/technologies/export?${new URLSearchParams(query).toString()}`;

  const chips = [];
  if (q) chips.push({ key: "q", label: t("Texto: {q}", { q }) });
  if (options) {
    const cluster = options.clusters.find((c) => String(c.id) === filters.cluster_id);
    const type = options.tech_types.find((c) => String(c.id) === filters.tech_type_id);
    const phase = options.phases.find((p) => p.code === filters.phase);
    if (cluster) chips.push({ key: "cluster_id", label: ts(cluster.name) });
    if (type) chips.push({ key: "tech_type_id", label: ts(type.name) });
    if (phase) chips.push({ key: "phase", label: ts(phase.name) });
  }
  if (filters.year) chips.push({ key: "year", label: t("Publicadas en {year}", { year: filters.year }) });

  return (
    <PublicShell
      page="expedientes"
      wide
      kicker={t("Consulta pública")}
      title={t("Expedientes de tecnologías emergentes")}
      lead={t("Fichas técnicas ya publicadas por el IETS. No incluye modelaciones presupuestales, comparadores estratégicos ni documentos confidenciales.")}
    >
      {stats && (
        <div className="public-kpis">
          <div>
            <b>{stats.published}</b>
            <span title={t("Tecnologías cuyo informe ya fue publicado. Algunas pueden no tener ficha pública por confidencialidad.")}>{t("Tecnologías publicadas")}</span>
          </div>
          <div>
            <b>{stats.cycles}</b>
            <span>{t("Ciclos formales")}</span>
          </div>
          {stats.last_published_at && (
            <div>
              <b className="is-date">{fmtDate(stats.last_published_at)}</b>
              <span>{t("Última publicación")}</span>
            </div>
          )}
        </div>
      )}

      <form
        className="public-search"
        role="search"
        onSubmit={(e) => {
          e.preventDefault();
          update({ q: text.trim() });
        }}
      >
        <input
          value={text}
          onChange={(e) => setText(e.target.value.slice(0, 80))}
          placeholder={t("Buscar por nombre comercial, denominación común internacional o indicación")}
          aria-label={t("Buscar expediente")}
        />
        <Button type="submit">{t("Buscar")}</Button>
      </form>
      <p className="pb-hint">{t("Busca sin importar tildes ni mayúsculas. También por fabricante, clúster o número de ensayo (NCT).")}</p>

      <div className="public-filters" data-testid="public-filters">
        {hasOptions && options.clusters.length > 1 && (
          <select aria-label={t("Filtrar por clúster")} value={filters.cluster_id} onChange={(e) => update({ cluster_id: e.target.value })}>
            <option value="">{t("Todos los clústeres")}</option>
            {options.clusters.map((c) => (
              <option key={c.id} value={c.id}>{`${ts(c.name)} (${c.count})`}</option>
            ))}
          </select>
        )}
        {hasOptions && options.tech_types.length > 1 && (
          <select aria-label={t("Filtrar por tipo de tecnología")} value={filters.tech_type_id} onChange={(e) => update({ tech_type_id: e.target.value })}>
            <option value="">{t("Todos los tipos de tecnología")}</option>
            {options.tech_types.map((type) => (
              <option key={type.id} value={type.id}>{`${ts(type.name)} (${type.count})`}</option>
            ))}
          </select>
        )}
        {hasOptions && options.phases.length > 1 && (
          <select aria-label={t("Filtrar por fase de desarrollo")} value={filters.phase} onChange={(e) => update({ phase: e.target.value })}>
            <option value="">{t("Todas las fases")}</option>
            {options.phases.map((p) => (
              <option key={p.code} value={p.code}>{`${ts(p.name)} (${p.count})`}</option>
            ))}
          </select>
        )}
        {hasOptions && options.years.length > 1 && (
          <select aria-label={t("Filtrar por año de publicación")} value={filters.year} onChange={(e) => update({ year: e.target.value })}>
            <option value="">{t("Todos los años")}</option>
            {options.years.map((y) => (
              <option key={y} value={y}>{`${y} (${options.year_counts?.[y] ?? 0})`}</option>
            ))}
          </select>
        )}
        <select aria-label={t("Ordenar resultados")} value={sort} onChange={(e) => update({ sort: e.target.value })} data-testid="public-sort">
          {SORTS.map(([code, label]) => (
            <option key={code} value={code}>{label}</option>
          ))}
        </select>
      </div>

      {chips.length > 0 && (
        <div className="pb-chips" data-testid="public-chips">
          {chips.map((chip) => (
            <button
              key={chip.key}
              type="button"
              className="pb-chip"
              onClick={() => {
                if (chip.key === "q") setText("");
                update({ [chip.key]: "" });
              }}
              aria-label={t("Quitar el filtro {filtro}", { filtro: chip.label })}
            >
              {chip.label} <span aria-hidden="true">×</span>
            </button>
          ))}
          <button type="button" className="public-filters-clear" onClick={clear}>
            {t("Quitar filtros")}
          </button>
        </div>
      )}

      {error && (
        <p className="public-submit-error" role="alert">
          {error}{" "}
          <button type="button" className="public-filters-clear" onClick={() => setAttempt((n) => n + 1)}>
            {t("Reintentar")}
          </button>
        </p>
      )}
      {loading && <p className="public-submit-lead">{t("Cargando expedientes...")}</p>}

      {!loading && !error && items.length === 0 && (
        <p className="public-submit-lead">
          {filtered ? t("No hay expedientes públicos que coincidan con la búsqueda.") : t("Aún no hay expedientes publicados.")}
        </p>
      )}
      {!loading && !error && items.length > 0 && (
        <div className="pb-count-row">
          <p className="public-submit-lead" data-testid="public-count" aria-live="polite">
            {filtered
              ? total === 1
                ? t("1 expediente con estos criterios")
                : t("{n} expedientes con estos criterios", { n: total })
              : total === 1
                ? t("1 expediente")
                : t("{n} expedientes", { n: total })}
          </p>
          <a className="pb-download" href={exportUrl} data-testid="public-export">
            {t("Descargar estos resultados (CSV)")}
          </a>
        </div>
      )}

      <ul className="public-fiche-list">
        {!loading &&
          items.map((item) => (
            <li key={item.id}>
              <Link to={`/expedientes/${item.id}`} data-testid={`public-item-${item.id}`}>
                <strong>{item.title}</strong>
                <span>{[item.inn_name, item.commercial_name !== item.title ? item.commercial_name : ""].filter(Boolean).join(" · ")}</span>
                {item.indication && <span className="pb-excerpt">{item.indication}</span>}
                <span className="pb-tags">
                  {item.cluster && <i className="pb-tag">{ts(item.cluster)}</i>}
                  {item.tech_type && <i className="pb-tag">{ts(item.tech_type)}</i>}
                  {item.phase_label && <i className="pb-tag is-phase">{ts(item.phase_label)}</i>}
                  {item.published_at && <i className="pb-tag is-plain">{t("Publicada el {fecha}", { fecha: fmtDate(item.published_at) })}</i>}
                </span>
                {(item.nct_ids || []).length > 0 && (
                  <em>{t("Ensayos: {ids}", { ids: item.nct_ids.slice(0, 3).join(", ") })}</em>
                )}
              </Link>
            </li>
          ))}
      </ul>

      {!loading && pages > 1 && (
        <nav className="public-pager" aria-label={t("Páginas de resultados")}>
          <Button variant="outline" disabled={page === 0} onClick={() => goTo(page - 1)}>
            {t("Anterior")}
          </Button>
          <span>{t("Página {page} de {pages}", { page: page + 1, pages })}</span>
          <Button variant="outline" disabled={page + 1 >= pages} onClick={() => goTo(page + 1)}>
            {t("Siguiente")}
          </Button>
        </nav>
      )}
    </PublicShell>
  );
}
