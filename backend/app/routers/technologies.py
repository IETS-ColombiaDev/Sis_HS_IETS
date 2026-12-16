from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import String, cast, exists, func, or_
from sqlalchemy.orm import Session

from .. import audit, corroboration, cycle_service, discard_rules, evaluation_service, reliability_service, screening_service
from ..classification import suggest_cluster, suggest_tech_type
from ..database import get_db
from ..deps import get_current_user, require_permission
from ..events import bump_state_version
from ..methodology import CONDITIONS, EXCLUSION_REASONS, TECHNOLOGY_STATUS_LABELS
from ..models import (
    AuditLog,
    Cluster,
    Cycle,
    CycleTechnology,
    Finding,
    PriorityScore,
    Source,
    TechType,
    Technology,
    User,
)
from ..rbac import P_SCREENING_WRITE, P_STAGING_ASSIGN, P_TECHNOLOGY_WRITE
from ..schemas import (
    AssignToCycleIn,
    AssignToCycleOut,
    CountItem,
    ExclusionIn,
    StagingBatchOut,
    StagingDiscardIn,
    StagingRestoreIn,
    StagingSampleIn,
    StagingStats,
    TechnologyOut,
    TechnologyUpdate,
)

router = APIRouter(prefix="/api/technologies", tags=["technologies"])


def _to_out(db: Session, tech: Technology, entry: CycleTechnology | None = None) -> TechnologyOut:
    out = TechnologyOut.model_validate(tech)
    out.nct_ids = list(tech.nct_ids or [])
    out.corroborating = list(tech.corroborating or [])
    out.corroboration_count = tech.corroboration_count or 1
    out.corroboration_bonus = tech.corroboration_bonus or 0
    out.icd10_codes = list(tech.icd10_codes or [])
    out.status_label = TECHNOLOGY_STATUS_LABELS.get(tech.status, tech.status)
    if tech.cluster:
        out.cluster_name = tech.cluster.name
    if tech.tech_type:
        out.tech_type_name = tech.tech_type.name
    if tech.suggested_cluster_id:
        suggested = db.get(Cluster, tech.suggested_cluster_id)
        out.suggested_cluster_name = suggested.name if suggested else ""
    if tech.source_id:
        source = db.get(Source, tech.source_id)
        out.source_title = source.title if source else ""
        out.source_url = (source.url or "") if source else ""
    payload = tech.raw_payload if isinstance(tech.raw_payload, dict) else {}
    out.has_raw = bool(payload)
    out.raw_origin = str(payload.get("origin") or "")
    out.signal_url = reliability_service.signal_link(db, tech)
    finding = db.get(Finding, tech.finding_id) if tech.finding_id else None
    if finding is not None:
        out.link_type = finding.link_type or ""
        out.link_status = finding.link_status or ""
        out.query_url = finding.query_url or ""
        out.evidence = finding.evidence if isinstance(finding.evidence, dict) else None
    verdict = tech.reliability if isinstance(tech.reliability, dict) else {}
    out.reliability_verdict = str(verdict.get("verdict") or "")
    out.reliability_score = verdict.get("score") if isinstance(verdict.get("score"), int) else None

    if entry is not None:
        out.cycle_id = entry.cycle_id
        out.cycle_status = entry.status
        out.cycle_status_label = TECHNOLOGY_STATUS_LABELS.get(entry.status, entry.status)
        out.priority_pct = float(entry.priority_pct) if entry.priority_pct is not None else None
        out.priority_points = entry.priority_points
        out.frozen = entry.frozen
        out.previous_priority_pct = (
            float(entry.previous_priority_pct) if entry.previous_priority_pct is not None else None
        )
        out.carried_from_cycle_id = entry.carried_from_cycle_id
        out.criteria_rated = (
            db.query(func.count(PriorityScore.id))
            .filter(
                PriorityScore.cycle_id == entry.cycle_id,
                PriorityScore.technology_id == tech.id,
            )
            .scalar()
            or 0
        )
    return out


