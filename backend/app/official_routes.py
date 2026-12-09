"""Rutas oficiales alternas: el mismo contenido de una fuente, leído desde un registro público.

Varias fuentes de la matriz bloquean la lectura automática desde el servidor
(cortafuegos anti-robot de farmacéuticas y medtech, sitios de gobierno que no
responden a centros de datos). Lo que esas páginas muestran también se publica
en registros oficiales hechos para consulta automática:

- **ClinicalTrials.gov (API v2)**: el pipeline de un fabricante son sus ensayos
  como patrocinador principal; los registros nacionales (ANZCTR, CTRI) se
  aproximan con los ensayos que tienen sede en ese país.
- **openFDA**: las autorizaciones 510(k) y PMA de dispositivos, por fabricante,
  y el buscador PMA completo.

Cada ruta tiene una dirección que una persona puede abrir (la búsqueda en
clinicaltrials.gov o la consulta de openFDA) y se descarga por la API, que se
convierte en un canal RSS: así sigue el mismo camino que el índice de PubMed.
Ninguna función lanza: si una ruta falla devuelve estado 0, y si responde sin
nada reciente devuelve 204; en ambos casos el rastreador sigue con la siguiente.
"""
from __future__ import annotations

import html as html_lib
import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta
from urllib.parse import parse_qs, quote, quote_plus, urlencode, urlparse

log = logging.getLogger(__name__)

CT_SEARCH = "https://clinicaltrials.gov/search"
CT_API = "https://clinicaltrials.gov/api/v2/studies"
OPENFDA = "https://api.fda.gov/device/"
MAX_ITEMS = 40
NO_RESULTS = 204
# Ventana de los ensayos actualizados y de las decisiones de FDA que se leen.
TRIAL_DAYS = 180
DEVICE_DAYS = 365

PHASE_LABEL = {"PHASE2": "Fase II", "PHASE3": "Fase III", "PHASE4": "Fase IV", "PHASE1": "Fase I", "EARLY_PHASE1": "Fase I temprana"}


@dataclass(frozen=True)
class Route:
    kind: str  # "lead" (patrocinador), "pais" (sede del ensayo), "510k" o "pma"
    value: str = ""  # patrocinador, país o fabricante
    label: str = ""


# Dominio (o dominio + inicio de ruta) -> rutas oficiales, en orden de preferencia.
# Los más específicos van primero.
ROUTES: dict[str, tuple[Route, ...]] = {
    "accessdata.fda.gov/scripts/cdrh/cfdocs/cfpma": (Route("pma", "", "Aprobaciones PMA recientes (openFDA)"),),
    "medicines.abbott.com": (Route("lead", "Abbott", "Ensayos de Abbott en ClinicalTrials.gov"),),
    "abbvie.com": (Route("lead", "AbbVie", "Ensayos de AbbVie en ClinicalTrials.gov"),),
    "bayer.com": (Route("lead", "Bayer", "Ensayos de Bayer en ClinicalTrials.gov"),),
    "lilly.com": (Route("lead", "Eli Lilly and Company", "Ensayos de Lilly en ClinicalTrials.gov"),),
    "jnj.com": (Route("lead", "Janssen", "Ensayos de Janssen (J&J) en ClinicalTrials.gov"),),
    "bd.com": (
        Route("510k", "Becton Dickinson", "Autorizaciones 510(k) de BD (openFDA)"),
        Route("lead", "Becton, Dickinson and Company", "Ensayos de BD en ClinicalTrials.gov"),
    ),
    # Aproximación: ensayos con sede en el país registrados en ClinicalTrials.gov.
    "anzctr.org.au": (Route("pais", "Australia OR New Zealand", "Ensayos con sede en Australia o Nueva Zelanda (ClinicalTrials.gov)"),),
    "ctri.nic.in": (Route("pais", "India", "Ensayos con sede en India (ClinicalTrials.gov)"),),
}


def _host_path(url: str) -> str:
    parts = urlparse(url or "")
    host = (parts.hostname or "").lower().removeprefix("www.")
    return f"{host}{(parts.path or '').lower()}"


def routes_for(url: str) -> tuple[Route, ...]:
    target = _host_path(url)
    host = target.split("/", 1)[0]
    for key, routes in ROUTES.items():
        if "/" in key:
            if target.startswith(key):
                return routes
        elif host == key or host.endswith("." + key):
            return routes
    return ()


