import { useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import api, { AI_TIMEOUT } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { aiEnabled } from "../ai/status";
import { HOWTO, NAV, SUGGESTED, fold, matchHowto, screenLabel } from "../constants/navigation";
import { t, tr } from "../i18n";
import Icon from "./Icon";
import Markdown from "./Markdown";
import "./nav-assistant.css";

const STORE_KEY = "iets_hs_nav_assistant";
// Pantallas con una caja de escritura fija abajo: el boton sube para no taparla.
const RAISED = new Set(["/chat"]);
const DEFAULT_SUGGESTED = [t("¿Qué tengo pendiente?"), t("¿Cómo clasifico una señal?"), t("¿Cómo califico P1 a P6?")];

function loadHistory() {
  try {
    const raw = sessionStorage.getItem(STORE_KEY);
    const data = raw ? JSON.parse(raw) : [];
    return Array.isArray(data) ? data.slice(-30) : [];
  } catch {
    return [];
  }
}

/** "1. a 2. b" en una sola linea se muestra como lista numerada. */
function asSteps(text) {
  const raw = String(text || "");
  if (!/(^|\s)1\.\s/.test(raw) || raw.includes("\n")) return raw;
  return raw.replace(/\s+(\d+)\.\s/g, "\n$1. ").trim();
}

/** Mapa compacto para la IA: solo lo que existe, con lo que el perfil puede hacer. */
function siteMap(can) {
  const screens = NAV.filter((n) => n.to && (!n.permission || can(n.permission)))
    .map((n) => `- ${n.label.replace(/^\d+\.\s*/, "")} (${n.to}): ${n.help || ""}`)
    .join("\n");
  const tasks = HOWTO.map((h) => {
    const allowed = !h.perm || can(h.perm);
    return `* ${h.title}${h.to ? ` [${h.to}]` : ""}${allowed ? "" : ` (${t("SU PERFIL NO TIENE PERMISO")})`}: ${h.steps.join(" ")}`;
  }).join("\n");
  return `${t("PANTALLAS")}\n${screens}\n\n${t("TAREAS")}\n${tasks}\n\n${t("CABECERA: «Guía» (guía rápida), selector de ciclo, menú del usuario (cambiar contraseña, cerrar sesión).")}`;
}

/**
 * Asistente de navegacion: responde "donde/como hago X" con pasos y un boton
 * para ir. Usa la IA si esta activa; si no (o si falla), un buscador local
 * sobre la misma base de conocimiento, asi que siempre responde.
 */
export default function NavAssistant({ onOpenGuide }) {
  const { user, can, status } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [messages, setMessages] = useState(loadHistory);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const listRef = useRef(null);
  const inputRef = useRef(null);
  // La IA puede estar conectada pero apagada para este uso (Configuración › Ajustes de la IA).
  const withAi = aiEnabled(status) && status?.ai_features?.nav !== false;

  useEffect(() => {
    try {
      sessionStorage.setItem(STORE_KEY, JSON.stringify(messages.slice(-30)));
    } catch {
      /* almacenamiento no disponible: la conversacion vive en memoria */
    }
  }, [messages]);

  useEffect(() => {
    if (open) {
      listRef.current?.scrollTo({ top: listRef.current.scrollHeight });
      setTimeout(() => inputRef.current?.focus(), 30);
    }
  }, [open, messages.length]);

  // Ctrl+K (o Cmd+K) abre el asistente desde cualquier pantalla; Esc lo cierra.
  useEffect(() => {
    const onKey = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen((v) => !v);
      } else if (e.key === "Escape" && open) {
        setOpen(false);
      }
    };
    // El botón «Asistente» de la cabecera lo abre sin depender de este componente.
    const onOpen = () => setOpen(true);
    window.addEventListener("keydown", onKey);
    window.addEventListener("nav-assistant:open", onOpen);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("nav-assistant:open", onOpen);
    };
  }, [open]);

  const screen = screenLabel(location.pathname) || t("el sistema");
  const suggestions = SUGGESTED[location.pathname] || DEFAULT_SUGGESTED;

  // Mientras escribe: pantallas que coinciden, para saltar sin preguntar.
  const jump = useMemo(() => {
    const q = fold(text);
    if (q.length < 2) return [];
    return NAV.filter((n) => n.to && (!n.permission || can(n.permission)) && fold(n.label).includes(q)).slice(0, 4);
  }, [text, can]);

  const go = (to) => {
    navigate(to);
    if (window.innerWidth < 640) setOpen(false);
  };

  const localAnswer = (question) => {
    const found = matchHowto(question);
    if (!found.length) {
      // Sin tarea que coincida: pantallas cuyo nombre o ayuda mencionan lo que preguntó.
      const words = fold(question)
        .split(/[^a-z0-9]+/)
        .filter((w) => w.length >= 4);
      const screens = NAV.filter(
        (n) => n.to && (!n.permission || can(n.permission)) && words.some((w) => fold(`${n.label} ${n.help || ""}`).includes(w))
      )
        .slice(0, 3)
        .map((n) => n.to);
      if (screens.length) {
        return { role: "assistant", kind: "ai", content: t("Esto puede estar en estas pantallas:"), routes: screens };
      }
      return {
        role: "assistant",
        kind: "none",
        content: t(
          "No encontré esa opción. Pruebe con otras palabras (por ejemplo «clasificar», «ciclo», «PDF») o abra la Guía para ver el recorrido completo."
        ),
      };
    }
    const [best, ...rest] = found;
    return {
      role: "assistant",
      kind: "howto",
      howto: best.id,
      also: rest.map((r) => r.id),
    };
  };

  const ask = async (raw) => {
    const question = (raw ?? text).trim();
    if (!question || busy) return;
    setText("");
    const history = messages.filter((m) => m.content).slice(-4).map((m) => ({ role: m.role, content: m.content }));
    setMessages((prev) => [...prev, { role: "user", content: question }]);
    const fallback = localAnswer(question);
    if (!withAi) {
      setMessages((prev) => [...prev, fallback]);
      return;
    }
    setBusy(true);
    try {
      const { data } = await api.post(
        "/chat/navigate",
        { question, path: location.pathname, context: siteMap(can), history },
        { timeout: AI_TIMEOUT }
      );
      if (data.ai_used && data.answer) {
        setMessages((prev) => [
          ...prev,
          { role: "assistant", kind: "ai", content: data.answer, routes: data.routes || [], also: fallback.howto ? [fallback.howto] : [] },
        ]);
      } else {
        setMessages((prev) => [...prev, fallback]);
      }
    } catch {
      setMessages((prev) => [...prev, fallback]);
    } finally {
      setBusy(false);
    }
  };

  const renderHowto = (id, compact = false) => {
    const h = HOWTO.find((x) => x.id === id);
    if (!h) return null;
    const allowed = !h.perm || can(h.perm);
    if (compact) {
      return (
        <button key={id} type="button" className="na-chip" onClick={() => ask(h.title)}>
          {h.title}
        </button>
      );
    }
    return (
      <div className="na-howto">
        <strong>{h.title}</strong>
        <ol>
          {h.steps.map((s) => (
            <li key={s}>{s}</li>
          ))}
        </ol>
        {!allowed && (
          <p className="na-warn">
            <Icon name="alert" size={13} /> {t("Su perfil no tiene este permiso: pídaselo a un superadministrador.")}
          </p>
        )}
        <div className="na-actions">
          {h.to && (
            <button type="button" className="na-go" onClick={() => go(h.to)} data-testid={`nav-assistant-go-${h.id}`}>
              {t("Ir a {screen} →", { screen: screenLabel(h.to) })}
            </button>
          )}
          {h.id === "guia" && onOpenGuide && (
            <button type="button" className="na-go" onClick={onOpenGuide}>
              {t("Abrir la guía →")}
            </button>
          )}
        </div>
      </div>
    );
  };

  if (!user) return null;

  return (
    <>
      {!open && (
        <button
          type="button"
          className={`na-fab${RAISED.has(location.pathname) ? " is-raised" : ""}${messages.length === 0 ? " is-new" : ""}`}
          onClick={() => setOpen(true)}
          aria-label={t("Abrir asistente de navegación")}
          title={t("¿Cómo llego a…? (Ctrl+K)")}
          data-testid="nav-assistant-open"
        >
          <Icon name="compass" size={20} />
          <span className="na-fab-label">
            {t("¿Cómo llego a…?")}
            <kbd className="na-kbd">Ctrl K</kbd>
          </span>
        </button>
      )}
      {open && (
        <section className="na-panel" role="dialog" aria-label={t("Asistente de navegación")} data-testid="nav-assistant">
          <header className="na-head">
            <div className="na-avatar">
              <Icon name="compass" size={18} />
            </div>
            <div className="na-head-text">
              <strong>{t("Asistente de navegación")}</strong>
              <span>{withAi ? t("Con IA · le indica dónde está cada cosa") : t("Le indica dónde está cada cosa")}</span>
            </div>
            {messages.length > 0 && (
              <button type="button" className="na-icon-btn" onClick={() => setMessages([])} title={t("Nueva conversación")} aria-label={t("Nueva conversación")}>
                <Icon name="refresh" size={15} />
              </button>
            )}
            <button type="button" className="na-icon-btn" onClick={() => setOpen(false)} aria-label={t("Cerrar asistente")}>
              <Icon name="x" size={16} />
            </button>
          </header>

          <div className="na-body" ref={listRef}>
            <div className="na-msg na-msg--bot">
              <p>
                {user?.name
                  ? tr(
                      "Hola, {name}. Está en <b>{screen}</b>. Pregúnteme cómo hacer algo y le muestro los pasos y el botón para ir.",
                      { name: user.name.split(" ")[0], screen },
                      { b: (c) => <strong>{c}</strong> }
                    )
                  : tr(
                      "Hola. Está en <b>{screen}</b>. Pregúnteme cómo hacer algo y le muestro los pasos y el botón para ir.",
                      { screen },
                      { b: (c) => <strong>{c}</strong> }
                    )}
              </p>
              <div className="na-chips">
                {suggestions.map((s) => (
                  <button key={s} type="button" className="na-chip" onClick={() => ask(s)}>
                    {s}
                  </button>
                ))}
              </div>
              <p className="na-concepts">
                {t("¿Quiere saber qué es algo o cómo se calcula (cribado, priorización, horizonte, modelo analítico)?")}{" "}
                <button
                  type="button"
                  className="na-link"
                  data-testid="nav-assistant-ask-ai"
                  onClick={() => {
                    setOpen(false);
                    navigate(`/chat?desde=${encodeURIComponent(location.pathname)}`);
                  }}
                >
                  {t("Pregúntele al Asistente IA →")}
                </button>
              </p>
            </div>

            {messages.map((m, i) =>
              m.role === "user" ? (
                <div key={i} className="na-msg na-msg--user">
                  {m.content}
                </div>
              ) : (
                <div key={i} className="na-msg na-msg--bot" data-testid="nav-assistant-answer">
                  {m.kind === "ai" && (
                    <>
                      <Markdown>{asSteps(m.content)}</Markdown>
                      {m.routes?.length > 0 && (
                        <div className="na-actions">
                          {m.routes.map((r) => (
                            <button key={r} type="button" className="na-go" onClick={() => go(r)}>
                              {t("Ir a {screen} →", { screen: screenLabel(r) })}
                            </button>
                          ))}
                        </div>
                      )}
                    </>
                  )}
                  {m.kind === "howto" && renderHowto(m.howto)}
                  {m.kind === "none" && (
                    <>
                      <p>{m.content}</p>
                      {onOpenGuide && (
                        <div className="na-actions">
                          <button type="button" className="na-go" onClick={onOpenGuide}>
                            {t("Abrir la guía →")}
                          </button>
                        </div>
                      )}
                    </>
                  )}
                  {m.also?.length > 0 && (
                    <div className="na-also">
                      <span>{t("También puede servirle:")}</span>
                      <div className="na-chips">{m.also.map((id) => renderHowto(id, true))}</div>
                    </div>
                  )}
                </div>
              )
            )}
            {busy && (
              <div className="na-msg na-msg--bot na-typing" aria-live="polite">
                <span />
                <span />
                <span />
              </div>
            )}
          </div>

          {jump.length > 0 && (
            <div className="na-jump">
              <span>{t("Ir directo:")}</span>
              {jump.map((n) => (
                <button key={n.to} type="button" className="na-chip" onClick={() => { setText(""); go(n.to); }}>
                  <Icon name={n.icon} size={13} /> {n.label.replace(/^\d+\.\s*/, "")}
                </button>
              ))}
            </div>
          )}

          <form
            className="na-form"
            onSubmit={(e) => {
              e.preventDefault();
              ask();
            }}
          >
            <input
              ref={inputRef}
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder={t("Ej.: ¿cómo paso señales al ciclo?")}
              aria-label={t("Pregunta para el asistente de navegación")}
              maxLength={500}
            />
            <button type="submit" disabled={!text.trim() || busy} aria-label={t("Enviar pregunta")}>
              <Icon name="send" size={16} />
            </button>
          </form>
        </section>
      )}
    </>
  );
}