def _get(db: Session, technology_id: int) -> Technology:
    tech = db.get(Technology, technology_id)
    if not tech:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tecnología no encontrada")
    return tech


def _entry_for(db: Session, cycle_id: int, technology_id: int) -> CycleTechnology | None:
    return (
        db.query(CycleTechnology)
        .filter(
            CycleTechnology.cycle_id == cycle_id,
            CycleTechnology.technology_id == technology_id,
        )
        .first()
    )


# --------------------------------------------------------------------------- #
#  Staging: bandeja de entrada (RF04)
# --------------------------------------------------------------------------- #
COLOMBIA_TZ = timezone(timedelta(hours=-5))

STAGING_STATUS = "capturada_no_asignada"
DISCARDED_STATUS = "excluida"  # estado de descarte existente (RF-004)
DISCARD_ACTION = "staging:discard"
RESTORE_ACTION = "staging:restore"
DISCARD_REASON_PREFIX = "Tecnología ya conocida"


def _inbox_discarded_filter():
    """`Solo cuenta como descarte de bandeja la tecnologia excluida que no
    fue fusionada, que nunca entro a un ciclo y que tiene `staging:discard` en la
    bitacora.
    """
    return (
        (Technology.status == DISCARDED_STATUS)
        & Technology.merged_into_id.is_(None)
        & ~Technology.cycle_entries.any()
        & exists().where(
            AuditLog.entity_type == "technologies",
            AuditLog.action == DISCARD_ACTION,
            AuditLog.entity_id == cast(Technology.id, String),
        )
    )


def _colombia_midnight_utc(day: date) -> datetime:
    """Medianoche de Colombia de `day`, en UTC: captured_at se guarda en UTC."""
    return datetime.combine(day, time.min, COLOMBIA_TZ).astimezone(timezone.utc)


