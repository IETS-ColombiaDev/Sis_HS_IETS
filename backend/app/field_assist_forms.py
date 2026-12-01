"""«Sugerir con IA» para postulaciones, fuentes, notas e informes de diseminación.

Sigue el mismo esquema de `field_assist` (señal y expediente): por campo hasta
tres propuestas, **reglas**, **modelo** (lo que el equipo ya guardó) e **ia**;
`field_assist._choose` elige una, dice si coinciden y aprende de lo aplicado.
La IA devuelve la razón de cada propuesta: si no la da, se dice que es genérica.

Nada se guarda solo: la persona aplica y luego guarda el formulario.
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from urllib.parse import urlsplit

from sqlalchemy import func
from sqlalchemy.orm import Session

from . import ai_service
from .catalog import CATEGORIES
from .field_assist import ORIGIN_LABELS, AssistError, _choose, _fold, _neighbors, _parse, trust
from .models import Finding, Recommendation, Source, Technology

log = logging.getLogger(__name__)

GENERIC_REASON = "Propuesto por el modelo de IA a partir del texto (no dio una razón)."
MAX_TEXT = 1500

SUBMISSION_FIELDS = ("inn_name", "manufacturer", "development_phase", "mechanism")
SUBMISSION_LABELS = {"inn_name": "DCI", "manufacturer": "Fabricante o desarrollador", "development_phase": "Fase de desarrollo",
                     "mechanism": "Mecanismo de acción"}

SOURCE_FIELDS = ("category", "access_level", "connector", "sync_frequency", "country", "language", "description")
SOURCE_LABELS = {"category": "Bloque", "access_level": "Nivel de acceso", "connector": "Adaptador", "sync_frequency": "Frecuencia",
                 "country": "País o ámbito", "language": "Idioma", "description": "Descripción"}
# Los valores con los que abre el formulario de una fuente nueva: no cuentan como «escritos».
SOURCE_DEFAULTS = {"category": CATEGORIES[1], "language": "Inglés", "connector": "html", "access_level": "D", "sync_frequency": "mensual"}
ACCESS_LEVELS = ("A", "B", "C", "D", "E")
FREQUENCIES = ("diaria", "semanal", "quincenal", "mensual", "trimestral", "semestral", "anual")

NOTE_FIELDS = ("title", "link")
NOTE_LABELS = {"title": "Título", "link": "Vincular a"}
NOTE_LINK_MIN = 0.3

RECOMMENDATION_FIELDS = ("title", "impact", "content")
RECOMMENDATION_LABELS = {"title": "Título", "impact": "Impacto", "content": "Contenido"}
IMPACTS = ("alto", "medio", "bajo")

ENTITY_FIELDS = {"submission": SUBMISSION_FIELDS, "source": SOURCE_FIELDS, "note": NOTE_FIELDS, "recommendation": RECOMMENDATION_FIELDS}


def _clean(values: dict | None) -> dict[str, str]:
    return {k: ("" if v is None else str(v)) for k, v in (values or {}).items()}


def _ai(prompt: str, fields: tuple[str, ...], *, max_tokens: int = 900, validate=None, limits: dict | None = None) -> tuple[dict[str, dict], str]:
    """Pide JSON al modelo de IA y deja solo los campos pedidos, válidos y con su razón."""
    text, model = ai_service.generate(prompt, system=ai_service.SYSTEM_ANALYST, temperature=0.2, max_tokens=max_tokens, timeout=60, purpose="suggest")
    if not text or text.startswith("[Error"):
        return {}, model
    data = _parse(text)
    reasons = data.get("reasons") if isinstance(data.get("reasons"), dict) else {}
    out: dict[str, dict] = {}
    for field in fields:
        value = str(data.get(field) or "").strip()
        if not value or (validate and (value := validate(field, value)) is None):
            continue
        reason = str(reasons.get(field) or "").strip() or GENERIC_REASON
        out[field] = {"value": value[: (limits or {}).get(field, 300)], "reason": reason[:300]}
    return out, model


def _run_ai(ai_on: bool, call) -> tuple[dict[str, dict], str]:
    if not ai_on:
        return {}, ""
    try:
        return call()
    except Exception:  # noqa: BLE001
        log.exception("Sugerencia de campos con IA")
        return {}, ""


def _assemble(db: Session, entity: str, fields: tuple[str, ...], labels: dict, values: dict, blocks: dict[str, dict],
              *, empty=None) -> list[dict]:
    """Una propuesta por campo, sin las que ya coinciden con lo escrito; primero las que llenan un vacío."""
    preferred = trust(db, entity)
    is_empty = empty or (lambda field, current: not current)
    out = []
    for field in fields:
        candidates = {origin: block[field] for origin, block in blocks.items() if field in block}
        chosen = _choose(field, candidates, preferred.get(field))
        if chosen is None:
            continue
        current = values.get(field, "").strip()
        if _fold(current) == _fold(str(chosen["value"])):
            continue
        chosen.update({"label": labels[field], "current": current, "fills_empty": is_empty(field, current)})
        if "display" in candidates[chosen["origin"]]:
            chosen["display"] = candidates[chosen["origin"]]["display"]
        out.append(chosen)
    out.sort(key=lambda s: (not s["fills_empty"], fields.index(s["field"])))
    return out


def _result(entity: str, suggestions: list, ai: dict, ai_on: bool, model: str, neighbors: int, what: str) -> dict:
    if suggestions:
        if ai:
            note = f"Propuestas del modelo de IA y del modelo del sistema, a partir de {what}."
        elif ai_on:
            note = "El modelo de IA no respondió: estas propuestas son del modelo del sistema y de las reglas."
        else:
            note = "Sin modelo de IA: estas propuestas son del modelo del sistema y de las reglas."
    elif not ai and ai_on:
        note = "El modelo de IA no respondió y el sistema no tiene nada que proponer con estos datos."
    else:
        note = "No hay nada que proponer: los campos ya coinciden con lo que sugeriría el sistema."
    return {
        "entity": entity, "suggestions": suggestions, "ai_used": bool(ai), "ai_error": "" if ai or not ai_on else ai_service.last_error(),
        "model": model if ai else "", "neighbors": neighbors, "note": note,
    }


def _vote(rows: list[dict], fields: tuple[str, ...], reason: str) -> dict[str, dict]:
    """El valor que más se repite en `rows` por campo, si lo tienen al menos dos y es mayoría."""
    out: dict[str, dict] = {}
    for field in fields:
        votes: dict[str, int] = defaultdict(int)
        display: dict[str, str] = {}
        for row in rows:
            value = str(row.get(field) or "").strip()
            if value:
                key = _fold(value)
                votes[key] += 1
                display.setdefault(key, value)
        if not votes:
            continue
        best = max(votes, key=votes.get)
        if votes[best] / sum(votes.values()) <= 0.5:
            continue
        out[field] = {"value": display[best], "reason": reason.format(n=votes[best])}
    return out


# --------------------------------------------------------------------------- #
#  Postulación (corrección de los datos de la tecnología)
# --------------------------------------------------------------------------- #
_PHASE_NAMES = {"fase_i": "Fase I", "fase_ii": "Fase II", "fase_iii": "Fase III", "fase_iv": "Fase IV", "autorizada": "Autorizada"}


def suggest_submission(db: Session, values: dict, *, use_ai: bool = True) -> dict:
    from .strategy_service import _phase_bucket

    values = _clean(values)
    names = [values.get(k, "").strip() for k in ("commercial_name", "inn_name")]
    if not any(names) and not values.get("indication", "").strip():
        raise AssistError("Escriba al menos el nombre o la indicación para poder sugerir.")
    rules: dict[str, dict] = {}
    if not values.get("development_phase", "").strip():
        bucket = _phase_bucket(" ".join(values.get(k, "") for k in ("indication", "mechanism")))
        if bucket in _PHASE_NAMES:
            rules["development_phase"] = {"value": _PHASE_NAMES[bucket], "reason": "La indicación o el mecanismo mencionan esa fase."}

    # Modelo: la misma tecnología ya registrada (por nombre comercial o DCI).
    keys = [n.lower() for n in names if n]
    techs = []
    if keys:
        techs = (
            db.query(Technology)
            .filter(func.lower(Technology.commercial_name).in_(keys) | func.lower(Technology.inn_name).in_(keys))
            .order_by(Technology.id.desc()).limit(5).all()
        )
    rows = [{"inn_name": t.inn_name, "manufacturer": t.manufacturer, "development_phase": t.development_phase} for t in techs]
    learned = _vote(rows, ("inn_name", "manufacturer", "development_phase"),
                    "La misma tecnología ya está registrada en el sistema con ese valor ({n} registro(s)).")

    ai_on = bool(use_ai and ai_service.enabled_for("suggest"))

    def call():
        known = "\n".join(f"- {r['inn_name'] or '-'} | {r['manufacturer'] or '-'} | {r['development_phase'] or '-'}" for r in rows) or "(no está registrada)"
        prompt = f"""Revisa los datos de esta tecnología postulada al escaneo de horizonte del IETS (Colombia) y propone los campos que falten o estén mal.
