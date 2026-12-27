"""Orquestacion de la cola de ingesta (RF01, RF03).

Los conectores no tocan la base. Aqui se encolan los trabajos, se abre o
cierra el cortacircuitos por fuente, se guarda el crudo y se proyecta cada
registro a `Finding` + `Technology`. Un fallo de un conector no aborta a los
demas: cada job vive en su propia transaccion.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Iterable

from sqlalchemy.orm import Session

from . import ingest, product_details
from .audit import record_action
from .events import bump_state_version
from .ingest.base import CanonicalRecord, ConnectorError, RateLimited, SchemaChanged
from .methodology import get_param
from .models import Finding, IngestJob, RawRecord, ScrapeLog, Source, Technology
from .priority import compute_screening_score, screening_weights
from .technology_service import sync_technology_from_finding

log = logging.getLogger(__name__)

HTML_CONNECTORS = {"html", "pdf", "", None}
GOVERNOR_LEVELS = {"A", "B"}
LEVEL_RANK = {"A": 4, "B": 3, "C": 2, "D": 1, "E": 0, "": 0}



SLIM_TEXT_MAX = 300


def slim_payload(payload) -> dict:
    """Solo los valores simples del primer nivel: sin secciones anidadas ni textos largos.

    El crudo de un conector (p. ej. un estudio de ClinicalTrials.gov con resultados)
    puede pesar cientos de KB; guardarlo también en la tecnología lo duplicaba.
    """
    if not isinstance(payload, dict):
        return {}
    out: dict = {}
    for key, value in payload.items():
        if isinstance(value, bool) or isinstance(value, (int, float)) or value is None:
            out[key] = value
        elif isinstance(value, str) and len(value) <= SLIM_TEXT_MAX:
            out[key] = value
    return out

def enqueue(
    db: Session,
    sources: Iterable[Source],
    *,
    triggered_by: str,
    origin: str = "manual",
) -> list[IngestJob]:
    """Crea un job por fuente. No ejecuta nada: eso lo hace `tick` o `run_job`.

    Los jobs se crean en orden alfabetico. La prioridad de la matriz EH era un
    comentario interno: no ordena ni filtra la vigilancia.
    """
    ordered = sorted(sources, key=lambda s: (s.title or "").lower())
    jobs: list[IngestJob] = []
    now = datetime.now(timezone.utc)
    # Sin cola activa, esto abre una corrida nueva: su inicio delimita el avance.
    starts_run = (
        db.query(IngestJob.id).filter(IngestJob.status.in_(("pendiente", "ejecutando"))).first() is None
    )
    for source in ordered:
        if getattr(source, "retired", False) or source.catalog_active is False:
            continue
        pending = (
            db.query(IngestJob)
            .filter(
                IngestJob.source_id == source.id,
                IngestJob.status.in_(("pendiente", "ejecutando")),
            )
            .first()
        )
        if pending:
            jobs.append(pending)
            continue
        job = IngestJob(
            connector=(source.connector or "html"),
            source_id=source.id,
            status="pendiente",
            scheduled_for=now,
            triggered_by=triggered_by,
            origin=origin,
        )
        db.add(job)
        jobs.append(job)
    if starts_run and jobs:
        from . import settings_store

        settings_store._upsert(db, RUN_STARTED_KEY, now.isoformat())
    db.commit()
    for job in jobs:
        db.refresh(job)
    return jobs


RUN_STARTED_KEY = "cfg.scan.run_started_at"


def run_started_at(db: Session) -> datetime | None:
    """Inicio de la corrida en curso o de la ultima (lo fija `enqueue`)."""
    from . import settings_store

    raw = settings_store.get_value(db, RUN_STARTED_KEY, "")
    try:
        value = datetime.fromisoformat(raw) if raw else None
    except ValueError:
        return None
    if value is not None and value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def enqueue_due(db: Session, *, triggered_by: str = "programador") -> list[IngestJob]:
    """Encola las fuentes cuyo intervalo ya vencio y cuyo circuito esta cerrado."""
    now = datetime.now(timezone.utc)
    due: list[Source] = []
    for source in db.query(Source).filter(Source.scrape_enabled.is_(True)).all():
        if _circuit_is_open(source, now):
            continue
        hours = source.scan_interval_hours or 24
        last = source.last_scraped_at
        if last and last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if last and (now - last) < timedelta(hours=hours):
            continue
        due.append(source)
    return enqueue(db, due, triggered_by=triggered_by, origin="programado") if due else []


def recover_stale(db: Session, *, minutes: int = 30) -> int:
    """Devuelve a la cola los jobs que quedaron `ejecutando` tras una caida.

    Sin esto, un job huerfano bloquea su fuente para siempre: `enqueue` reutiliza
    el job pendiente o en ejecucion en lugar de crear uno nuevo.
    """
    limit = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    stale = []
    for job in db.query(IngestJob).filter(IngestJob.status == "ejecutando").all():
        started = job.started_at or job.created_at
        if started is not None and started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        if started is None or started < limit:
            stale.append(job)
    # El job interrumpido vuelve al FINAL de la cola: si fue esa fuente la que tumbo
    # el proceso (p. ej. memoria en Render), reintentarla primero lo volvia a tumbar
    # y la corrida quedaba clavada en el mismo porcentaje. Asi las demas avanzan.
    # Detras del ultimo pendiente (que suele estar vencido desde que se encolo la
    # corrida): queda al final del orden sin hacerle esperar.
    last = last_scheduled_pending(db)
    now = datetime.now(timezone.utc)
    for offset, job in enumerate(stale, start=1):
        resume_at = (last + timedelta(milliseconds=offset)) if last is not None else now
        job.finished_at = now
        job.message = "Interrumpido: el proceso se detuvo durante la ejecución; se reintenta al final de la cola."
        if (job.attempts or 0) < (job.max_attempts or 3):
            job.status = "pendiente"
            job.scheduled_for = resume_at
        else:
            job.status = "error"
    if stale:
        db.commit()
    return len(stale)


def last_scheduled_pending(db: Session) -> datetime | None:
    """Fecha del ultimo job pendiente de la cola (None si no hay)."""
    row = (
        db.query(IngestJob.scheduled_for)
        .filter(IngestJob.status == "pendiente", IngestJob.scheduled_for.isnot(None))
        .order_by(IngestJob.scheduled_for.desc())
        .first()
    )
    if row is None or row[0] is None:
        return None
    value = row[0]
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def tick(db: Session, *, limit: int = 4) -> list[IngestJob]:
    """Toma hasta `limit` jobs vencidos y los ejecuta. Aislados entre si."""
    now = datetime.now(timezone.utc)
    pending = (
        db.query(IngestJob)
        .filter(IngestJob.status == "pendiente", IngestJob.scheduled_for <= now)
        .order_by(IngestJob.scheduled_for.asc(), IngestJob.id.asc())
        .limit(limit)
        .all()
    )
    done: list[IngestJob] = []
    for job in pending:
        # Reclamo atomico: el worker regular y un `kick` pueden haber leido el
        # mismo job pendiente. Solo quien lo pasa a `ejecutando` lo corre.
        claimed = (
            db.query(IngestJob)
            .filter(IngestJob.id == job.id, IngestJob.status == "pendiente")
            .update({IngestJob.status: "ejecutando"}, synchronize_session=False)
        )
        db.commit()
        if not claimed:
            continue
        done.append(run_job(db, job.id))
    return done


def claim_next(db: Session) -> int | None:
    """Reclama el siguiente job vencido (pasa a `ejecutando`) y devuelve su id.

    Varios hilos del worker llaman esto a la vez: el UPDATE condicionado al
    estado `pendiente` garantiza que cada job lo corra uno solo.
    """
    for _ in range(20):
        now = datetime.now(timezone.utc)
        job = (
            db.query(IngestJob.id)
            .filter(IngestJob.status == "pendiente", IngestJob.scheduled_for <= now)
            .order_by(IngestJob.scheduled_for.asc(), IngestJob.id.asc())
            .first()
        )
        if job is None:
            return None
        claimed = (
            db.query(IngestJob)
            .filter(IngestJob.id == job.id, IngestJob.status == "pendiente")
            .update({IngestJob.status: "ejecutando"}, synchronize_session=False)
        )
        db.commit()
        if claimed:
            return job.id
    return None


def next_pending_at(db: Session) -> datetime | None:
    """Fecha del proximo job pendiente (incluye reintentos programados a futuro)."""
    row = (
        db.query(IngestJob.scheduled_for)
        .filter(IngestJob.status == "pendiente")
        .order_by(IngestJob.scheduled_for.asc())
        .first()
    )
    if row is None or row[0] is None:
        return None
    value = row[0]
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def cancel_pending(db: Session, *, actor: str, source_ids: list[int] | None = None) -> int:
    """Cancela los jobs que aun no arrancan. Los que estan corriendo terminan solos."""
    from . import scan_progress

    query = db.query(IngestJob).filter(IngestJob.status == "pendiente")
    if source_ids:
        query = query.filter(IngestJob.source_id.in_(source_ids))
    jobs = query.all()
    now = datetime.now(timezone.utc)
    for job in jobs:
        job.status = "cancelado"
        job.finished_at = now
        job.message = f"Cancelado por {actor}."
        if job.source_id:
            scan_progress.forget(job.source_id)
    if jobs:
        record_action(
            db,
            entity_type="ingest_jobs",
            entity_id="cola",
            action="ingest_cancel",
            new_value={"cancelled": len(jobs), "by": actor},
        )
        db.commit()
        bump_state_version(db)
    return len(jobs)


def max_parallel() -> int:
    """Tope de carriles que admite la maquina (INGEST_MAX_PARALLEL; 3, o 1 en Render).

    En Render gratuito (0,1 CPU y 512 MB) varios rastreos a la vez agotan la
    memoria y el proceso se reinicia: alli se fija en 1 (render.yaml).
    """
    import os

    # Render define RENDER=true en sus contenedores: sin variable explicita, uno a la vez.
    default = "1" if os.environ.get("RENDER") else "3"
    try:
        return max(1, min(int(os.environ.get("INGEST_MAX_PARALLEL", default) or default), 8))
    except ValueError:
        return int(default)


def parallel_jobs(db: Session) -> int:
    """Fuentes que el worker atiende a la vez (parametro `ingest.parallel_jobs`, con el tope de la maquina)."""
    try:
        value = int(get_param(db, "ingest.parallel_jobs", 3) or 3)
    except (TypeError, ValueError):
        value = 3
    return max(1, min(value, 8, max_parallel()))


JOB_TIMEOUT_DEFAULT_MIN = 20


def job_timeout_seconds(db: Session) -> float:
    """Tiempo maximo por fuente (parametro `ingest.job_timeout_minutes`, minimo 2 min)."""
    try:
        minutes = float(get_param(db, "ingest.job_timeout_minutes", JOB_TIMEOUT_DEFAULT_MIN) or JOB_TIMEOUT_DEFAULT_MIN)
    except (TypeError, ValueError):
        minutes = JOB_TIMEOUT_DEFAULT_MIN
    return max(2.0, minutes) * 60.0


def run_job_guarded(job_id: int, timeout_s: float) -> str:
    """Corre un job en su propio hilo y sesion con tiempo maximo.

    Devuelve "ok" (termino, con el desenlace que sea) o "timeout". Sin este tope,
    una sola fuente colgada (una pagina que no cierra la conexion, un proveedor de
    IA que no responde) retenia el carril para siempre y la corrida quedaba
    detenida en la fuente N. Al agotarse el tiempo se cierra el job con error, el
    hilo recibe la senal de corte en su siguiente paso y la cola sigue.
    """
    import threading

    from . import scan_progress
    from .database import SessionLocal

    abort = threading.Event()
    done = threading.Event()

    def target() -> None:
        db = SessionLocal()
        token = scan_progress.arm(abort)
        try:
            run_job(db, job_id)
        except scan_progress.JobAborted:
            db.rollback()
        except Exception as exc:  # noqa: BLE001
            log.exception("Job de ingesta %s", job_id)
            db.rollback()
            # El hilo no puede morir dejando la fuente «en curso»: ocuparia su lugar
            # en pantalla hasta el tiempo maximo y la corrida pareceria detenida.
            _abandon_job(job_id, f"{type(exc).__name__}: {exc}")
        finally:
            scan_progress.disarm(token)
            db.close()
            done.set()

    worker = threading.Thread(target=target, name=f"ingest-job-{job_id}", daemon=True)
    worker.start()
    if done.wait(timeout_s):
        return "ok"
    abort.set()

    def close_job() -> bool:
        db = SessionLocal()
        try:
            _expire_job(db, job_id, timeout_s)
            return True
        except Exception:  # noqa: BLE001 - p. ej. SQLite ocupado por el hilo que se esta soltando
            log.warning("No se pudo cerrar por tiempo el job %s; se reintenta", job_id, exc_info=True)
            db.rollback()
            return False
        finally:
            db.close()

    closed = close_job()
    # Margen para que el hilo suelte la fuente antes de tomar la siguiente.
    done.wait(30)
    if not closed:
        close_job()
    return "timeout"


def _abandon_job(job_id: int, reason: str) -> None:
    """Cierra en una sesion nueva un job cuyo hilo fallo sin dejar desenlace."""
    from . import scan_progress
    from .database import SessionLocal, run_with_db_retry

    db = SessionLocal()
    try:
        def close() -> None:
            job = db.get(IngestJob, job_id)
            if job is None or job.status != "ejecutando":
                return
            job.message = f"La fuente falló al guardar y se reintentará: {reason}"[:2000]
            job.finished_at = datetime.now(timezone.utc)
            if (job.attempts or 0) < (job.max_attempts or 3):
                job.status = "pendiente"
                job.scheduled_for = datetime.now(timezone.utc) + timedelta(minutes=1)
            else:
                job.status = "error"
            db.commit()
            if job.source_id:
                scan_progress.finish(job.source_id, ok=False, detail=job.message[:240])

        run_with_db_retry(db, close)
    except Exception:  # noqa: BLE001
        log.warning("No se pudo cerrar el job %s tras su fallo", job_id, exc_info=True)
        db.rollback()
    finally:
        db.close()


def _expire_job(db: Session, job_id: int, timeout_s: float) -> None:
    from . import scan_progress

    job = db.get(IngestJob, job_id)
    if job is None or job.status != "ejecutando":
        return
    minutes = int(round(timeout_s / 60))
    live = scan_progress.get(job.source_id) if job.source_id else None
    where = ""
    if live and live.get("stage"):
        label = scan_progress.STAGE_LABELS.get(live["stage"], live["stage"]).lower()
        where = f" (iba en: {label}{' · ' + live['detail'][:90] if live.get('detail') else ''})"
    job.status = "error"
    job.finished_at = datetime.now(timezone.utc)
    job.message = (
        f"Tiempo máximo agotado: la fuente superó {minutes} min{where}. La vigilancia siguió con la "
        "siguiente. Ajuste el tope en Configuración › Gobierno metodológico (ingest.job_timeout_minutes)."
    )[:2000]
    record_action(
        db,
        entity_type="ingest_jobs",
        entity_id=str(job.id),
        action="ingest_timeout",
        new_value={"source_id": job.source_id, "minutes": minutes},
    )
    db.commit()
    if job.source_id:
        scan_progress.finish(job.source_id, ok=False, detail=job.message[:240])
        scan_progress.persist(db, job.source_id, job)
    bump_state_version(db)


def run_job(db: Session, job_id: int) -> IngestJob:
    """Ejecuta un job y deja su etapa en `scan_progress` para la pantalla de vigilancia."""
    from . import scan_progress

    job = db.get(IngestJob, job_id)
    if job is None:
        raise ValueError(f"job {job_id} no existe")
    source_id = job.source_id
    if source_id is None:
        return _run_job(db, job)
    scan_progress.start(source_id, job.id, connector=job.connector or "")
    token = scan_progress.bind(source_id)
    try:
        job = _run_job(db, job)
    except Exception as exc:  # noqa: BLE001
        scan_progress.finish(source_id, ok=False, detail=f"{type(exc).__name__}: {exc}"[:240])
        raise
    finally:
        scan_progress.unbind(token)
    _report_final(scan_progress, source_id, job)
    if job.status != "pendiente":
        # Los reintentos aun pendientes no cuentan: el informe guarda el desenlace.
        scan_progress.persist(db, source_id, job)
    return job


def _report_final(scan_progress, source_id: int, job: IngestJob) -> None:
    if job.status in ("ok", "parcial"):
        detail = f"+{job.items_new} nuevas de {job.items_found} detectadas"
        if job.status == "parcial":
            detail += " (parcial)"
        scan_progress.finish(source_id, ok=True, detail=detail, items_found=job.items_found, items_new=job.items_new)
    elif job.status == "pendiente":
        when = job.scheduled_for.strftime("%H:%M") if job.scheduled_for else "pronto"
        scan_progress.finish(
            source_id,
            ok=False,
            final_stage="en_cola",
            detail=f"Falló: {job.message} · reintento {job.attempts + 1}/{job.max_attempts or 3} a las {when} UTC"[:240],
        )
    else:
        scan_progress.finish(source_id, ok=False, detail=(job.message or "Error")[:240])


def _run_job(db: Session, job: IngestJob) -> IngestJob:
    from . import scan_progress

    job.status = "ejecutando"
    job.attempts = (job.attempts or 0) + 1
    job.started_at = datetime.now(timezone.utc)
    job.message = ""
    db.commit()

    source = db.get(Source, job.source_id) if job.source_id else None
    if source is None:
        return _fail(db, job, "La fuente asociada ya no existe.", retry=False)

    now = datetime.now(timezone.utc)
    # El circuito protege la vigilancia programada de insistir sobre un sitio
    # caido. Una corrida manual es una orden explicita: se intenta igual.
    if _circuit_is_open(source, now) and (job.origin or "") != "manual":
        return _fail(
            db,
            job,
            f"Circuito abierto hasta {source.circuit_open_until.isoformat()}.",
            retry=False,
        )

    connector_code = (job.connector or source.connector or "html").lower()
    used_html = connector_code in HTML_CONNECTORS
    if (source.access_level or "").upper() in GOVERNOR_LEVELS and source.catalog_code:
        from .probe_service import probe_source

        scan_progress.stage("sonda", "Verificando la salud de la fuente antes de ingerir")
        probe = probe_source(db, source)
        if probe.get("status") in {"ambar", "rojo"} and used_html:
            # Una fuente web no se suspende por la sonda: el rastreador tiene sus
            # propias rutas (cliente compatible con navegador, RSS, índice, Google News)
            # y se intenta siempre. Antes un 403 en la sonda dejaba la fuente sin leer.
            scan_progress.stage(
                "sonda",
                f"Sonda {probe.get('status')}: {probe.get('message')} Se intenta igual por las rutas de acceso."[:240],
            )
        elif probe.get("status") in {"ambar", "rojo"}:
            return _fail(
                db,
                job,
                f"Sonda {probe.get('status')}: {probe.get('message')}. Ingesta no arrancada.",
                retry=probe.get("status") == "rojo",
            )
    # Nada queda a medio escribir antes de salir a la red: una escritura abierta
    # durante la descarga bloquea a las demas fuentes (SQLite tiene un solo escritor).
    db.commit()
    try:
        if used_html:
            found, new, message, partial = _run_html(db, source, job.triggered_by)
        else:
            found, new, message, partial = _run_adapter(db, source, job, connector_code)
    except SchemaChanged as exc:
        source.health_status = "ambar"
        source.scrape_enabled = False
        source.last_error = str(exc)[:2000]
        return _fail(db, job, str(exc), retry=False)
    except RateLimited as exc:
        _open_circuit(db, source, hours=1, error=str(exc))
        return _fail(db, job, str(exc), retry=True)
    except ConnectorError as exc:
        if not used_html:
            scan_progress.attempt(source.url or "", "error", str(exc)[:160], route="api")
        _trip_failure(db, source, str(exc))
        return _fail(db, job, str(exc), retry=True)
    except Exception as exc:  # noqa: BLE001
        log.exception("Fallo inesperado en el job %s (%s)", job.id, connector_code)
        # La sesion puede venir rota (p. ej. base ocupada a mitad de una escritura):
        # sin deshacer primero, registrar el fallo tambien fallaria.
        db.rollback()
        _trip_failure(db, source, str(exc))
        return _fail(db, job, f"{type(exc).__name__}: {exc}", retry=True)

    # Cerrado por tiempo mientras terminaba: el desenlace ya lo escribio el worker.
    scan_progress.check_abort()
    _clear_circuit(source)
    source.last_scraped_at = datetime.now(timezone.utc)
    source.last_ok_at = source.last_scraped_at
    if source.health_status != "ambar":
        source.health_status = "verde"
    job.items_found = found
    job.items_new = new
    job.message = message
    job.status = "parcial" if partial else "ok"
    job.finished_at = datetime.now(timezone.utc)
    if not used_html:
        _mirror_scrape_log(db, source, job)
    record_action(
        db,
        entity_type="ingest_jobs",
        entity_id=str(job.id),
        action="ingest_run",
        new_value={
            "connector": connector_code,
            "source_id": source.id,
            "items_found": found,
            "items_new": new,
            "status": job.status,
        },
    )
    db.commit()
    db.refresh(job)
    bump_state_version(db)
    return job


def persist_record(
    db: Session,
    record: CanonicalRecord,
    *,
    source: Source,
    connector: str,
    job_id: int | None,
    captured_by: str,
    index: dict | None = None,
) -> tuple[RawRecord, bool]:
    """Guarda el crudo y, si es nuevo, crea la senal y la tecnologia.

    `index` (de `prefetch_index`) trae ya cargados los crudos, las huellas y los
    nombres del lote: con el, ninguna fila consulta la base por separado y la
    misma senal (mismo nombre normalizado) en la fuente o su organizacion no se
    vuelve a crear, solo se anota que se volvio a ver.
    """
    payload = record.raw if isinstance(record.raw, dict) else {"value": record.raw}
    payload_hash = hashlib.sha256(
        json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:32]

    if index is not None:
        raw = index["raws"].get(record.external_id)
    else:
        raw = (
            db.query(RawRecord)
            .filter(RawRecord.connector == connector, RawRecord.external_id == record.external_id)
            .first()
        )
    adapter = ingest.get_connector(connector)
    adapter_version = getattr(adapter, "adapter_version", "") if adapter else ""
    if raw is None:
        raw = RawRecord(
            connector=connector,
            external_id=record.external_id,
            source_id=source.id,
            job_id=job_id,
            payload=payload,
            payload_hash=payload_hash,
            adapter_version=adapter_version,
            endpoint=(source.url or "")[:1024],
        )
        db.add(raw)
        db.flush()
        if index is not None:
            index["raws"][record.external_id] = raw
    else:
        raw.payload = payload
        raw.payload_hash = payload_hash
        raw.job_id = job_id
        raw.adapter_version = adapter_version or raw.adapter_version
        raw.endpoint = (source.url or raw.endpoint or "")[:1024]
        raw.reprocessed_count = (raw.reprocessed_count or 0) + 1
        raw.fetched_at = datetime.now(timezone.utc)
        if raw.finding_id:
            # RF20: el registro ya visto puede traer una fase clinica nueva (por
            # ejemplo un ensayo que pasa de fase II a fase III). Se actualiza la
            # tecnologia y se avisa a los suscriptores.
            if record.development_phase:
                tech = db.get(Technology, raw.technology_id) if raw.technology_id else None
                if tech is None:
                    tech = db.query(Technology).filter(Technology.finding_id == raw.finding_id).first()
                    if tech is not None:
                        raw.technology_id = tech.id
                if tech is not None:
                    from . import strategy_service

                    strategy_service.update_development_phase(db, tech, record.development_phase)
            return raw, False

    from . import signal_window

    if not signal_window.record_allowed(db, source, record.published_date, record.fda_approval_date, record.ema_approval_date):
        # Fuera de la vigencia por anos: el registro crudo queda, la senal no entra a la bandeja.
        return raw, False

    content_hash = record.content_hash(connector)
    if index is not None:
        existing = index["hashes"].get(content_hash)
    else:
        existing = (
            db.query(Finding)
            .filter(Finding.source_id == source.id, Finding.content_hash == content_hash)
            .first()
        )
    from . import signal_dedup

    key = signal_dedup.name_key(record.commercial_name or record.title)
    if existing is None and index is not None and key and key in index["names"]:
        # D-02: la misma senal ya entro (otra fila, otro mes, otro enlace de la organizacion).
        existing = index["names"][key]
        signal_dedup.register_repeat(
            existing,
            seen_at=datetime.now(timezone.utc),
            area=record.therapeutic_area or record.indication or "",
            times=0 if key in index["seen"] else 1,
        )
        index["seen"].add(key)
    if existing:
        raw.finding_id = existing.id
        tech = db.query(Technology).filter(Technology.finding_id == existing.id).first()
        if tech:
            raw.technology_id = tech.id
        raw.processed_at = datetime.now(timezone.utc)
        return raw, False

    score = compute_screening_score(
        horizon=record.horizon,
        technology_type=record.technology_type,
        phase=record.development_phase,
        therapeutic_area=record.therapeutic_area or record.indication,
        summary=record.summary,
        technology=record.commercial_name,
        title=record.title,
        weights=screening_weights(db),
    )
    from . import link_hosts

    finding = Finding(
        source_id=source.id,
        title=record.title[:600],
        # Un servidor de pruebas no es publico: queda la pagina de la fuente.
        url=link_hosts.without_test_host(record.url, source.url or "")[:1024],
        summary=record.summary,
        raw_content=json.dumps(payload, default=str)[:8000],
        technology=record.commercial_name[:400],
        technology_type=record.technology_type or "otro",
        horizon=record.horizon,
        phase=record.development_phase,
        therapeutic_area=(record.therapeutic_area or record.indication)[:300],
        published_date=record.published_date[:60],
        content_hash=content_hash,
        name_key=key,
        last_seen_at=datetime.now(timezone.utc),
        screening_score=score,
        status="nuevo",
        details=product_details.merge(
            record.details,
            product_details.extract(
                title=record.title, summary=record.summary, technology_type=record.technology_type
            ),
        )
        or None,
    )
    from . import signal_links

    signal_links.annotate(finding, source, query_url=source.url or "")
    db.add(finding)
    db.flush()
    if index is not None:
        index["hashes"][content_hash] = finding
        if key:
            index["names"][key] = finding
            index["seen"].add(key)

    tech = sync_technology_from_finding(db, finding, captured_by=captured_by)
    _apply_canonical(tech, record, source)
    tech.raw_payload = {
        "origin": "connector",
        "connector": connector,
        "external_id": record.external_id,
        "access_level": source.access_level or "",
        "catalog_code": source.catalog_code or "",
        "adapter_version": adapter_version,
        # El registro completo vive una sola vez, en raw_records. Aquí solo los
        # datos sueltos que leen los enlaces de la ficha (drug_code, k_number, url).
        "raw_record_id": raw.id,
        "payload": slim_payload(payload),
    }

    raw.finding_id = finding.id
    raw.technology_id = tech.id
    raw.processed_at = datetime.now(timezone.utc)
    if record.development_phase:
        tech.development_phase = record.development_phase[:120]
    from . import strategy_service

    strategy_service.watch_technology(db, tech, previous_phase="", previous_status="")
    return raw, True


def filter_record_names(records: list[CanonicalRecord]) -> tuple[list[CanonicalRecord], int]:
    """D-03 para filas de tablas y archivos: solo entra lo que nombra un producto o una molecula."""
    from .scraper import name_noise_reason

    kept = [r for r in records if not name_noise_reason(r.commercial_name or r.title, from_table=True)]
    return kept, len(records) - len(kept)


def prefetch_index(db: Session, source: Source, connector: str, records: list[CanonicalRecord]) -> dict:
    """Crudos, huellas y nombres del lote en tres consultas (no una por fila).

    Los nombres se buscan en la fuente y en los demas enlaces de su organizacion,
    igual que la desduplicacion del escaneo HTML.
    """
    from . import signal_dedup
    from .scraper import sibling_source_ids

    ids = [r.external_id for r in records if r.external_id]
    hashes = [r.content_hash(connector) for r in records]
    keys = sorted({k for k in (signal_dedup.name_key(r.commercial_name or r.title) for r in records) if k})
    scope = [source.id, *sibling_source_ids(db, source)]
    raws = {
        r.external_id: r
        for r in db.query(RawRecord).filter(RawRecord.connector == connector, RawRecord.external_id.in_(ids or [""])).all()
    }
    found = {
        f.content_hash: f
        for f in db.query(Finding).filter(Finding.source_id == source.id, Finding.content_hash.in_(hashes or [""])).all()
    }
    names: dict[str, Finding] = {}
    rows = (
        db.query(Finding)
        .filter(Finding.source_id.in_(scope), Finding.name_key.in_(keys or [""]))
        .order_by(Finding.created_at.asc(), Finding.id.asc())
        .all()
    )
    for finding in rows:
        names.setdefault(finding.name_key, finding)  # la primera captura es la que queda
    return {"raws": raws, "hashes": found, "names": names, "seen": set()}


def _would_be_new(record: CanonicalRecord, index: dict | None, connector: str) -> bool:
    """El registro crearia una senal nueva (no esta por crudo, huella ni nombre)."""
    if index is None:
        return True
    from . import signal_dedup

    raw = index["raws"].get(record.external_id)
    if raw is not None and raw.finding_id:
        return False
    if record.content_hash(connector) in index["hashes"]:
        return False
    key = signal_dedup.name_key(record.commercial_name or record.title)
    return not (key and key in index["names"])


def list_connectors() -> list[dict]:
    return [
        {
            "code": c.code,
            "label": c.label,
            "description": c.description,
            "min_interval": c.min_interval,
            "requires_url": c.requires_url,
        }
        for c in ingest.all_connectors()
    ] + [
        {
            "code": "html",
            "label": "Rastreo HTML / PDF (último recurso)",
            "description": "El scraper genérico se conserva para referentes sin API.",
            "min_interval": 0.0,
            "requires_url": True,
        },
        {
            "code": "pdf",
            "label": "Extracción de PDF",
            "description": "Documentos oficiales sin capa de datos (MHRA, ACE).",
            "min_interval": 0.0,
            "requires_url": True,
        },
    ]


# --------------------------------------------------------------------------- #
#  Internos
# --------------------------------------------------------------------------- #
def _run_adapter(
    db: Session, source: Source, job: IngestJob, connector_code: str
) -> tuple[int, int, str, bool]:
    adapter = ingest.get_connector(connector_code)
    if adapter is None:
        raise ConnectorError(f"No hay adaptador registrado para '{connector_code}'.")

    from . import scan_progress

    max_records = int(get_param(db, "ingest.max_records_per_run", 50) or 50)
    scan_progress.stage("conectando", f"Consultando la API ({adapter.label or connector_code})")
    db.commit()  # sin escritura abierta mientras responde la API
    bulk = bool(getattr(adapter, "name_filter", False))
    fetch_config = dict(source.connector_config or {})
    if bulk and not isinstance(fetch_config.get("table"), dict):
        # Lector de tablas (D-04): since_days, max_rows y columnas desde el flujo de la fuente.
        from . import source_profile

        fetch_config["table"] = source_profile.normalize_profile(source.scan_profile)["table"]
    result = adapter.fetch(config=fetch_config, url=source.url or "")
    scan_progress.attempt(source.url or "", "ok", f"{len(result.records)} registro(s)", route="api")
    scan_progress.accessed("api", 200, f"API respondió: {len(result.records)} registro(s)")
    scan_progress.note("search", enabled=False, reason="Fuente con API: los registros llegan estructurados, no se busca en la web")
    scan_progress.note("ai", used=False, reason="Registros estructurados de la API: se mapean campo a campo, sin IA")
    records = list(result.records)
    index = None
    noise = 0
    budget = None
    if bulk:
        from .table_reader import MAX_ROWS_CAP

        # Las filas vienen de la mas reciente a la mas antigua. Se revisan todas (hasta el
        # tope de lectura) y `max_rows` limita solo las NUEVAS: lo ya capturado no gasta
        # cupo y la corrida siguiente toma las siguientes mas recientes.
        table_cfg = fetch_config.get("table") or {}
        budget = max(max_records, int(table_cfg.get("max_rows") or 0), int(fetch_config.get("page_size") or 0))
        max_records = MAX_ROWS_CAP
        records, noise = filter_record_names(records[:max_records])
        index = prefetch_index(db, source, connector_code, records)
    scan_progress.stage("guardando", f"Guardando hasta {min(len(records), max_records)} registro(s)")
    cfg = dict(source.connector_config or {})
    if result.next_cursor:
        cfg["pageToken"] = result.next_cursor
        source.connector_config = cfg
    elif "pageToken" in cfg:
        # Ultima pagina (o cursor caducado y reiniciado): la proxima corrida
        # vuelve a empezar por lo mas reciente.
        cfg.pop("pageToken")
        source.connector_config = cfg
    if result.schema_signature and not source.schema_signature:
        source.schema_signature = result.schema_signature
    new = 0
    deferred = 0
    for record in records[:max_records]:
        if budget is not None and new >= budget and _would_be_new(record, index, connector_code):
            deferred += 1  # entra en la proxima corrida
            continue
        _raw, created = persist_record(
            db,
            record,
            source=source,
            connector=connector_code,
            job_id=job.id,
            captured_by=job.triggered_by or connector_code,
            index=index,
        )
        if created:
            new += 1
    message = result.message
    if noise:
        message = f"{message} {noise} fila(s) sin nombre de producto o molécula quedaron fuera.".strip()
    if deferred:
        message = f"{message} {deferred} fila(s) más antiguas quedan para la próxima corrida (tope {budget} nuevas).".strip()
    return len(result.records), new, message, result.partial


def _run_html(db: Session, source: Source, triggered_by: str) -> tuple[int, int, str, bool]:
    from .scraper import scrape_source

    scrape_log = scrape_source(db, source, triggered_by=triggered_by)
    if scrape_log.status == "error":
        # Un 403 o una caida de la fuente no es un job "ok": cuenta para el
        # reintento y el cortacircuitos como cualquier conector.
        raise ConnectorError(scrape_log.message or "El escaneo HTML fallo.")
    return (
        scrape_log.items_found or 0,
        scrape_log.items_new or 0,
        scrape_log.message or "",
        scrape_log.status == "parcial",
    )


def _apply_canonical(tech: Technology, record: CanonicalRecord, source: Source | None = None) -> None:
    incoming = ((source.access_level if source else "") or "").upper()
    existing = ((tech.raw_payload or {}).get("access_level") or "").upper()
    agency = (source.connector if source else "") in {"fda", "ema", "health_canada"}

    def take(current, incoming_value, *, agency_field: bool = False) -> bool:
        if not incoming_value:
            return False
        if not current:
            return True
        if agency_field and agency:
            return True
        if LEVEL_RANK.get(incoming, 0) < LEVEL_RANK.get(existing, 0) and incoming in {"D", "E"}:
            return False
        return True

    if take(tech.inn_name, record.inn_name):
        tech.inn_name = record.inn_name[:400]
    if take(tech.manufacturer, record.manufacturer):
        tech.manufacturer = record.manufacturer[:300]
    if take(tech.mechanism, record.mechanism):
        tech.mechanism = record.mechanism
    if take(tech.indication, record.indication):
        tech.indication = record.indication
    if record.nct_ids:
        merged = list(dict.fromkeys([*(tech.nct_ids or []), *record.nct_ids]))
        tech.nct_ids = merged
    if take(tech.phase3_completion_date, record.phase3_completion_date):
        tech.phase3_completion_date = record.phase3_completion_date
    if take(tech.fda_approval_date, record.fda_approval_date, agency_field=True):
        tech.fda_approval_date = record.fda_approval_date
    if take(tech.ema_approval_date, record.ema_approval_date, agency_field=True):
        tech.ema_approval_date = record.ema_approval_date
    if take(tech.regulatory_status, record.regulatory_status, agency_field=True):
        tech.regulatory_status = record.regulatory_status[:120]


def _circuit_is_open(source: Source, now: datetime) -> bool:
    until = source.circuit_open_until
    if until is None:
        return False
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    return until > now


def _trip_failure(db: Session, source: Source, error: str) -> None:
    source.failure_streak = (source.failure_streak or 0) + 1
    source.last_error = (error or "")[:2000]
    threshold = int(get_param(db, "ingest.circuit_failures", 3) or 3)
    hours = int(get_param(db, "ingest.circuit_cooldown_hours", 6) or 6)
    if source.failure_streak >= threshold:
        _open_circuit(db, source, hours=hours, error=error)


def _open_circuit(db: Session, source: Source, *, hours: int, error: str) -> None:
    source.circuit_open_until = datetime.now(timezone.utc) + timedelta(hours=hours)
    source.last_error = (error or "")[:2000]
    db.add(source)


def _clear_circuit(source: Source) -> None:
    source.failure_streak = 0
    source.circuit_open_until = None
    source.last_error = ""


def _fail(db: Session, job: IngestJob, message: str, *, retry: bool) -> IngestJob:
    from . import scan_progress

    # Si el worker ya cerro el job por tiempo, este hilo no reescribe su desenlace.
    scan_progress.check_abort()
    job.message = message
    job.finished_at = datetime.now(timezone.utc)
    max_attempts = job.max_attempts or 3
    if retry and job.attempts < max_attempts:
        delay = min(2 ** (job.attempts - 1), 16)
        job.status = "pendiente"
        job.scheduled_for = datetime.now(timezone.utc) + timedelta(minutes=delay)
    else:
        job.status = "error"
    db.commit()
    db.refresh(job)
    return job


def _mirror_scrape_log(db: Session, source: Source, job: IngestJob) -> None:
    """La pantalla de vigilancia sigue leyendo scrape_logs; se replica el resultado."""
    db.add(
        ScrapeLog(
            source_id=source.id,
            status=job.status,
            items_found=job.items_found,
            items_new=job.items_new,
            message=f"[{job.connector}] {job.message}",
            triggered_by=job.triggered_by,
            started_at=job.started_at,
            finished_at=job.finished_at,
        )
    )