# --------------------------------------------------------------------------- #
#  RF-005: buscador de la pantalla principal y recorrido por etapas
# --------------------------------------------------------------------------- #
@router.get("/search")
def search_technologies(
    q: str = Query("", max_length=200),
    limit: int = Query(30, ge=1, le=100),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Busca tecnologias y senales por nombre (parcial, sin tildes ni mayusculas)."""
    from .. import tech_search

    return tech_search.search(db, q, limit=limit)


@router.get("/{technology_id}/history")
def technology_history(
    technology_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Recorrido de la tecnologia por etapas, desde la bitacora."""
    from .. import tech_search

    try:
        return tech_search.history(db, technology_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/staging", response_model=list[TechnologyOut])
def list_staging(
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    q: str | None = Query(None),
    source_id: int | None = Query(None),
    channel: str | None = Query(None),
    tech_type_id: int | None = Query(None, description="Solo las de esta tipologia"),
    since: datetime | None = Query(None),
    date_from: date | None = Query(None, description="Capturadas desde este dia (hora Colombia)"),
    date_to: date | None = Query(None, description="Capturadas hasta este dia, inclusive (hora Colombia)"),
    corroborated: bool | None = Query(None, description="Solo las que otra fuente tambien reporta"),
    view: str | None = Query(None, description="'descartadas' (RF-004) o 'legacy' (senales de fuentes del inventario anterior)"),
    sort: Literal["puntaje", "recientes"] = Query(
        "puntaje", description="'puntaje' (cribado + corroboracion) o 'recientes' (fecha de captura)"
    ),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """Senales capturadas aun no asignadas a ningun ciclo.

    Orden por defecto (`sort=puntaje`): puntaje de cribado + bono de corroboracion
    (RF-002), luego lo mas reciente. Con `sort=recientes`: fecha de captura descendente.
    """
    corroboration.refresh_for_read(db)
    if view == "descartadas":
        query = db.query(Technology).filter(_inbox_discarded_filter())
    elif view == "legacy":
        query = db.query(Technology).filter(Technology.status == STAGING_STATUS, Technology.legacy.is_(True))
    else:
        # Las senales de fuentes legacy viven en su propia bandeja hasta que se recuperen.
        query = db.query(Technology).filter(Technology.status == STAGING_STATUS, Technology.legacy.isnot(True))
    if corroborated:
        query = query.filter(Technology.corroboration_count > 1)
    if source_id:
        query = query.filter(Technology.source_id == source_id)
    if channel:
        query = query.filter(Technology.source_channel == channel)
    if tech_type_id is not None:
        query = query.filter(Technology.tech_type_id == tech_type_id)
    if since:
        query = query.filter(Technology.captured_at >= since)
    if date_from:
        query = query.filter(Technology.captured_at >= _colombia_midnight_utc(date_from))
    if date_to:
        query = query.filter(Technology.captured_at < _colombia_midnight_utc(date_to + timedelta(days=1)))
    if q:
        like = f"%{q.lower()}%"
        query = query.filter(
            or_(
                func.lower(Technology.commercial_name).like(like),
                func.lower(Technology.inn_name).like(like),
                func.lower(Technology.summary).like(like),
            )
        )
    # Total filtrado para paginar desde la interfaz sin cambiar el contrato de lista.
    response.headers["X-Total-Count"] = str(query.with_entities(func.count(Technology.id)).scalar() or 0)
    if sort == "recientes":
        ordering = (Technology.captured_at.desc(), Technology.id.desc())
    else:
        ordering = (
            (Technology.screening_score + func.coalesce(Technology.corroboration_bonus, 0)).desc(),
            Technology.captured_at.desc(),
            Technology.id.desc(),
        )
    rows = (
        query.order_by(*ordering)
        .offset(offset)
        .limit(limit)
        .all()
    )
    return [_to_out(db, t) for t in rows]


@router.get("/staging/stats", response_model=StagingStats)
def staging_stats(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    base = db.query(Technology).filter(Technology.status == "capturada_no_asignada", Technology.legacy.isnot(True))
    unassigned = base.with_entities(func.count(Technology.id)).scalar() or 0
    legacy = db.query(func.count(Technology.id)).filter(
        Technology.status == "capturada_no_asignada", Technology.legacy.is_(True)
    ).scalar() or 0
    total = db.query(func.count(Technology.id)).scalar() or 0
    discarded = db.query(func.count(Technology.id)).filter(_inbox_discarded_filter()).scalar() or 0

    by_channel = [
        CountItem(label=row[0] or "sin canal", value=row[1])
        for row in base.with_entities(Technology.source_channel, func.count(Technology.id))
        .group_by(Technology.source_channel)
        .all()
    ]
    by_source = [
        CountItem(label=row[0] or "Sin fuente", value=row[1])
        for row in (
            base.join(Source, Source.id == Technology.source_id, isouter=True)
            .with_entities(Source.title, func.count(Technology.id))
            .group_by(Source.title)
            .order_by(func.count(Technology.id).desc())
            .limit(10)
            .all()
        )
    ]
    without_cluster = base.filter(Technology.cluster_id.is_(None)).with_entities(
        func.count(Technology.id)
    ).scalar() or 0
    without_type = base.filter(Technology.tech_type_id.is_(None)).with_entities(
        func.count(Technology.id)
    ).scalar() or 0
    corroboration.refresh_for_read(db)
    corroborated = base.filter(Technology.corroboration_count > 1).with_entities(
        func.count(Technology.id)
    ).scalar() or 0

    return StagingStats(
        total=total,
        unassigned=unassigned,
        by_channel=by_channel,
        by_source=by_source,
        without_cluster=without_cluster,
        without_tech_type=without_type,
        corroborated=corroborated,
        discarded=discarded,
        legacy=legacy,
    )


@router.post("/staging/discard", response_model=StagingBatchOut)
def discard_from_staging(
    payload: StagingDiscardIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_STAGING_ASSIGN)),
):
    reason = f"{DISCARD_REASON_PREFIX}: {payload.reason}"
    affected = 0
    rejected: list[str] = []
    for tech_id in dict.fromkeys(payload.technology_ids):
        tech = db.get(Technology, tech_id)
        if tech is None:
            rejected.append(f"Tecnología {tech_id}: no existe.")
            continue
        if tech.status != STAGING_STATUS:
            name = tech.commercial_name or tech.inn_name or f"ID {tech_id}"
            rejected.append(f"{name}: ya no está en la bandeja de entrada.")
            continue
        tech.status = DISCARDED_STATUS
        audit.record_action(
            db,
            entity_type="technologies",
            entity_id=tech.id,
            action=DISCARD_ACTION,
            old_value={"status": STAGING_STATUS},
            new_value={"status": DISCARDED_STATUS, "reason": reason, "actor": user.email},
        )
        affected += 1
    db.commit()
    if affected:
        bump_state_version(db)
    return StagingBatchOut(affected=affected, rejected=rejected)


@router.post("/staging/restore", response_model=StagingBatchOut)
def restore_to_staging(
    payload: StagingRestoreIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_STAGING_ASSIGN)),
):
    ids = list(dict.fromkeys(payload.technology_ids))
    restorable = {
        t.id: t
        for t in db.query(Technology).filter(Technology.id.in_(ids), _inbox_discarded_filter()).all()
    }
    affected = 0
    rejected: list[str] = []
    for tech_id in ids:
        tech = restorable.get(tech_id)
        if tech is None:
            rejected.append(f"Tecnología {tech_id}: no fue descartada desde la bandeja.")
            continue
        tech.status = STAGING_STATUS
        audit.record_action(
            db,
            entity_type="technologies",
            entity_id=tech.id,
            action=RESTORE_ACTION,
            old_value={"status": DISCARDED_STATUS},
            new_value={"status": STAGING_STATUS, "actor": user.email},
        )
        affected += 1
    db.commit()
    if affected:
        bump_state_version(db)
    return StagingBatchOut(affected=affected, rejected=rejected)