Usa solo lo que dice el texto y lo que ya está registrado. No inventes: si no se puede saber, deja "".

POSTULACIÓN:
- Nombre comercial: {values.get('commercial_name', '')[:300]}
- DCI: {values.get('inn_name', '')[:300]}
- Fabricante: {values.get('manufacturer', '')[:300]}
- Fase de desarrollo: {values.get('development_phase', '')[:120]}
- Indicación: {values.get('indication', '')[:MAX_TEXT]}
- Mecanismo de acción: {values.get('mechanism', '')[:MAX_TEXT]}
- Enlaces: {values.get('evidence_links', '')[:600]}

LA MISMA TECNOLOGÍA YA REGISTRADA (DCI | fabricante | fase):
{known}

Responde SOLO con JSON:
{{"inn_name": "denominación común internacional", "manufacturer": "fabricante", "development_phase": "Fase I|Fase II|Fase III|Fase IV|Autorizada",
"mechanism": "mecanismo de acción en una o dos frases", "reasons": {{"campo": "por qué, en una frase, citando el dato"}}}}"""
        return _ai(prompt, SUBMISSION_FIELDS, limits={"mechanism": 1000, "development_phase": 120})

    ai, model = _run_ai(ai_on, call)
    suggestions = _assemble(db, "submission", SUBMISSION_FIELDS, SUBMISSION_LABELS, values,
                            {"ia": ai, "modelo": learned, "reglas": rules})
    return _result("submission", suggestions, ai, ai_on, model, len(techs), "los datos de la postulación")


# --------------------------------------------------------------------------- #
#  Fuente
# --------------------------------------------------------------------------- #
_TLD = {
    "co": ("Colombia", "Español"), "mx": ("México", "Español"), "ar": ("Argentina", "Español"), "cl": ("Chile", "Español"),
    "pe": ("Perú", "Español"), "es": ("España", "Español"), "br": ("Brasil", "Portugués"), "pt": ("Portugal", "Portugués"),
    "uk": ("Reino Unido", "Inglés"), "ca": ("Canadá", "Inglés"), "au": ("Australia", "Inglés"), "nz": ("Nueva Zelanda", "Inglés"),
    "ie": ("Irlanda", "Inglés"), "fr": ("Francia", "Francés"), "de": ("Alemania", "Alemán"), "it": ("Italia", "Italiano"),
    "nl": ("Países Bajos", "Neerlandés"), "jp": ("Japón", "Japonés"), "kr": ("Corea del Sur", "Coreano"),
    "eu": ("Unión Europea", "Inglés"), "int": ("Internacional", "Inglés"), "gov": ("Estados Unidos", "Inglés"),
}
_KNOWN_HOSTS = {
    "clinicaltrials.gov": ("clinicaltrials", "A", "Registros de ensayos clinicos"),
    "euclinicaltrials.eu": ("ctis", "A", "Registros de ensayos clinicos"),
    "trialsearch.who.int": ("who_ictrp", "B", "Registros de ensayos clinicos"),
    "pubmed.ncbi.nlm.nih.gov": ("pubmed", "A", "Literatura y organismos internacionales"),
    "fda.gov": ("fda", "A", "Agencias regulatorias"),
    "ema.europa.eu": ("ema", "B", "Agencias regulatorias"),
    "canada.ca": ("health_canada", "A", "Agencias regulatorias"),
}
_CATEGORY_WORDS = (
    ("Registros de ensayos clinicos", ("ensayo", "trial", "registry", "registro de estudios")),
    ("Agencias de HTA y redes de EH", ("hta", "ets", "evaluacion de tecnologias", "technology assessment", "horizon scanning",
                                        "euroscan", "nice", "cadth", "eunethta", "redets")),
    ("Agencias regulatorias", ("agencia", "agency", "regulat", "invima", "anvisa", "cofepris", "medicines", "administration")),
    ("Fabricantes de I+D", ("pipeline", "pharma", "laboratorio", "biotech", "therapeutics", "inc.")),
    ("Revistas y portales de noticias", ("news", "noticias", "journal", "revista", "magazine", "portal")),
    ("Literatura y organismos internacionales", ("pubmed", "literatura", "organizacion mundial", "world health", "ops", "who")),
)


def _host(url: str) -> str:
    try:
        host = urlsplit(url if "://" in url else f"https://{url}").hostname or ""
    except ValueError:
        return ""
    return host.lower().removeprefix("www.")


def _source_rules(values: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    url = values.get("url", "").strip()
    host = _host(url) if url else ""
    if host:
        for known, (connector, level, category) in _KNOWN_HOSTS.items():
            if host == known or host.endswith(f".{known}"):
                out["connector"] = {"value": connector, "reason": f"El sistema tiene un adaptador propio para {known}."}
                out["access_level"] = {"value": level, "reason": "Es el nivel con el que ese adaptador consulta la fuente."}
                out["category"] = {"value": category, "reason": f"{known} es una fuente de ese bloque."}
                break
        if "connector" not in out and urlsplit(url).path.lower().endswith(".pdf"):
            out["connector"] = {"value": "pdf", "reason": "La dirección apunta a un PDF."}
        tld = host.rsplit(".", 1)[-1]
        if host.endswith(".gov") or tld in _TLD:
            country, language = _TLD["gov" if host.endswith(".gov") else tld]
            out["country"] = {"value": country, "reason": f"El dominio termina en .{tld}."}
            out["language"] = {"value": language, "reason": f"El dominio termina en .{tld}."}
        if re.search(r"(rss|feed|atom)(\b|[/._-])", url.lower()):
            out["access_level"] = {"value": "B", "reason": "La dirección es un canal RSS o feed oficial."}
    if "category" not in out:
        low = f" {_fold(values.get('title', '') + ' ' + values.get('description', ''))} "
        hits = [cat for cat, words in _CATEGORY_WORDS if any(f" {w}" in low or f"{w} " in low for w in words)]
        if len(hits) == 1:
            out["category"] = {"value": hits[0], "reason": "El nombre o la descripción usan palabras de ese bloque."}
    return out


def suggest_source(db: Session, values: dict, *, source_id: int | None = None, use_ai: bool = True) -> dict:
    values = _clean(values)
    if not values.get("title", "").strip() and not values.get("url", "").strip():
        raise AssistError("Escriba al menos el nombre o la URL de la fuente para poder sugerir.")
    rules = _source_rules(values)
    host = _host(values.get("url", ""))
    siblings = []
    if host:
        candidates = db.query(Source).filter(Source.url.ilike(f"%{host}%"))
        if source_id:
            candidates = candidates.filter(Source.id != source_id)
        siblings = [s for s in candidates.limit(20).all() if _host(s.url) == host]
    rows = [{f: getattr(s, f) for f in SOURCE_FIELDS if f != "description"} for s in siblings]
    learned = _vote(rows, ("category", "access_level", "connector", "sync_frequency", "country", "language"),
                    "Otras {n} fuente(s) del mismo dominio en el catálogo tienen ese valor.")

    ai_on = bool(use_ai and ai_service.enabled_for("suggest"))

    def validate(field: str, value: str):
        if field == "category":
            return next((c for c in CATEGORIES if _fold(c) == _fold(value)), None)
        if field == "access_level":
            return value.upper() if value.upper() in ACCESS_LEVELS else None
        if field == "sync_frequency":
            return value.lower() if value.lower() in FREQUENCIES else None
        return value

    def call():
        prompt = f"""Completa la ficha de esta fuente del catálogo de escaneo de horizonte del IETS (Colombia). Usa solo lo que dicen el nombre, la URL y la descripción; no inventes.

