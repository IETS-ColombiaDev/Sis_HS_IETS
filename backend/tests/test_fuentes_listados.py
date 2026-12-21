"""Fuentes con listados que entraban sin generar senales (FDA, Health Canada, PCORI, EMA)."""
from pathlib import Path

import httpx
import pytest

from app import link_matrix, scraper, source_matrix
from app.ingest import base

XLSX = Path(__file__).parent / "fixtures" / "matriz_fuentes_escaneo_eh.xlsx"
SUR = (
    "https://www.canada.ca/en/health-canada/services/drug-health-product-review-approval/"
    "submissions-under-review/new-drug-submissions-under-review.html"
)
PCORI_PAGE = (
    "https://www.pcori.org/implementation-evidence/emerging-topics-reports-and-horizon-scans/"
    "pcori-health-care-horizon-scanning-system"
)
TABLE = "<html><body>" + "<table id='tbl'><tr><th>Medicinal Ingredient(s)</th></tr>" + "<tr><td>Acoltremon</td></tr>" * 200 + "</table></body></html>"


# --------------------------------------------------------------------------- #
#  1. canada.ca: User-Agent honesto
# --------------------------------------------------------------------------- #
@pytest.fixture()
def akamai(monkeypatch):
    """Respuesta simulada de canada.ca: cuelga si el User-Agent dice Chrome, 200 si es honesto."""
    seen: list[str] = []

    def fake_tls_get(url, *, timeout, headers, params=None):
        agent = headers.get("User-Agent", "")
        seen.append(agent)
        if "Chrome" in agent:
            raise httpx.ReadTimeout("tarpit", request=httpx.Request("GET", url))
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content=TABLE.encode(), request=httpx.Request("GET", url))

    monkeypatch.setattr(base, "tls_get", fake_tls_get)
    monkeypatch.setattr(scraper.time, "sleep", lambda *_: None)
    return seen


def test_canada_ca_is_fetched_with_an_honest_user_agent(akamai):
    status, ctype, text, _raw = scraper._fetch_plain(SUR, timeout=5.0, retries=0)
    assert status == 200 and "html" in ctype and "Acoltremon" in text
    assert akamai == [scraper.HONEST_UA]  # un solo intento, sin esperar al de Chrome


def test_other_sites_keep_the_browser_headers(akamai):
    assert scraper.request_headers("https://www.fda.gov/x") is scraper.BROWSER_HEADERS
    assert scraper.request_headers("https://canada.ca/en.html")["User-Agent"] == scraper.HONEST_UA
    assert scraper.request_headers("https://notcanada.ca/x") is scraper.BROWSER_HEADERS
    # Un sitio que se comporta igual pero no esta en la lista sigue fallando como antes.
    status, *_ = scraper._fetch_plain("https://www.example.org/x", timeout=5.0, retries=0)
    assert status == 0 and "Chrome" in akamai[-1]


# --------------------------------------------------------------------------- #
#  2 y 3. Matriz por enlace
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def built():
    parsed = source_matrix.parse_workbook(XLSX)
    return {b["catalog_code"]: b for b in link_matrix.build_sources(parsed)}


def test_submissions_under_review_is_read_as_a_page_not_the_dpd(built):
    assert not any("submissions-under-review" in prefix for prefix, _ in link_matrix.API_RULES)
    src = built["EH-065"]  # pagina indice de Submissions Under Review, consulta activa
    assert src["connector"] == "html" and src["scrape_enabled"] is True
    assert "canada.ca" in src["url"] and "health-products.canada.ca" not in src["url"]
    assert not any(b["connector"] == "health_canada" for b in built.values())


def test_pcori_information_page_is_an_alias_of_the_api_source(built):
    page, api = built["EH-100"], built["EH-099"]
    assert api["connector"] == "pcori_hs" and api["scrape_enabled"] is True
    assert PCORI_PAGE in api["reference_urls"] and "EH-100" in api["catalog_note"]
    assert page["scrape_enabled"] is False and page["entry_urls"] == []
    assert page["scan_profile"]["web_search"] is False and "EH-099" in page["catalog_note"]
    # Una sola fuente ingiere PCORI.
    assert sum(1 for b in built.values() if b["scrape_enabled"] and "pcori" in b["url"]) == 1


def test_pcori_alias_holds_even_if_the_matrix_marks_the_page_active():
    parsed = source_matrix.parse_workbook(XLSX)
    for row in parsed["rows"]:
        if row["code"] == "EH-100":
            row["link_origin"] = link_matrix.ORIGIN_ACTIVE
    built = {b["catalog_code"]: b for b in link_matrix.build_sources(parsed)}
    assert built["EH-100"]["scrape_enabled"] is False and built["EH-100"]["entry_urls"] == []
    assert built["EH-099"]["connector"] == "pcori_hs"
