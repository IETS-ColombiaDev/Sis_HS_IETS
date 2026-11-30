"""Sugerencias para rellenar campos (reglas, modelo del sistema y modelo de IA) y su aprendizaje."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import field_assist, field_assist_forms
from ..database import get_db
from ..deps import get_current_user
from ..models import EvaluationDoc, Finding, Note, Recommendation, Source, Submission, User
from ..rbac import P_NOTE_WRITE, P_REPORT_WRITE, P_SOURCE_WRITE, P_STAGING_ASSIGN, P_TECHNOLOGY_WRITE, has_permission

router = APIRouter(prefix="/api/assist", tags=["assist"])

# Quién puede pedir sugerencias de cada formulario: quien puede guardarlo.
ENTITY_PERMISSION = {
    "finding": P_TECHNOLOGY_WRITE, "evaluation_doc": P_REPORT_WRITE, "submission": P_STAGING_ASSIGN, "source": P_SOURCE_WRITE,
    "note": P_NOTE_WRITE, "recommendation": P_REPORT_WRITE,
}
# Formulario -> (modelo, mensaje si el registro no existe).
ENTITY_MODEL = {
    "submission": (Submission, "Postulación no encontrada"), "source": (Source, "Fuente no encontrada"),
    "note": (Note, "Nota no encontrada"), "recommendation": (Recommendation, "Informe no encontrado"),
}


class SuggestIn(BaseModel):
    entity: str = Field(max_length=40)
    entity_id: int | None = None
    values: dict = Field(default_factory=dict)
    fields: list[str] | None = Field(default=None, max_length=40)
    use_ai: bool = True


class FeedbackIn(BaseModel):
    entity: str = Field(max_length=40)
    entity_id: int | None = None
    field: str = Field(max_length=80)
    origin: str = Field(max_length=20)
    action: str = Field(max_length=20)
    agreed: bool = False


def _allowed(user: User, entity: str) -> None:
    permission = ENTITY_PERMISSION.get(entity)
    if permission is None:
        raise HTTPException(status_code=422, detail="Este formulario todavía no admite sugerencias.")
    if not has_permission(user, permission):
        raise HTTPException(status_code=403, detail="Su perfil no edita este formulario, así que no puede pedir sugerencias para él.")


@router.post("/suggest")
def suggest(payload: SuggestIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Propone valores para los campos de un formulario. No guarda nada: la persona aplica y luego guarda."""
    _allowed(user, payload.entity)
    if len(str(payload.values)) > 60000:
        raise HTTPException(status_code=422, detail="El formulario es demasiado largo para pedir sugerencias de una vez.")
    try:
        if payload.entity == "finding":
            if payload.entity_id is not None and db.get(Finding, payload.entity_id) is None:
                raise HTTPException(status_code=404, detail="Hallazgo no encontrado")
            result = field_assist.suggest_finding(db, payload.values, finding_id=payload.entity_id, use_ai=payload.use_ai)
        elif payload.entity in ENTITY_MODEL:
            model, missing = ENTITY_MODEL[payload.entity]
            if payload.entity_id is not None and db.get(model, payload.entity_id) is None:
                raise HTTPException(status_code=404, detail=missing)
            if payload.entity == "submission" and payload.entity_id is None:
                raise HTTPException(status_code=422, detail="Indique la postulación que se corrige.")
            result = _suggest_form(db, payload)
        else:
            doc = db.get(EvaluationDoc, payload.entity_id or 0)
            if doc is None:
                raise HTTPException(status_code=404, detail="Expediente no encontrado")
            if doc.status == "publicado":
                raise HTTPException(status_code=409, detail="El expediente ya fue publicado: no admite cambios.")
            result = field_assist.suggest_doc(db, doc, payload.values, fields=payload.fields, use_ai=payload.use_ai)
    except field_assist.AssistError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    field_assist.record_suggestion(db, result, payload.entity_id)
    db.commit()
    return result


def _suggest_form(db: Session, payload: SuggestIn) -> dict:
    values, eid, use_ai = payload.values, payload.entity_id, payload.use_ai
    if payload.entity == "submission":
        return field_assist_forms.suggest_submission(db, values, use_ai=use_ai)
    if payload.entity == "source":
        return field_assist_forms.suggest_source(db, values, source_id=eid, use_ai=use_ai)
    if payload.entity == "note":
        return field_assist_forms.suggest_note(db, values, editing=eid is not None, use_ai=use_ai)
    return field_assist_forms.suggest_recommendation(db, values, recommendation_id=eid, use_ai=use_ai)


@router.post("/feedback", status_code=204)
def feedback(payload: FeedbackIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Guarda si la persona aplicó o descartó una propuesta: de ahí aprende el sistema a quién creerle."""
    _allowed(user, payload.entity)
    try:
        field_assist.feedback(
            db, entity=payload.entity, entity_id=payload.entity_id, field=payload.field, origin=payload.origin,
            action=payload.action, agreed=payload.agreed,
        )
    except field_assist.AssistError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()


@router.get("/stats")
def stats(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Cuántas propuestas se aplicaron y cuántas se descartaron, por origen y por campo."""
    return field_assist.stats(db)
