import { useCallback, useEffect, useRef, useState } from "react";
import api, { apiError } from "../api/client";
import { refreshPublicSite } from "../branding/publicSite";
import { Card, SectionTitle } from "./Card";
import Button from "./Button";
import Badge from "./Badge";
import Icon from "./Icon";
import ConfirmDialog from "./ConfirmDialog";
import { Input, Textarea } from "./Field";
import { t, ts } from "../i18n";

const TEXT_FIELDS = {
  title: { label: t("Título"), help: t("Vacío: se usa el de fábrica, que se traduce al idioma de quien mira.") },
  lead: { label: t("Texto de entrada"), help: t("La frase bajo el título. Vacío: el de fábrica.") },
  notice: { label: t("Aviso destacado"), help: t("Opcional. Sale en un recuadro al inicio de la página: sirve para anunciar un cierre, una fecha o un cambio.") },
};
// La ficha toma su título de la tecnología: solo admite el aviso.
const TEXTS_BY_PAGE = { ficha: ["notice"] };
const MODE_LABEL = { opcional: t("Opcional"), obligatorio: t("Obligatorio"), oculto: t("Oculto") };

/**
 * Configuración › Páginas públicas: encender y apagar cada página, cambiar sus
 * textos, elegir los campos de la ficha y del formulario de postulación, cargar un
 * logo propio y copiar el enlace de cada una.
 */
