"""Sugerencias para rellenar campos: reglas, modelo del sistema y modelo de IA en equipo.

Cada campo recibe hasta tres propuestas:

- **reglas**: lo que se deduce del propio texto (fase, tipo de tecnologia).
- **modelo**: el voto de las señales parecidas que el equipo ya guardó (el mismo
  indice TF-IDF de `intelligence`). Funciona sin IA.
- **ia**: el modelo de IA, que ve el texto, las señales parecidas y las otras dos
  propuestas (recuperacion aumentada).

`suggest` elige una por campo y explica por que. Cuando dos coinciden lo dice
(«coinciden»): es la señal mas fuerte. El sistema aprende de lo que pasa
despues: `feedback` guarda si la persona aplicó o descartó cada propuesta, y
`trust` usa ese historial para decidir, campo por campo, a quien creerle cuando
la IA y el modelo no coinciden.

Nada se guarda solo: la persona aplica cada propuesta y despues guarda el
formulario como siempre.
"""
from __future__ import annotations

import json
import logging
import re
from collections import Counter, defaultdict

from sqlalchemy.orm import Session

from . import ai_service, intelligence
from .audit import record_action
from .evaluation import FIELD_LABELS
from .models import AuditLog, EvaluationDoc, Finding, Technology

log = logging.getLogger(__name__)

SUGGEST_ACTION = "assist:suggest"
FEEDBACK_ACTION = "assist:feedback"
ORIGINS = ("ia", "modelo", "reglas")
ORIGIN_LABELS = {"ia": "Modelo de IA", "modelo": "Modelo del sistema", "reglas": "Reglas"}
NEIGHBORS = 8
MIN_SIMILARITY = 0.12
MIN_SHARE = 0.5  # parte del voto que debe tener el valor ganador
# Decisiones por campo y origen a partir de las cuales el historial decide a quien creerle.
TRUST_MIN_DECISIONS = 8
FEEDBACK_WINDOW = 3000
MAX_TEXT = 1200

FINDING_FIELDS = ("technology", "technology_type", "horizon", "phase", "therapeutic_area", "summary")
FINDING_LABELS = {
    "technology": "Tecnología", "technology_type": "Tipo", "horizon": "Horizonte temporal", "phase": "Fase de desarrollo",
    "therapeutic_area": "Área terapéutica", "summary": "Resumen / evidencia",
}
FINDING_TYPES = ("medicamento", "dispositivo", "digital", "otro")
FINDING_HORIZONS = ("emergente", "transicional", "inminente")
# Campos del expediente que la IA no redacta: cifras presupuestales y notas reservadas.
DOC_EXCLUDED = ("budget_year_1", "budget_year_2", "budget_year_3", "confidential_note", "early_dialogue_notes")
DOC_FIELDS = tuple(key for key in FIELD_LABELS if key not in DOC_EXCLUDED)


class AssistError(ValueError):
    """Petición que no se puede atender (entidad o campo desconocido)."""


# --------------------------------------------------------------------------- #
#  Reglas: lo que se deduce del texto
# --------------------------------------------------------------------------- #
_TYPE_WORDS = {
    "dispositivo": ("dispositivo", "device", "implante", "implant", "cateter", "catheter", "stent", "protesis", "prosthesis",
                    "marcapasos", "pacemaker", "valvula", "valve", "sensor", "monitor"),
    "digital": ("software", "aplicacion", "app ", "algoritmo", "algorithm", "inteligencia artificial", "telemedicina",
                "telehealth", "digital", "plataforma"),
    "medicamento": ("mab ", "nib ", "anticuerpo", "antibody", "vacuna", "vaccine", "farmaco", "drug", "terapia genica",
                    "gene therapy", "terapia celular", "cell therapy", "inhibidor", "inhibitor", "molecula", "biologico",
                    "biosimilar", "medicamento"),
}
_PHASE_NAMES = {"fase_i": "Fase I", "fase_ii": "Fase II", "fase_iii": "Fase III", "fase_iv": "Fase IV", "autorizada": "Autorizada"}
_HORIZON_BY_PHASE = {"fase_i": "emergente", "fase_ii": "emergente", "fase_iii": "transicional", "fase_iv": "inminente",
                     "autorizada": "inminente"}


