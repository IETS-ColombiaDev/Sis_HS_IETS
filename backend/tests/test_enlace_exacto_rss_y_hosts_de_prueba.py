"""La URL exacta de una senal es la de su noticia: ni el canal RSS ni un servidor de pruebas.

Casos reales: Abbott entra por su RSS de respaldo y las senales quedaban con la URL
del canal mas `#:~:text=`; Elevate Plus (Philips) quedo con `tst.usa.philips.com`.
Todo corre con HTML y RSS de ejemplo, sin red.
"""
from __future__ import annotations

import json

import pytest
from frente_b_support import api  # noqa: F401  (fixture)

from app import (
    ai_service, evidence_locator, link_hosts, link_resolver, official_routes, scraper, signal_links, web_search,
)
from app.models import Finding, Note, Source, Technology

FEED = "https://abbott.mediaroom.com/press-releases?pagetemplate=rss"
AMULET = "https://abbott.mediaroom.com/2026-12-01-Abbott-receives-FDA-approval-for-Amulet-360"
ULTREON = "https://abbott.mediaroom.com/2026-11-23-Abbott-launches-Ultreon-3-0-in-Brazil,-coronary-imaging"
RSS = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<rss version="2.0"><channel><title>Abbott MediaRoom</title><link>https://abbott.mediaroom.com/</link>
<item><title>Abbott receives FDA approval for next-generation Amulet™ 360 device to treat atrial fibrillation</title>
<link>{AMULET}</link><description></description><pubDate>Tue, 01 Dec 2026 09:00:00 -0500</pubDate>
<enclosure url="https://mma.example.com/logo.jpg" type="image/jpeg" /></item>
<item><title>Abbott launches Ultreon™ 3.0 in Brazil, AI-powered coronary imaging platform</title>
<link>{ULTREON}</link><description></description><pubDate>Mon, 23 Nov 2026 09:00:00 -0500</pubDate></item>
</channel></rss>"""

SOLUTIONS = "https://www.usa.philips.com/healthcare/solutions"
TST = "https://tst.usa.philips.com/healthcare/product/HC989/elevate-plus"
PUBLIC = "https://www.usa.philips.com/healthcare/product/HC989/elevate-plus"
PHILIPS_PAGE = f"""<html><head><title>Philips solutions</title></head><body><main>
<h2>New devices</h2><ul><li><a href="{TST}">Elevate Plus</a> ultrasound imaging device, FDA cleared</li></ul>
</main></body></html>"""


@pytest.fixture(autouse=True)
def _sin_red(monkeypatch, tmp_path):
    from app import link_matrix, source_matrix

    monkeypatch.setattr(link_matrix, "DATA_FILE", tmp_path / "sin_matriz_enlaces.json")
    source_matrix._cache = None
    monkeypatch.setattr(scraper, "_unreachable_until", {})
    monkeypatch.setattr(official_routes, "fetch", lambda url, timeout=25.0: (official_routes.NO_RESULTS, "", "", b""))
    monkeypatch.setattr(
        web_search, "search_for_source",
        lambda *a, **k: {"results": [], "steps": [], "queries": [], "query_origin": ""},
    )
    monkeypatch.setattr(signal_links, "_get", lambda url: pytest.fail(f"salio a la red: {url}"))
    yield
    source_matrix._cache = None


@pytest.fixture()
def abbott(api):  # noqa: F811
    return api.add_source(title="Abbott", url="https://www.abbott.com/", connector="html", connector_config={},
                          scan_profile={"web_search": False, "ocr": False, "max_pages": 1})


@pytest.fixture()
def philips(api):  # noqa: F811
    return api.add_source(title="Philips HealthTech", url=SOLUTIONS, connector="html", connector_config={},
                          scan_profile={"web_search": False, "ocr": False, "max_pages": 1})


def _fetch(pages):
    def fetch(url, timeout=None, retries=None):
        if url in pages:
            body = pages[url]
            return 200, "application/rss+xml" if body.startswith("<?xml") else "text/html", body, body.encode()
        return 403, "text/html", "", b""

    return fetch


def _scan(env, monkeypatch, sid, pages, ai_rows=None, items=None):
    """Captura real; la IA responde `ai_rows`, o los candidatos son `items`."""
    monkeypatch.setattr(scraper, "fetch_url", _fetch(pages))
    with monkeypatch.context() as m:
        if ai_rows is not None:
            m.setattr(ai_service, "web_assist_enabled", lambda: True)
            m.setattr(ai_service, "ocr_enabled", lambda: False)
            m.setattr(ai_service, "generate", lambda *a, **k: (json.dumps(ai_rows), "prueba"))
        if items is not None:
            m.setattr(scraper, "_enrich_with_ai", lambda *a, **k: [dict(i) for i in items])
        with env.db() as db:
            return scraper.scrape_source(db, db.get(Source, sid), triggered_by="test").message


def _item(name, url, **kw):
    return {"title": name, "technology": name, "technology_type": "dispositivo", "therapeutic_area": "",
            "summary": "", "url": url, "horizon": "", **kw}


def _stored(env, sid, name, url, *, status="nuevo", note=False, **kw):
    """Senal de una captura anterior, con su tecnologia en la bandeja."""
    with env.db() as db:
        finding = Finding(source_id=sid, title=name, technology=name, url=url, query_url=kw.pop("query_url", url),
                          content_hash=f"h-{name}", status=status, link_type="consulta", **kw)
        db.add(finding)
        db.flush()
        db.add(Technology(commercial_name=name, finding_id=finding.id, source_id=sid, url=url))
        if note:
            db.add(Note(entity_type="finding", entity_id=finding.id, content="Revisada por el equipo"))
        db.commit()
        return finding.id


def _get(env, fid):
    with env.db() as db:
        finding = db.get(Finding, fid)
        tech = db.query(Technology).filter(Technology.finding_id == fid).one()
        return finding.url, finding.link_type, tech.url, dict(finding.evidence or {})


# --------------------------------------------------------------------------- #
#  1. RSS: la URL es el <link> del <item>
# --------------------------------------------------------------------------- #
def test_ai_signals_from_the_rss_fallback_get_the_link_of_their_item(api, monkeypatch, abbott):  # noqa: F811
    message = _scan(api, monkeypatch, abbott, {FEED: RSS}, ai_rows=[
        {"title": "Amulet 360 para fibrilación auricular", "technology": "Amulet 360", "url": FEED,
         "evidencia": "FDA approval for next-generation Amulet™ 360 device"},
        # Sin cita y con la URL del canal: se reconoce por el nombre.
        {"title": "Ultreon 3.0 imagen coronaria", "technology": "Ultreon 3.0", "url": FEED},
    ])
    with api.db() as db:
        found = {f.technology: f for f in db.query(Finding).filter(Finding.source_id == abbott)}
        assert {n: f.url for n, f in found.items()} == {"Amulet 360": AMULET, "Ultreon 3.0": ULTREON}, message
        for f in found.values():
            assert f.query_url == FEED and f.link_type == "exacto"
            assert "pagetemplate=rss" not in f.link
            assert not (f.evidence or {}).get("locator_url")


def test_rules_without_ai_also_use_the_item_link(api, monkeypatch, abbott):  # noqa: F811
    _scan(api, monkeypatch, abbott, {FEED: RSS})
    with api.db() as db:
        urls = {f.url for f in db.query(Finding).filter(Finding.source_id == abbott)}
    assert urls and urls <= {AMULET, ULTREON}


def test_a_signal_without_its_item_stays_as_query_page_without_highlight(api, monkeypatch, abbott):  # noqa: F811
    _scan(api, monkeypatch, abbott, {FEED: RSS}, items=[_item("Navitor", FEED)])
    with api.db() as db:
        f = db.query(Finding).filter(Finding.source_id == abbott).one()
        assert (f.url, f.link_type) == (FEED, "consulta")
        assert f.link == FEED  # sin #:~:text=
        assert not f.evidence.get("locator_url")


def test_crawled_feed_is_cut_between_items_never_inside_a_link():
    items = "".join(f"<item><title>Device number {i}</title><link>https://x.example.org/news/{i:04d}</link></item>" for i in range(200))
    xml = f'<?xml version="1.0"?><rss version="2.0"><channel><title>c</title>{items}</channel></rss>'
    corpus = scraper.crawl_site("https://x.example.org/feed/", html=xml, max_pages=1, max_chars=1500, follow_links=False)["combined"]
    urls = [seg["url"] for seg in evidence_locator.segments(corpus, "")]
    assert len(corpus) <= 1500 and len(urls) > 5
    assert all(len(u) == len("https://x.example.org/news/0000") for u in urls)


def test_item_link_in_atom_guid_and_relative_forms():
    atom = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>c</title>
    <entry><title>Alpha device</title><link rel="self" href="https://x.example.org/api/1"/>
    <link rel="alternate" href="/news/alpha"/></entry></feed>"""
    assert scraper.feed_items(atom, "https://x.example.org/feed/")[0]["url"] == "https://x.example.org/news/alpha"
    rss = """<?xml version="1.0"?><rss version="2.0"><channel><title>c</title>
    <item><title>Beta device</title><guid>https://x.example.org/news/beta</guid></item>
    <item><title>Gamma device</title><guid isPermaLink="false">https://x.example.org/id/9</guid></item></channel></rss>"""
    assert [i["url"] for i in scraper.feed_items(rss)] == ["https://x.example.org/news/beta", ""]


