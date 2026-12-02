"""Tareas programadas del worker (P0-4 vigilancia y P1-4 barrido de duplicados).

El worker en proceso llama `run_due_tasks` en cada vuelta. Cada tarea tiene un
interruptor y un intervalo en horas que se editan desde /configuracion
(`settings_store.load_schedule`). Toda ejecucion, programada o manual, deja una
fila en `scheduled_runs` con su resultado: ese es el registro de ejecucion que
exige el backlog.

- **Vigilancia**: encola las fuentes habilitadas cuya frecuencia propia ya
  vencio (`ingest_service.enqueue_due`). No ejecuta los conectores: eso lo hace
  el mismo worker con `tick`, fuera del hilo de cualquier peticion web. La
  corrida queda `en_curso` hasta que sus jobs terminan; entonces se consolidan
  los totales y, si hubo senales nuevas, se avisa en la bandeja de alertas.
- **Duplicados**: llama `screening_service.scan_duplicates` tal cual, sobre el
  ciclo activo (o todo el acervo si no hay ciclo abierto). Si aparecen
  propuestas nuevas se avisa a quien puede resolverlas.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import OperationalError, PendingRollbackError
from sqlalchemy.orm import Session

from . import rbac, settings_store
from .database import is_lock_error
from .audit import record_action
from .events import bump_state_version
from .models import AlertEvent, IngestJob, ScheduledRun, User

log = logging.getLogger(__name__)

TASK_SCAN = "vigilancia"
TASK_DEDUP = "duplicados"
TASKS = {
    TASK_SCAN: {
        "label": "Vigilancia programada",
        "enabled_key": "scan_enabled",
        "hours_key": "scan_interval_hours",
        "permission": rbac.P_SCAN_RUN,
    },
    TASK_DEDUP: {
        "label": "Barrido de duplicados",
        "enabled_key": "dedup_enabled",
        "hours_key": "dedup_interval_hours",
        "permission": rbac.P_SCREENING_WRITE,
    },
}
FINISHED_JOB_STATUSES = {"ok", "parcial", "error", "cancelado"}
ALERT_KIND_SCAN = "vigilancia_programada"
ALERT_KIND_DEDUP = "duplicados_propuestos"

# Una sola tarea a la vez: el worker y el boton "Ejecutar ahora" no deben
# pisarse sobre la misma cola.
_lock = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _commit(db: Session, *keep) -> None:
    """COMMIT con reintento: la copia Firebase/navegador puede ocupar SQLite."""
    from sqlalchemy.orm.session import make_transient

    last: Exception | None = None
    for i in range(8):
        try:
            for obj in keep:
                db.add(obj)
            db.commit()
            return
        except (OperationalError, PendingRollbackError) as exc:
            last = exc
            if not is_lock_error(exc) and not isinstance(exc, PendingRollbackError):
                raise
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
            for obj in keep:
                if getattr(obj, "id", None) is None:
                    try:
                        make_transient(obj)
                    except Exception:  # noqa: BLE001
                        pass
            time.sleep(0.25 * (i + 1))
    assert last is not None
    raise last


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------- #
#  Consulta
# --------------------------------------------------------------------------- #
# Alcance de una corrida de vigilancia (detail["scope"]). Solo `vencidas` es la
# tarea programada: las otras dos las lanza una persona desde la pantalla y no
# mueven el reloj de la programacion.
SCOPE_DUE = "vencidas"
SCOPE_ALL = "todas"
SCOPE_SELECTION = "seleccion"
SCOPE_LABELS = {
    SCOPE_DUE: "Fuentes con frecuencia vencida",
    SCOPE_ALL: "Todas las fuentes activas",
    SCOPE_SELECTION: "Fuentes seleccionadas",
}


def _scope(run: ScheduledRun) -> str:
    return (run.detail or {}).get("scope") or SCOPE_DUE


def last_run(db: Session, task: str, *, any_scope: bool = False) -> ScheduledRun | None:
    """Ultima corrida de la tarea. Sin `any_scope`, solo las de la tarea programada."""
    rows = (
        db.query(ScheduledRun)
        .filter(ScheduledRun.task == task)
        .order_by(ScheduledRun.started_at.desc(), ScheduledRun.id.desc())
        .limit(1 if any_scope else 60)
        .all()
    )
    for run in rows:
        if any_scope or _scope(run) == SCOPE_DUE:
            return run
    return None


def next_due(db: Session, task: str, cfg: dict | None = None) -> datetime | None:
    """Momento en que la tarea vuelve a correr. None si esta apagada."""
    cfg = cfg or settings_store.load_schedule(db)
    meta = TASKS[task]
    if not cfg[meta["enabled_key"]]:
        return None
    last = last_run(db, task)
    if last is None:
        return _now()
    return _aware(last.started_at) + timedelta(hours=int(cfg[meta["hours_key"]]))


def is_due(db: Session, task: str, cfg: dict | None = None, now: datetime | None = None) -> bool:
    due = next_due(db, task, cfg)
    return due is not None and due <= (now or _now())


def schedule_overview(db: Session) -> dict:
    """Estado de cada tarea para la pantalla de configuracion y la de vigilancia."""
    cfg = settings_store.load_schedule(db)
    tasks = []
    for code, meta in TASKS.items():
        last = last_run(db, code)
        tasks.append(
            {
                "task": code,
                "label": meta["label"],
                "enabled": bool(cfg[meta["enabled_key"]]),
                "interval_hours": int(cfg[meta["hours_key"]]),
                "next_run_at": next_due(db, code, cfg),
                "last_run": run_out(db, last) if last else None,
            }
        )
    return {**cfg, "tasks": tasks}


def run_out(db: Session, run: ScheduledRun) -> dict:
    """Serializa una corrida; la de vigilancia en curso reporta su avance vivo."""
    detail = dict(run.detail or {})
    data = {
        "id": run.id,
        "task": run.task,
        "label": TASKS.get(run.task, {}).get("label", run.task),
        "status": run.status,
        "origin": run.origin,
        "triggered_by": run.triggered_by,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "items_found": run.items_found or 0,
        "items_new": run.items_new or 0,
        "message": run.message or "",
        "jobs_total": len(detail.get("job_ids") or []),
        "jobs_pending": 0,
        "cycle_code": detail.get("cycle_code", ""),
    }
    if run.task == TASK_SCAN and detail.get("job_ids"):
        jobs = db.query(IngestJob).filter(IngestJob.id.in_(detail["job_ids"])).all()
        data["jobs_pending"] = sum(1 for j in jobs if j.status not in FINISHED_JOB_STATUSES)
        if run.status == "en_curso":
            data["items_found"] = sum(j.items_found or 0 for j in jobs)
            data["items_new"] = sum(j.items_new or 0 for j in jobs)
    return data


def list_runs(db: Session, *, task: str | None = None, limit: int = 30) -> list[dict]:
    query = db.query(ScheduledRun)
    if task:
        query = query.filter(ScheduledRun.task == task)
    rows = query.order_by(ScheduledRun.started_at.desc(), ScheduledRun.id.desc()).limit(limit).all()
    return [run_out(db, r) for r in rows]


# --------------------------------------------------------------------------- #
#  Ejecucion
# --------------------------------------------------------------------------- #
def run_scan(db: Session, *, origin: str = "programado", triggered_by: str = "programador") -> ScheduledRun:
    """Encola las fuentes vencidas. No espera a los conectores."""
    from .ingest_service import enqueue_due

    run = ScheduledRun(task=TASK_SCAN, origin=origin, triggered_by=triggered_by, status="en_curso")
    _commit(db, run)
    try:
        jobs = enqueue_due(db, triggered_by=triggered_by if origin == "manual" else "programador")
    except Exception as exc:  # noqa: BLE001
        log.exception("Vigilancia programada")
        db.rollback()
        run.status = "error"
        run.message = f"No se pudo encolar la vigilancia: {type(exc).__name__}: {exc}"[:2000]
        run.finished_at = _now()
        _commit(db, run)
        return run

    job_ids = [j.id for j in jobs]
    run.detail = {"job_ids": job_ids, "source_ids": [j.source_id for j in jobs], "scope": SCOPE_DUE}
    if not job_ids:
        run.status = "sin_trabajo"
        run.finished_at = _now()
        run.message = "Ninguna fuente habilitada tenía la frecuencia vencida. No se encoló nada."
    else:
        run.message = f"{len(job_ids)} fuente(s) encoladas; el worker las procesa en segundo plano."
    record_action(
        db,
        entity_type="scheduled_runs",
        entity_id=str(run.id),
        action="schedule:scan",
        new_value={"origin": origin, "jobs": len(job_ids), "actor": triggered_by},
    )
    _commit(db, run)
    db.refresh(run)
    bump_state_version(db)
    return run


def run_dedup(db: Session, *, origin: str = "programado", triggered_by: str = "programador") -> ScheduledRun:
    """Barrido difuso sobre el ciclo activo, sin tocar la logica del motor."""
    from . import screening_service
    from .cycle_service import get_active_cycle

    cycle = get_active_cycle(db)
    run = ScheduledRun(
        task=TASK_DEDUP,
        origin=origin,
        triggered_by=triggered_by,
        status="en_curso",
        detail={"cycle_id": cycle.id if cycle else None, "cycle_code": cycle.code if cycle else ""},
    )
    _commit(db, run)
    try:
        result = screening_service.scan_duplicates(
            db, cycle_id=cycle.id if cycle else None, actor=triggered_by
        )
    except Exception as exc:  # noqa: BLE001
        log.exception("Barrido programado de duplicados")
        db.rollback()
        run.status = "error"
        run.message = f"El barrido falló: {type(exc).__name__}: {exc}"[:2000]
        run.finished_at = _now()
        _commit(db, run)
        return run

    created = int(result.get("created") or 0)
    run.items_found = int(result.get("detected") or 0)
    run.items_new = created
    run.status = "ok"
    run.finished_at = _now()
    if cycle is None:
        scope = "todo el acervo (no hay ciclo abierto)"
    elif cycle.code.lower().startswith("ciclo"):
        scope = cycle.code
    else:
        scope = f"el ciclo {cycle.code}"
    run.message = (
        f"Barrido sobre {scope}: {run.items_found} pares sobre el umbral, "
        f"{created} propuesta(s) nueva(s), {result.get('pending', 0)} pendiente(s) de revisión."
    )
    run.detail = {**(run.detail or {}), **{k: result.get(k) for k in ("refreshed", "pending", "threshold")}}
    _commit(db, run)
    # Una vez al día también se limpian los registros operativos vencidos.
    try:
        from . import retention

        removed = retention.purge(db)
        if any(removed.values()):
            run.detail = {**(run.detail or {}), "limpieza": removed}
            _commit(db, run)
    except Exception:  # noqa: BLE001 - la limpieza nunca hace fallar el barrido
        log.exception("Limpieza de registros operativos")
        db.rollback()
    if created:
        notify(
            db,
            permission=rbac.P_SCREENING_WRITE,
            kind=ALERT_KIND_DEDUP,
            title=f"{created} propuesta(s) de fusión nuevas por revisar",
            body=(
                f"El barrido de duplicados encontró {created} par(es) nuevos en {scope}. "
                "Revise y confirme o descarte cada propuesta en Filtrado y depuración > Duplicados."
            ),
        )
    db.refresh(run)
    bump_state_version(db)
    return run


def finalize_scan_runs(db: Session) -> int:
    """Cierra las corridas de vigilancia cuyos jobs ya terminaron. Devuelve cuantas."""
    closed = 0
    for run in db.query(ScheduledRun).filter(
        ScheduledRun.task == TASK_SCAN, ScheduledRun.status == "en_curso"
    ).all():
        job_ids = (run.detail or {}).get("job_ids") or []
        jobs = db.query(IngestJob).filter(IngestJob.id.in_(job_ids)).all() if job_ids else []
        if any(j.status not in FINISHED_JOB_STATUSES for j in jobs):
            continue
        errors = sum(1 for j in jobs if j.status in {"error", "cancelado"})
        partial = sum(1 for j in jobs if j.status == "parcial")
        run.items_found = sum(j.items_found or 0 for j in jobs)
        run.items_new = sum(j.items_new or 0 for j in jobs)
        if jobs and errors == len(jobs):
            run.status = "error"
        elif errors or partial:
            run.status = "parcial"
        else:
            run.status = "ok"
        # La corrida termina cuando termina su ultima fuente, no cuando el worker lo nota.
        ends = [_aware(j.finished_at) for j in jobs if j.finished_at]
        run.finished_at = max(ends) if ends else _now()
        summary = _scan_summary(db, jobs)
        no_access = summary["outcomes"].get("no_entro", 0)
        run.detail = {**(run.detail or {}), "summary": summary}
        run.message = (
            f"{len(jobs)} fuente(s) procesadas: {run.items_new} señal(es) nuevas de "
            f"{run.items_found} detectadas"
            + (f"; {errors} con error" if errors else "")
            + (f"; no se pudo entrar a {no_access}" if no_access else "")
            + "."
        )
        db.commit()
        closed += 1
        if run.items_new:
            notify(
                db,
                permission=rbac.P_STAGING_ASSIGN,
                kind=ALERT_KIND_SCAN,
                title=f"{run.items_new} señal(es) nuevas en la bandeja de entrada",
                body=(
                    f"La vigilancia {'manual' if run.origin == 'manual' else 'programada'} procesó "
                    f"{len(jobs)} fuente(s) y dejó {run.items_new} "
                    "señal(es) nuevas por clasificar en la Bandeja de entrada."
                ),
            )
    if closed:
        bump_state_version(db)
    return closed


def record_manual_scan(db: Session, jobs: list, *, triggered_by: str, scope: str) -> ScheduledRun | None:
    """Deja en el historial una vigilancia lanzada a mano desde la pantalla.

    Si ya hay una corrida manual abierta, las fuentes nuevas se suman a ella: para
    quien mira la pantalla es la misma vigilancia. Nunca lanza: el historial no
    puede impedir que la vigilancia corra.
    """
    try:
        job_ids = [j.id for j in jobs if j.id]
        if not job_ids:
            return None
        source_ids = [j.source_id for j in jobs if j.id]
        open_run = (
            db.query(ScheduledRun)
            .filter(ScheduledRun.task == TASK_SCAN, ScheduledRun.status == "en_curso", ScheduledRun.origin == "manual")
            .order_by(ScheduledRun.id.desc())
            .first()
        )
        if open_run is not None and _scope(open_run) != SCOPE_DUE:
            detail = dict(open_run.detail or {})
            detail["job_ids"] = list(dict.fromkeys([*(detail.get("job_ids") or []), *job_ids]))
            detail["source_ids"] = list(dict.fromkeys([*(detail.get("source_ids") or []), *source_ids]))
            if scope == SCOPE_ALL:
                detail["scope"] = SCOPE_ALL
            open_run.detail = detail
            open_run.message = f"{len(detail['job_ids'])} fuente(s) encoladas; el worker las procesa en segundo plano."
            _commit(db, open_run)
            return open_run
        run = ScheduledRun(
            task=TASK_SCAN,
            origin="manual",
            triggered_by=triggered_by,
            status="en_curso",
            detail={"job_ids": job_ids, "source_ids": source_ids, "scope": scope},
            message=f"{len(job_ids)} fuente(s) encoladas; el worker las procesa en segundo plano.",
        )
        _commit(db, run)
        return run
    except Exception:  # noqa: BLE001
        log.exception("No se pudo registrar la vigilancia en el historial")
        db.rollback()
        return None


def _scan_summary(db: Session, jobs: list) -> dict:
    """Totales de una corrida: fuentes por estado y por desenlace de acceso."""
    from . import scan_progress

    counts = {status: 0 for status in ("ok", "parcial", "error", "cancelado")}
    for job in jobs:
        if job.status in counts:
            counts[job.status] += 1
    report = scan_progress.load_report(db)
    outcomes = {key: 0 for key in scan_progress.OUTCOME_LABELS if key not in ("en_curso", "sin_ejecutar")}
    failed: list[dict] = []
    for job in jobs:
        entry = report.get(str(job.source_id))
        if entry and entry.get("job_id") != job.id:
            entry = None  # el informe ya guarda una corrida posterior de esa fuente
        if entry is None:
            # Sin detalle guardado, el estado del job dice lo esencial.
            if job.status in ("error", "cancelado"):
                outcome = "no_entro"
            else:
                outcome = "entro_directo" if (job.items_found or 0) else "entro_sin_senales"
        else:
            outcome = scan_progress.access_outcome(entry)
        if outcome in outcomes:
            outcomes[outcome] += 1
        if outcome in ("no_entro", "fallo_despues") and len(failed) < 60:
            failed.append({"source_id": job.source_id, "outcome": outcome, "message": (job.message or "")[:240]})
    return {"sources_total": len(jobs), "counts": counts, "outcomes": outcomes, "failed": failed}


def scan_history(db: Session, *, limit: int = 30) -> dict:
    """Historial de vigilancias: inicio, fin, duracion y resumen de cada corrida."""
    try:
        finalize_scan_runs(db)
    except Exception:  # noqa: BLE001 - consultar el historial no depende de cerrar corridas
        log.exception("Cierre de corridas al consultar el historial")
        db.rollback()
    rows = (
        db.query(ScheduledRun)
        .filter(ScheduledRun.task == TASK_SCAN, ScheduledRun.status != "sin_trabajo")
        .order_by(ScheduledRun.started_at.desc(), ScheduledRun.id.desc())
        .limit(limit)
        .all()
    )
    failed_ids: set[int] = set()
    runs = []
    for run in rows:
        detail = dict(run.detail or {})
        job_ids = detail.get("job_ids") or []
        summary = detail.get("summary")
        pending = 0
        if run.status == "en_curso" or not summary:
            jobs = db.query(IngestJob).filter(IngestJob.id.in_(job_ids)).all() if job_ids else []
            pending = sum(1 for j in jobs if j.status not in FINISHED_JOB_STATUSES)
            summary = _scan_summary(db, [j for j in jobs if j.status in FINISHED_JOB_STATUSES])
            summary["sources_total"] = len(job_ids)
            found = sum(j.items_found or 0 for j in jobs)
            new = sum(j.items_new or 0 for j in jobs)
        else:
            found, new = run.items_found or 0, run.items_new or 0
        started = _aware(run.started_at)
        finished = _aware(run.finished_at)
        end = finished or _now()
        failed = [dict(item) for item in summary.get("failed") or []]
        failed_ids.update(item["source_id"] for item in failed if item.get("source_id"))
        scope = detail.get("scope") or SCOPE_DUE
        runs.append(
            {
                "id": run.id,
                "status": run.status,
                "origin": run.origin,
                "scope": scope,
                "scope_label": SCOPE_LABELS.get(scope, scope),
                "triggered_by": run.triggered_by,
                "started_at": started,
                "finished_at": finished,
                "duration_seconds": max(0, int((end - started).total_seconds())) if started else None,
                "sources_total": summary.get("sources_total", len(job_ids)),
                "sources_pending": pending,
                "counts": summary.get("counts", {}),
                "outcomes": summary.get("outcomes", {}),
                "failed": failed,
                "items_found": found,
                "items_new": new,
                "message": run.message or "",
            }
        )
    if failed_ids:
        from .models import Source

        titles = dict(db.query(Source.id, Source.title).filter(Source.id.in_(list(failed_ids))).all())
        for row in runs:
            for item in row["failed"]:
                item["title"] = titles.get(item["source_id"]) or f"Fuente {item['source_id']}"
    last = next((r for r in runs if r["status"] != "en_curso"), None)
    return {"runs": runs, "last_finished": last, "scope_labels": SCOPE_LABELS}


def run_task(db: Session, task: str, *, origin: str, triggered_by: str) -> ScheduledRun:
    if task not in TASKS:
        raise ValueError(f"Tarea desconocida: {task}")
    with _lock:
        if task == TASK_SCAN:
            return run_scan(db, origin=origin, triggered_by=triggered_by)
        return run_dedup(db, origin=origin, triggered_by=triggered_by)


def run_due_tasks(db: Session, now: datetime | None = None) -> list[ScheduledRun]:
    """Punto de entrada del worker: corre lo que vencio y consolida lo terminado."""
    cfg = settings_store.load_schedule(db)
    done: list[ScheduledRun] = []
    for task in TASKS:
        if is_due(db, task, cfg, now):
            done.append(run_task(db, task, origin="programado", triggered_by="programador"))
    finalize_scan_runs(db)
    return done


# --------------------------------------------------------------------------- #
#  Aviso en la bandeja de alertas
# --------------------------------------------------------------------------- #
def notify(db: Session, *, permission: str, kind: str, title: str, body: str) -> int:
    """Deja un aviso en plataforma a cada usuario activo con el permiso.

    Si el usuario ya tiene un aviso del mismo tipo sin leer, se actualiza en
    lugar de acumular uno nuevo: la bandeja no debe llenarse de repeticiones.
    """
    count = 0
    for user in db.query(User).filter(User.is_active.is_(True)).all():
        if not rbac.has_permission(user, permission):
            continue
        existing = (
            db.query(AlertEvent)
            .filter(AlertEvent.user_id == user.id, AlertEvent.kind == kind, AlertEvent.read_at.is_(None))
            .first()
        )
        if existing:
            existing.title = title[:400]
            existing.body = body
            existing.created_at = _now()
        else:
            db.add(AlertEvent(user_id=user.id, kind=kind, title=title[:400], body=body))
        count += 1
    db.commit()
    return count
