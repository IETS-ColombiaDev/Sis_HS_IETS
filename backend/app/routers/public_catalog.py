"""Vista publica de transparencia y fichas (RF17 capa publica, RF18)."""
from __future__ import annotations

import csv
import io
import time
from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from .. import public_site, strategy_service
from ..config import settings
from ..database import get_db
from ..strategy_service import StrategyRuleError
from ..schemas import PublicFicheListItem, PublicFicheOut, PublicStatsOut
from .submissions import _client_ip

router = APIRouter(prefix="/api/public", tags=["public-catalog"])

# Tope por IP para el buscador publico. Vive en memoria: protege el listado, no un DDoS.
_hits: dict[str, list[float]] = defaultdict(list)
WINDOW = 60.0
# Abrir el buscador hace tres consultas; el tope deja navegar con holgura a una persona.
MAX_HITS = 90
# Las descargas son mas costosas: tope propio.
MAX_EXPORTS = 10
MAX_TRACKED_IPS = 5000
# Los agregados cambian poco: el navegador y el proxy pueden guardarlos un momento.
CACHE_SECONDS = 60


def _rate_limit(request: Request, bucket: str = "", limit: int | None = None) -> None:
    """Tope por persona. Detras del proxy se usa la IP real, no la del proxy."""
    limit = MAX_HITS if limit is None else limit
    key = f"{bucket}:{_client_ip(request)}"
    now = time.monotonic()
    recent = [t for t in _hits[key] if now - t < WINDOW]
    if len(recent) >= limit:
        _hits[key] = recent
        wait = max(1, int(WINDOW - (now - recent[0])) + 1)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Demasiadas consultas desde esta dirección. Intente de nuevo en un minuto.",
            headers={"Retry-After": str(wait)},
        )
    recent.append(now)
    _hits[key] = recent
    if len(_hits) > MAX_TRACKED_IPS:
        for stale in [k for k, v in _hits.items() if not v or now - v[-1] >= WINDOW]:
            _hits.pop(stale, None)


def _require_page(db: Session, key: str) -> None:
    """Una página apagada desde el panel no responde: ni la pantalla ni su API."""
    if not public_site.page_enabled(db, key):
        raise HTTPException(status_code=404, detail="Esta página pública no está disponible en este momento.")


@router.get("/site")
def site(response: Response, db: Session = Depends(get_db)):
    """Qué páginas públicas están encendidas, sus textos, los campos y el logo. Sin datos internos."""
    response.headers["Cache-Control"] = "no-cache"
    return public_site.public_view(db)


def _cacheable(response: Response) -> None:
    response.headers["Cache-Control"] = f"public, max-age={CACHE_SECONDS}"


def _check_filters(phase: str, sort: str) -> None:
    if phase and phase not in strategy_service.PUBLIC_PHASE_LABELS:
        raise HTTPException(status_code=422, detail="Fase no reconocida.")
    if sort not in strategy_service.PUBLIC_SORTS:
        raise HTTPException(status_code=422, detail="Orden no reconocido.")


@router.get("/strategy/stats", response_model=PublicStatsOut)
def public_stats(request: Request, response: Response, db: Session = Depends(get_db)):
    _rate_limit(request)
    _require_page(db, "transparencia")
    data = strategy_service.public_stats(db)
    if "budget" in data or "comparators" in data:
        raise HTTPException(status_code=500, detail="la vista pública no puede filtrar modelaciones")
    _cacheable(response)
    return PublicStatsOut(**data)


