/**
 * Traducción de títulos de contenido (señales, fuentes) al idioma de la interfaz.
 *
 * Algunas fuentes publican en japonés, chino u otros idiomas. Este gancho pide
 * al servidor la traducción de los textos que lo necesitan; el servidor la hace
 * una vez con el modelo de IA y la guarda. Mientras llega, o si no hay IA, se
 * muestra el original. El modo (Configuración › IA) dice qué se traduce:
 * «otras_escrituras» (por omisión), «todo» o «apagada».
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import api from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { getLanguage } from "./index";

// Griego, cirílico, hebreo, árabe, devanagari, tailandés, japonés, chino y coreano.
const FOREIGN = /[\u0370-\u03ff\u0400-\u04ff\u0590-\u05ff\u0600-\u06ff\u0900-\u097f\u0e00-\u0e7f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff\uff66-\uff9f]/;
const MAX_PER_REQUEST = 60;
// lang|texto -> traducción ("" = se preguntó y no hay traducción por ahora).
const cache = new Map();
const inFlight = new Set();

export function hasForeignScript(text) {
  return FOREIGN.test(String(text || ""));
}

function lang() {
  return getLanguage().startsWith("en") ? "en" : "es";
}

function shouldAsk(text, mode) {
  if (!text || mode === "apagada") return false;
  // En «todo» el servidor decide por el idioma del texto; aquí solo se filtra lo obvio.
  return mode === "todo" ? text.length > 3 : hasForeignScript(text);
}

export default function useContentTranslation(texts) {
  const { status, user } = useAuth();
  const mode = status?.translation_mode || "otras_escrituras";
  const [, setVersion] = useState(0);
  const code = lang();

  const wanted = useMemo(() => {
    const out = [];
    for (const raw of texts || []) {
      const text = String(raw || "").replace(/\s+/g, " ").trim();
      const key = `${code}|${text}`;
      if (shouldAsk(text, mode) && !cache.has(key) && !inFlight.has(key) && !out.includes(text)) out.push(text);
    }
    return out.slice(0, MAX_PER_REQUEST);
  }, [texts, mode, code]);

  useEffect(() => {
    if (!user || !wanted.length) return undefined;
    let alive = true;
    const keys = wanted.map((text) => `${code}|${text}`);
    keys.forEach((k) => inFlight.add(k));
    api
      .post("/translate", { texts: wanted, lang: code }, { timeout: 90_000 })
      .then(({ data }) => {
        const found = data?.translations || {};
        wanted.forEach((text) => cache.set(`${code}|${text}`, found[text] || ""));
      })
      .catch(() => {
        /* sin traducción: se muestra el original */
      })
      .finally(() => {
        keys.forEach((k) => inFlight.delete(k));
        if (alive) setVersion((v) => v + 1);
      });
    return () => {
      alive = false;
    };
  }, [wanted, code, user]);

  /** El texto en el idioma de la interfaz si ya hay traducción; si no, el original. */
  const tx = useCallback(
    (text) => {
      const clean = String(text || "").replace(/\s+/g, " ").trim();
      return cache.get(`${code}|${clean}`) || text;
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [code, wanted]
  );
  return tx;
}
