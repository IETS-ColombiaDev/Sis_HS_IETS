"""Rutas oficiales alternas para las fuentes que bloquean al servidor (análisis del 09/12/2026)."""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import ingest_service, official_routes, scan_progress, scraper
from app.database import Base
from app.models import Finding, Source

STUDY = {
    "protocolSection": {
        "identificationModule": {"nctId": "NCT01234567", "briefTitle": "A Study of Telisotuzumab in Colorectal Cancer"},
        "statusModule": {"overallStatus": "RECRUITING", "lastUpdatePostDateStruct": {"date": "2026-12-01"}},
        "designModule": {"phases": ["PHASE3"]},
        "conditionsModule": {"conditions": ["Colorectal Cancer"]},
        "armsInterventionsModule": {"interventions": [
            {"type": "DRUG", "name": "Telisotuzumab adizutecan"},
            {"type": "DRUG", "name": "Placebo"},
        ]},
        "sponsorCollaboratorsModule": {"leadSponsor": {"name": "AbbVie"}},
    }
}
DEVICE = {"device_name": "BD Alaris Infusion Pump", "applicant": "Becton Dickinson", "k_number": "K261234",
          "decision_date": "2026-11-20", "decision_description": "Substantially Equivalent", "product_code": "FRN"}


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine, autoflush=False)()
    yield session
    session.close()


@pytest.mark.parametrize(
    "url, kind, value",
    [
        ("https://www.abbvie.com/our-science/pipeline.html", "lead", "AbbVie"),
        ("https://www.bayer.com/en/pharma/development-pipeline", "lead", "Bayer"),
        ("https://www.lilly.com/discovery/clinical-development-pipeline", "lead", "Eli Lilly and Company"),
        ("https://www.investor.jnj.com/pipeline/development-pipeline/default.aspx", "lead", "Janssen"),
        ("https://medicines.abbott.com/", "lead", "Abbott"),
        ("https://www.bd.com/es-es/our-products", "510k", "Becton Dickinson"),
        ("https://www.anzctr.org.au/", "pais", "Australia OR New Zealand"),
        ("https://ctri.nic.in/Clinicaltrials/advancesearchmain.php", "pais", "India"),
        ("https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfPMA/pma.cfm", "pma", ""),
    ],
)
def test_each_blocked_source_has_an_official_route_that_round_trips(url, kind, value):
    urls = official_routes.official_urls(url)
    assert urls, url
    assert all(official_routes.is_official_route(u) for u in urls)
    route = official_routes._route_of(urls[0])
    assert (route.kind, route.value) == (kind, value)


def test_sources_that_answer_do_not_get_a_registry_route():
    assert official_routes.official_urls("https://www.pfizer.com/science/drug-product-pipeline") == []
    # El buscador De Novo comparte carpeta con el PMA, pero no es el PMA.
    assert official_routes.official_urls("https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfPMN/denovo.cfm") == []
    assert not official_routes.is_official_route("https://api.fda.gov/")
    assert not official_routes.is_official_route("https://clinicaltrials.gov/api/v2/studies")


def test_a_trial_reads_as_the_technology_not_the_protocol():
    item = official_routes.trial_item(STUDY)
    assert item["title"].startswith("Telisotuzumab adizutecan · Colorectal Cancer (Fase III)")
    assert "Placebo" not in item["title"]
    assert item["link"] == "https://clinicaltrials.gov/study/NCT01234567"
    assert "Patrocinador: AbbVie" in item["summary"]


def test_a_device_clearance_names_device_number_and_maker():
    item = official_routes.device_item(DEVICE, "device/510k", "https://fda.test/K261234")
    assert item["title"] == "BD Alaris Infusion Pump (510(k) K261234)"
    assert "Fabricante: Becton Dickinson" in item["summary"]