def test_feed_match_does_not_guess():
    feed = link_resolver.Feed(FEED, RSS)
    assert feed.link_for("Amulet", "Amulet") == AMULET
    assert feed.link_for("Abbott", "Abbott") == ""  # el dueno del canal no distingue un item
    # Dos noticias que nombran igual el producto: sin nada que las distinga, no se elige.
    twice = RSS.replace("Abbott launches Ultreon™ 3.0 in Brazil, AI-powered coronary imaging platform",
                        "Abbott receives FDA approval for next-generation Amulet™ 360 device to treat atrial fibrillation")
    assert link_resolver.Feed(FEED, twice).link_for("Amulet 360", "Amulet 360") == ""


# --------------------------------------------------------------------------- #
#  2. Hosts de prueba
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("url,expected", [
    (TST, True), ("https://www.staging.ge.com/a", True), ("https://dev.minsalud.gov.co/a", True),
    ("https://qa.example.org:8443/a", True), ("https://test.example.co.uk/a", True),
    (PUBLIC, False), ("https://dev.to/a", False), ("https://www.test.com/a", False),
    ("https://qa.com.co/a", False), ("https://latest.example.org/test/dev", False), ("", False),
])
def test_test_hosts_are_recognized_by_subdomain(url, expected):
    assert link_hosts.is_test_url(url) is expected


