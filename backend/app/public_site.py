"""Páginas públicas administrables: encendido, textos, campos, logo y enlaces.

La configuración vive en AppMeta (`public.site`, JSON) y solo guarda lo que el
administrador cambió: un texto vacío significa «el de fábrica», que la interfaz
traduce al idioma de quien mira. Un texto escrito aquí se muestra tal cual en
todos los idiomas.

Las reglas se aplican en el servidor, no solo en la pantalla: una página
apagada responde 404 en sus rutas públicas, la ficha solo entrega los campos
elegidos y el formulario de postulación valida los campos marcados como
obligatorios. Los campos presupuestales y reservados nunca se pueden publicar.
"""
from __future__ import annotations

import base64
import hashlib
import json

from sqlalchemy.orm import Session

from . import branding, settings_store
from .evaluation import FIELD_LABELS

SITE_KEY = "public.site"
LOGO_KEY = "public.logo"
TEXT_MAX = {"title": 160, "lead": 600, "footer": 600, "notice": 600}

# Páginas que cualquiera abre sin cuenta. `can_disable` falso: se administra el texto pero no se apaga.
PAGES: dict[str, dict] = {
    "expedientes": {"label": "Buscador de expedientes", "path": "/expedientes", "can_disable": True,
                    "about": "Lista y búsqueda de las fichas publicadas."},
    "ficha": {"label": "Ficha pública de una tecnología", "path": "/expedientes/{id}", "can_disable": True,
              "about": "La ficha de cada tecnología publicada y su descarga."},
    "transparencia": {"label": "Transparencia", "path": "/transparencia", "can_disable": True,
                      "about": "Estadísticas agregadas de lo publicado."},
    "postular": {"label": "Postular una tecnología", "path": "/postular", "can_disable": True,
                 "about": "Formulario para que terceros propongan tecnologías."},
    "revisar": {"label": "Portal del revisor externo", "path": "/revisar/{enlace personal}", "can_disable": False,
                "about": "Acceso de cada revisor con su enlace. No se apaga: dejaría revisiones a medias."},
}
PAGE_TEXTS = ("title", "lead", "notice")

# Campos de la ficha que nunca se publican, se elija lo que se elija.
NEVER_PUBLIC = frozenset({"budget_year_1", "budget_year_2", "budget_year_3", "comparators_sgsss", "early_dialogue_notes",
                          "confidential_note"})
FICHE_FIELDS = tuple(key for key in FIELD_LABELS if key not in NEVER_PUBLIC)

# Campos del formulario de postulación que se pueden pedir, hacer obligatorios u ocultar.
SUBMIT_FIELDS: dict[str, str] = {
    "manufacturer": "Fabricante o desarrollador",
    "development_phase": "Fase de desarrollo",
    "mechanism": "Mecanismo de acción",
    "submitter_name": "Nombre de quien postula",
    "submitter_org": "Organización",
}
SUBMIT_MODES = ("opcional", "obligatorio", "oculto")
# Lo que el formulario pide siempre: sin esto la postulación no se puede moderar.
SUBMIT_FIXED = ("Tecnología reportada (nombre comercial o DCI)", "Indicación propuesta", "Enlaces a la fuente",
                "Correo de quien postula", "Declaración de conflicto de interés")


class PublicSiteError(ValueError):
    """Cambio que no se puede guardar; el mensaje se muestra tal cual."""


def defaults() -> dict:
    return {
        "pages": {key: {"enabled": True, **{text: "" for text in PAGE_TEXTS}} for key in PAGES},
        "footer": "",
        "fiche_fields": list(FICHE_FIELDS),
        "submit_fields": {key: "opcional" for key in SUBMIT_FIELDS},
        # Buscadores (Google, Bing): apagado por omisión. Encendido solo se
        # indexan las páginas públicas encendidas; nunca el sistema interno ni
        # el portal del revisor (cada enlace es personal).
        "search_indexing": False,
    }


def _clean_text(value, kind: str) -> str:
    text = " ".join(str(value or "").split()) if kind == "title" else str(value or "").strip()
    limit = TEXT_MAX[kind]
    if len(text) > limit:
        raise PublicSiteError(f"El texto supera el máximo de {limit} caracteres.")
    if "<" in text and ">" in text:
        raise PublicSiteError("Los textos no admiten etiquetas HTML: escriba solo texto.")
    return text


