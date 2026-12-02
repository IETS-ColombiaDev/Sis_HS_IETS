"""Fachada del modelo de IA. El proveedor (MiniMax, Gemini) sale de la configuracion.

El proveedor `auto` usa MiniMax si hay llave; si no, Gemini. `off` la apaga.
El OCR de paginas e imagenes solo corre cuando `ai_ocr_enabled` esta activo
y el proveedor tiene un modelo de vision.

Los textos visibles hablan de "modelo de IA": el nombre del proveedor se
toma de `describe()`, nunca se escribe fijo. Toda salida pasa por `generate`,
que fija el idioma y descarta texto en chino, japones o coreano.
"""
from __future__ import annotations

import contextvars
import json
import logging
import re
import threading
import time

from . import ai_tuning, gemini_service, minimax_service
from .config import settings

log = logging.getLogger(__name__)

SYSTEM_ANALYST = (
    "Eres un analista senior de evaluacion de tecnologias sanitarias (ETS) del IETS "
    "(Instituto de Evaluacion Tecnologica en Salud de Colombia). Especialista en escaneo "
    "de horizonte (horizon scanning). Respondes en espanol, con rigor tecnico, de forma "
    "estructurada y accionable para el contexto del sistema de salud colombiano."
)

# Idioma de la interfaz (cabecera X-UI-Language). El sistema escribe en español;
# solo las respuestas conversacionales siguen el idioma que eligió la persona.
_LANGUAGE_RULES = {
    "en-GB": (
        "IMPORTANT: the user interface is set to British English. Write your whole answer in "
        "British English (UK spelling and usage: prioritise, programme, centre, paediatric), "
        "even though the context and these instructions are in Spanish. Keep proper names, "
        "source titles and quoted text in their original language."
    ),
    "en-US": (
        "IMPORTANT: the user interface is set to American English. Write your whole answer in "
        "American English (US spelling and usage: prioritize, program, center, pediatric), "
        "even though the context and these instructions are in Spanish. Keep proper names, "
        "source titles and quoted text in their original language."
    ),
}


def language_rule(language: str | None) -> str:
    """Instruccion de idioma para el modelo; cadena vacia en español o si el codigo no se reconoce."""
    return _LANGUAGE_RULES.get((language or "").strip(), "")


def _localized(system: str, language: str | None) -> str:
    rule = language_rule(language)
    if not rule:
        return system
    return system.replace("Respondes en espanol", "Respondes en ingles") + " " + rule


_lock = threading.Lock()
_runtime_provider: str = (settings.ai_provider or "auto").strip().lower() or "auto"
_runtime_ocr: bool = bool(settings.ai_ocr_enabled)
_runtime_web: bool = bool(settings.ai_web_enabled)


def configure_runtime(
    provider: str | None = None,
    ocr_enabled: bool | None = None,
    web_enabled: bool | None = None,
    minimax_api_key: str | None = None,
    minimax_model: str | None = None,
    gemini_api_key: str | None = None,
    gemini_model: str | None = None,
) -> None:
    global _runtime_provider, _runtime_ocr, _runtime_web
    with _lock:
        if provider is not None:
            value = (provider or "auto").strip().lower()
            _runtime_provider = value if value in {"auto", "minimax", "gemini", "off"} else "auto"
        if ocr_enabled is not None:
            _runtime_ocr = bool(ocr_enabled)
        if web_enabled is not None:
            _runtime_web = bool(web_enabled)
    if minimax_api_key is not None or minimax_model is not None:
        minimax_service.configure_runtime(api_key=minimax_api_key, model=minimax_model)
    if gemini_api_key is not None or gemini_model is not None:
        gemini_service.configure_runtime(api_key=gemini_api_key, model=gemini_model)


def provider() -> str:
    return _runtime_provider