def _fold(text: str) -> str:
    return intelligence.fold(text or "")


def _rules(values: dict) -> dict[str, dict]:
    from .strategy_service import _phase_bucket

    text = " ".join(str(values.get(k) or "") for k in ("title", "summary", "technology", "phase"))
    low = f" {_fold(text)} "
    out: dict[str, dict] = {}
    bucket = _phase_bucket(text)
    if bucket in _PHASE_NAMES:
        out["phase"] = {"value": _PHASE_NAMES[bucket], "reason": "El texto menciona esa fase."}
        out["horizon"] = {
            "value": _HORIZON_BY_PHASE[bucket],
            "reason": f"Por la fase ({_PHASE_NAMES[bucket]}): es una referencia, no reemplaza el cálculo de horizonte del ciclo.",
        }
    hits = {kind: next((w.strip() for w in words if w in low), "") for kind, words in _TYPE_WORDS.items()}
    found = [(kind, word) for kind, word in hits.items() if word]
    if len(found) == 1:
        out["technology_type"] = {"value": found[0][0], "reason": f"El texto menciona «{found[0][1]}»."}
    return out


# --------------------------------------------------------------------------- #
#  Modelo del sistema: voto de las señales parecidas ya guardadas
# --------------------------------------------------------------------------- #
def _neighbors(db: Session, text: str, exclude_finding: int | None) -> list[tuple[Finding, float]]:
    """Señales parecidas al texto, con su parecido. Usa el índice de la base de conocimiento."""
    try:
        intelligence.safe_sync(db)
        ranked = intelligence.index(db).query(text, limit=NEIGHBORS * 3)
    except Exception:  # noqa: BLE001
        log.exception("Sugerencia de campos: no se pudo consultar la base de conocimiento")
        db.rollback()
        return []
    scores = {doc["technology_id"]: score for doc, score in ranked if score >= MIN_SIMILARITY}
    if not scores:
        return []
    techs = db.query(Technology.id, Technology.finding_id).filter(Technology.id.in_(list(scores))).all()
    by_finding = {fid: scores[tid] for tid, fid in techs if fid and fid != exclude_finding}
    if not by_finding:
        return []
    rows = db.query(Finding).filter(Finding.id.in_(list(by_finding))).all()
    pairs = sorted(((row, by_finding[row.id]) for row in rows), key=lambda pair: -pair[1])
    return pairs[:NEIGHBORS]


