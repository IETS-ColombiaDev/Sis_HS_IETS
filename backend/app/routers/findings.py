"""CRUD y consulta de hallazgos (tecnologias/senales detectadas en el escaneo)."""
from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import ai_service
from ..database import get_db
from ..deps import get_current_user, require_permission
from ..events import bump_state_version
from ..audit import record_action
from ..models import AuditLog, CycleTechnology, Finding, Note, RawRecord, Recommendation, Source, Technology, User
from ..priority import compute_screening_score, explain_screening_score, screening_threshold, screening_weights
from ..rbac import P_TECHNOLOGY_WRITE
from ..schemas import FindingBulkStatusIn, FindingCreate, FindingOut, FindingUpdate
from ..technology_service import sync_technology_from_finding

router = APIRouter(prefix="/api/findings", tags=["findings"])


def _apply_screening(finding: Finding, db: Session | None = None) -> None:
    finding.screening_score = compute_screening_score(
        horizon=finding.horizon,
        technology_type=finding.technology_type,
        phase=finding.phase,
        therapeutic_area=finding.therapeutic_area,
        summary=finding.summary,
        technology=finding.technology,
        title=finding.title,
        weights=screening_weights(db),
    )


FINDING_STATUSES = {"nuevo", "revisado", "priorizado", "descartado"}
FINDING_TYPES = {"medicamento", "dispositivo", "digital", "otro", ""}
FINDING_HORIZONS = {"emergente", "transicional", "inminente", ""}


def _check_choices(data: dict) -> None:
    """Rechaza valores fuera de los catalogos que la interfaz ofrece."""
    if data.get("status") is not None and data["status"] not in FINDING_STATUSES:
        raise HTTPException(status_code=422, detail="Estado de señal inválido.")
    if data.get("technology_type") is not None and data["technology_type"] not in FINDING_TYPES:
        raise HTTPException(status_code=422, detail="Tipo de tecnología inválido.")
    if data.get("horizon") is not None and data["horizon"] not in FINDING_HORIZONS:
        raise HTTPException(status_code=422, detail="Horizonte inválido.")
    for field, limit in MAX_LENGTHS.items():
        if isinstance(data.get(field), str) and len(data[field]) > limit:
            raise HTTPException(status_code=422, detail=f"El campo «{field}» admite hasta {limit} caracteres.")


def _to_out_many(db: Session, findings: list[Finding]) -> list[FindingOut]:
    """Salida de varias señales con tres consultas en total, no tres por señal."""
    ids = [f.id for f in findings]
    if not ids:
        return []
    tech_of = dict(db.query(Technology.finding_id, Technology.id).filter(Technology.finding_id.in_(ids)).all())
    recs = dict(
        db.query(Recommendation.finding_id, func.count(Recommendation.id))
        .filter(Recommendation.finding_id.in_(ids)).group_by(Recommendation.finding_id).all()
    )
    notes = dict(
        db.query(Note.entity_id, func.count(Note.id))
        .filter(Note.entity_type == "finding", Note.entity_id.in_(ids)).group_by(Note.entity_id).all()
    )
    out = []
    for finding in findings:
        item = FindingOut.model_validate(finding)
        item.source_title = finding.source.title if finding.source else ""
        item.source_category = finding.source.category if finding.source else ""
        item.source_url = finding.source.url if finding.source else ""
        item.technology_id = tech_of.get(finding.id)
        item.recommendations_count = int(recs.get(finding.id, 0))
        item.notes_count = int(notes.get(finding.id, 0))
        out.append(item)
    return out


def _to_out(db: Session, finding: Finding) -> FindingOut:
    return _to_out_many(db, [finding])[0]


FINDING_SORTS = ("recientes", "antiguas", "cribado", "titulo")
LINK_TYPES = ("exacto", "consulta", "sin_enlace")
# Una señal nueva que nadie ha revisado en este tiempo se cuenta como atrasada.
STALE_NEW_DAYS = 30
MAX_LENGTHS = {"title": 600, "url": 1024, "technology": 400, "technology_type": 120, "horizon": 60, "phase": 120,
               "therapeutic_area": 300, "published_date": 60, "summary": 20000}