FUENTE:
- Nombre: {values.get('title', '')[:300]}
- URL: {values.get('url', '')[:400]}
- Descripción actual: {values.get('description', '')[:MAX_TEXT]}
- País o ámbito: {values.get('country', '')}
- Idioma: {values.get('language', '')}

Bloques posibles: {' | '.join(CATEGORIES)}
Niveles de acceso: A (API estable), B (feed o descarga oficial), C (página estructurada), D (página que confirma), E (curaduría humana)
Frecuencias: {' | '.join(FREQUENCIES)}

Responde SOLO con JSON (deja "" lo que no se pueda saber):
{{"category": "uno de los bloques", "access_level": "A|B|C|D|E", "sync_frequency": "una de las frecuencias",
"country": "país o ámbito, en español", "language": "idioma principal, en español", "description": "qué publica y por qué sirve al escaneo, en hasta 300 caracteres",
"reasons": {{"campo": "por qué, en una frase"}}}}"""
        return _ai(prompt, tuple(f for f in SOURCE_FIELDS if f != "connector"), validate=validate, limits={"description": 600})

    ai, model = _run_ai(ai_on, call)
    is_new = source_id is None

    def empty(field: str, current: str) -> bool:
        return not current or (is_new and current == SOURCE_DEFAULTS.get(field))

    suggestions = _assemble(db, "source", SOURCE_FIELDS, SOURCE_LABELS, values, {"ia": ai, "modelo": learned, "reglas": rules}, empty=empty)
    return _result("source", suggestions, ai, ai_on, model, len(siblings), "el nombre, la URL y otras fuentes del mismo dominio")


# --------------------------------------------------------------------------- #
#  Nota
# --------------------------------------------------------------------------- #
def suggest_note(db: Session, values: dict, *, editing: bool = False, use_ai: bool = True) -> dict:
    values = _clean(values)
    content = values.get("content", "").strip()
    if len(content) < 15:
        raise AssistError("Escriba primero el contenido de la nota (al menos una frase) para poder sugerir.")
    rules: dict[str, dict] = {}
    first = re.split(r"(?<=[.!?])\s|\n", content, maxsplit=1)[0].strip()
    if first and not values.get("title", "").strip():
        title = first if len(first) <= 80 else first[:77].rsplit(" ", 1)[0] + "..."
        rules["title"] = {"value": title.rstrip("."), "reason": "Es la primera frase de la nota."}

    learned: dict[str, dict] = {}
    neighbors = []
    if not editing and values.get("entity_type", "general") == "general":
        neighbors = [(f, s) for f, s in _neighbors(db, content, None) if s >= NOTE_LINK_MIN]
        if neighbors:
            finding, score = neighbors[0]
            name = (finding.technology or finding.title or f"#{finding.id}")[:90]
            learned["link"] = {
                "value": f"finding:{finding.id}", "display": f"Señal: {name}",
                "reason": f"La nota habla de lo mismo que la señal «{name}» (parecido {score:.2f}).",
            }

    ai_on = bool(use_ai and ai_service.enabled_for("suggest"))

    def call():
        prompt = f"""Propón un título corto (hasta 80 caracteres, sin punto final) para esta nota del equipo de escaneo de horizonte. Usa solo lo que dice la nota.

