import { useEffect, useId, useRef, useState } from "react";
import { LANGUAGES, getLanguage, setLanguage, t } from "../i18n";

/**
 * Banderas dibujadas en SVG: los emojis de bandera no se ven en Windows.
 * Español lleva la de Colombia; cada inglés, la de su país.
 */
function Flag({ code }) {
  const common = { className: "lang-flag", viewBox: "0 0 60 40", "aria-hidden": "true", focusable: "false" };
  if (code === "es") {
    return (
      <svg {...common}>
        <rect width="60" height="40" fill="#FCD116" />
        <rect y="20" width="60" height="10" fill="#003893" />
        <rect y="30" width="60" height="10" fill="#CE1126" />
      </svg>
    );
  }
  if (code === "en-GB") {
    return (
      <svg {...common}>
        <rect width="60" height="40" fill="#012169" />
        <path d="M0 0 60 40M60 0 0 40" stroke="#fff" strokeWidth="8" />
        <path d="M0 0 60 40M60 0 0 40" stroke="#C8102E" strokeWidth="3" />
        <path d="M30 0v40M0 20h60" stroke="#fff" strokeWidth="13" />
        <path d="M30 0v40M0 20h60" stroke="#C8102E" strokeWidth="7" />
      </svg>
    );
  }
  return (
    <svg {...common}>
      <rect width="60" height="40" fill="#fff" />
      {[0, 2, 4, 6, 8, 10, 12].map((i) => (
        <rect key={i} y={(i * 40) / 13} width="60" height={40 / 13} fill="#B22234" />
      ))}
      <rect width="26" height={(40 / 13) * 7} fill="#3C3B6E" />
      {[4, 10, 16].map((y) => [4, 10, 16, 22].map((x) => <circle key={`${x}-${y}`} cx={x} cy={y + 1} r="1.3" fill="#fff" />))}
    </svg>
  );
}

/**
 * Selector de idioma: español (Colombia), inglés británico e inglés americano.
 * Cambiarlo recarga la página (ver i18n/index.js). `tone="dark"` para fondos azules.
 */
export default function LanguageSwitch({ tone = "light", className = "" }) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef(null);
  const listId = useId();
  const currentCode = getLanguage();
  const current = LANGUAGES.find((l) => l.code === currentCode) || LANGUAGES[0];

  useEffect(() => {
    if (!open) return undefined;
    const onDown = (ev) => {
      if (rootRef.current && !rootRef.current.contains(ev.target)) setOpen(false);
    };
    const onKey = (ev) => {
      if (ev.key === "Escape") {
        setOpen(false);
        rootRef.current?.querySelector("button")?.focus();
      }
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const move = (ev) => {
    if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") return;
    ev.preventDefault();
    const items = [...(rootRef.current?.querySelectorAll('[role="option"]') || [])];
    if (!items.length) return;
    const at = items.indexOf(document.activeElement);
    const next = ev.key === "ArrowDown" ? (at + 1) % items.length : (at - 1 + items.length) % items.length;
    items[next].focus();
  };

  return (
    <div ref={rootRef} className={`lang-switch lang-switch--${tone} ${className}`.trim()} onKeyDown={move}>
      <button
        type="button"
        className="lang-switch-button"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-label={`${t("Idioma de la interfaz")}: ${current.label}`}
        title={t("Idioma de la interfaz")}
        data-testid="language-switch"
        data-value={current.code}
        onClick={() => setOpen((v) => !v)}
      >
        <Flag code={current.code} />
        <span className="lang-switch-label">{current.label}</span>
        <span className="lang-switch-short">{current.short}</span>
        <span className="lang-switch-caret" aria-hidden="true">▾</span>
      </button>
      {open && (
        <ul id={listId} className="lang-switch-menu" role="listbox" aria-label={t("Idioma de la interfaz")}>
          {LANGUAGES.map((l) => (
            <li key={l.code} role="presentation">
              <button
                type="button"
                role="option"
                aria-selected={l.code === current.code}
                lang={l.html}
                className={l.code === current.code ? "is-current" : ""}
                data-testid={`language-option-${l.code}`}
                onClick={() => {
                  setOpen(false);
                  setLanguage(l.code);
                }}
              >
                <Flag code={l.code} />
                <span>{l.label}</span>
                <span className="lang-switch-country">{l.country}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