export default function PublicSitePanel({ toast }) {
  const [data, setData] = useState(null);
  const [form, setForm] = useState(null);
  const [busy, setBusy] = useState("");
  const [confirmReset, setConfirmReset] = useState(false);
  const fileRef = useRef(null);

  const take = (d) => {
    setData(d);
    setForm(JSON.parse(JSON.stringify(d.config)));
  };

  const load = useCallback(async () => {
    try {
      const res = await api.get("/config/public-site");
      take(res.data);
    } catch (e) {
      toast?.error(apiError(e, t("No se pudo cargar la configuración de las páginas públicas")));
    }
  }, [toast]);

  useEffect(() => {
    load();
  }, [load]);

  if (!data || !form) return null;
  const dirty = JSON.stringify(form) !== JSON.stringify(data.config);
  const setPage = (key, changes) => setForm((f) => ({ ...f, pages: { ...f.pages, [key]: { ...f.pages[key], ...changes } } }));

  const run = async (name, action, okMessage) => {
    setBusy(name);
    try {
      const res = await action();
      if (res?.data?.config) take(res.data);
      if (okMessage) toast?.success(okMessage);
      // Las páginas públicas abiertas en este navegador toman el cambio sin recargar.
      refreshPublicSite();
      return res;
    } catch (e) {
      toast?.error(apiError(e, t("No se pudo guardar")));
      return null;
    } finally {
      setBusy("");
    }
  };

  const save = () => run("save", () => api.put("/config/public-site", form), t("Páginas públicas actualizadas."));

  // Encender o apagar se guarda de inmediato: es lo que más se usa y no debe quedar a medias.
  const toggle = (page) => {
    const enabled = !data.config.pages[page.key].enabled;
    const changes = { [page.key]: { enabled } };
    // El buscador y la ficha van juntos al apagar la ficha.
    if (page.key === "ficha" && !enabled) changes.expedientes = { enabled: false };
    return run(
      `toggle-${page.key}`,
      () => api.put("/config/public-site", { pages: changes }),
      enabled ? t("«{pagina}» quedó encendida.", { pagina: ts(page.label) }) : t("«{pagina}» quedó apagada.", { pagina: ts(page.label) })
    );
  };

  const copy = async (url) => {
    try {
      await navigator.clipboard.writeText(url);
      toast?.success(t("Enlace copiado."));
    } catch {
      window.prompt(t("Copie el enlace:"), url);
    }
  };

  const uploadLogo = async (file) => {
    if (!file) return;
    const body = new FormData();
    body.append("file", file);
    setBusy("logo");
    try {
      const res = await api.put("/config/public-site/logo", body);
      setData((d) => ({ ...d, logo: res.data }));
      toast?.success(t("Logo de las páginas públicas actualizado."));
      refreshPublicSite();
    } catch (e) {
      toast?.error(apiError(e, t("No se pudo cargar el logo")));
    } finally {
      setBusy("");
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  const removeLogo = async () => {
    setBusy("logo");
    try {
      const res = await api.delete("/config/public-site/logo");
      setData((d) => ({ ...d, logo: res.data }));
      toast?.success(t("Logo quitado: las páginas públicas usan el institucional."));
      refreshPublicSite();
    } catch (e) {
      toast?.error(apiError(e, t("No se pudo quitar el logo")));
    } finally {
      setBusy("");
    }
  };

  const toggleFicheField = (key) =>
    setForm((f) => ({
      ...f,
      fiche_fields: f.fiche_fields.includes(key) ? f.fiche_fields.filter((k) => k !== key) : data.fiche_fields.map((x) => x.key).filter((k) => k === key || f.fiche_fields.includes(k)),
    }));

  return (
    <div data-testid="public-site-panel" style={{ display: "grid", gap: 16 }}>
      {data.pages.map((page) => {
        const saved = data.config.pages[page.key];
        const texts = TEXTS_BY_PAGE[page.key] || ["title", "lead", "notice"];
        return (
          <Card key={page.key} data-testid={`public-page-${page.key}`}>
            <SectionTitle
              right={
                <div className="fb-toolbar">
                  <Badge tone={saved.enabled ? "ok" : "warning"}>{saved.enabled ? t("Encendida") : t("Apagada")}</Badge>
                  {page.can_disable ? (
                    <Button
                      size="sm"
                      variant={saved.enabled ? "outline" : "primary"}
                      loading={busy === `toggle-${page.key}`}
                      onClick={() => toggle(page)}
                      data-testid={`public-toggle-${page.key}`}
                    >
                      {saved.enabled ? t("Apagar") : t("Encender")}
                    </Button>
                  ) : (
                    <span className="psp-fixed">{t("Siempre encendida")}</span>
                  )}
                </div>
              }
            >
              {ts(page.label)}
            </SectionTitle>
            <p className="psp-about">{ts(page.about)}</p>

            <div className="psp-url">
              <span className="psp-url-label">{t("Enlace")}</span>
              <code data-testid={`public-url-${page.key}`}>{page.url}</code>
              {page.shareable ? (
                <>
                  <Button size="sm" variant="ghost" onClick={() => copy(page.url)} data-testid={`public-copy-${page.key}`}>
                    <Icon name="link" size={14} /> {t("Copiar")}
                  </Button>
                  <a href={page.url} target="_blank" rel="noopener noreferrer" className="psp-open">
                    <Icon name="external" size={14} /> {t("Abrir")}
                  </a>
                </>
              ) : (
                <span className="psp-fixed">
                  {page.key === "ficha" ? t("Cada ficha tiene su enlace: se copia desde la propia ficha.") : t("Cada revisor recibe su enlace personal al ser invitado.")}
                </span>
              )}
            </div>

            <div className="psp-texts">
              {texts.map((field) =>
                field === "title" ? (
                  <Input
                    key={field}
                    id={`psp-${page.key}-${field}`}
                    label={TEXT_FIELDS[field].label}
                    help={TEXT_FIELDS[field].help}
                    maxLength={data.limits.title}
                    value={form.pages[page.key][field]}
                    onChange={(e) => setPage(page.key, { [field]: e.target.value })}
                  />
                ) : (
                  <Textarea
                    key={field}
                    id={`psp-${page.key}-${field}`}
                    label={TEXT_FIELDS[field].label}
                    help={TEXT_FIELDS[field].help}
                    rows={2}
                    maxLength={data.limits[field]}
                    value={form.pages[page.key][field]}
                    onChange={(e) => setPage(page.key, { [field]: e.target.value })}
                  />
                )
              )}
            </div>

            {page.key === "ficha" && (
              <div data-testid="public-fiche-fields">
                <h4 className="source-section-title">{t("Campos que muestra la ficha")}</h4>
                <div className="psp-checks">
                  {data.fiche_fields.map((field) => (
                    <label key={field.key} className="fb-check">
                      <input type="checkbox" checked={form.fiche_fields.includes(field.key)} onChange={() => toggleFicheField(field.key)} />
                      {ts(field.label)}
                    </label>
                  ))}
                </div>
                <p className="psp-note">
                  {t("Nunca se publican, se elija lo que se elija: {lista}. Tampoco los campos que cada expediente marque como confidenciales.", {
                    lista: data.never_public.map((name) => ts(name)).join(", "),
                  })}
                </p>
              </div>
            )}

            {page.key === "postular" && (
              <div data-testid="public-submit-fields">
                <h4 className="source-section-title">{t("Campos del formulario")}</h4>
                <div className="psp-modes">
                  {data.submit_fields.map((field) => (
                    <label key={field.key} className="psp-mode">
                      <span>{ts(field.label)}</span>
                      <select
                        className="filter-select"
                        value={form.submit_fields[field.key]}
                        onChange={(e) => setForm((f) => ({ ...f, submit_fields: { ...f.submit_fields, [field.key]: e.target.value } }))}
                        aria-label={t("Cómo se pide {campo}", { campo: ts(field.label) })}
                        data-testid={`public-submit-mode-${field.key}`}
                      >
                        {data.submit_modes.map((mode) => (
                          <option key={mode} value={mode}>{MODE_LABEL[mode] || mode}</option>
                        ))}
                      </select>
                    </label>
                  ))}
                </div>
                <p className="psp-note">
                  {t("Siempre se piden: {lista}.", { lista: data.submit_fixed.map((name) => ts(name)).join("; ") })}
                </p>
              </div>
            )}
          </Card>
        );
      })}

      <Card data-testid="public-site-indexing">
        <SectionTitle>{t("Buscadores (Google, Bing)")}</SectionTitle>
        <label className="psp-index-toggle">
          <input
            type="checkbox"
            checked={Boolean(data.config.search_indexing)}
            disabled={busy === "indexing"}
            data-testid="public-site-indexing-toggle"
            onChange={(e) => {
              const allow = e.target.checked;
              run(
                "indexing",
                () => api.put("/config/public-site", { search_indexing: allow }),
                allow ? t("Los buscadores pueden indexar las páginas públicas encendidas.") : t("Los buscadores ya no indexan el sitio.")
              );
            }}
          />
          <span>
            <strong>{t("Permitir que los buscadores indexen las páginas públicas")}</strong>
            <small>
              {t("Apagado (recomendado mientras no se publique): robots.txt bloquea todo el sitio y cada respuesta lleva «noindex». Encendido: solo se indexan el buscador de expedientes, Transparencia y Postular, si están encendidas. El sistema interno y el portal del revisor nunca se indexan.")}
            </small>
          </span>
        </label>
      </Card>

      <Card data-testid="public-site-general">
        <SectionTitle>{t("Pie de página y logo")}</SectionTitle>
        <Textarea
          id="psp-footer"
          label={t("Pie de página de todas las páginas públicas")}
          help={t("Vacío: se usa el de fábrica.")}
          rows={2}
          maxLength={data.limits.footer}
          value={form.footer}
          onChange={(e) => setForm((f) => ({ ...f, footer: e.target.value }))}
        />
        <h4 className="source-section-title">{t("Logo de las páginas públicas")}</h4>
        <div className="psp-logo">
          <div className="psp-logo-box" data-testid="public-logo-preview">
            {data.logo.logo ? <img src={data.logo.logo} alt={t("Logo de las páginas públicas")} /> : <span>{t("Usa el institucional")}</span>}
          </div>
          <div>
            <p className="psp-note" style={{ marginTop: 0 }}>
              {t("Opcional. Si carga uno, las páginas públicas lo muestran en lugar del logo institucional. PNG, JPG o WebP de hasta {kb} KB.", { kb: data.logo_max_kb })}
            </p>
            <div className="fb-toolbar">
              <input ref={fileRef} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={(e) => uploadLogo(e.target.files?.[0])} data-testid="public-logo-input" />
              <Button size="sm" variant="secondary" loading={busy === "logo"} onClick={() => fileRef.current?.click()}>
                {data.logo.logo ? t("Cambiar logo") : t("Cargar logo")}
              </Button>
              {data.logo.logo && (
                <Button size="sm" variant="ghost" onClick={removeLogo} disabled={busy === "logo"} data-testid="public-logo-remove">
                  {t("Quitar")}
                </Button>
              )}
            </div>
          </div>
        </div>
      </Card>

      <div className="psp-save">
        <span>{dirty ? t("Hay cambios de textos o campos sin guardar.") : t("Los textos y campos están guardados.")}</span>
        <div className="fb-toolbar">
          <Button variant="ghost" onClick={() => setConfirmReset(true)} data-testid="public-site-reset">
            {t("Restaurar todo")}
          </Button>
          <Button variant="secondary" disabled={!dirty} onClick={() => setForm(JSON.parse(JSON.stringify(data.config)))}>
            {t("Descartar cambios")}
          </Button>
          <Button onClick={save} loading={busy === "save"} disabled={!dirty} data-testid="public-site-save">
            {t("Guardar textos y campos")}
          </Button>
        </div>
      </div>

      <ConfirmDialog
        open={confirmReset}
        onClose={() => setConfirmReset(false)}
        onConfirm={async () => {
          setConfirmReset(false);
          await run("reset", () => api.post("/config/public-site/reset"), t("Páginas públicas restauradas a como venían."));
        }}
        title={t("Restaurar las páginas públicas")}
        message={t("Todas las páginas quedan encendidas, con los textos de fábrica y todos los campos. El logo no cambia.")}
        confirmLabel={t("Restaurar")}
      />
    </div>
  );
}