def normalize(data: dict | None, *, strict: bool = False) -> dict:
    """Deja solo lo conocido y válido. Con `strict`, un valor inválido es un error; sin él, se ignora."""
    out = defaults()
    data = data if isinstance(data, dict) else {}

    def fail(message: str) -> None:
        if strict:
            raise PublicSiteError(message)

    pages = data.get("pages") if isinstance(data.get("pages"), dict) else {}
    for key, incoming in pages.items():
        if key not in PAGES:
            fail(f"Página desconocida: {key}.")
            continue
        if not isinstance(incoming, dict):
            continue
        page = out["pages"][key]
        if "enabled" in incoming:
            enabled = bool(incoming["enabled"])
            if not enabled and not PAGES[key]["can_disable"]:
                fail(f"«{PAGES[key]['label']}» no se puede apagar.")
            else:
                page["enabled"] = enabled
        for text in PAGE_TEXTS:
            if text in incoming:
                try:
                    page[text] = _clean_text(incoming[text], "title" if text == "title" else text)
                except PublicSiteError:
                    if strict:
                        raise
    # Sin buscador, la ficha sigue abriendo por enlace directo; sin ficha, el buscador no tendría a dónde llevar.
    if not out["pages"]["ficha"]["enabled"] and out["pages"]["expedientes"]["enabled"]:
        fail("Para apagar la ficha pública apague también el buscador: sus resultados llevan a la ficha.")
        out["pages"]["expedientes"]["enabled"] = False
    if "footer" in data:
        try:
            out["footer"] = _clean_text(data["footer"], "footer")
        except PublicSiteError:
            if strict:
                raise
    if "fiche_fields" in data:
        chosen = data["fiche_fields"] if isinstance(data["fiche_fields"], list) else []
        reserved = [key for key in chosen if key in NEVER_PUBLIC]
        if reserved:
            fail("Los campos presupuestales y reservados no se pueden publicar: "
                 + ", ".join(FIELD_LABELS.get(key, key) for key in reserved) + ".")
        unknown = [key for key in chosen if key not in FIELD_LABELS]
        if unknown:
            fail(f"Campo desconocido: {unknown[0]}.")
        kept = [key for key in FICHE_FIELDS if key in chosen]
        if not kept:
            fail("La ficha pública necesita al menos un campo.")
            kept = list(FICHE_FIELDS)
        out["fiche_fields"] = kept
    if "search_indexing" in data:
        out["search_indexing"] = bool(data["search_indexing"])
    if "submit_fields" in data and isinstance(data["submit_fields"], dict):
        for key, mode in data["submit_fields"].items():
            if key not in SUBMIT_FIELDS:
                fail(f"Campo del formulario desconocido: {key}.")
            elif mode not in SUBMIT_MODES:
                fail(f"Opción no reconocida para «{SUBMIT_FIELDS[key]}». Use opcional, obligatorio u oculto.")
            else:
                out["submit_fields"][key] = mode
    return out


def load(db: Session) -> dict:
    raw = settings_store.get_value(db, SITE_KEY, "")
    try:
        return normalize(json.loads(raw) if raw else {})
    except (ValueError, TypeError):
        return defaults()


def save(db: Session, changes: dict) -> tuple[dict, dict]:
    """Aplica los cambios sobre lo guardado. Devuelve (configuración, resumen de lo que cambió)."""
    current = load(db)
    merged = json.loads(json.dumps(current))
    changes = changes if isinstance(changes, dict) else {}
    for key, incoming in (changes.get("pages") or {}).items():
        if isinstance(incoming, dict) and key in merged["pages"]:
            merged["pages"][key].update(incoming)
        else:
            merged["pages"][key] = incoming
    for key in ("footer", "fiche_fields", "search_indexing"):
        if key in changes:
            merged[key] = changes[key]
    if isinstance(changes.get("submit_fields"), dict):
        merged["submit_fields"] = {**merged["submit_fields"], **changes["submit_fields"]}
    cfg = normalize(merged, strict=True)
    settings_store.set_value(db, SITE_KEY, json.dumps(cfg, ensure_ascii=False))
    _remember_indexing(cfg)
    return cfg, diff(current, cfg)


def reset(db: Session) -> dict:
    settings_store.set_value(db, SITE_KEY, "")
    _remember_indexing(defaults())
    return defaults()


def diff(before: dict, after: dict) -> dict:
    """Qué cambió, para la bitácora: sin textos largos."""
    out: dict = {}
    for key in PAGES:
        a, b = before["pages"][key], after["pages"][key]
        if a["enabled"] != b["enabled"]:
            out[f"{key}.encendida"] = b["enabled"]
        changed = [text for text in PAGE_TEXTS if a[text] != b[text]]
        if changed:
            out[f"{key}.textos"] = ", ".join(changed)
    if before.get("search_indexing") != after.get("search_indexing"):
        out["buscadores"] = "permitidos" if after.get("search_indexing") else "bloqueados"
    if before["footer"] != after["footer"]:
        out["pie"] = "cambiado"
    if before["fiche_fields"] != after["fiche_fields"]:
        out["campos_ficha"] = len(after["fiche_fields"])
    modes = {k: v for k, v in after["submit_fields"].items() if before["submit_fields"].get(k) != v}
    if modes:
        out["campos_postulacion"] = "; ".join(f"{k}: {v}" for k, v in modes.items())
    return out


# --------------------------------------------------------------------------- #
#  Logo propio de las páginas públicas (opcional; si no hay, se usa el institucional)
# --------------------------------------------------------------------------- #
def get_logo(db: Session) -> dict:
    value = settings_store.get_value(db, LOGO_KEY, "")
    return {"logo": value, "version": hashlib.sha256(value.encode("utf-8")).hexdigest()[:16] if value else ""}


