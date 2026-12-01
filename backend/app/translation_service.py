"""Traducción de títulos de contenido al idioma de la interfaz.

Algunas fuentes publican en japonés (PMDA), chino, coreano u otros idiomas. La
bandeja y los listados muestran esos títulos traducidos al idioma de quien mira;
el original queda a mano (tooltip) para buscarlo en la fuente.

- Se traduce con el modelo de IA (uso «translation», que se puede apagar) y el
  resultado se guarda en `content_translations`: cada texto se traduce una vez.
- Modo `otras_escrituras` (por omisión): solo textos con escritura no latina.
  Modo `todo`: además, textos en un idioma latino distinto al de la interfaz
  (por ejemplo títulos en español con la interfaz en inglés). `apagada`: nada.
- Sin IA, o con la traducción apagada, se devuelve lo que ya esté guardado.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re

from sqlalchemy.orm import Session

from . import ai_service, ai_tuning
from .models import ContentTranslation

log = logging.getLogger(__name__)

MAX_TEXTS = 60
MAX_CHARS = 600
BATCH = 25
LANGS = {"es": "español", "en": "inglés"}

# Escrituras que una persona hispanohablante o anglohablante no puede leer.
_FOREIGN = re.compile(
    "[Ͱ-ϿЀ-ӿ֐-׿؀-ۿऀ-ॿ฀-๿"
    "぀-ヿ㐀-䶿一-鿿가-힯豈-﫿ｦ-ﾟ]"
)
_WORD = re.compile(r"[a-záéíóúñüàèìòùâêîôûçãõäöß]+", re.IGNORECASE)
_STOPWORDS = {
    "es": {"de", "la", "el", "los", "las", "y", "en", "para", "con", "del", "por", "una", "un", "que", "se", "sobre", "al"},
    "en": {"the", "of", "and", "in", "for", "with", "to", "on", "a", "an", "by", "from", "as", "at", "is", "or"},
    "pt": {"do", "da", "dos", "das", "em", "para", "com", "uma", "não", "ao", "pelo", "pela"},
    "fr": {"le", "les", "des", "du", "et", "pour", "avec", "une", "dans", "sur", "aux", "est"},
    "de": {"der", "die", "das", "und", "für", "mit", "von", "zur", "zum", "ein", "eine", "bei", "ist"},
    "it": {"il", "della", "delle", "dei", "per", "con", "una", "nel", "alla", "degli", "è"},
}


def norm_lang(lang: str | None) -> str:
    code = (lang or "es").strip().lower()
    return "en" if code.startswith("en") else "es"


def has_foreign_script(text: str) -> bool:
    return bool(_FOREIGN.search(text or ""))


def guess_language(text: str) -> str:
    """Idioma probable de un texto latino por sus palabras vacías ('' si no se sabe)."""
    words = [w.lower() for w in _WORD.findall(text or "")]
    if len(words) < 3:
        return ""
    scores = {lang: sum(1 for w in words if w in stop) for lang, stop in _STOPWORDS.items()}
    best = max(scores, key=scores.get)
    if scores[best] == 0:
        return ""
    if sorted(scores.values())[-2] == scores[best]:
        return ""  # empate: no se adivina
    return best


def needs_translation(text: str, lang: str, mode: str) -> bool:
    text = (text or "").strip()
    if not text or mode == "apagada":
        return False
    if has_foreign_script(text):
        return True
    if mode != "todo":
        return False
    guessed = guess_language(text)
    return bool(guessed) and guessed != norm_lang(lang)


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def cached(db: Session, texts: list[str], lang: str) -> dict[str, str]:
    by_hash = {_hash(t): t for t in texts}
    if not by_hash:
        return {}
    rows = (
        db.query(ContentTranslation)
        .filter(ContentTranslation.lang == lang, ContentTranslation.text_hash.in_(list(by_hash)))
        .all()
    )
    return {by_hash[r.text_hash]: r.translated for r in rows if r.text_hash in by_hash and r.translated}


def _ask_ai(texts: list[str], lang: str) -> tuple[dict[str, str], str]:
    numbered = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(texts))
    target = LANGS[lang]
    prompt = f"""Traduce al {target} estos títulos de tecnologías sanitarias (dispositivos, medicamentos, programas).
Traducción fiel y breve, con la terminología médica habitual en {target}. Conserva tal cual los nombres
comerciales, siglas y códigos (por ejemplo NCT, números de registro). No agregues explicaciones.

{numbered}

Responde SOLO con JSON: {{"1": "traducción", "2": "traducción", ...}}"""
    language = "en-US" if lang == "en" else None
    text, model = ai_service.generate(
        prompt, system="Eres un traductor médico profesional.", temperature=0.1, max_tokens=2000,
        timeout=60, language=language, purpose="translation",
    )
    if not text or text.startswith("[Error"):
        return {}, model
    match = re.search(r"\{[\s\S]*\}", text)
    if not match:
        return {}, model
    try:
        data = json.loads(match.group(0))
    except (ValueError, TypeError):
        return {}, model
    out: dict[str, str] = {}
    for i, original in enumerate(texts):
        value = data.get(str(i + 1)) if isinstance(data, dict) else None
        if isinstance(value, str):
            value = " ".join(value.split())[:MAX_CHARS]
            if value and not has_foreign_script(value):
                out[original] = value
    return out, model


def translate(db: Session, texts: list, lang: str | None) -> dict:
    """Traduce los textos que lo necesiten. Devuelve {"translations": {original: traducción}, ...}."""
    lang = norm_lang(lang)
    mode = ai_tuning.current()["translation_mode"]
    clean: list[str] = []
    for raw in texts[:MAX_TEXTS] if isinstance(texts, list) else []:
        text = " ".join(str(raw or "").split())[:MAX_CHARS]
        if text and text not in clean and needs_translation(text, lang, mode):
            clean.append(text)
    found = cached(db, clean, lang)
    missing = [t for t in clean if t not in found]
    ai_used = False
    if missing and ai_service.enabled_for("translation"):
        for start in range(0, len(missing), BATCH):
            chunk = missing[start:start + BATCH]
            done, model = _ask_ai(chunk, lang)
            ai_used = ai_used or bool(done)
            for original, translated in done.items():
                found[original] = translated
                db.add(ContentTranslation(text_hash=_hash(original), lang=lang, original=original,
                                          translated=translated, model=(model or "")[:120]))
            try:
                db.commit()
            except Exception:  # noqa: BLE001 - otra petición la guardó al mismo tiempo
                db.rollback()
    return {
        "lang": lang,
        "mode": mode,
        "translations": found,
        "pending": [t for t in clean if t not in found],
        "ai_used": ai_used,
    }