def active_provider() -> str:
    pref = provider()
    if pref == "off":
        # Apagada a proposito (panel o AI_PROVIDER=off): MINIMAX_API_KEY no la enciende.
        return ""
    if pref == "minimax" and minimax_service.is_enabled():
        return "minimax"
    if pref == "gemini" and gemini_service.is_enabled():
        return "gemini"
    if pref == "auto":
        if minimax_service.is_enabled():
            return "minimax"
        if gemini_service.is_enabled():
            return "gemini"
    if minimax_service.is_enabled():
        return "minimax"
    if gemini_service.is_enabled():
        return "gemini"
    return ""


def is_enabled() -> bool:
    return bool(active_provider())


def enabled_for(purpose: str) -> bool:
    """Hay IA y ese uso (chat, nav, suggest, writing, scan, analytics, translation) está encendido."""
    return is_enabled() and ai_tuning.feature_enabled(purpose)


def has_key() -> bool:
    return minimax_service.has_key() or gemini_service.has_key()


def current_model() -> str:
    who = active_provider()
    if who == "minimax":
        return minimax_service.current_model()
    if who == "gemini":
        return gemini_service.current_model()
    return ""


def ocr_enabled() -> bool:
    return _runtime_ocr and provider() != "off" and minimax_service.is_enabled()


def web_assist_enabled() -> bool:
    return _runtime_web and is_enabled()


def list_available_models(for_provider: str | None = None) -> list[str]:
    who = (for_provider or active_provider() or "minimax").lower()
    if who == "gemini":
        return gemini_service.list_available_models()
    return minimax_service.list_available_models()


def detect_best_models() -> dict:
    """Relee modelos MiniMax y elige el mejor que responda."""
    models = minimax_service.list_available_models(force=True)
    chosen = minimax_service.detect_model(force=True, probe=True) or ""
    return {
        "ok": bool(chosen),
        "provider": "minimax",
        "model": chosen,
        "available_models": models,
        "vision_model": minimax_service.vision_model() if minimax_service.is_enabled() else "",
    }


def test_connection(provider_name: str | None = None, api_key: str | None = None) -> dict:
    who = (provider_name or active_provider() or "minimax").lower()
    if who == "gemini":
        result = gemini_service.test_connection(api_key=api_key)
        result["provider"] = "gemini"
    else:
        result = minimax_service.test_connection(api_key=api_key)
        result["provider"] = "minimax"
    message = str(result.get("message") or "")
    if message.startswith("[Error"):
        message = friendly_error(message, who)
    result["message"] = clean_message(message)
    result["provider_name"] = PROVIDER_NAMES.get(who, "")
    return result

# --------------------------------------------------------------------------- #
#  Nombre del proveedor, idioma de salida y limpieza de la respuesta
# --------------------------------------------------------------------------- #
# El sistema habla de "modelo de IA"; el proveedor concreto sale de la configuracion.
PROVIDER_NAMES = {"minimax": "MiniMax", "gemini": "Google Gemini"}
GENERIC_NAME = "modelo de IA"


def provider_name(who: str | None = None) -> str:
    """Nombre visible del proveedor activo (o del indicado); cadena vacia si no hay."""
    return PROVIDER_NAMES.get((who if who is not None else active_provider()) or "", "")


def describe() -> dict:
    """Como nombrar la IA en pantalla: proveedor elegido, modelo y etiqueta lista."""
    who = active_provider()
    name = provider_name(who)
    model = current_model() if who else ""
    return {
        "provider": who,
        "provider_name": name,
        "model": model,
        "label": " · ".join(part for part in (name, model) if part),
    }


# Escrituras que el sistema no debe mostrar: chino, japones y coreano (y su puntuacion).
_FOREIGN_SCRIPT = re.compile(
    "[\u2e80-\u2fdf\u3000-\u303f\u3040-\u30ff\u3100-\u312f\u3130-\u318f\u31a0-\u31ff"
    "\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]+"
)
# Si al quitar esos caracteres queda menos de esta parte, la respuesta no sirve.
_MIN_KEPT = 0.6
_SPANISH_RULE = (
    "Escribe exclusivamente en espanol. Nunca uses caracteres chinos, japoneses ni coreanos, "
    "ni siquiera en razonamientos, notas o parentesis."
)
_NO_FOREIGN_RULE = " Never use Chinese, Japanese or Korean characters."


