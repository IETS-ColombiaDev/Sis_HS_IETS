"""Ajustes finos del modelo de IA: dónde se usa y con qué temperatura.

Cada uso de la IA (asistente de consulta, asistente de navegación, «Sugerir con
IA», redacción, lectura de páginas en la vigilancia, análisis, traducción) se
puede apagar por separado y tiene su propia temperatura. Además hay límites
comunes: tokens máximos por respuesta, tiempo de espera y diversidad (top-p).

Se guarda en AppMeta (`cfg.ai_tuning`) como JSON. Cada proceso (api, worker) lo
lee con una caché corta, así un cambio en el panel llega a todos sin reiniciar.
Un uso apagado se comporta como la IA sin configurar: cada pantalla responde con
sus reglas o su respaldo.
"""
from __future__ import annotations

import json
import threading
import time

from sqlalchemy.orm import Session

KEY = "cfg.ai_tuning"
CACHE_S = 30.0

# uso -> (etiqueta, temperatura por omisión, explicación)
FEATURES: dict[str, tuple[str, float, str]] = {
    "chat": ("Asistente de consulta", 0.3, "Responde preguntas sobre señales, tecnologías e informes."),
    "nav": ("Asistente de navegación", 0.2, "Indica dónde está cada pantalla y cómo hacer cada tarea."),
    "suggest": ("Sugerir con IA en formularios", 0.2, "Propone valores de campos; sin IA proponen las reglas y el modelo del sistema."),
    "writing": ("Redacción", 0.5, "Mejora notas y redacta borradores de informes y recomendaciones."),
    "scan": ("Lectura en la vigilancia", 0.2, "Lee páginas, clasifica señales y completa datos durante el escaneo."),
    "analytics": ("Análisis e indicadores", 0.2, "Explica tableros y la confiabilidad de las señales."),
    "translation": ("Traducción de títulos", 0.1, "Traduce títulos escritos en otro idioma al idioma de la interfaz."),
}
TRANSLATION_MODES = ("otras_escrituras", "todo", "apagada")

DEFAULTS: dict = {
    "features": {name: {"enabled": True, "temperature": temp} for name, (_l, temp, _h) in FEATURES.items()},
    "max_output_tokens": 4096,
    "timeout_s": 90,
    "top_p": 1.0,
    "translation_mode": "otras_escrituras",
}
TEMP_MIN, TEMP_MAX = 0.0, 1.5
TOKENS_MIN, TOKENS_MAX = 256, 16384
TIMEOUT_MIN, TIMEOUT_MAX = 10, 300
TOP_P_MIN, TOP_P_MAX = 0.1, 1.0

_lock = threading.Lock()
_cache: tuple[float, dict] | None = None


def defaults() -> dict:
    return json.loads(json.dumps(DEFAULTS))


def _number(value, low: float, high: float, name: str, *, integer: bool = False):
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"«{name}» debe ser un número.") from exc
    if number != number or number < low or number > high:  # NaN o fuera de rango
        raise ValueError(f"«{name}» debe estar entre {low:g} y {high:g}.")
    return int(round(number)) if integer else round(number, 2)


def normalize(data: dict) -> dict:
    """Valida y completa con los valores por omisión. Lanza ValueError legible."""
    if not isinstance(data, dict):
        raise ValueError("Los ajustes de IA deben ser un objeto.")
    out = defaults()
    features = data.get("features") or {}
    if not isinstance(features, dict):
        raise ValueError("«features» debe ser un objeto.")
    for name, raw in features.items():
        if name not in FEATURES:
            raise ValueError(f"Uso de IA no reconocido: {name}.")
        if not isinstance(raw, dict):
            raise ValueError(f"El ajuste de «{FEATURES[name][0]}» debe ser un objeto.")
        if "enabled" in raw:
            out["features"][name]["enabled"] = bool(raw["enabled"])
        if "temperature" in raw:
            out["features"][name]["temperature"] = _number(raw["temperature"], TEMP_MIN, TEMP_MAX, f"Temperatura de {FEATURES[name][0]}")
    if "max_output_tokens" in data:
        out["max_output_tokens"] = _number(data["max_output_tokens"], TOKENS_MIN, TOKENS_MAX, "Tokens por respuesta", integer=True)
    if "timeout_s" in data:
        out["timeout_s"] = _number(data["timeout_s"], TIMEOUT_MIN, TIMEOUT_MAX, "Tiempo de espera", integer=True)
    if "top_p" in data:
        out["top_p"] = _number(data["top_p"], TOP_P_MIN, TOP_P_MAX, "Diversidad (top-p)")
    if "translation_mode" in data:
        mode = str(data["translation_mode"] or "")
        if mode not in TRANSLATION_MODES:
            raise ValueError("El modo de traducción debe ser otras_escrituras, todo o apagada.")
        out["translation_mode"] = mode
    return out


def _read(db: Session) -> dict:
    from . import settings_store

    raw = settings_store.get_value(db, KEY, "")
    if raw:
        try:
            return normalize(json.loads(raw))
        except (ValueError, TypeError):
            pass
    return defaults()


def load(db: Session) -> dict:
    return _read(db)


def save(db: Session, data: dict) -> dict:
    from . import settings_store

    clean = normalize(data)
    settings_store.set_value(db, KEY, json.dumps(clean, ensure_ascii=False))
    _remember(clean)
    return clean


def reset(db: Session) -> dict:
    from . import settings_store

    settings_store.set_value(db, KEY, "")
    _remember(defaults())
    return defaults()


def _remember(value: dict) -> None:
    """Este proceso usa lo recién guardado; los demás lo leen al vencer su caché."""
    global _cache
    with _lock:
        _cache = (time.monotonic() + CACHE_S, value)


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None


def current() -> dict:
    """Ajustes vigentes con caché corta. Si la base no responde, los por omisión."""
    global _cache
    now = time.monotonic()
    with _lock:
        if _cache and _cache[0] > now:
            return _cache[1]
    try:
        from .database import SessionLocal

        with SessionLocal() as db:
            value = _read(db)
    except Exception:  # noqa: BLE001 - sin base (pruebas, arranque) valen los por omisión
        value = defaults()
    with _lock:
        _cache = (now + CACHE_S, value)
    return value


def feature_enabled(name: str) -> bool:
    entry = current()["features"].get(name)
    return bool(entry["enabled"]) if entry else True


def temperature(name: str, fallback: float) -> float:
    entry = current()["features"].get(name)
    return float(entry["temperature"]) if entry else fallback


def public_flags() -> dict:
    """Lo que la interfaz necesita saber: qué usos están encendidos y el modo de traducción."""
    tuning = current()
    return {
        "features": {name: bool(v["enabled"]) for name, v in tuning["features"].items()},
        "translation_mode": tuning["translation_mode"],
    }


def describe(db: Session | None = None) -> dict:
    """Ajustes y catálogo para el panel de configuración."""
    return {
        **(load(db) if db is not None else current()),
        "catalog": [{"key": k, "label": label, "default_temperature": temp, "help": help_} for k, (label, temp, help_) in FEATURES.items()],
        "limits": {
            "temperature": [TEMP_MIN, TEMP_MAX], "max_output_tokens": [TOKENS_MIN, TOKENS_MAX],
            "timeout_s": [TIMEOUT_MIN, TIMEOUT_MAX], "top_p": [TOP_P_MIN, TOP_P_MAX],
        },
        "translation_modes": list(TRANSLATION_MODES),
    }