def _public_host(monkeypatch, status):
    asked = []

    def check(url, *, retry=True):
        asked.append(url)
        return status, 200 if status == "ok" else 404, url

    monkeypatch.setattr(signal_links, "check_url", check)
    return asked


@pytest.mark.parametrize("status,expected,kind", [("ok", PUBLIC, "exacto"), ("caido", SOLUTIONS, "consulta")])
def test_elevate_plus_never_keeps_the_test_server(api, monkeypatch, philips, status, expected, kind):  # noqa: F811
    asked = _public_host(monkeypatch, status)
    _scan(api, monkeypatch, philips, {SOLUTIONS: PHILIPS_PAGE}, items=[_item("Elevate Plus", TST)])
    with api.db() as db:
        f = db.query(Finding).filter(Finding.source_id == philips).one()
        tech = db.query(Technology).filter(Technology.finding_id == f.id).one()
        assert (f.url, f.link_type, tech.url) == (expected, kind, expected)
        # La pagina consultada enlaza el servidor de pruebas: ubicar la senal no lo trae de vuelta.
        assert "tst." not in f.link + str((f.evidence or {}).get("locator_url"))
    assert asked[0] == PUBLIC


def test_public_check_is_remembered_and_a_silent_host_is_not_asked_again(monkeypatch):
    asked = _public_host(monkeypatch, "sin_respuesta")
    links = link_hosts.PublicLinks()
    for n in range(5):
        assert links.resolve(f"https://tst.usa.philips.com/p/{n}", SOLUTIONS) == SOLUTIONS
    assert len(asked) == 2  # www.usa.philips.com y usa.philips.com, una vez cada uno
    assert links.resolve(TST, "https://dev.philips.com/") == ""