@router.post("/staging/recover", response_model=StagingBatchOut)
def recover_legacy(
    payload: StagingRestoreIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_STAGING_ASSIGN)),
):
    """Bandeja Legacy: devuelve senales de fuentes del inventario anterior a la bandeja de pendientes."""
    ids = list(dict.fromkeys(payload.technology_ids))
    found = {t.id: t for t in db.query(Technology).filter(Technology.id.in_(ids), Technology.legacy.is_(True)).all()}
    affected = 0
    rejected: list[str] = []
    for tech_id in ids:
        tech = found.get(tech_id)
        if tech is None:
            rejected.append(f"Tecnología {tech_id}: no está en la bandeja Legacy.")
            continue
        tech.legacy = False
        audit.record_action(
            db,
            entity_type="technologies",
            entity_id=tech.id,
            action="staging:recover_legacy",
            old_value={"legacy": True},
            new_value={"legacy": False, "actor": user.email},
        )
        affected += 1
    db.commit()
    if affected:
        bump_state_version(db)
    return StagingBatchOut(affected=affected, rejected=rejected)


# TEMPORAL: piloto de muestreo. Muestra estratificada de la bandeja en Excel para
# que el equipo técnico la evalúe a ciegas.
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.post("/staging/sample")
def staging_sample(
    payload: StagingSampleIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_STAGING_ASSIGN)),
):
    """Sorteo reproducible y Excel de evaluación (instrucciones, evaluación, diseño, sugerencia oculta).

    Sin IA la sugerencia (reglas y conocimiento) es rápida y el archivo sale en la
    respuesta. Si la sugerencia llamaría a la IA, se arma en segundo plano: responde
    202 con el estado; el avance se lee en /staging/sample/state y el archivo en
    /staging/sample/file.
    """
    from .. import staging_sample as sampling
    from ..database import SessionLocal

    params = {
        "n": payload.n,
        "seed": payload.seed,
        "min_per_stratum": payload.min_por_estrato,
        "double_review": payload.doble_revision,
        "priority_sources": sorted(set(payload.fuentes_prioritarias)),
    }
    background = sampling.ai_would_run(db)
    if background and sampling.state().get("running"):
        raise HTTPException(status_code=409, detail="Ya se está armando otra muestra; espere a que termine.")
    drawn = sampling.draw(
        db,
        n=params["n"],
        seed=params["seed"],
        min_per_stratum=params["min_per_stratum"],
        double_review=params["double_review"],
        priority_sources=params["priority_sources"],
    )
    if not drawn["ids"]:
        raise HTTPException(status_code=422, detail="La bandeja no tiene señales pendientes para muestrear.")
    sampling.record(db, drawn, params, user.email)

    if background:
        job = sampling.start_background(SessionLocal, drawn, params, user.email)
        return Response(
            content=json.dumps({**job, "background": True}),
            status_code=status.HTTP_202_ACCEPTED,
            media_type="application/json",
        )

    suggested = sampling.suggestions(db, [row["tech"] for row in drawn["rows"]])
    content = sampling.build_workbook(db, drawn, suggested, params, actor=user.email)
    name = sampling.filename(params["seed"])
    return Response(
        content=content,
        media_type=XLSX_MIME,
        headers={"Content-Disposition": f'attachment; filename="{name}"', "X-Sample-Ids": str(len(drawn["ids"]))},
    )