def save_logo(db: Session, content: bytes) -> dict:
    if not content:
        raise branding.LogoError("El archivo está vacío.")
    if len(content) > branding.MAX_LOGO_BYTES:
        raise branding.LogoError(
            f"El logo supera el máximo de {branding.MAX_LOGO_BYTES // 1024} KB. Reduzca la imagen e intente de nuevo."
        )
    mime = branding.detect_type(content)
    if not mime:
        raise branding.LogoError("Formato no admitido. Use una imagen PNG, JPG o WebP.")
    settings_store.set_value(db, LOGO_KEY, f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}")
    return get_logo(db)


def remove_logo(db: Session) -> dict:
    settings_store.set_value(db, LOGO_KEY, "")
    return get_logo(db)


# --------------------------------------------------------------------------- #
#  Lo que ven las páginas públicas y lo que ve el panel
# --------------------------------------------------------------------------- #
def links(base_url: str) -> dict[str, str]:
    base = (base_url or "").rstrip("/")
    return {key: f"{base}{meta['path']}" for key, meta in PAGES.items()}


def public_view(db: Session) -> dict:
    """Lo que necesita la interfaz pública: sin datos internos."""
    cfg = load(db)
    return {
        "pages": cfg["pages"],
        "footer": cfg["footer"],
        "fiche_fields": cfg["fiche_fields"],
        "submit_fields": cfg["submit_fields"],
        "logo": get_logo(db),
    }


def admin_view(db: Session, base_url: str) -> dict:
    cfg = load(db)
    urls = links(base_url)
    return {
        "config": cfg,
        "defaults": defaults(),
        "pages": [
            {"key": key, **meta, "url": urls[key], "shareable": "{" not in meta["path"]}
            for key, meta in PAGES.items()
        ],
        "fiche_fields": [{"key": key, "label": FIELD_LABELS[key]} for key in FICHE_FIELDS],
        "never_public": [FIELD_LABELS[key] for key in FIELD_LABELS if key in NEVER_PUBLIC],
        "submit_fields": [{"key": key, "label": label} for key, label in SUBMIT_FIELDS.items()],
        "submit_fixed": list(SUBMIT_FIXED),
        "submit_modes": list(SUBMIT_MODES),
        "limits": TEXT_MAX,
        "logo": get_logo(db),
        "logo_max_kb": branding.MAX_LOGO_BYTES // 1024,
    }


def page_enabled(db: Session, key: str) -> bool:
    return bool(load(db)["pages"].get(key, {}).get("enabled", True))


def filter_fiche_body(db: Session, body: dict) -> dict:
    """Deja en la ficha solo los campos elegidos para publicar."""
    allowed = set(load(db)["fiche_fields"])
    return {key: value for key, value in (body or {}).items() if key in allowed}


def check_submission(db: Session, data: dict) -> dict:
    """Aplica al formulario de postulación lo configurado: exige lo obligatorio y descarta lo oculto."""
    modes = load(db)["submit_fields"]
    clean = dict(data)
    for key, label in SUBMIT_FIELDS.items():
        mode = modes.get(key, "opcional")
        if mode == "oculto":
            clean[key] = ""
        elif mode == "obligatorio" and not str(clean.get(key) or "").strip():
            raise PublicSiteError(f"El campo «{label}» es obligatorio.")
    return clean


# --------------------------------------------------------------------------- #
#  Buscadores: robots.txt y la cabecera X-Robots-Tag
# --------------------------------------------------------------------------- #
INDEX_CACHE_S = 30.0
# Página pública -> prefijo de ruta que se puede indexar.
INDEXABLE = {"expedientes": "/expedientes", "transparencia": "/transparencia", "postular": "/postular"}
_index_cache: tuple[float, dict] | None = None


def _remember_indexing(cfg: dict) -> None:
    import time

    global _index_cache
    _index_cache = (time.monotonic() + INDEX_CACHE_S, cfg)


def _cached_config() -> dict:
    """Configuración con caché corta: se consulta en cada respuesta para la cabecera de buscadores."""
    import time

    global _index_cache
    if _index_cache and _index_cache[0] > time.monotonic():
        return _index_cache[1]
    try:
        from .database import SessionLocal

        with SessionLocal() as db:
            cfg = load(db)
    except Exception:  # noqa: BLE001 - sin base, lo seguro: no indexar
        cfg = defaults()
    _remember_indexing(cfg)
    return cfg


def indexable_prefixes() -> list[str]:
    """Rutas que los buscadores pueden indexar ahora (vacía si está apagado)."""
    cfg = _cached_config()
    if not cfg.get("search_indexing"):
        return []
    return [path for key, path in INDEXABLE.items() if cfg["pages"].get(key, {}).get("enabled", True)]


def may_index(path: str) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for prefix in indexable_prefixes())


def robots_txt() -> str:
    prefixes = indexable_prefixes()
    lines = ["User-agent: *", *(f"Allow: {prefix}" for prefix in prefixes), "Disallow: /"]
    return "\n".join(lines) + "\n"