def route_url(route: Route) -> str:
    """Dirección legible por una persona que identifica la ruta."""
    if route.kind == "lead":
        return f"{CT_SEARCH}?{urlencode({'lead': route.value, 'aggFilters': 'phase:2 3 4'})}"
    if route.kind == "pais":
        return f"{CT_SEARCH}?{urlencode({'locStr': route.value, 'aggFilters': 'phase:2 3 4'})}"
    if route.kind == "510k":
        term = quote_plus('applicant:"' + route.value + '"')
        return f"{OPENFDA}510k.json?search={term}&sort=decision_date:desc&limit={MAX_ITEMS}"
    if route.kind == "pma":
        return f"{OPENFDA}pma.json?search=_exists_:trade_name&sort=decision_date:desc&limit={MAX_ITEMS}"
    return ""


def official_urls(url: str) -> list[str]:
    return [u for u in (route_url(r) for r in routes_for(url)) if u]


def is_official_route(url: str) -> bool:
    url = url or ""
    if url.startswith(CT_SEARCH + "?") and ("lead=" in url or "locStr=" in url):
        return True
    return url.startswith(OPENFDA) and ".json?search=" in url


def _route_of(url: str) -> Route | None:
    query = parse_qs(urlparse(url).query)
    if url.startswith(CT_SEARCH):
        if query.get("lead"):
            return Route("lead", query["lead"][0])
        if query.get("locStr"):
            return Route("pais", query["locStr"][0])
        return None
    if url.startswith(OPENFDA + "510k"):
        match = re.search(r'applicant:"([^"]+)"', (query.get("search") or [""])[0])
        return Route("510k", match.group(1)) if match else None
    if url.startswith(OPENFDA + "pma"):
        return Route("pma")
    return None


def fetch(url: str, timeout: float = 25.0) -> tuple[int, str, str, bytes]:
    """Canal RSS con lo publicado en el registro oficial. (estado, tipo, texto, bytes)."""
    route = _route_of(url)
    if route is None:
        return 0, "", "", b""
    try:
        if route.kind in ("lead", "pais"):
            status, items = _trials(route, timeout)
        else:
            status, items = _devices(route, timeout)
    except Exception as exc:  # noqa: BLE001 - una ruta que falla no tumba la vigilancia
        log.info("Ruta oficial sin respuesta (%s): %s", url[:120], type(exc).__name__)
        return 0, "", "", b""
    if status != 200:
        return status, "", "", b""
    if not items:
        # 204: el registro respondio sin nada reciente. El rastreador pasa a la ruta siguiente.
        return NO_RESULTS, "", "", b""
    feed = _rss(_title(route), url, items)
    return 200, "application/rss+xml", feed, feed.encode("utf-8")


def _title(route: Route) -> str:
    return {
        "lead": f"ClinicalTrials.gov · patrocinador {route.value}",
        "pais": f"ClinicalTrials.gov · ensayos con sede en {route.value}",
        "510k": f"openFDA · 510(k) de {route.value}",
        "pma": "openFDA · aprobaciones PMA",
    }.get(route.kind, "Registro oficial")


def _trials(route: Route, timeout: float) -> tuple[int, list[dict]]:
    import httpx

    since = (date.today() - timedelta(days=TRIAL_DAYS)).isoformat()
    params = {
        "pageSize": MAX_ITEMS,
        "sort": "LastUpdatePostDate:desc",
        "filter.advanced": f"AREA[Phase](PHASE2 OR PHASE3 OR PHASE4) AND AREA[LastUpdatePostDate]RANGE[{since},MAX]",
    }
    params["query.lead" if route.kind == "lead" else "query.locn"] = route.value
    # El cortafuegos de ClinicalTrials.gov rechaza User-Agent desconocidos: va el del cliente.
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        resp = client.get(CT_API, params=params)
    if resp.status_code != 200:
        return resp.status_code, []
    items = []
    for study in resp.json().get("studies") or []:
        item = trial_item(study)
        if item:
            items.append(item)
    return 200, items