@router.get("/staging/sample/state")
def staging_sample_state(user: User = Depends(require_permission(P_STAGING_ASSIGN))):
    from .. import staging_sample as sampling

    return sampling.state()


@router.get("/staging/sample/file")
def staging_sample_file(user: User = Depends(require_permission(P_STAGING_ASSIGN))):
    from .. import staging_sample as sampling

    content, name = sampling.result()
    if not content:
        raise HTTPException(status_code=404, detail="La muestra todavía no está lista.")
    return Response(
        content=content, media_type=XLSX_MIME, headers={"Content-Disposition": f'attachment; filename="{name}"'}
    )


@router.post("/assign-to-cycle", response_model=AssignToCycleOut)
def assign_to_cycle(
    payload: AssignToCycleIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_STAGING_ASSIGN)),
):
    """Arrastre por lotes del staging al ciclo (RF08).

    Regla de la fase 1: toda tecnologia asignada debe tener cluster y tipologia.
    """
    cycle = (
        db.get(Cycle, payload.cycle_id)
        if payload.cycle_id
        else cycle_service.get_active_cycle(db)
    )
    if cycle is None:
        raise HTTPException(
            status_code=409,
            detail="No hay un ciclo activo. Cree un ciclo antes de asignar señales.",
        )
    if cycle.status == "cerrado_consolidado":
        raise HTTPException(status_code=409, detail="El ciclo está cerrado y no admite asignaciones.")
    if cycle.is_historic:
        raise HTTPException(status_code=409, detail="El ciclo histórico no admite asignaciones.")

    assigned = 0
    skipped = 0
    rejected: list[str] = []

    for tech_id in payload.technology_ids:
        tech = db.get(Technology, tech_id)
        if tech is None:
            rejected.append(f"Tecnología {tech_id}: no existe.")
            continue
        if _entry_for(db, cycle.id, tech_id) is not None:
            skipped += 1
            continue
        if tech.cluster_id is None or tech.tech_type_id is None:
            name = tech.commercial_name or tech.inn_name or f"ID {tech_id}"
            rejected.append(f"{name}: requiere clúster y tipología antes de asignarse.")
            continue

        db.add(
            CycleTechnology(
                cycle_id=cycle.id,
                technology_id=tech.id,
                status="asignada_a_ciclo",
                assigned_by=user.email,
            )
        )
        tech.status = "asignada_a_ciclo"
        assigned += 1

    if assigned:
        audit.record_action(
            db,
            entity_type="cycles",
            entity_id=cycle.id,
            action="staging:assign_batch",
            new_value={"assigned": assigned, "actor": user.email},
        )
    db.commit()
    bump_state_version(db)
    return AssignToCycleOut(
        cycle_id=cycle.id,
        cycle_code=cycle.code,
        assigned=assigned,
        skipped=skipped,
        rejected=rejected,
    )