EXPORT_LIMIT = 5000


def _day(value: str | None, name: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value[:10]).replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"La fecha «{name}» debe tener el formato AAAA-MM-DD.") from exc


def _filtered(
    db: Session, *, source_id=None, horizon=None, technology_type=None, status_filter=None, q=None,
    min_score=None, link_type=None, has_report=None, created_from=None, created_to=None,
):
    query = db.query(Finding)
    if source_id:
        query = query.filter(Finding.source_id == source_id)
    if horizon:
        query = query.filter(Finding.horizon == horizon)
    if technology_type:
        query = query.filter(Finding.technology_type == technology_type)
    if status_filter:
        query = query.filter(Finding.status == status_filter)
    if min_score:
        query = query.filter(Finding.screening_score >= int(min_score))
    if link_type:
        if link_type not in LINK_TYPES:
            raise HTTPException(status_code=422, detail="Tipo de enlace inválido.")
        query = query.filter(Finding.link_type == link_type)
    if has_report is not None:
        with_report = db.query(Recommendation.finding_id).filter(Recommendation.finding_id.isnot(None))
        query = query.filter(Finding.id.in_(with_report) if has_report else ~Finding.id.in_(with_report))
    start, end = _day(created_from, "desde"), _day(created_to, "hasta")
    if start is not None:
        query = query.filter(Finding.created_at >= start)
    if end is not None:
        query = query.filter(Finding.created_at < end + timedelta(days=1))
    if q:
        # Cada palabra debe estar en el título, el resumen, la tecnología, el área o la fuente.
        for word in q.lower().split()[:8]:
            like = f"%{word}%"
            sources = db.query(Source.id).filter(func.lower(Source.title).like(like))
            query = query.filter(
                func.lower(Finding.title).like(like)
                | func.lower(Finding.summary).like(like)
                | func.lower(Finding.technology).like(like)
                | func.lower(Finding.therapeutic_area).like(like)
                | Finding.source_id.in_(sources)
            )
    return query


def _ordered(query, sort: str):
    if sort not in FINDING_SORTS:
        raise HTTPException(status_code=422, detail="Orden no reconocido.")
    if sort == "antiguas":
        return query.order_by(Finding.created_at.asc(), Finding.id.asc())
    if sort == "cribado":
        return query.order_by(Finding.screening_score.desc(), Finding.created_at.desc(), Finding.id.desc())
    if sort == "titulo":
        return query.order_by(func.lower(Finding.title).asc(), Finding.id.asc())
    return query.order_by(Finding.created_at.desc(), Finding.id.desc())


def _filter_args(
    source_id: int | None = Query(None),
    horizon: str | None = Query(None),
    technology_type: str | None = Query(None),
    status_filter: str | None = Query(None, alias="status"),
    q: str | None = Query(None, max_length=200),
    min_score: int | None = Query(None, ge=0, le=100),
    link_type: str | None = Query(None),
    has_report: bool | None = Query(None),
    created_from: str | None = Query(None, max_length=10),
    created_to: str | None = Query(None, max_length=10),
) -> dict:
    return {
        "source_id": source_id, "horizon": horizon, "technology_type": technology_type, "status_filter": status_filter,
        "q": q, "min_score": min_score, "link_type": link_type, "has_report": has_report,
        "created_from": created_from, "created_to": created_to,
    }