def has_foreign_script(text: str) -> bool:
    return bool(_FOREIGN_SCRIPT.search(text or ""))


def strip_foreign_script(text: str) -> str:
    """Quita los tramos en chino, japones o coreano y ordena lo que queda."""
    out = _FOREIGN_SCRIPT.sub(" ", text or "")
    out = re.sub(r"\(\s*\)|\[\s*\]", "", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r" +([,.;:)\]])", r"\1", out)
    out = re.sub(r"([(\[]) +", r"\1", out)
    return "\n".join(line.rstrip() for line in out.split("\n")).strip()


def output_rule(language: str | None) -> str:
    """Regla de idioma que acompana a toda generacion."""
    rule = language_rule(language)
    return (rule + _NO_FOREIGN_RULE) if rule else _SPANISH_RULE


def _with_output_rule(system: str | None, language: str | None) -> str:
    rule = output_rule(language)
    base = (system or "").strip()
    if rule in base or (language_rule(language) and language_rule(language) in base):
        return base + (_NO_FOREIGN_RULE if language_rule(language) and _NO_FOREIGN_RULE not in base else "")
    return f"{base} {rule}".strip()


_ERROR_REASONS = (
    (("401", "403", "unauthorized", "invalid api key", "invalid_api_key", "permission"), "la llave no es válida o no tiene permiso"),
    (("402", "insufficient", "balance", "quota", "billing"), "el plan no tiene saldo o cupo disponible"),
    (("429", "rate limit", "too many"), "se alcanzó el límite de consultas; intente de nuevo en unos minutos"),
    (("timeout", "timed out", "deadline"), "tardó demasiado en responder"),
    (("500", "502", "503", "504", "529", "overloaded", "unavailable"), "el servicio del proveedor no está disponible"),
    (("connect", "network", "dns", "ssl"), "no se pudo establecer la conexión"),
)


def friendly_error(raw: str, who: str | None = None) -> str:
    """Error del proveedor en español claro, sin el texto crudo (que puede venir en otro idioma)."""
    low = (raw or "").lower()
    code = re.search(r"http (\d{3})", low)
    reason = "no respondió"
    for needles, text in _ERROR_REASONS:
        if any(n in low for n in needles):
            reason = text
            break
    name = provider_name(who) or GENERIC_NAME
    suffix = f" (HTTP {code.group(1)})" if code else ""
    return f"[Error del modelo de IA ({name}): {reason}{suffix}.]"


def clean_message(text: str) -> str:
    """Mensaje de un proveedor apto para mostrar: sin tramos en otra escritura."""
    if not has_foreign_script(text):
        return text or ""
    return strip_foreign_script(text) or "El proveedor respondió con un mensaje que no se pudo interpretar."


# El ultimo error del proveedor en esta peticion, ya explicado: lo lee quien necesite decirle a la persona
# por que la respuesta no vino del modelo de IA.
_last_error: contextvars.ContextVar[str] = contextvars.ContextVar("ai_last_error", default="")


def last_error() -> str:
    """Motivo, en lenguaje claro, de que la última generación de esta petición fallara; vacío si no falló."""
    return _last_error.get()


def error_reason(text: str) -> str:
    """De `[Error del modelo de IA (X): motivo.]` deja solo el motivo."""
    match = re.match(r"^\[Error del modelo de IA \((.+?)\): (.+?)\]$", (text or "").strip())
    return match.group(2).rstrip(".") if match else ""


def connection() -> dict:
    """Estado de la conexión sin llamar al proveedor: qué hay elegido y por qué no está activo, si no lo está."""
    described = describe()
    preferred = provider()
    if described["provider"]:
        reason = ""
    elif preferred == "off":
        reason = "apagada"
    elif not has_key():
        reason = "sin_llave"
    else:
        reason = "proveedor_sin_llave"
    return {**described, "enabled": bool(described["provider"]), "preferred": preferred, "reason": reason}