# --------------------------------------------------------------------------- #
#  Consulta de tecnologias
# --------------------------------------------------------------------------- #
@router.get("", response_model=list[TechnologyOut])
def list_technologies(
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    cycle_id: int | None = Query(None),
    cycle_status: str | None = Query(None),
    cluster_id: int | None = Query(None),
    tech_type_id: int | None = Query(None),
    condition: str | None = Query(None),
    q: str | None = Query(None),
    limit: int = Query(200, le=1000),
    offset: int = Query(0, ge=0),
):
    if cycle_id:
        query = (
            db.query(Technology, CycleTechnology)
            .join(CycleTechnology, CycleTechnology.technology_id == Technology.id)
            .filter(CycleTechnology.cycle_id == cycle_id)
        )
        if cycle_status:
            query = query.filter(CycleTechnology.status == cycle_status)
    else:
        query = db.query(Technology)

    if cluster_id:
        query = query.filter(Technology.cluster_id == cluster_id)
    if tech_type_id:
        query = query.filter(Technology.tech_type_id == tech_type_id)
    if condition:
        query = query.filter(Technology.condition == condition)
    if q:
        like = f"%{q.lower()}%"
        query = query.filter(
            or_(
                func.lower(Technology.commercial_name).like(like),
                func.lower(Technology.inn_name).like(like),
                func.lower(Technology.indication).like(like),
            )
        )

    response.headers["X-Total-Count"] = str(query.with_entities(func.count(Technology.id)).scalar() or 0)
    rows = (
        query.order_by(Technology.screening_score.desc(), Technology.captured_at.desc(), Technology.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    if cycle_id:
        return [_to_out(db, tech, entry) for tech, entry in rows]
    return [_to_out(db, tech) for tech in rows]


@router.get("/{technology_id}", response_model=TechnologyOut)
def get_technology(
    technology_id: int,
    cycle_id: int | None = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    tech = _get(db, technology_id)
    entry = _entry_for(db, cycle_id, technology_id) if cycle_id else None
    return _to_out(db, tech, entry)


@router.get("/{technology_id}/locate")
def locate_technology(
    technology_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Donde vive la tecnologia: estado global y su instancia en cada ciclo.

    Alimenta los enlaces directos `?tecnologia=<id>` de la bandeja y del
    tablero: con esto cada pantalla decide si la muestra, a que pestana va o a
    que ciclo debe cambiar el usuario.
    """
    tech = _get(db, technology_id)
    merged_into = db.get(Technology, tech.merged_into_id) if tech.merged_into_id else None
    rows = (
        db.query(CycleTechnology, Cycle)
        .join(Cycle, Cycle.id == CycleTechnology.cycle_id)
        .filter(CycleTechnology.technology_id == tech.id)
        .order_by(Cycle.opened_on.desc())
        .all()
    )
    return {
        "id": tech.id,
        "name": tech.commercial_name or tech.inn_name or f"Tecnología {tech.id}",
        "status": tech.status,
        "status_label": TECHNOLOGY_STATUS_LABELS.get(tech.status, tech.status),
        "merged_into_id": tech.merged_into_id,
        "merged_into_name": (
            (merged_into.commercial_name or merged_into.inn_name or f"Tecnología {merged_into.id}")
            if merged_into
            else ""
        ),
        "entries": [
            {
                "cycle_id": cycle.id,
                "cycle_code": cycle.code,
                "cycle_status": cycle.status,
                "is_historic": bool(cycle.is_historic),
                "status": entry.status,
                "status_label": TECHNOLOGY_STATUS_LABELS.get(entry.status, entry.status),
                "frozen": bool(entry.frozen),
                "exclusion_reason": EXCLUSION_REASONS.get(entry.exclusion_reason_code or "", ""),
                "exclusion_note": entry.exclusion_note or "",
            }
            for entry, cycle in rows
        ],
    }


@router.put("/{technology_id}", response_model=TechnologyOut)
def update_technology(
    technology_id: int,
    payload: TechnologyUpdate,
    cycle_id: int | None = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_TECHNOLOGY_WRITE)),
):
    tech = _get(db, technology_id)
    data = payload.model_dump(exclude_unset=True)

    if "condition" in data and data["condition"] and data["condition"] not in CONDITIONS:
        raise HTTPException(status_code=422, detail="Condición inválida: use 'emergente', 'nueva' o 'ninguna'.")
    if data.get("cluster_id") and not db.get(Cluster, data["cluster_id"]):
        raise HTTPException(status_code=422, detail="Clúster inexistente.")
    if data.get("tech_type_id") and not db.get(TechType, data["tech_type_id"]):
        raise HTTPException(status_code=422, detail="Tipología inexistente.")
    # Regla de la fase 1: toda tecnologia asignada a un ciclo conserva cluster y
    # tipologia. Solo en la bandeja se puede dejar la clasificacion en blanco.
    if tech.status != "capturada_no_asignada":
        for field, label in (("cluster_id", "el clúster"), ("tech_type_id", "la tipología")):
            if field in data and data[field] is None:
                raise HTTPException(
                    status_code=422,
                    detail=f"La tecnología ya está asignada a un ciclo: no se puede quitar {label}.",
                )

    # Datos de producto (RF-003): texto libre; nulo equivale a vaciar el campo.
    for key in ("dosage_form", "strength", "route", "brand", "device_model"):
        if key in data:
            data[key] = (data[key] or "").strip()

    for key, value in data.items():
        setattr(tech, key, value)
    # D-07: si cambian las fechas de aprobacion, se recalcula el descarte sugerido.
    if {"fda_approval_date", "ema_approval_date"} & data.keys():
        discard_rules.apply(tech, db.get(Finding, tech.finding_id) if tech.finding_id else None)
    db.commit()
    db.refresh(tech)
    bump_state_version(db)
    entry = _entry_for(db, cycle_id, technology_id) if cycle_id else None
    return _to_out(db, tech, entry)


@router.post("/{technology_id}/suggest-classification")
def suggest_classification(
    technology_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_TECHNOLOGY_WRITE)),
):
    """Propuesta de cluster, tipologia y condicion, con confianza y evidencia.

    Combina las reglas del catalogo con lo que el equipo ya clasifico (base de
    conocimiento de senales) y, si esta encendida, la IA. El evaluador siempre confirma.
    """
    from .. import intelligence

    tech = _get(db, technology_id)
    return intelligence.suggest(db, tech)


@router.get("/{technology_id}/reliability")
def get_reliability(
    technology_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Ultimo dictamen guardado (o null) y la URL de la senal para abrirla."""
    tech = _get(db, technology_id)
    return {
        "url": reliability_service.signal_link(db, tech),
        "assessment": tech.reliability if isinstance(tech.reliability, dict) else None,
    }


@router.post("/{technology_id}/reliability")
def assess_reliability(
    technology_id: int,
    use_ai: bool = Query(True),
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_TECHNOLOGY_WRITE)),
):
    """Revisa si la senal es confiable: chequeos verificables y dictamen de la IA.

    Orienta, no decide: el evaluador sigue clasificando y puede descartarla.
    """
    tech = _get(db, technology_id)
    result = reliability_service.assess(db, tech, use_ai=use_ai)
    result["assessed_by"] = user.email
    tech.reliability = result
    db.commit()
    return {"url": reliability_service.signal_link(db, tech), "assessment": result}


# --------------------------------------------------------------------------- #
#  Filtrado dentro del ciclo
# --------------------------------------------------------------------------- #
@router.post("/{technology_id}/cycles/{cycle_id}/qualify", response_model=TechnologyOut)
def qualify_for_prioritization(
    technology_id: int,
    cycle_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_SCREENING_WRITE)),
):
    """Marca la tecnologia como apta para priorizacion tras el filtrado.

    Desde la fase 3 el paso esta condicionado al criterio de novedad: una
    tecnologia con registro sanitario vigente en Colombia no avanza sin
    justificacion explicita de nueva indicacion, nueva forma farmaceutica o
    combinacion (RF10 y RF11).
    """
    entry = _entry_for(db, cycle_id, technology_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="La tecnología no está asignada a este ciclo.")
    if entry.frozen:
        raise HTTPException(status_code=409, detail="El ciclo está congelado.")
    if entry.status == "excluida":
        # La exclusion es inmutable (RF12): marcarla apta la resucitaria con la
        # causa de exclusion todavia registrada.
        raise HTTPException(
            status_code=409,
            detail="La tecnología fue excluida con causa tipificada y la exclusión no se revierte.",
        )
    if entry.status != "asignada_a_ciclo":
        if entry.status == "filtrada_apta_priorizacion":
            return _to_out(db, _get(db, technology_id), entry)
        raise HTTPException(
            status_code=409,
            detail=(
                "La tecnología ya superó el filtrado y está en "
                f"'{TECHNOLOGY_STATUS_LABELS.get(entry.status, entry.status)}'."
            ),
        )

    allowed, reason = screening_service.novelty_gate(db, cycle_id, technology_id)
    if not allowed:
        raise HTTPException(status_code=409, detail=reason)

    entry.status = "filtrada_apta_priorizacion"
    tech = _get(db, technology_id)
    tech.status = "filtrada_apta_priorizacion"
    db.commit()
    bump_state_version(db)
    return _to_out(db, tech, entry)