# --------------------------------------------------------------------------- #
#  3. Lo ya guardado: se corrige en la siguiente captura, salvo lo trabajado
# --------------------------------------------------------------------------- #
def test_next_capture_fixes_stored_feed_links_and_leaves_team_work_alone(api, monkeypatch, abbott):  # noqa: F811
    old = _stored(api, abbott, "Amulet 360", FEED, evidence={"locator_url": f"{FEED}#:~:text=Amulet"})
    reviewed = _stored(api, abbott, "Ultreon 3.0", FEED, status="revisado")
    aged_out = _stored(api, abbott, "Navitor", FEED)
    # La captura propone la trabajada con el mismo titulo y su URL exacta: ni se cambia ni se duplica.
    message = _scan(api, monkeypatch, abbott, {FEED: RSS}, items=[_item("Ultreon 3.0", ULTREON)])
    url, kind, tech_url, evidence = _get(api, old)
    assert (url, kind, tech_url) == (AMULET, "exacto", AMULET), message
    assert evidence["previous_url"] == FEED and "locator_url" not in evidence
    assert _get(api, reviewed)[:3] == (FEED, "consulta", FEED)
    assert _get(api, aged_out)[0] == FEED  # su noticia ya no esta en el canal
    with api.db() as db:
        assert db.query(Finding).filter(Finding.source_id == abbott).count() == 3
    assert "1 con enlace corregido" in message


def test_next_capture_fixes_stored_test_hosts_and_leaves_team_work_alone(api, monkeypatch, philips):  # noqa: F811
    _public_host(monkeypatch, "ok")
    old = _stored(api, philips, "Elevate Plus", TST, query_url=SOLUTIONS)
    noted = _stored(api, philips, "Lumify", TST.replace("elevate-plus", "lumify"), query_url=SOLUTIONS, note=True)
    # No hace falta que la senal vuelva a salir en la captura.
    _scan(api, monkeypatch, philips, {SOLUTIONS: PHILIPS_PAGE}, items=[])
    assert _get(api, old)[:3] == (PUBLIC, "exacto", PUBLIC)
    assert _get(api, noted)[0] == TST.replace("elevate-plus", "lumify")


def test_worked_signal_is_not_relinked_by_title(api, monkeypatch, philips):  # noqa: F811
    fid = _stored(api, philips, "Elevate Plus", SOLUTIONS, note=True)
    _scan(api, monkeypatch, philips, {SOLUTIONS: PHILIPS_PAGE}, items=[_item("Elevate Plus", PUBLIC)])
    assert _get(api, fid)[0] == SOLUTIONS
    with api.db() as db:
        assert db.query(Finding).filter(Finding.source_id == philips).one().capture_count == 2


def test_a_signal_captured_by_the_system_counts_as_untouched(api, monkeypatch, philips):  # noqa: F811
    """La tipologia y la condicion que llena la captura no son trabajo del equipo (segun la bitacora)."""
    from app import audit

    audit.install_listeners()
    _public_host(monkeypatch, "ok")
    _scan(api, monkeypatch, philips, {SOLUTIONS: PHILIPS_PAGE}, items=[_item("Elevate Plus", PUBLIC)])
    with api.db() as db:  # como quedo guardada antes de esta correccion
        fid = db.query(Finding).filter(Finding.source_id == philips).one().id
        db.query(Finding).update({Finding.url: TST}, synchronize_session=False)
        db.query(Technology).update({Technology.url: TST}, synchronize_session=False)
        db.commit()
    for _ in range(2):  # la segunda captura ya no encuentra que corregir
        message = _scan(api, monkeypatch, philips, {SOLUTIONS: PHILIPS_PAGE}, items=[])
    assert _get(api, fid)[:3] == (PUBLIC, "exacto", PUBLIC)
    assert "enlace corregido" not in message


def test_connector_records_do_not_keep_test_hosts_either(api):  # noqa: F811
    from frente_b_support import fixture_record

    from app import ingest_service

    record = {**fixture_record("EXT-9", "Elevate Plus"), "url": TST}
    sid = api.add_source(url=SOLUTIONS, connector_config={"records": [record]})
    with api.db() as db:
        ingest_service.run_job(db, ingest_service.enqueue(db, [db.get(Source, sid)], triggered_by="test")[0].id)
        f = db.query(Finding).filter(Finding.source_id == sid).one()
        assert (f.url, f.link_type) == (SOLUTIONS, "consulta")
