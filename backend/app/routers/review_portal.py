"""Portal publico de revisores externos (RF16). Sin cuenta permanente.

El revisor solo ve sus propias observaciones: ni las de otros pares ni las
internas, y nunca el correo de quien las respondio.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from .. import audit
from .. import evaluation as catalog
from .. import evaluation_service
from ..database import get_db
from ..evaluation_service import EvaluationRuleError
from ..models import ReviewComment
from ..schemas import (
    EvaluationCoiIn,
    ReviewCommentIn,
    ReviewCommentOut,
    ReviewDeclineIn,
    ReviewSubmitIn,
    ReviewerAccessOut,
)

router = APIRouter(prefix="/api/public/reviews", tags=["review-portal"])

# Quien respondio una observacion: el revisor externo no ve correos internos.
TEAM_LABEL = "Equipo del IETS"
MAX_NOTE_CHARS = 4000
MAX_STATEMENT_CHARS = 4000


def _resolve(db: Session, token: str):
    try:
        return evaluation_service.resolve_reviewer_token(db, token)
    except EvaluationRuleError as exc:
        detail = str(exc)
        if detail == "TOKEN_EXPIRED":
            raise HTTPException(
                status_code=401,
                detail="El enlace de revisión expiró. Solicite una nueva invitación.",
            ) from exc
        if detail == "TOKEN_INVALID":
            raise HTTPException(status_code=401, detail="Enlace de revisión inválido.") from exc
        if detail == "TOKEN_REVOKED":
            raise HTTPException(
                status_code=401,
                detail="La invitación fue revocada por la coordinación del IETS.",
            ) from exc
        raise HTTPException(status_code=409, detail=detail) from exc


def _active(db: Session, token: str):
    """Como `_resolve`, pero niega escribir a quien ya declino."""
    assignment, doc = _resolve(db, token)
    if assignment.status == "declinado":
        raise HTTPException(status_code=409, detail="Usted declinó esta revisión.")
    return assignment, doc


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _comment_out(row: ReviewComment, labels: dict[int, str]) -> ReviewCommentOut:
    item = ReviewCommentOut.model_validate(row)
    item.version_label = labels.get(row.version_id or 0, "")
    item.resolved_by = TEAM_LABEL if row.resolved_at is not None else ""
    return item


def _ordered_body(body: dict | None) -> dict:
    """El cuerpo en el orden del informe, no en el que se guardo."""
    body = dict(body or {})
    ordered = {key: body[key] for key in catalog.FIELD_LABELS if key in body}
    ordered.update({key: value for key, value in body.items() if key not in ordered})
    return ordered


def _access(db, assignment, doc) -> ReviewerAccessOut:
    declined = assignment.status == "declinado"
    granted = bool(assignment.coi_signed) and not declined
    comments: list[ReviewCommentOut] = []
    body = None
    changed: list[str] = []
    if granted:
        body = _ordered_body(doc.body)
        labels = evaluation_service.version_labels(db, doc.id)
        comments = [_comment_out(c, labels) for c in evaluation_service.own_comments(db, assignment)]
        if assignment.status in catalog.REVIEW_VERDICTS:
            changed = evaluation_service.changes_since(db, doc, assignment.submitted_at)
    expires = _aware(assignment.expires_at)
    days_left = None
    if expires is not None:
        days_left = max(0, (expires - datetime.now(timezone.utc)).days)
    resolved = sum(1 for c in comments if c.resolved_at is not None)
    open_doc = doc.status != "publicado"
    return ReviewerAccessOut(
        access="declined" if declined else "granted" if granted else "coi_required",
        assignment_id=assignment.id,
        doc_id=doc.id,
        title=doc.title,
        product_level=doc.product_level,
        product_level_label=catalog.PRODUCT_LEVEL_LABELS.get(doc.product_level, doc.product_level),
        status=doc.status,
        status_label=catalog.EDITORIAL_STATUS_LABELS.get(doc.status, doc.status),
        assignment_status=assignment.status,
        submitted_at=assignment.submitted_at,
        can_submit=granted and doc.status not in ("borrador", "revision_interna", "publicado"),
        can_comment=granted and open_doc,
        days_left=days_left,
        version_label=f"v{int(doc.version_major or 0)}.{int(doc.version_minor or 0)}",
        coi_signed_at=assignment.coi_signed_at,
        coi_has_conflict=bool(assignment.coi_has_conflict),
        comment_summary={"total": len(comments), "open": len(comments) - resolved, "resolved": resolved},
        changed_since_review=changed,
        updated_since_review=bool(changed),
        decline_reason=assignment.decline_reason or "" if declined else "",
        declined_at=assignment.declined_at if declined else None,
        reviewer_name=assignment.reviewer_name,
        expires_at=assignment.expires_at,
        body=body,
        confidential=bool(doc.confidential),
        comments=comments,
        field_labels=catalog.FIELD_LABELS,
    )


def _own_comment(db: Session, assignment, comment_id: int) -> ReviewComment:
    row = db.get(ReviewComment, comment_id)
    if row is None or row.assignment_id != assignment.id:
        raise HTTPException(status_code=404, detail="Observación no encontrada")
    return row


@router.get("/{token}", response_model=ReviewerAccessOut)
def open_invite(token: str, db: Session = Depends(get_db)):
    assignment, doc = _resolve(db, token)
    if assignment.first_opened_at is None:
        assignment.first_opened_at = datetime.now(timezone.utc)
        audit.record_action(
            db,
            entity_type="review_assignments",
            entity_id=assignment.id,
            action="review:opened",
            new_value={"email": assignment.reviewer_email, "doc_id": doc.id},
        )
        db.commit()
        db.refresh(assignment)
    return _access(db, assignment, doc)


@router.post("/{token}/coi", response_model=ReviewerAccessOut)
def sign_coi(token: str, payload: EvaluationCoiIn, db: Session = Depends(get_db)):
    assignment, doc = _active(db, token)
    if len(payload.statement or "") > MAX_STATEMENT_CHARS:
        raise HTTPException(
            status_code=422, detail=f"El detalle del conflicto supera el máximo de {MAX_STATEMENT_CHARS} caracteres."
        )
    if payload.has_conflict and not (payload.statement or "").strip():
        raise HTTPException(status_code=422, detail="Describa el conflicto que declara.")
    try:
        evaluation_service.sign_coi(
            db,
            assignment,
            accepted=payload.accepted,
            statement=payload.statement,
            has_conflict=payload.has_conflict,
            actor=assignment.reviewer_email,
        )
    except EvaluationRuleError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    db.refresh(assignment)
    return _access(db, assignment, doc)


@router.post("/{token}/decline", response_model=ReviewerAccessOut)
def decline(token: str, payload: ReviewDeclineIn, db: Session = Depends(get_db)):
    """El revisor avisa que no puede revisar: la coordinacion lo ve y puede invitar a otro."""
    assignment, doc = _resolve(db, token)
    try:
        evaluation_service.decline_review(db, assignment, reason=payload.reason)
    except EvaluationRuleError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    db.refresh(assignment)
    return _access(db, assignment, doc)


def _can_comment(assignment, doc) -> None:
    if not assignment.coi_signed:
        raise HTTPException(
            status_code=403,
            detail="Sin declaración de conflicto de interés no se habilita la lectura.",
        )
    if doc.status == "publicado":
        raise HTTPException(
            status_code=409, detail="El documento ya fue publicado; sus observaciones quedaron cerradas."
        )


@router.post("/{token}/comments", response_model=ReviewCommentOut)
def add_comment(token: str, payload: ReviewCommentIn, db: Session = Depends(get_db)):
    assignment, doc = _active(db, token)
    _can_comment(assignment, doc)
    if len(evaluation_service.own_comments(db, assignment)) >= evaluation_service.MAX_PORTAL_COMMENTS:
        raise HTTPException(
            status_code=409,
            detail=f"Llegó al máximo de {evaluation_service.MAX_PORTAL_COMMENTS} observaciones para esta revisión.",
        )
    if payload.field_key and payload.field_key not in (doc.body or {}):
        raise HTTPException(status_code=422, detail="La sección indicada no existe en este documento.")
    try:
        row = evaluation_service.add_comment(
            db,
            doc,
            body=payload.body,
            author=assignment.reviewer_name or assignment.reviewer_email,
            field_key=payload.field_key,
            assignment_id=assignment.id,
        )
    except EvaluationRuleError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    audit.record_action(
        db,
        entity_type="review_comments",
        entity_id=row.id,
        action="review:comment",
        new_value={"doc_id": doc.id, "email": assignment.reviewer_email, "field": row.field_key},
    )
    db.commit()
    db.refresh(row)
    return _comment_out(row, evaluation_service.version_labels(db, doc.id))


@router.put("/{token}/comments/{comment_id}", response_model=ReviewCommentOut)
def edit_comment(token: str, comment_id: int, payload: ReviewCommentIn, db: Session = Depends(get_db)):
    assignment, doc = _active(db, token)
    _can_comment(assignment, doc)
    row = _own_comment(db, assignment, comment_id)
    if payload.field_key and payload.field_key not in (doc.body or {}):
        raise HTTPException(status_code=422, detail="La sección indicada no existe en este documento.")
    try:
        evaluation_service.edit_own_comment(db, row, body=payload.body, field_key=payload.field_key)
    except EvaluationRuleError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    db.refresh(row)
    return _comment_out(row, evaluation_service.version_labels(db, doc.id))


@router.delete("/{token}/comments/{comment_id}", status_code=204)
def delete_comment(token: str, comment_id: int, db: Session = Depends(get_db)):
    assignment, doc = _active(db, token)
    _can_comment(assignment, doc)
    row = _own_comment(db, assignment, comment_id)
    try:
        evaluation_service.delete_own_comment(db, row)
    except EvaluationRuleError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()


@router.post("/{token}/submit", response_model=ReviewerAccessOut)
def submit_review(token: str, payload: ReviewSubmitIn, db: Session = Depends(get_db)):
    assignment, doc = _active(db, token)
    note = (payload.note or "").strip()
    if len(note) > MAX_NOTE_CHARS:
        raise HTTPException(status_code=422, detail=f"La nota supera el máximo de {MAX_NOTE_CHARS} caracteres.")
    try:
        evaluation_service.submit_review(db, assignment, verdict=payload.verdict, note=note)
        if note:
            evaluation_service.add_comment(
                db,
                doc,
                body=note,
                author=assignment.reviewer_name or assignment.reviewer_email,
                assignment_id=assignment.id,
            )
    except EvaluationRuleError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    db.refresh(assignment)
    return _access(db, assignment, doc)