NOTA:
{content[:MAX_TEXT]}

Responde SOLO con JSON: {{"title": "título", "reasons": {{"title": "por qué, en una frase"}}}}"""
        return _ai(prompt, ("title",), max_tokens=300, limits={"title": 120})

    ai, model = _run_ai(ai_on, call)
    suggestions = _assemble(db, "note", NOTE_FIELDS, NOTE_LABELS, values, {"ia": ai, "modelo": learned, "reglas": rules})
    return _result("note", suggestions, ai, ai_on, model, len(neighbors), "el contenido de la nota")


# --------------------------------------------------------------------------- #
#  Informe de diseminación
# --------------------------------------------------------------------------- #
def suggest_recommendation(db: Session, values: dict, *, recommendation_id: int | None = None, use_ai: bool = True) -> dict:
    values = _clean(values)
    finding = None
    if values.get("finding_id", "").strip().isdigit():
        finding = db.get(Finding, int(values["finding_id"]))
    elif recommendation_id:
        rec = db.get(Recommendation, recommendation_id)
        finding = db.get(Finding, rec.finding_id) if rec is not None and rec.finding_id else None
    text = " ".join(values.get(k, "") for k in ("title", "content")).strip()
    if finding is None and not text:
        raise AssistError("Elija la señal de origen o escriba el título o el contenido para poder sugerir.")
    name = (finding.technology or finding.title)[:120] if finding is not None else ""

    rules: dict[str, dict] = {}
    if finding is not None and not values.get("title", "").strip():
        rules["title"] = {"value": f"Recomendación sobre {name}", "reason": "Título de referencia con el nombre de la señal de origen."}

    # Modelo: el impacto que el equipo dio a los informes de señales parecidas.
    query = " ".join(filter(None, [finding.title if finding else "", finding.summary if finding else "", text]))
    neighbors = _neighbors(db, query, finding.id if finding is not None else None)
    impacts = []
    if neighbors:
        recs = (
            db.query(Recommendation.impact).filter(Recommendation.finding_id.in_([f.id for f, _ in neighbors]), Recommendation.impact != "")
            .filter(Recommendation.id != (recommendation_id or 0)).all()
        )
        impacts = [{"impact": impact} for (impact,) in recs]
    learned = _vote(impacts, ("impact",), "{n} informe(s) de señales parecidas tienen ese impacto.")

    fields = tuple(f for f in RECOMMENDATION_FIELDS if f != "content" or not values.get("content", "").strip())
    ai_on = bool(use_ai and ai_service.enabled_for("suggest"))

    def validate(field: str, value: str):
        if field == "impact":
            return value.lower() if value.lower() in IMPACTS else None
        return value

    def call():
        signal = (
            f"- Título: {finding.title[:300]}\n- Tecnología: {finding.technology or ''}\n- Tipo: {finding.technology_type or ''}\n"
            f"- Horizonte: {finding.horizon or ''}\n- Fase: {finding.phase or ''}\n- Área terapéutica: {finding.therapeutic_area or ''}\n"
            f"- Resumen: {(finding.summary or '')[:MAX_TEXT]}"
        ) if finding is not None else "(sin señal de origen)"
        want_content = "content" in fields
        prompt = f"""Ayuda a completar este informe de diseminación del escaneo de horizonte del IETS para Colombia. Usa solo la información dada; no inventes cifras, estudios ni fechas.