@router.post("/{technology_id}/cycles/{cycle_id}/exclude", response_model=TechnologyOut)
def exclude_from_cycle(
    technology_id: int,
    cycle_id: int,
    payload: ExclusionIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_SCREENING_WRITE)),
):
    """Excluye con causa tipificada obligatoria e inmutable (RF12)."""
    if payload.reason_code not in EXCLUSION_REASONS:
        raise HTTPException(
            status_code=422,
            detail=f"Motivo inválido. Opciones: {', '.join(EXCLUSION_REASONS)}",
        )
    entry = _entry_for(db, cycle_id, technology_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="La tecnología no está asignada a este ciclo.")
    if entry.frozen:
        raise HTTPException(status_code=409, detail="El ciclo está congelado.")
    if entry.exclusion_reason_code:
        raise HTTPException(
            status_code=409,
            detail="La causa de exclusión ya fue registrada y no es editable.",
        )
    if entry.status in ("en_evaluacion", "publicada"):
        raise HTTPException(
            status_code=409,
            detail=(
                "La tecnología ya está en evaluación temprana o publicada; no se excluye "
                "del ciclo. Registre la decisión en el expediente."
            ),
        )

    entry.status = "excluida"
    entry.exclusion_reason_code = payload.reason_code
    entry.exclusion_note = payload.note
    entry.excluded_at = datetime.now(timezone.utc)
    entry.excluded_by = user.email
    tech = _get(db, technology_id)
    tech.status = "excluida"
    db.commit()
    bump_state_version(db)
    return _to_out(db, tech, entry)


@router.post("/{technology_id}/cycles/{cycle_id}/to-evaluation", response_model=TechnologyOut)
def send_to_evaluation(
    technology_id: int,
    cycle_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_TECHNOLOGY_WRITE)),
):
    """Pasa una tecnologia priorizada a evaluacion temprana (fase 5 del plan)."""
    entry = _entry_for(db, cycle_id, technology_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="La tecnología no está asignada a este ciclo.")
    if entry.frozen:
        raise HTTPException(status_code=409, detail="El ciclo está cerrado y sus instancias congeladas.")
    if entry.status != "priorizada":
        raise HTTPException(
            status_code=409,
            detail="Solo las tecnologías priorizadas pasan a evaluación temprana.",
        )
    evaluation_service.start_evaluation(db, entry, actor=user.email)
    db.commit()
    bump_state_version(db)
    return _to_out(db, _get(db, technology_id), entry)
