import { Link, NavLink } from "react-router-dom";
import Icon from "./Icon";
import LanguageSwitch from "./LanguageSwitch";
import { BrandMark } from "../branding/BrandingContext";
import { pageEnabled, pageText, usePublicSite } from "../branding/publicSite";
import { t } from "../i18n";

/**
 * Marco institucional de las pantallas publicas.
 * Evita que postular, expedientes, transparencia y revision parezcan formularios sueltos.
 *
 * `page` es la clave de la pagina en Configuracion › Paginas publicas: con ella el
 * marco aplica lo que el administrador fijo (apagada, titulo, entrada, aviso) y el
 * menu solo ofrece las paginas encendidas.
 */
export default function PublicShell({ kicker, title, lead, children, wide, page = "" }) {
  const site = usePublicSite();
  const off = Boolean(page) && !pageEnabled(site, page);
  const shownTitle = (page && pageText(site, page, "title")) || title;
  const shownLead = (page && pageText(site, page, "lead")) || lead;
  const notice = page ? pageText(site, page, "notice") : "";
  // La portada del marco: la primera pagina encendida.
  const home = ["transparencia", "expedientes", "postular"].find((key) => pageEnabled(site, key));
  const logo = site.logo?.logo || "";

  return (
    <div className="public-shell">
      <header className="public-shell-bar">
        <Link to={home ? `/${home}` : "/login"} className="public-shell-brand">
          {logo ? (
            <div className="public-shell-mark brand-mark has-logo" data-testid="public-logo">
              <img src={logo} alt={t("Logo institucional")} />
            </div>
          ) : (
            <BrandMark className="public-shell-mark" iconSize={20} />
          )}
          <span>
            <strong>{t("Escaneo de Horizonte")}</strong>
            <em>IETS Colombia</em>
          </span>
        </Link>
        <nav className="public-shell-nav">
          {pageEnabled(site, "expedientes") && <NavLink to="/expedientes">{t("Expedientes")}</NavLink>}
          {pageEnabled(site, "transparencia") && <NavLink to="/transparencia">{t("Transparencia")}</NavLink>}
          {pageEnabled(site, "postular") && <NavLink to="/postular">{t("Postular tecnología")}</NavLink>}
          <NavLink to="/login" className="public-shell-access">
            {t("Acceso institucional")}
          </NavLink>
          <LanguageSwitch />
        </nav>
      </header>

      <main className={`public-shell-main${wide && !off ? " is-wide" : ""}`}>
        {off ? (
          <div data-testid="public-page-off">
            <p className="public-submit-kicker">{kicker}</p>
            <h1>{t("Esta página no está disponible")}</h1>
            <p className="public-submit-lead">
              {t("El IETS la tiene cerrada en este momento. Puede volver más tarde o consultar las otras páginas públicas.")}
            </p>
            {home && (
              <p className="public-submit-foot">
                <Link to={`/${home}`}>
                  <Icon name="external" size={14} /> {t("Ir a las páginas disponibles")}
                </Link>
              </p>
            )}
          </div>
        ) : (
          <>
            {kicker && <p className="public-submit-kicker">{kicker}</p>}
            {shownTitle && <h1>{shownTitle}</h1>}
            {shownLead && <p className="public-submit-lead">{shownLead}</p>}
            {notice && (
              <p className="fa-notice fa-notice--info" data-testid="public-notice" style={{ whiteSpace: "pre-wrap" }}>
                {notice}
              </p>
            )}
            {children}
          </>
        )}
      </main>

      <footer className="public-shell-foot">
        {site.footer ||
          t("Instituto de Evaluación Tecnológica en Salud. Las fichas públicas no incluyen modelaciones presupuestales ni información confidencial.")}
      </footer>
    </div>
  );
}