@router.get("/technologies", response_model=list[PublicFicheListItem])
def search_fiches(
    request: Request,
    response: Response,
    q: str = Query("", max_length=80),
    cluster_id: int | None = Query(default=None),
    tech_type_id: int | None = Query(default=None),
    phase: str = Query("", max_length=20),
    year: int | None = Query(default=None, ge=2000, le=2100),
    sort: str = Query("recientes", max_length=20),
    limit: int = Query(50, ge=1, le=50),
    offset: int = Query(0, ge=0, le=100000),
    db: Session = Depends(get_db),
):
    """Buscador avanzado de expedientes publicos (RF18). El total va en `X-Total-Count`."""
    _rate_limit(request)
    _require_page(db, "expedientes")
    _check_filters(phase, sort)
    items, total = strategy_service.search_public_fiches(
        db, q=q, cluster_id=cluster_id, tech_type_id=tech_type_id, phase=phase, year=year,
        sort=sort, limit=limit, offset=offset,
    )
    response.headers["X-Total-Count"] = str(total)
    response.headers["Access-Control-Expose-Headers"] = "X-Total-Count"
    return [PublicFicheListItem(**item) for item in items]


@router.get("/technologies/filters")
def fiche_filters(request: Request, response: Response, db: Session = Depends(get_db)):
    """Opciones de filtro con al menos una ficha publica (cluster, tipologia, fase, ano)."""
    _rate_limit(request)
    _require_page(db, "expedientes")
    _cacheable(response)
    return strategy_service.public_fiche_filters(db)


@router.get("/technologies/export")
def export_catalog(
    request: Request,
    q: str = Query("", max_length=80),
    cluster_id: int | None = Query(default=None),
    tech_type_id: int | None = Query(default=None),
    phase: str = Query("", max_length=20),
    year: int | None = Query(default=None, ge=2000, le=2100),
    sort: str = Query("recientes", max_length=20),
    db: Session = Depends(get_db),
):
    """El catalogo publico (con los filtros aplicados) en CSV: datos abiertos, sin campos restringidos."""
    _rate_limit(request, "export", MAX_EXPORTS)
    _require_page(db, "expedientes")
    _check_filters(phase, sort)
    base = (settings.public_base_url or str(request.base_url)).rstrip("/")
    rows = strategy_service.public_export_rows(
        db, base, q=q, cluster_id=cluster_id, tech_type_id=tech_type_id, phase=phase, year=year, sort=sort
    )
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\n")
    writer.writerow(strategy_service.PUBLIC_EXPORT_HEADERS)
    for row in rows:
        writer.writerow([strategy_service._csv_cell(value) for value in row])
    return Response(
        content=("﻿" + buf.getvalue()).encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="expedientes_publicos_iets.csv"'},
    )


def _fiche(db: Session, technology_id: int) -> dict:
    """La ficha con solo los campos que el panel dejó publicar."""
    data = strategy_service.public_fiche(db, technology_id)
    data["body"] = public_site.filter_fiche_body(db, data.get("body") or {})
    data["field_labels"] = {key: label for key, label in (data.get("field_labels") or {}).items() if key in data["body"]}
    # Con el buscador apagado, la ficha no enlaza a otras.
    if not public_site.page_enabled(db, "expedientes"):
        data["related"] = []
    return data


@router.get("/technologies/{technology_id}", response_model=PublicFicheOut)
def get_fiche(technology_id: int, request: Request, db: Session = Depends(get_db)):
    _rate_limit(request)
    _require_page(db, "ficha")
    try:
        return PublicFicheOut(**_fiche(db, technology_id))
    except StrategyRuleError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/technologies/{technology_id}/export")
def export_fiche(technology_id: int, request: Request, format: str = "html", db: Session = Depends(get_db)):
    _rate_limit(request, "export", MAX_EXPORTS)
    _require_page(db, "ficha")
    try:
        data = _fiche(db, technology_id)
    except StrategyRuleError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    html = strategy_service.render_public_fiche_html(data)
    if format == "pdf":
        from ..pdf_export import pdf_response

        return pdf_response(html, f"ficha-publica-{technology_id}.pdf", data.get("title") or "Ficha pública")
    return Response(
        content=html,
        media_type="text/html; charset=utf-8",
        headers={"Content-Disposition": f'inline; filename="ficha-publica-{technology_id}.html"'},
    )
