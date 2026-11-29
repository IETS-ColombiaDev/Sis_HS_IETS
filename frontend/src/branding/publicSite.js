import { useEffect, useState } from "react";
import axios from "axios";

/**
 * Configuración de las páginas públicas que el administrador fija en
 * Configuración › Páginas públicas: cuáles están encendidas, sus textos, los
 * campos y el logo. Se pide una sola vez por carga de la aplicación y la última
 * copia queda en el navegador para pintar de inmediato.
 *
 * Un texto vacío significa «el de fábrica»: la página usa el suyo, traducido.
 */
const CACHE_KEY = "iets_hs_public_site";
const EMPTY = { pages: {}, footer: "", fiche_fields: null, submit_fields: {}, logo: { logo: "", version: "" }, loaded: false };

let current = readCache();
let request = null;
const listeners = new Set();

function readCache() {
  try {
    const raw = JSON.parse(localStorage.getItem(CACHE_KEY) || "null");
    return raw && typeof raw === "object" && raw.pages ? { ...EMPTY, ...raw, loaded: false } : EMPTY;
  } catch {
    return EMPTY;
  }
}

function publish(next) {
  current = next;
  try {
    localStorage.setItem(CACHE_KEY, JSON.stringify(next));
  } catch {
    /* sin almacenamiento: se vuelve a pedir al entrar */
  }
  listeners.forEach((fn) => fn(next));
}

/** Vuelve a pedir la configuración (la usa el panel después de guardar). */
export function refreshPublicSite() {
  request = axios
    .get("/api/public/site")
    .then(({ data }) => publish({ ...EMPTY, ...data, loaded: true }))
    .catch(() => publish({ ...current, loaded: true }));
  return request;
}

export function usePublicSite() {
  const [site, setSite] = useState(current);
  useEffect(() => {
    listeners.add(setSite);
    if (!request) refreshPublicSite();
    else setSite(current);
    return () => listeners.delete(setSite);
  }, []);
  return site;
}

/** Una página está encendida salvo que el panel diga lo contrario. */
export function pageEnabled(site, key) {
  return site?.pages?.[key]?.enabled !== false;
}

/** Texto que el administrador escribió para una página, o cadena vacía si dejó el de fábrica. */
export function pageText(site, key, field) {
  return site?.pages?.[key]?.[field] || "";
}

/** Cómo se pide un campo del formulario de postulación: opcional, obligatorio u oculto. */
export function submitMode(site, field) {
  return site?.submit_fields?.[field] || "opcional";
}