def trial_item(study: dict) -> dict | None:
    """Un ensayo como item de canal: el titulo nombra la intervencion, no el protocolo."""
    proto = study.get("protocolSection") or {}
    ident = proto.get("identificationModule") or {}
    nct = (ident.get("nctId") or "").strip()
    if not nct:
        return None
    status = proto.get("statusModule") or {}
    design = proto.get("designModule") or {}
    arms = proto.get("armsInterventionsModule") or {}
    conds = (proto.get("conditionsModule") or {}).get("conditions") or []
    sponsor = ((proto.get("sponsorCollaboratorsModule") or {}).get("leadSponsor") or {}).get("name") or ""
    interventions = [
        i.get("name", "").strip()
        for i in arms.get("interventions") or []
        if i.get("name") and (i.get("type") or "").upper() not in ("PROCEDURE", "BEHAVIORAL", "OTHER")
        and not re.search(r"placebo|standard of care|best supportive", i.get("name", ""), re.I)
    ]
    phases = ", ".join(PHASE_LABEL.get(p, p) for p in design.get("phases") or [])
    brief = (ident.get("briefTitle") or "").strip()
    head = " + ".join(dict.fromkeys(interventions[:3])) or brief
    cond = ", ".join(conds[:2])
    title = f"{head} · {cond}" if cond and head != brief else head
    if phases:
        title += f" ({phases})"
    summary = " · ".join(
        part
        for part in (
            brief if head != brief else "",
            f"Condición: {', '.join(conds[:5])}" if conds else "",
            f"Intervención: {', '.join(interventions[:5])}" if interventions else "",
            f"Fase: {phases}" if phases else "",
            f"Estado: {status.get('overallStatus', '')}" if status.get("overallStatus") else "",
            f"Patrocinador: {sponsor}" if sponsor else "",
            f"Registro: {nct}",
        )
        if part
    )
    when = (status.get("lastUpdatePostDateStruct") or {}).get("date") or ""
    return {"title": title[:400], "link": f"https://clinicaltrials.gov/study/{nct}", "summary": summary[:1500], "date": when}


def _devices(route: Route, timeout: float) -> tuple[int, list[dict]]:
    import httpx

    since = (date.today() - timedelta(days=DEVICE_DAYS)).strftime("%Y%m%d")
    until = date.today().strftime("%Y%m%d")
    window = f"decision_date:[{since}+TO+{until}]"
    if route.kind == "510k":
        dataset = "device/510k"
        search = f"applicant:%22{quote(route.value)}%22+AND+{window}"
    else:
        dataset = "device/pma"
        search = f"_exists_:trade_name+AND+{window}"
    # openFDA no acepta el '+' codificado: la consulta va armada a mano.
    endpoint = f"https://api.fda.gov/{dataset}.json?search={search}&sort=decision_date:desc&limit={MAX_ITEMS}"
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        resp = client.get(endpoint)
    if resp.status_code == 404:  # openFDA responde 404 cuando no hay resultados
        return 200, []
    if resp.status_code != 200:
        return resp.status_code, []
    from .ingest.fda import device_url

    items = []
    for row in resp.json().get("results") or []:
        item = device_item(row, dataset, device_url(row, dataset))
        if item:
            items.append(item)
    return 200, items


def device_item(row: dict, dataset: str, link: str) -> dict | None:
    name = (row.get("trade_name") or row.get("device_name") or "").strip()
    if not name:
        return None
    number = (row.get("k_number") or row.get("pma_number") or "").strip()
    supplement = (row.get("supplement_number") or "").strip()
    if supplement:
        number = f"{number}/{supplement}"
    kind = "510(k)" if "510k" in dataset else "PMA"
    generic = (row.get("generic_name") or "").strip()
    applicant = (row.get("applicant") or "").strip()
    title = f"{name} · {generic}" if generic and generic.lower() != name.lower() else name
    title += f" ({kind} {number})" if number else f" ({kind})"
    raw_date = (row.get("decision_date") or "").strip()
    summary = " · ".join(
        part
        for part in (
            f"Autorización {kind} de la FDA",
            f"Fabricante: {applicant}" if applicant else "",
            f"Decisión: {row.get('decision_description') or row.get('decision_code') or ''}".rstrip(": "),
            f"Código de producto: {row.get('product_code')}" if row.get("product_code") else "",
            f"Motivo: {row.get('ao_statement')}" if row.get("ao_statement") else "",
        )
        if part and not part.endswith("Decisión")
    )
    return {"title": title[:400], "link": link, "summary": summary[:1500], "date": raw_date}


def _rss(title: str, link: str, items: list[dict]) -> str:
    esc = html_lib.escape
    body = "".join(
        f"<item><title>{esc(i['title'])}</title><link>{esc(i['link'])}</link>"
        f"<description>{esc(i['summary'])}</description><pubDate>{esc(i['date'])}</pubDate></item>"
        for i in items
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
        f"<title>{esc(title)}</title><link>{esc(link)}</link>{body}</channel></rss>"
    )