def test_fallbacks_try_the_registry_before_rss_newsroom_and_google_news():
    src = Source(title="BD", url="https://www.bd.com/en-us/about-bd/innovation-at-bd", language="en")
    urls = scraper.fallback_urls(src, [])
    labels = [scraper.access_route(src, u, []) for u in urls]
    assert labels[:3] == ["registro_oficial", "registro_oficial", "sala_prensa"]
    assert labels[-1] == "google_news"
    mdn = Source(title="MDN", url="https://www.medicaldevice-network.com/sector/medical-devices/", language="en")
    assert scraper.access_route(mdn, scraper.fallback_urls(mdn, [])[0], []) == "rss_oficial"


def test_a_blocked_pipeline_is_read_from_clinicaltrials(db, monkeypatch):
    scan_progress.clear()
    src = Source(title="AbbVie · Listado de medicamentos", url="https://www.abbvie.com/our-science/pipeline.html",
                 connector="html", scrape_enabled=True, access_level="D", category="Fabricantes de I+D", language="en")
    db.add(src)
    db.commit()
    feed = official_routes._rss("ClinicalTrials.gov", "x", [official_routes.trial_item(STUDY)])
    calls = []

    def official(url, timeout=25.0):
        calls.append(url)
        return 200, "application/rss+xml", feed, feed.encode()

    monkeypatch.setattr(scraper, "fetch_url", lambda url, timeout=None, retries=None: (403, "text/html", "", b""))
    monkeypatch.setattr(official_routes, "fetch", official)
    monkeypatch.setattr(scraper, "_enrich_with_ai", lambda data, **kw: data)

    job = ingest_service.run_job(db, ingest_service.enqueue(db, [src], triggered_by="test")[0].id)
    state = scan_progress.get(src.id)
    assert calls and calls[0].startswith("https://clinicaltrials.gov/search?lead=AbbVie")
    assert state["accessed"] is True and state["access_via"] == "registro_oficial", job.message
    found = db.query(Finding).filter(Finding.source_id == src.id).all()
    assert any(f.url == "https://clinicaltrials.gov/study/NCT01234567" for f in found)


def test_an_empty_registry_hands_over_to_the_official_rss(db, monkeypatch):
    """Abbott no tiene ensayos recientes como «Abbott»: sigue su sala de prensa (RSS oficial)."""
    scan_progress.clear()
    src = Source(title="Abbott · Informacion de medicamentos", url="https://medicines.abbott.com/",
                 connector="html", scrape_enabled=True, access_level="D", category="Fabricantes de I+D", language="en")
    db.add(src)
    db.commit()
    rss = ('<?xml version="1.0"?><rss version="2.0"><channel><title>Abbott</title>'
           "<item><title>Abbott receives FDA approval for new FreeStyle Libre glucose sensor</title>"
           "<link>https://abbott.mediaroom.com/1</link><description>device approval</description></item></channel></rss>")

    def fetch(url, timeout=None, retries=None):
        if "mediaroom" in url:
            return 200, "application/rss+xml", rss, rss.encode()
        return 403, "text/html", "", b""

    monkeypatch.setattr(scraper, "fetch_url", fetch)
    monkeypatch.setattr(official_routes, "fetch", lambda url, timeout=25.0: (official_routes.NO_RESULTS, "", "", b""))
    monkeypatch.setattr(scraper, "_enrich_with_ai", lambda data, **kw: data)
    monkeypatch.setattr(scraper, "_add_search_snippets", lambda db, source, profile, context, crawl: crawl)

    ingest_service.run_job(db, ingest_service.enqueue(db, [src], triggered_by="test")[0].id)
    state = scan_progress.get(src.id)
    assert state["access_via"] == "rss_oficial"
    routes = [a["route"] for a in state["access_attempts"]]
    assert "registro_oficial" in routes and routes.index("registro_oficial") < routes.index("rss_oficial")


def test_cda_amc_reports_are_read_from_pubmed():
    from app import access_routes

    index = access_routes.journal_index_url("https://www.cda-amc.ca/find-reports")
    assert index and access_routes.is_journal_index(index)
    src = Source(title="CDA-AMC", url="https://www.cda-amc.ca/find-reports", language="en")
    assert scraper.access_route(src, index, []) == "indice_pubmed"
