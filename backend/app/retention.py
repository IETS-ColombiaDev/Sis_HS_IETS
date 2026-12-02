"""Limpieza de registros operativos viejos, para que la base no crezca sin límite.

Se borran solo registros de funcionamiento que ya no se consultan: corridas de
escaneo y trabajos de ingesta terminados, avisos ya leídos y corridas
programadas antiguas. Nunca se toca la bitácora (`audit_log`, inmutable), ni
señales, tecnologías, fuentes, expedientes o notas. Corre una vez al día junto
con el barrido de duplicados.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from .models import AlertEvent, IngestJob, ScheduledRun, ScrapeLog

log = logging.getLogger(__name__)

KEEP_DAYS = {"scrape_logs": 180, "ingest_jobs": 180, "alert_events": 180, "scheduled_runs": 365}
FINISHED_JOBS = ("ok", "parcial", "error", "cancelado")


def purge(db: Session, now: datetime | None = None) -> dict[str, int]:
    """Borra lo vencido y devuelve cuántas filas salieron de cada tabla."""
    now = now or datetime.now(timezone.utc)

    def cutoff(table: str) -> datetime:
        return now - timedelta(days=KEEP_DAYS[table])

    removed = {
        "scrape_logs": db.query(ScrapeLog).filter(ScrapeLog.started_at < cutoff("scrape_logs")).delete(synchronize_session=False),
        "ingest_jobs": db.query(IngestJob)
        .filter(IngestJob.status.in_(FINISHED_JOBS), IngestJob.created_at < cutoff("ingest_jobs"))
        .delete(synchronize_session=False),
        "alert_events": db.query(AlertEvent)
        .filter(AlertEvent.read_at.isnot(None), AlertEvent.created_at < cutoff("alert_events"))
        .delete(synchronize_session=False),
        "scheduled_runs": db.query(ScheduledRun)
        .filter(ScheduledRun.status != "en_curso", ScheduledRun.started_at < cutoff("scheduled_runs"))
        .delete(synchronize_session=False),
    }
    db.commit()
    if any(removed.values()):
        log.info("Limpieza de registros operativos: %s", removed)
    return removed