def _learned(neighbors: list[tuple[Finding, float]]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for field in ("technology_type", "horizon", "therapeutic_area", "phase"):
        votes: dict[str, float] = defaultdict(float)
        names: dict[str, list[str]] = defaultdict(list)
        display: dict[str, str] = {}
        for finding, score in neighbors:
            value = str(getattr(finding, field) or "").strip()
            if not value:
                continue
            key = _fold(value)
            votes[key] += score
            display.setdefault(key, value)
            names[key].append((finding.technology or finding.title or "")[:60])
        if not votes:
            continue
        best = max(votes, key=votes.get)
        share = votes[best] / sum(votes.values())
        support = len(names[best])
        if share < MIN_SHARE or support < 2:
            continue
        out[field] = {
            "value": display[best],
            "confidence": round(share, 2),
            "reason": f"{support} señales parecidas que el equipo ya guardó tienen ese valor (por ejemplo: {', '.join(names[best][:2])}).",
        }
    return out


# --------------------------------------------------------------------------- #
#  Modelo de IA
# --------------------------------------------------------------------------- #
def _parse(text: str) -> dict:
    match = re.search(r"\{[\s\S]*\}", text or "")
    try:
        data = json.loads(match.group(0) if match else text)
    except (ValueError, TypeError, AttributeError):
        return {}
    return data if isinstance(data, dict) else {}


def _ai_finding(values: dict, neighbors: list[tuple[Finding, float]], hints: dict, fields: tuple[str, ...]) -> tuple[dict[str, dict], str]:
    examples = "\n".join(
        f"- {f.title[:90]} | tipo: {f.technology_type or '-'} | horizonte: {f.horizon or '-'} | fase: {f.phase or '-'} | área: {f.therapeutic_area or '-'}"
        for f, _score in neighbors[:5]
    ) or "(sin señales parecidas)"
    hint_lines = "\n".join(f"- {FINDING_LABELS[k]}: {v['value']} ({origin})" for origin, block in hints.items() for k, v in block.items()) or "(ninguna)"
    prompt = f"""Completa la ficha de esta señal de escaneo de horizonte. Usa solo lo que dice el texto; no inventes.

SEÑAL:
- Título: {str(values.get('title') or '')[:300]}
- Tecnología: {str(values.get('technology') or '')[:200]}
- Resumen: {str(values.get('summary') or '')[:MAX_TEXT]}
- Fase: {values.get('phase') or ''}
- Área terapéutica: {values.get('therapeutic_area') or ''}
- Tipo: {values.get('technology_type') or ''}
- Horizonte: {values.get('horizon') or ''}

SEÑALES PARECIDAS QUE EL EQUIPO YA CLASIFICÓ:
{examples}

PROPUESTAS DEL SISTEMA (reglas y modelo aprendido):
{hint_lines}

Responde SOLO con JSON con estas llaves (deja "" lo que el texto no permita saber):
{{"technology": "nombre corto de la tecnología", "technology_type": "medicamento|dispositivo|digital|otro",
"horizon": "emergente|transicional|inminente", "phase": "fase de desarrollo", "therapeutic_area": "área terapéutica",
"summary": "resumen claro de hasta 400 caracteres", "reasons": {{"campo": "por qué, en una frase"}}}}
Campos pedidos: {', '.join(fields)}."""
    text, model = ai_service.generate(prompt, system=ai_service.SYSTEM_ANALYST, temperature=0.2, max_tokens=900, timeout=60, purpose="suggest")
    if not text or text.startswith("[Error"):
        return {}, model
    data = _parse(text)
    reasons = data.get("reasons") if isinstance(data.get("reasons"), dict) else {}
    out: dict[str, dict] = {}
    for field in fields:
        value = str(data.get(field) or "").strip()
        if not value:
            continue
        if field == "technology_type":
            value = value.lower()
            if value not in FINDING_TYPES:
                continue
        if field == "horizon":
            value = value.lower()
            if value not in FINDING_HORIZONS:
                continue
        limit = 1000 if field == "summary" else 300
        out[field] = {"value": value[:limit], "reason": str(reasons.get(field) or "Propuesto por el modelo de IA a partir del texto.")[:300]}
    return out, model


# --------------------------------------------------------------------------- #
#  Aprendizaje: a quien creerle
# --------------------------------------------------------------------------- #
def stats(db: Session, entity: str | None = None) -> dict:
    """Propuestas aplicadas y descartadas por campo y por origen (de la bitácora)."""
    rows = (
        db.query(AuditLog.new_value)
        .filter(AuditLog.action == FEEDBACK_ACTION)
        .order_by(AuditLog.id.desc()).limit(FEEDBACK_WINDOW).all()
    )
    by_origin: dict[str, list[int]] = {o: [0, 0] for o in ORIGINS}
    by_field: dict[str, dict[str, list[int]]] = defaultdict(lambda: {o: [0, 0] for o in ORIGINS})
    total = applied = 0
    for (value,) in rows:
        if not isinstance(value, dict) or (entity and value.get("entity") != entity):
            continue
        origin = value.get("origin")
        if origin not in ORIGINS:
            continue
        ok = value.get("action") == "aplicada"
        total += 1
        applied += ok
        by_origin[origin][0] += 1
        by_origin[origin][1] += ok
        bucket = by_field[f"{value.get('entity')}.{value.get('field')}"][origin]
        bucket[0] += 1
        bucket[1] += ok
    return {
        "decided": total, "applied": applied, "rate": round(applied / total, 3) if total else None,
        "by_origin": [
            {"origin": o, "label": ORIGIN_LABELS[o], "decided": n, "applied": ok, "rate": round(ok / n, 3) if n else None}
            for o, (n, ok) in by_origin.items()
        ],
        "by_field": {key: {o: {"decided": n, "applied": ok} for o, (n, ok) in origins.items()} for key, origins in by_field.items()},
        "trust_min": TRUST_MIN_DECISIONS,
    }


def trust(db: Session, entity: str) -> dict[str, str]:
    """Por campo, el origen que el equipo ha aceptado más (solo con historial suficiente)."""
    out: dict[str, str] = {}
    for key, origins in stats(db, entity)["by_field"].items():
        field = key.split(".", 1)[1]
        rated = {o: d["applied"] / d["decided"] for o, d in origins.items() if d["decided"] >= TRUST_MIN_DECISIONS}
        if len(rated) >= 2:
            out[field] = max(rated, key=rated.get)
    return out


def _choose(field: str, candidates: dict[str, dict], preferred: str | None) -> dict | None:
    """Una propuesta por campo: gana el acuerdo; si no lo hay, el origen con mejor historial; si no, IA > modelo > reglas."""
    if not candidates:
        return None
    folded = {origin: _fold(str(c["value"])) for origin, c in candidates.items()}
    groups = Counter(folded.values())
    value_key, count = groups.most_common(1)[0]
    agreeing = [origin for origin in ORIGINS if folded.get(origin) == value_key]
    if count >= 2:
        origin = agreeing[0]
    elif preferred in candidates:
        origin, agreeing = preferred, [preferred]
    else:
        origin = next(o for o in ORIGINS if o in candidates)
        agreeing = [origin]
    chosen = candidates[origin]
    others = [
        {"origin": o, "label": ORIGIN_LABELS[o], "value": c["value"]}
        for o, c in candidates.items() if o not in agreeing
    ]
    return {
        "field": field, "value": chosen["value"], "reason": chosen["reason"], "origin": origin,
        "origin_label": ORIGIN_LABELS[origin], "agreed": [ORIGIN_LABELS[o] for o in agreeing] if len(agreeing) > 1 else [],
        "learned_preference": bool(count < 2 and preferred == origin and preferred != next(o for o in ORIGINS if o in candidates)),
        "alternatives": others,
    }


# --------------------------------------------------------------------------- #
#  Señal capturada
# --------------------------------------------------------------------------- #
def suggest_finding(db: Session, values: dict, *, finding_id: int | None = None, use_ai: bool = True) -> dict:
    values = {k: ("" if v is None else str(v)) for k, v in (values or {}).items()}
    text = " ".join(values.get(k, "") for k in ("title", "technology", "summary", "therapeutic_area")).strip()
    if not text:
        raise AssistError("Escriba al menos el título o el resumen para poder sugerir.")
    rules = _rules(values)
    neighbors = _neighbors(db, text, finding_id)
    learned = _learned(neighbors)
    ai: dict[str, dict] = {}
    model = ""
    ai_on = bool(use_ai and ai_service.enabled_for("suggest"))
    if ai_on:
        try:
            ai, model = _ai_finding(values, neighbors, {"reglas": rules, "modelo aprendido": learned}, FINDING_FIELDS)
        except Exception:  # noqa: BLE001
            log.exception("Sugerencia de campos con IA")
            ai = {}
    preferred = trust(db, "finding")
    suggestions = []
    for field in FINDING_FIELDS:
        candidates = {origin: block[field] for origin, block in (("ia", ai), ("modelo", learned), ("reglas", rules)) if field in block}
        chosen = _choose(field, candidates, preferred.get(field))
        if chosen is None:
            continue
        current = values.get(field, "").strip()
        if _fold(current) == _fold(str(chosen["value"])):
            continue
        chosen["label"] = FINDING_LABELS[field]
        chosen["current"] = current
        chosen["fills_empty"] = not current or (field == "technology_type" and current == "otro")
        suggestions.append(chosen)
    # Primero lo que llena un vacío; después lo que cambiaría algo ya escrito.
    suggestions.sort(key=lambda s: (not s["fills_empty"], FINDING_FIELDS.index(s["field"])))
    return {
        "entity": "finding", "suggestions": suggestions, "ai_used": bool(ai), "ai_error": "" if ai or not ai_on else ai_service.last_error(),
        "model": model if ai else "", "neighbors": len(neighbors),
        "note": _note(suggestions, bool(ai), ai_on, len(neighbors)),
    }


def _note(suggestions: list, ai_used: bool, ai_on: bool, neighbors: int) -> str:
    if suggestions:
        if ai_used:
            return f"Propuestas del modelo de IA y del modelo del sistema, con {neighbors} señales parecidas a la vista."
        if ai_on:
            return "El modelo de IA no respondió: estas propuestas son del modelo del sistema y de las reglas."
        return "Sin modelo de IA: estas propuestas son del modelo del sistema y de las reglas."
    if neighbors == 0 and not ai_used:
        return "No hay señales parecidas guardadas ni datos suficientes en el texto para proponer algo."
    return "No hay nada que proponer: los campos ya coinciden con lo que sugeriría el sistema."


# --------------------------------------------------------------------------- #
#  Expediente de evaluación
# --------------------------------------------------------------------------- #
def _doc_from_data(tech: Technology | None, finding: Finding | None) -> dict[str, dict]:
    """Lo que se puede llenar con datos ya registrados, sin redactar."""
    out: dict[str, dict] = {}
    if tech is None:
        return out
    if (tech.indication or "").strip():
        out["health_condition"] = {"value": tech.indication.strip(), "reason": "Es la indicación registrada en la tecnología."}
    phase = (tech.development_phase or "").strip()
    ncts = ", ".join(tech.nct_ids or [])
    if phase or ncts:
        parts = [f"Fase declarada: {phase}." if phase else "", f"Ensayos registrados: {ncts}." if ncts else ""]
        out["evidence_phases"] = {"value": " ".join(p for p in parts if p), "reason": "Fase y ensayos ya registrados en la tecnología."}
    return out


def _ai_doc(doc: EvaluationDoc, tech: Technology | None, finding: Finding | None, body: dict, fields: list[str], examples: str) -> tuple[dict[str, dict], str]:
    wanted = "\n".join(f'- "{key}": {FIELD_LABELS[key]}' for key in fields)
    written = "\n".join(f"- {FIELD_LABELS[k]}: {str(v)[:400]}" for k, v in body.items() if k in FIELD_LABELS and str(v or "").strip()) or "(nada todavía)"
    prompt = f"""Redacta un borrador de los campos pedidos del expediente de evaluación temprana de esta tecnología para el IETS (Colombia).
Usa solo la información dada. Si algo no se puede saber con ella, escribe "Por completar:" y qué dato falta. No inventes cifras, estudios ni fechas.
Cada campo: 2 a 5 frases claras, en prosa, sin listas.

TECNOLOGÍA:
- Nombre: {(tech.commercial_name if tech else '') or doc.title}
- Denominación común: {tech.inn_name if tech else ''}
- Fabricante: {tech.manufacturer if tech else ''}
- Indicación: {(tech.indication if tech else '')[:600]}
- Fase de desarrollo: {tech.development_phase if tech else ''}
- Ensayos: {', '.join((tech.nct_ids or []) if tech else [])}
- Resumen: {((tech.summary if tech else '') or (finding.summary if finding else ''))[:MAX_TEXT]}

YA ESCRITO EN EL EXPEDIENTE:
{written}

CÓMO HA ESCRITO EL EQUIPO ESTOS CAMPOS EN OTROS EXPEDIENTES (solo como guía de estilo; no copies su contenido):
{examples or '(sin ejemplos)'}

CAMPOS PEDIDOS:
{wanted}

Responde SOLO con JSON: {{"llave_del_campo": "texto", ...}}"""
    text, model = ai_service.generate(prompt, system=ai_service.SYSTEM_ANALYST, temperature=0.3, max_tokens=1800, timeout=90, purpose="suggest")
    if not text or text.startswith("[Error"):
        return {}, model
    data = _parse(text)
    return (
        {key: {"value": str(data[key]).strip()[:4000], "reason": "Borrador del modelo de IA con los datos de la tecnología. Revíselo antes de guardar."}
         for key in fields if str(data.get(key) or "").strip()},
        model,
    )


def _doc_examples(db: Session, doc: EvaluationDoc, fields: list[str]) -> str:
    rows = (
        db.query(EvaluationDoc)
        .filter(EvaluationDoc.status == "publicado", EvaluationDoc.id != doc.id)
        .order_by(EvaluationDoc.published_at.desc()).limit(2).all()
    )
    lines = []
    for row in rows:
        for key in fields[:4]:
            value = str((row.body or {}).get(key) or "").strip()
            if value:
                lines.append(f"- {FIELD_LABELS[key]}: {value[:260]}")
    return "\n".join(lines[:8])


def suggest_doc(db: Session, doc: EvaluationDoc, body: dict, *, fields: list[str] | None = None, use_ai: bool = True) -> dict:
    body = {k: ("" if v is None else str(v)) for k, v in (body or {}).items()}
    allowed = [key for key in (fields or DOC_FIELDS) if key in DOC_FIELDS]
    if fields and not allowed:
        raise AssistError("Esos campos no admiten sugerencias: las cifras presupuestales y las notas reservadas las escribe el equipo.")
    empty = [key for key in allowed if not body.get(key, "").strip()]
    tech = db.get(Technology, doc.technology_id)
    finding = db.get(Finding, tech.finding_id) if tech is not None and tech.finding_id else None
    data = {k: v for k, v in _doc_from_data(tech, finding).items() if k in empty}
    ai: dict[str, dict] = {}
    model = ""
    ai_on = bool(use_ai and ai_service.enabled_for("suggest"))
    if ai_on and empty:
        try:
            ai, model = _ai_doc(doc, tech, finding, body, empty, _doc_examples(db, doc, empty))
        except Exception:  # noqa: BLE001
            log.exception("Borrador de expediente con IA")
            ai = {}
    suggestions = []
    for key in empty:
        candidates = {origin: block[key] for origin, block in (("ia", ai), ("reglas", data)) if key in block}
        chosen = _choose(key, candidates, None)
        if chosen is None:
            continue
        chosen.update({"label": FIELD_LABELS[key], "current": "", "fills_empty": True})
        suggestions.append(chosen)
    if not empty:
        note = "Todos los campos que admiten sugerencia ya tienen texto."
    elif suggestions and ai:
        note = "Borradores del modelo de IA con los datos de la tecnología. Son un punto de partida: revise cada uno."
    elif suggestions:
        note = ("El modelo de IA no respondió" if ai_on else "Sin modelo de IA") + ": solo se proponen los campos que salen de datos ya registrados."
    else:
        note = ("El modelo de IA no respondió" if ai_on else "Sin modelo de IA") + " y no hay datos registrados que llenen estos campos."
    return {
        "entity": "evaluation_doc", "suggestions": suggestions, "ai_used": bool(ai),
        "ai_error": "" if ai or not ai_on else ai_service.last_error(), "model": model if ai else "", "neighbors": 0, "note": note,
    }


# --------------------------------------------------------------------------- #
#  Registro de lo sugerido y de lo que la persona hizo con ello
# --------------------------------------------------------------------------- #
def record_suggestion(db: Session, result: dict, entity_id: int | None) -> None:
    record_action(
        db, entity_type="assist", entity_id=entity_id or 0, action=SUGGEST_ACTION,
        new_value={"entity": result["entity"], "fields": [s["field"] for s in result["suggestions"]],
                   "origins": [s["origin"] for s in result["suggestions"]], "ai_used": result["ai_used"]},
    )


def feedback(db: Session, *, entity: str, entity_id: int | None, field: str, origin: str, action: str, agreed: bool = False) -> None:
    from .field_assist_forms import ENTITY_FIELDS

    known = {"finding": FINDING_FIELDS, "evaluation_doc": DOC_FIELDS, **ENTITY_FIELDS}.get(entity)
    if known is None:
        raise AssistError("Entidad no reconocida.")
    if origin not in ORIGINS or action not in ("aplicada", "descartada"):
        raise AssistError("Valoración no reconocida.")
    if field not in known:
        raise AssistError("Campo no reconocido.")
    record_action(
        db, entity_type="assist", entity_id=entity_id or 0, action=FEEDBACK_ACTION,
        new_value={"entity": entity, "field": field, "origin": origin, "action": action, "agreed": bool(agreed)},
    )