SEÑAL DE ORIGEN:
{signal}

INFORME:
- Título: {values.get('title', '')[:300]}
- Impacto: {values.get('impact', '')}
- Contenido: {values.get('content', '')[:MAX_TEXT] or '(vacío)'}

Responde SOLO con JSON:
{{"title": "título claro de hasta 120 caracteres", "impact": "alto|medio|bajo (para el sistema de salud colombiano)",
{'"content": "borrador en Markdown con las secciones ## Síntesis, ## Relevancia para Colombia y ## Recomendación; escribe Por completar: donde falte un dato",' if want_content else ''}
"reasons": {{"campo": "por qué, en una frase"}}}}"""
        return _ai(prompt, fields, max_tokens=1600 if want_content else 400, validate=validate, limits={"title": 300, "content": 6000})

    ai, model = _run_ai(ai_on, call)
    suggestions = _assemble(db, "recommendation", fields, RECOMMENDATION_LABELS, values, {"ia": ai, "modelo": learned, "reglas": rules})
    return _result("recommendation", suggestions, ai, ai_on, model, len(neighbors), "la señal de origen y los informes de señales parecidas")


__all__ = ["ENTITY_FIELDS", "ORIGIN_LABELS", "suggest_note", "suggest_recommendation", "suggest_source", "suggest_submission"]