@router.get("/stats")
def findings_stats(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    filters: dict = Depends(_filter_args),
):
    """Conteos sobre el total filtrado, no sobre la pagina que se ve en pantalla."""
    base = _filtered(db, **filters)
    by_status = dict(
        base.with_entities(Finding.status, func.count(Finding.id)).group_by(Finding.status).all()
    )
    by_horizon = dict(base.with_entities(Finding.horizon, func.count(Finding.id)).group_by(Finding.horizon).all())
    by_type = dict(
        base.with_entities(Finding.technology_type, func.count(Finding.id)).group_by(Finding.technology_type).all()
    )
    # Las fuentes del selector no dependen del propio filtro de fuente: si no, al elegir una desaparecen las demás.
    per_source = (
        _filtered(db, **{**filters, "source_id": None})
        .with_entities(Finding.source_id, func.count(Finding.id))
        .group_by(Finding.source_id).order_by(func.count(Finding.id).desc()).limit(200).all()
    )
    titles = dict(db.query(Source.id, Source.title).filter(Source.id.in_([sid for sid, _n in per_source] or [0])).all())
    threshold = screening_threshold(db)
    stale_before = datetime.now(timezone.utc) - timedelta(days=STALE_NEW_DAYS)
    return {
        "total": sum(by_status.values()),
        "by_status": {k or "sin_estado": v for k, v in by_status.items()},
        "by_horizon": {k or "sin_horizonte": v for k, v in by_horizon.items()},
        "by_type": {k or "otro": v for k, v in by_type.items()},
        "sources": [{"id": sid, "title": titles.get(sid, f"Fuente {sid}"), "count": n} for sid, n in per_source],
        "high_priority": base.filter(Finding.screening_score >= threshold)
        .with_entities(func.count(Finding.id))
        .scalar()
        or 0,
        "threshold": threshold,
        "stale_new": base.filter(Finding.status == "nuevo", Finding.created_at < stale_before)
        .with_entities(func.count(Finding.id)).scalar() or 0,
        "stale_days": STALE_NEW_DAYS,
    }


@router.get("", response_model=list[FindingOut])
def list_findings(
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    filters: dict = Depends(_filter_args),
    sort: str = Query("recientes", max_length=20),
    limit: int = Query(200, le=1000),
    offset: int = Query(0, ge=0),
):
    query = _filtered(db, **filters)
    response.headers["X-Total-Count"] = str(query.with_entities(func.count(Finding.id)).scalar() or 0)
    findings = _ordered(query, sort).offset(offset).limit(limit).all()
    return _to_out_many(db, findings)


@router.get("/export")
def export_findings(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    filters: dict = Depends(_filter_args),
    sort: str = Query("recientes", max_length=20),
):
    """Las señales filtradas en CSV (hasta `EXPORT_LIMIT`). La descarga queda en la bitácora."""
    rows = _to_out_many(db, _ordered(_filtered(db, **filters), sort).limit(EXPORT_LIMIT).all())
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\n")
    writer.writerow([
        "Título", "Tecnología", "Tipo", "Horizonte", "Fase", "Área terapéutica", "Estado", "Cribado", "Fuente",
        "Publicado", "Capturada", "Tipo de enlace", "Enlace", "Informes", "Notas",
    ])
    for f in rows:
        writer.writerow([_cell(v) for v in (
            f.title, f.technology, f.technology_type, f.horizon, f.phase, f.therapeutic_area, f.status, f.screening_score,
            f.source_title, f.published_date, f.created_at.strftime("%Y-%m-%d") if f.created_at else "", f.link_type,
            f.url, f.recommendations_count, f.notes_count,
        )])
    record_action(db, entity_type="findings", entity_id="export", action="finding:export",
                  new_value={"rows": len(rows), "filters": {k: v for k, v in filters.items() if v not in (None, "")}})
    db.commit()
    return Response(
        content=("\ufeff" + buf.getvalue()).encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="senales_capturadas.csv"'},
    )


def _cell(value) -> str:
    text = "" if value is None else str(value)
    # Neutraliza fórmulas al abrir el CSV en una hoja de cálculo.
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _set_status(db: Session, finding: Finding, new_status: str, reason: str, *, bulk: bool = False) -> bool:
    """Cambia el estado y deja el evento con su motivo. Devuelve si cambió."""
    old = finding.status
    if old == new_status:
        return False
    finding.status = new_status
    record_action(
        db, entity_type="findings", entity_id=finding.id, action="finding:status",
        old_value={"status": old},
        new_value={"status": new_status, "reason": (reason or "").strip(), "bulk": bulk, "title": (finding.title or "")[:200]},
    )
    return True


