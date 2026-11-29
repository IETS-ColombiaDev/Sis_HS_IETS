"""Sugerencias para rellenar campos (reglas, modelo del sistema y modelo de IA) y su aprendizaje."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import field_assist
from ..database import get_db
from ..deps import get_current_user
from ..models import EvaluationDoc, Finding, User
from ..rbac import P_REPORT_WRITE, P_TECHNOLOGY_WRITE, has_permission

router = APIRouter(prefix="/api/assist", tags=["assist"])

# Quién puede pedir sugerencias de cada formulario: quien puede guardarlo.
ENTITY_PERMISSION = {"finding": P_TECHNOLOGY_WRITE, "evaluation_doc": P_REPORT_WRITE}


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