def ping(timeout: float = 25.0) -> dict:
    """Le hace una pregunta mínima al proveedor activo y dice si respondió, en cuánto y, si no, por qué."""
    state = connection()
    if not state["enabled"]:
        return {**state, "ok": False, "seconds": None, "error": state["reason"]}
    started = time.monotonic()
    try:
        text, model = generate("Responde solo con la palabra: listo", max_tokens=200, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        log.warning("Prueba de conexión con el modelo de IA: %s", exc)
        text, model = friendly_error(f"[Error: {exc}]", state["provider"]), state["model"]
    seconds = round(time.monotonic() - started, 1)
    failed = not text or text.startswith("[Error")
    return {
        **state, "model": model or state["model"], "ok": not failed, "seconds": seconds,
        "error": (error_reason(text) or "no respondió") if failed else "",
    }


def _dispatch(
    who: str,
    prompt: str,
    system: str | None,
    temperature: float,
    images: list[dict] | None,
    max_tokens: int | None,
    timeout: float | None,
    top_p: float | None = None,
) -> tuple[str, str]:
    if who == "minimax":
        kwargs = {
            "system": system,
            "temperature": max(0.1, min(2.0, temperature if temperature else 0.7)),
            "images": images,
        }
        if top_p is not None:
            kwargs["top_p"] = top_p
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if timeout is not None:
            kwargs["timeout"] = timeout
        text, model = minimax_service.generate(prompt, **kwargs)
        if text and not text.startswith("[Error"):
            return text, model
        if gemini_service.is_enabled() and not images:
            fallback, gmodel = gemini_service._generate(prompt, system=system, temperature=temperature, top_p=top_p, max_tokens=max_tokens)
            if fallback and not fallback.startswith("[Error"):
                return fallback, gmodel or model
        return text, model
    if who == "gemini":
        return gemini_service._generate(prompt, system=system, temperature=temperature, top_p=top_p, max_tokens=max_tokens)
    return ("", "")


def generate(
    prompt: str,
    system: str | None = None,
    temperature: float = 0.5,
    images: list[dict] | None = None,
    max_tokens: int | None = None,
    timeout: float | None = None,
    language: str | None = None,
    purpose: str | None = None,
) -> tuple[str, str]:
    """Genera texto con el proveedor activo. Devuelve (texto, modelo).

    `purpose` dice para qué se usa (chat, nav, suggest, writing, scan, analytics,
    translation): si ese uso está apagado en Configuración se devuelve ("", "")
    como si no hubiera IA, y la temperatura sale de los ajustes de ese uso.
    Siempre se aplican el tope de tokens, el tiempo de espera y el top-p.

    Toda salida lleva la regla de idioma (español, o el de la interfaz si se
    indica `language`). Si aun asi el modelo responde con caracteres chinos,
    japoneses o coreanos se le pide una vez mas; lo que quede se limpia, y si
    la respuesta era casi toda en otra escritura se devuelve como error para
    que cada pantalla use su respuesta de respaldo.
    """
    _last_error.set("")
    who = active_provider()
    if not who:
        return ("", "")
    if purpose and not ai_tuning.feature_enabled(purpose):
        return ("", "")
    tuning = ai_tuning.current()
    if purpose:
        temperature = ai_tuning.temperature(purpose, temperature)
    # La vigilancia tiene su propio tope (Configuración › Vigilancia): el común no la recorta.
    cap = int(tuning["max_output_tokens"])
    if max_tokens and purpose != "scan":
        max_tokens = min(max_tokens, cap)
    timeout = timeout or float(tuning["timeout_s"])
    top_p = float(tuning["top_p"]) if float(tuning["top_p"]) < 1.0 else None
    full_system = _with_output_rule(system, language)
    text, model = _dispatch(who, prompt, full_system, temperature, images, max_tokens, timeout, top_p)
    if not text:
        return text, model
    if text.startswith("[Error"):
        log.warning("Modelo de IA (%s): %s", who, text[:300])
        explained = friendly_error(text, who)
        _last_error.set(error_reason(explained))
        return explained, model
    if not has_foreign_script(text):
        return text, model
    strict = f"{prompt}\n\n{output_rule(language)} Reescribe la respuesta completa cumpliendo esa regla."
    again, again_model = _dispatch(who, strict, full_system, temperature, images, max_tokens, timeout, top_p)
    if again and not again.startswith("[Error") and not has_foreign_script(again):
        return again, again_model or model
    best = again if again and not again.startswith("[Error") else text
    cleaned = strip_foreign_script(best)
    if len(cleaned) < _MIN_KEPT * len(best.strip()):
        log.warning("Modelo de IA (%s): respuesta en otra escritura descartada", who)
        _last_error.set("respondió en un idioma no admitido")
        return f"[Error del modelo de IA ({provider_name(who) or GENERIC_NAME}): respondió en un idioma no admitido.]", model
    return cleaned, model


def generate_adoption_recommendation(finding, source) -> tuple[str, str]:
    prompt = f"""Analiza la siguiente tecnologia/senal identificada en un ejercicio de escaneo de horizonte y elabora una recomendacion de adopcion para Colombia.

TECNOLOGIA / HALLAZGO:
- Titulo: {finding.title}
- Tecnologia: {finding.technology}
- Tipo: {finding.technology_type}
- Horizonte estimado: {finding.horizon or 'no determinado'}
- Fase: {finding.phase or 'no determinada'}
- Area terapeutica: {finding.therapeutic_area or 'no determinada'}
- Resumen: {finding.summary or 'sin resumen'}
- Fuente: {source.title} ({source.url})

Entrega una recomendacion con esta estructura en Markdown:
1. **Sintesis** (2-3 lineas).
2. **Relevancia para Colombia** (carga de enfermedad, brechas de acceso, encaje en el sistema).
3. **Consideraciones regulatorias** (rol de INVIMA, ruta ETS del IETS, tiempos).
4. **Impacto potencial** (clinico, presupuestal, equidad) y una etiqueta de impacto: alto / medio / bajo.
5. **Acciones recomendadas** (pasos concretos y priorizados).
6. **Riesgos e incertidumbres**.

Se concreto y evita afirmaciones no sustentadas. Termina con una linea: "IMPACTO: alto|medio|bajo".
"""
    text, model = generate(prompt, system=SYSTEM_ANALYST, temperature=0.6, purpose="writing")
    if not text or text.startswith("[Error"):
        text = _fallback_recommendation(finding, source)
        model = model or "fallback (sin IA)"
    return text, model


def chat_answer(
    question: str, context: str, history: list[dict], language: str | None = None, fallback: str = ""
) -> tuple[str, str]:
    """Respuesta del asistente. `fallback` es lo que se muestra si el modelo de IA no responde."""
    hist_txt = ""
    for h in history[-6:]:
        role = "Usuario" if h.get("role") == "user" else "Asistente"
        hist_txt += f"{role}: {h.get('content', '')}\n"

    prompt = f"""Contexto disponible del sistema de escaneo de horizonte del IETS. Puede traer: como funciona el
sistema (conceptos y calculos con los parametros vigentes), el estado actual (cifras de hoy), fuentes sugeridas,
memoria del equipo, elementos adjuntos y senales y fuentes encontradas:
---
{context if context.strip() else 'No hay contexto especifico recuperado para esta consulta.'}
---

Historial reciente de la conversacion:
{hist_txt or '(sin historial)'}

Pregunta del usuario: {question}

Responde en {'ingles' if language_rule(language) else 'espanol'}, basandote principalmente en el contexto proporcionado. Si el contexto no
alcanza, indicalo y ofrece orientacion general de ETS/escaneo de horizonte. Cita las fuentes por
su titulo cuando corresponda. Se claro y conciso.
Reglas: (1) si preguntan que es algo del sistema o como se calcula, explicalo con los numeros exactos del
contexto y di en que pantalla se hace; no inventes formulas ni umbrales. (2) Si preguntan por cifras o por el
estado, usa solo las del contexto. (3) Si el contexto trae fuentes sugeridas y ayudan a la pregunta, recomiendalas
diciendo por que. (4) Si el modelo analitico esta sin calibrar o el equipo acepta pocas sugerencias, sugierelo
cuando venga al caso. (5) Termina, si aporta, con el siguiente paso concreto dentro del sistema.
{language_rule(language)}"""
    text, model = generate(prompt, system=_localized(SYSTEM_ANALYST, language), temperature=0.3, language=language, purpose="chat")
    if not text or text.startswith("[Error"):
        text = fallback or _fallback_chat(question, context)
        model = model or "fallback (sin IA)"
    return text, model


def enhance_note_content(title: str, content: str, context: str = "") -> tuple[str, str]:
    prompt = f"""Mejora la siguiente nota del equipo de escaneo de horizonte del IETS (Colombia).
Mantén el sentido original, hazla más clara, profesional y accionable. Usa Markdown breve si ayuda.

Titulo: {title or '(sin titulo)'}
Contexto vinculado: {context or 'nota general'}
Contenido actual:
{content}

Devuelve SOLO el contenido mejorado (sin repetir el titulo)."""
    text, model = generate(prompt, system=SYSTEM_ANALYST, temperature=0.4, purpose="writing")
    if not text or text.startswith("[Error"):
        return (content, "fallback (sin IA)")
    return (text, model)


def enrich_finding(finding, source) -> tuple[dict, str]:
    prompt = f"""Analiza este hallazgo de escaneo de horizonte sanitario y responde SOLO con JSON valido (sin markdown):
{{
  "summary": "resumen claro max 400 caracteres",
  "technology": "nombre corto de la tecnologia",
  "technology_type": "medicamento|dispositivo|digital|otro",
  "horizon": "emergente|transicional|inminente|",
  "therapeutic_area": "area terapeutica o vacio",
  "phase": "fase de desarrollo o vacio"
}}

Hallazgo: {finding.title}
Resumen actual: {finding.summary or 'sin resumen'}
Tecnologia: {finding.technology or ''}
Fuente: {source.title if source else ''} ({getattr(source, 'url', '') or ''})
Contenido raw: {(finding.raw_content or '')[:800]}"""
    text, model = generate(prompt, system=SYSTEM_ANALYST, temperature=0.3, purpose="scan")
    if not text or text.startswith("[Error"):
        return ({}, model or "fallback (sin IA)")
    try:
        match = re.search(r"\{[\s\S]*\}", text)
        data = json.loads(match.group(0) if match else text)
        allowed_types = {"medicamento", "dispositivo", "digital", "otro"}
        allowed_horizons = {"emergente", "transicional", "inminente", ""}
        if data.get("technology_type") not in allowed_types:
            data["technology_type"] = finding.technology_type or "otro"
        if data.get("horizon") not in allowed_horizons:
            data["horizon"] = finding.horizon or ""
        return (data, model)
    except Exception:  # noqa: BLE001
        return ({}, model)


def _fallback_recommendation(finding, source) -> str:
    return (
        f"### Recomendación preliminar (modo sin IA)\n\n"
        f"**Tecnología:** {finding.technology or finding.title}\n\n"
        f"**Tipo:** {finding.technology_type or 'no determinado'} | "
        f"**Horizonte:** {finding.horizon or 'no determinado'}\n\n"
        f"Este hallazgo proviene de *{source.title}*. Para generar una recomendación de adopción "
        f"detallada para Colombia, configure el modelo de IA en Configuración. "
        f"Entretanto, se sugiere: (1) verificar la señal en INVIMA y en la ruta de ETS del IETS, "
        f"(2) estimar carga de enfermedad y población objetivo en Colombia, y (3) evaluar impacto "
        f"presupuestal preliminar.\n\nIMPACTO: medio"
    )


def _fallback_chat(question: str, context: str) -> str:
    if context.strip():
        return (
            "Modo sin IA (configure el modelo de IA en Configuración para respuestas generativas). "
            "Según la información disponible en el sistema, estos son los elementos más relevantes "
            f"para su consulta:\n\n{context[:1500]}"
        )
    return (
        "Modo sin IA. No se encontró contexto específico para su consulta en la base de datos. "
        "Configure el modelo de IA y ejecute un escaneo de las fuentes para enriquecer la información."
    )