@router.post("/bulk-status")
def bulk_status(
    payload: FindingBulkStatusIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_TECHNOLOGY_WRITE)),
):
    """Cambia el estado de varias señales a la vez (hasta 200), con un motivo común."""
    _check_choices({"status": payload.status})
    ids = list(dict.fromkeys(payload.ids))
    findings = db.query(Finding).filter(Finding.id.in_(ids)).all()
    changed = 0
    for finding in findings:
        if _set_status(db, finding, payload.status, payload.reason, bulk=True):
            changed += 1
    if changed:
        record_action(db, entity_type="findings", entity_id="bulk", action="finding:bulk_status",
                      new_value={"status": payload.status, "changed": changed, "requested": len(ids),
                                 "reason": payload.reason.strip()})
    db.commit()
    for finding in findings:
        sync_technology_from_finding(db, finding, captured_by=user.email, commit=False)
    db.commit()
    bump_state_version(db)
    return {"requested": len(ids), "found": len(findings), "changed": changed, "unchanged": len(findings) - changed,
            "missing": len(ids) - len(findings), "status": payload.status}


# --------------------------------------------------------------------------- #
#  RF-001: tipo de enlace de cada senal, evidencia y verificacion
# --------------------------------------------------------------------------- #
@router.get("/links/report")
def links_report(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Conteo por fuente: enlace exacto, pagina de consulta, sin enlace y enlaces caidos."""
    from .. import signal_links

    out = signal_links.report(db)
    out["check"] = signal_links.check_state()
    return out


@router.get("/links/report.csv")
def links_report_csv(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    import csv
    import io

    from fastapi.responses import StreamingResponse

    from .. import signal_links

    data = signal_links.report(db)
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    writer.writerow(["fuente", "senales", "enlace_exacto", "pagina_de_consulta", "sin_enlace", "sin_clasificar",
                     "no_responde", "redirige", "bloquea_verificacion", "tipo_predominante"])
    for row in data["sources"]:
        writer.writerow([row["source_title"], row["total"], row["exacto"], row["consulta"], row["sin_enlace"],
                         row["sin_clasificar"], row["caido"], row["redirigido"], row["bloqueado"], row["predominante"]])
    return StreamingResponse(
        iter(["\ufeff" + buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="enlaces_por_fuente.csv"'},
    )


@router.post("/links/classify")
def links_classify(db: Session = Depends(get_db), user: User = Depends(require_permission(P_TECHNOLOGY_WRITE))):
    """Clasifica las senales ya capturadas y les guarda la evidencia de captura (no cambia la URL)."""
    from .. import signal_links

    result = signal_links.backfill(db, actor=user.email)
    bump_state_version(db)
    return result


@router.post("/links/check")
def links_check(
    limit: int = Query(2000, ge=1, le=5000),
    user: User = Depends(require_permission(P_TECHNOLOGY_WRITE)),
):
    """Verifica en segundo plano si cada enlace responde. El avance se lee en /links/report."""
    import threading

    from .. import signal_links
    from ..database import SessionLocal

    state = signal_links.check_state()
    if state.get("running"):
        return state
    threading.Thread(
        target=signal_links.check_links,
        args=(SessionLocal,),
        kwargs={"limit": limit, "actor": user.email},
        name="link-check",
        daemon=True,
    ).start()
    return {**state, "running": True}


@router.post("/links/resolve")
def links_resolve(
    retry: bool = Query(False, description="Reintentar tambien las que ya se ubicaron resaltando el texto"),
    user: User = Depends(require_permission(P_TECHNOLOGY_WRITE)),
):
    """Ubica en segundo plano la senal exacta de las que quedaron en pagina de consulta (RF-001)."""
    from .. import link_resolver
    from ..database import SessionLocal

    return link_resolver.start(SessionLocal, actor=user.email, retry=retry)


@router.get("/links/resolve/state")
def links_resolve_state(user: User = Depends(get_current_user)):
    from .. import link_resolver

    return link_resolver.state()


@router.get("/links/diagnosis")
def links_diagnosis(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Por fuente: como quedaron sus enlaces y si conviene mejorar la URL en la matriz."""
    from .. import link_resolver

    out = link_resolver.diagnose(db)
    out["resolve"] = link_resolver.state()
    return out


@router.get("/links/diagnosis.xlsx")
def links_diagnosis_xlsx(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    from fastapi.responses import StreamingResponse

    from .. import link_resolver
    from ..xlsx_report import XLSX_MEDIA_TYPE

    data, filename = link_resolver.build_diagnosis_xlsx(db)
    return StreamingResponse(
        iter([data]),
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


SCORE_FIELDS = ("horizon", "technology_type", "phase", "therapeutic_area", "summary", "technology", "title")
HISTORY_FIELDS = {
    "title": "título", "summary": "resumen", "technology": "tecnología", "technology_type": "tipo", "horizon": "horizonte",
    "phase": "fase", "therapeutic_area": "área terapéutica", "published_date": "fecha de publicación", "url": "enlace",
}
STATUS_WORDS = {"nuevo": "nuevo", "revisado": "revisado", "priorizado": "a seguir", "descartado": "descartado"}


@router.get("/{finding_id}/score")
def finding_score(finding_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Por qué la señal tiene ese puntaje de cribado: cada criterio con lo que suma."""
    finding = db.get(Finding, finding_id)
    if not finding:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Hallazgo no encontrado")
    items = explain_screening_score(**{k: getattr(finding, k) or "" for k in SCORE_FIELDS}, weights=screening_weights(db))
    threshold = screening_threshold(db)
    total = min(100, sum(item["points"] for item in items))
    return {"score": total, "stored": finding.screening_score, "threshold": threshold, "highlighted": total >= threshold,
            "possible": min(100, sum(item["max"] for item in items if item["key"] != "ensayo")), "items": items}


@router.get("/{finding_id}/history")
def finding_history(finding_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Lo que le ha pasado a la señal: captura, ediciones y cambios de estado con su motivo."""
    if not db.get(Finding, finding_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Hallazgo no encontrado")
    rows = (
        db.query(AuditLog)
        .filter(AuditLog.entity_type == "findings", AuditLog.entity_id == str(finding_id))
        .order_by(AuditLog.id.desc()).limit(60).all()
    )
    names = {
        u.email: u.name for u in db.query(User).filter(User.email.in_({r.user_email for r in rows if r.user_email} or {""})).all()
    }
    out = []
    for row in rows:
        old, new = row.old_value or {}, row.new_value or {}
        if row.action == "finding:status":
            label = "Cambio de estado"
            detail = f"{STATUS_WORDS.get(old.get('status'), old.get('status') or '-')} → {STATUS_WORDS.get(new.get('status'), new.get('status') or '-')}"
            if new.get("reason"):
                detail += f" · Motivo: {new['reason']}"
        elif row.action == "create":
            label, detail = "Señal capturada", ""
        elif row.action == "update":
            changed = [name for key, name in HISTORY_FIELDS.items() if key in new and old.get(key) != new.get(key)]
            if not changed:
                continue  # solo cambió el estado o el puntaje: ya lo cuenta su propio evento
            label, detail = "Señal editada", "Cambió: " + ", ".join(changed)
        else:
            continue
        out.append({
            "id": row.id, "at": row.occurred_at, "label": label, "detail": detail,
            "actor": names.get(row.user_email) or row.user_email or "sistema",
        })
    return out[:30]


@router.get("/{finding_id}", response_model=FindingOut)
def get_finding(finding_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    finding = db.get(Finding, finding_id)
    if not finding:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Hallazgo no encontrado")
    return _to_out(db, finding)


@router.post("", response_model=FindingOut, status_code=status.HTTP_201_CREATED)
def create_finding(
    payload: FindingCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_TECHNOLOGY_WRITE)),
):
    source = db.get(Source, payload.source_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fuente no encontrada")
    from ..scraper import _hash

    data = payload.model_dump()
    _check_choices(data)
    if not (data.get("title") or "").strip():
        raise HTTPException(status_code=422, detail="El título de la señal es obligatorio.")
    content_hash = _hash(data["title"], data.get("url", ""))
    finding = Finding(content_hash=content_hash, **data)
    from .. import signal_links

    signal_links.annotate(finding, source)
    _apply_screening(finding, db)
    db.add(finding)
    db.commit()
    db.refresh(finding)
    sync_technology_from_finding(db, finding, captured_by=user.email, commit=True)
    bump_state_version(db)
    return _to_out(db, finding)


@router.put("/{finding_id}", response_model=FindingOut)
def update_finding(
    finding_id: int,
    payload: FindingUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_TECHNOLOGY_WRITE)),
):
    finding = db.get(Finding, finding_id)
    if not finding:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Hallazgo no encontrado")
    data = payload.model_dump(exclude_unset=True)
    _check_choices(data)
    if "title" in data and not (data["title"] or "").strip():
        raise HTTPException(status_code=422, detail="El título de la señal no puede quedar vacío.")
    reason = data.pop("reason", None) or ""
    new_status = data.pop("status", None)
    for key, value in data.items():
        setattr(finding, key, value)
    if new_status is not None:
        _set_status(db, finding, new_status, reason)
    _apply_screening(finding, db)
    db.commit()
    db.refresh(finding)
    sync_technology_from_finding(db, finding, captured_by=user.email, commit=True)
    bump_state_version(db)
    return _to_out(db, finding)


@router.post("/{finding_id}/enhance-ai", response_model=FindingOut)
def enhance_finding_ai(
    finding_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_TECHNOLOGY_WRITE)),
):
    """Enriquece resumen y clasificacion de un hallazgo con MiniMax / Gemini."""
    if not ai_service.enabled_for("scan"):
        raise HTTPException(status_code=400, detail="IA no configurada o apagada para este uso. Revísela en Configuración › IA.")
    finding = db.get(Finding, finding_id)
    if not finding:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Hallazgo no encontrado")
    updates, _model = ai_service.enrich_finding(finding, finding.source)
    if not updates:
        raise HTTPException(status_code=502, detail="La IA no pudo enriquecer el hallazgo. Intente de nuevo.")
    for key in ("summary", "technology", "technology_type", "horizon", "therapeutic_area", "phase"):
        val = updates.get(key)
        if val is not None and str(val).strip():
            setattr(finding, key, str(val)[:1000] if key == "summary" else str(val)[:390])
    _apply_screening(finding, db)
    db.commit()
    db.refresh(finding)
    sync_technology_from_finding(db, finding, captured_by=user.email, commit=True)
    bump_state_version(db)
    return _to_out(db, finding)


@router.delete("/{finding_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_finding(
    finding_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_TECHNOLOGY_WRITE)),
):
    """Elimina una senal capturada por error (ruido, pagina no pertinente).

    Solo mientras su tecnologia siga en la bandeja sin asignar: una vez que entro
    a un ciclo es parte del expediente metodologico y se descarta con el estado
    `descartado`, no se borra. La tecnologia huerfana se elimina con ella para que
    no quede en la bandeja de entrada una ficha sin captura de origen.
    """
    finding = db.get(Finding, finding_id)
    if not finding:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Hallazgo no encontrado")
    tech = db.query(Technology).filter(Technology.finding_id == finding.id).first()
    if tech is not None:
        in_cycle = (
            db.query(func.count(CycleTechnology.id))
            .filter(CycleTechnology.technology_id == tech.id)
            .scalar()
            or 0
        )
        if in_cycle or tech.status != "capturada_no_asignada" or tech.merged_into_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "La señal ya originó una tecnología asignada a un ciclo: forma parte del "
                    "expediente y no se elimina. Márquela como descartada."
                ),
            )
        absorbed = db.query(func.count(Technology.id)).filter(Technology.merged_into_id == tech.id).scalar() or 0
        if absorbed:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Otra tecnología se fusionó en esta; no se puede eliminar. Márquela como descartada.",
            )
    db.query(RawRecord).filter(RawRecord.finding_id == finding.id).update(
        {RawRecord.finding_id: None, RawRecord.technology_id: None}, synchronize_session=False
    )
    db.query(Note).filter(Note.entity_type == "finding", Note.entity_id == finding.id).delete(
        synchronize_session=False
    )
    if tech is not None:
        from ..models import MergeProposal

        db.query(MergeProposal).filter(
            (MergeProposal.technology_a_id == tech.id) | (MergeProposal.technology_b_id == tech.id)
        ).delete(synchronize_session=False)
        db.delete(tech)
    db.delete(finding)
    db.commit()
    bump_state_version(db)
    return None
