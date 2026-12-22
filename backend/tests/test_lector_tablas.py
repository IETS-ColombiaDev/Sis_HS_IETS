"""D-04: lector de tablas HTML y de archivos XLSX/CSV publicados por las fuentes.

Todo corre sin red con los extractos de `tests/fixtures/tablas`:

- `fda_breakthrough.html`: tabla de dispositivos de FDA Breakthrough Devices
  (fechas mm/dd/aaaa, una tabla de criterios que no es listado y un pie de pagina).
- `canada_sur.html`: tabla SUR de Health Canada con filas repetidas, filas viejas,
  una fila sin nombre y una fila de total que no nombra un producto.
- `ema_medicamentos_encabezado_fila15.xlsx`: tabla de la EMA con los encabezados
  en la fila 15, columnas vacias al final, uso veterinario, retirados y genericos.
- `dispositivos_preambulo.csv`: CSV con dos filas de portada antes del encabezado.
- `ema_listado.html`: pagina con un enlace por mes (el nombre del archivo cambia).

La fecha de referencia es el 21/12/2026: con `since_days` = 365 el corte es el 21/12/2025.
"""
from __future__ import annotations

import io
from datetime import date
from pathlib import Path

import httpx
import pytest
from frente_b_support import api  # noqa: F401  (fixture)
from sqlalchemy import event

from app import scraper, source_profile, table_reader
from app.ingest import base, ema, file_feed
from app.models import Finding, IngestJob, RawRecord, Source, Technology

FIXTURES = Path(__file__).parent / "fixtures" / "tablas"
TODAY = date(2026, 12, 21)
FDA_URL = "https://www.fda.example.gov/medical-devices/breakthrough-devices-program"
SUR_URL = "https://www.canada.example.ca/en/health-canada/submissions-under-review/supplemental.html"
EMA_PAGE = "https://www.ema.example.eu/en/medicines/download-medicine-data"


def _text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@pytest.fixture(autouse=True)
def _fecha_fija(monkeypatch):
    monkeypatch.setattr(table_reader, "_today", lambda: TODAY)


@pytest.fixture(autouse=True)
def _sin_matriz_empaquetada(monkeypatch, tmp_path):
    from app import link_matrix, source_matrix

    monkeypatch.setattr(link_matrix, "DATA_FILE", tmp_path / "sin_matriz_enlaces.json")
    source_matrix._cache = None
    yield
    source_matrix._cache = None


# --------------------------------------------------------------------------- #
#  Encabezados, columnas y fechas
# --------------------------------------------------------------------------- #
def test_map_columns_reconoce_las_tres_fuentes():
    fda = table_reader.map_columns(["Manufacturer", "Trade Name", "Marketing Submission Number", "Marketing Submission Decision Date"])
    assert fda["name"] == 1 and fda["manufacturer"] == 0 and fda["date"] == [3]

    sur = table_reader.map_columns([
        "Medicinal Ingredient(s)", "Therapeutic Area", "Year, Month Submission was Accepted into Review",
        "Company Name (available for submissions accepted into review on or after October 1, 2018)",
        "Submission 'Class' (if applicable) (available for submissions accepted into review on or after October 1, 2018)",
    ])
    assert sur["name"] == 0 and sur["area"] == 1 and sur["manufacturer"] == 3
    # La columna de empresa nombra "accepted into review" pero no es fecha: la descartan sus valores.
    assert 2 in sur["date"]

    ema_cols = table_reader.map_columns([
        "Category", "Name of medicine", "EMA product number", "International non-proprietary name (INN) / common name",
        "European Commission decision date", "Opinion adopted date", "Marketing authorisation date", "Last updated date",
        "Marketing authorisation developer / applicant / holder", "Therapeutic indication",
    ])
    assert ema_cols["name"] == 1  # no el numero de producto ni la DCI
    assert ema_cols["manufacturer"] == 8 and ema_cols["indication"] == 9
    # Solo fechas de novedad: ni la decision de la Comision (cambia con cada variacion) ni la de actualizacion.
    assert ema_cols["date"] == [5, 6]


def test_columnas_forzadas_desde_el_catalogo():
    cols = table_reader.map_columns(["Codigo", "Producto", "Nombre comercial"], {"name_column": "Producto"})
    assert cols["name"] == 1
    assert table_reader.map_columns(["a", "b", "c"], {"name_column": 2})["name"] == 2


def test_parse_date_formatos_y_dia_primero():
    assert table_reader.parse_date("2026-08") == date(2026, 8, 1)
    assert table_reader.parse_date("06/26/2026") == date(2026, 6, 26)  # FDA: mm/dd
    assert table_reader.parse_date("25/09/2024") == date(2024, 9, 25)  # EMA: dd/mm
    assert table_reader.parse_date("03/04/2026", dayfirst=True) == date(2026, 4, 3)
    assert table_reader.parse_date("Jan 5, 2026") == date(2026, 1, 5)
    assert table_reader.parse_date("5 de marzo de 2026") == date(2026, 3, 5)
    assert table_reader.parse_date("20261130") == date(2026, 11, 30)
    assert table_reader.parse_date("Not applicable") is None


def test_detecta_encabezados_en_la_fila_15_del_xlsx():
    cfg = table_reader.normalize_config(None)
    headers, rows = file_feed.read_table(
        io.BytesIO(_bytes("ema_medicamentos_encabezado_fila15.xlsx")), "", {}, cfg, name_hint="medicines.xlsx"
    )
    assert headers[:2] == ["Category", "Name of medicine"]
    assert len(headers) == 15  # sin las columnas vacias del final
    assert rows[0][1] == "Ambelvist"


def test_detecta_encabezados_despues_de_la_portada_del_csv():
    headers, rows = file_feed.read_table(
        io.BytesIO(_bytes("dispositivos_preambulo.csv")), "text/csv", {}, table_reader.normalize_config(None)
    )
    assert headers == ["Device name", "Manufacturer", "Approval date", "Indication"]
    assert rows[0][0] == "CardioMEMS HF System"


def test_header_row_forzado():
    rows = [["x", "y"], ["Producto", "Fecha"], ["Alfamab", "2026-11-01"]]
    assert table_reader.detect_header_row(rows, {"header_row": 2}) == 1


# --------------------------------------------------------------------------- #
#  Tablas HTML
# --------------------------------------------------------------------------- #
def test_fda_cada_fila_es_un_candidato_ordenado_por_fecha():
    items, stats = table_reader.html_table_items(_text("fda_breakthrough.html"), FDA_URL)
    names = [i["title"] for i in items]
    # Solo la tabla de dispositivos: ni la de criterios ni la del pie.
    assert stats["tables"] == 1 and stats["rows"] == 9
    assert names == [
        "Dexcom G8 Continuous Glucose Monitoring System",
        "PHAST INSTRUMENT AND PHAST BLOOD CULTURE GRAM-NEGATIVE PANEL",
        "UNEEG EPISIGHT SYSTEM",
        "Hugo RAS System",
        "TriClip G5 Transcatheter Tricuspid Valve Repair System",
        "SAPIEN M3 TRANSCATHETER MITRAL VALVE REPLACEMENT SYSTEM",
    ]
    hugo = items[3]
    assert hugo["url"].endswith("DEN250012.pdf")  # enlace de la celda del nombre
    assert items[0]["url"] == FDA_URL  # sin enlace propio: la pagina
    assert hugo["published_date"] == "2026-03-15"
    assert "Fabricante: Medtronic, Inc." in hugo["summary"]
    assert hugo["raw_content"].startswith("Fila de la tabla: Manufacturer: Medtronic, Inc. | Trade Name: Hugo RAS System")


def test_filas_mas_antiguas_que_since_days_no_entran():
    html = _text("fda_breakthrough.html")
    items, stats = table_reader.html_table_items(html, FDA_URL, {"since_days": 365})
    names = {i["title"] for i in items}
    # 20/12/2025 queda a un dia del corte (21/12/2025); 22/12/2025 entra.
    assert "Stentrode Brain-Computer Interface" not in names
    assert "SAPIEN M3 TRANSCATHETER MITRAL VALVE REPLACEMENT SYSTEM" in names
    assert "Cala Trio" not in names and "FARAPULSE PULSED FIELD ABLATION SYSTEM" not in names
    assert stats["old"] == 3

    # La antiguedad es configurable por fuente: con 30 dias no queda ninguna, con 0 entran todas.
    assert table_reader.html_table_items(html, FDA_URL, {"since_days": 30})[0] == []
    assert len(table_reader.html_table_items(html, FDA_URL, {"since_days": 0})[0]) == 9


def test_un_mes_sin_dia_cuenta_hasta_fin_de_mes():
    items, _ = table_reader.html_table_items(_text("canada_sur.html"), SUR_URL, {"since_days": 365})
    tirzepatide = next(i for i in items if i["title"] == "Tirzepatide")
    assert tirzepatide["published_date"] == "2026-02-01"  # la fila mas reciente de las dos


def test_canada_filas_repetidas_se_juntan_en_una():
    items, stats = table_reader.html_table_items(_text("canada_sur.html"), SUR_URL)
    names = [i["title"] for i in items]
    assert names.count("Pembrolizumab") + names.count("PEMBROLIZUMAB") == 1
    assert names.count("Pirtobrutinib") == 1 and names.count("Belzutifan") == 1
    assert stats["repeated"] == 5
    assert stats["old"] == 2  # Adalimumab 2024-09 y Ustekinumab 2025-06
    assert stats["unnamed"] == 2  # la fila sin ingrediente y la fila de total
    pirto = next(i for i in items if i["title"] == "Pirtobrutinib")
    assert pirto["published_date"] == "2026-09-01"  # queda la mas reciente
    assert "Fila repetida:" in pirto["raw_content"]
    assert pirto["therapeutic_area"] == "Antineoplastic agents"


def test_tope_max_rows_corta_lo_mas_antiguo():
    items, stats = table_reader.html_table_items(_text("fda_breakthrough.html"), FDA_URL, {"max_rows": 2})
    assert [i["published_date"] for i in items] == ["2026-09-02", "2026-06-26"]
    assert stats["cut"] == 4


def test_tabla_desactivada_en_la_fuente():
    assert table_reader.html_table_items(_text("fda_breakthrough.html"), FDA_URL, {"enabled": False})[0] == []


def test_perfil_de_fuente_trae_since_days_365_por_defecto():
    profile = source_profile.normalize_profile({})
    assert profile["table"]["since_days"] == 365 and profile["table"]["max_rows"] == 150
    assert source_profile.normalize_profile({"table": {"since_days": 90}})["table"]["since_days"] == 90
    assert source_profile.normalize_profile({"table": {"max_rows": 5000}})["table"]["max_rows"] == table_reader.MAX_ROWS_CAP


# --------------------------------------------------------------------------- #
#  Escaneo HTML de punta a punta
# --------------------------------------------------------------------------- #
def _serve(monkeypatch, pages: dict[str, str]):
    def fake_fetch(url, timeout=None, retries=None):
        html = pages.get(url, "")
        return (200 if html else 404), "text/html", html, html.encode()

    monkeypatch.setattr(scraper, "fetch_url", fake_fetch)


def _scan(api, sid):
    with api.db() as db:
        return scraper.scrape_source(db, db.get(Source, sid), triggered_by="test")


PROFILE = {"web_search": False, "ocr": False, "ai": False, "crawl": False, "follow_links": False, "max_pages": 1}


def test_escaneo_guarda_cada_fila_y_no_repite_en_la_segunda_corrida(api, monkeypatch):
    _serve(monkeypatch, {SUR_URL: _text("canada_sur.html")})
    sid = api.add_source(title="Health Canada SUR", url=SUR_URL, connector="html", connector_config={}, scan_profile=PROFILE)
    log = _scan(api, sid)
    assert log.status != "error"
    with api.db() as db:
        rows = db.query(Finding).filter(Finding.source_id == sid).all()
        names = sorted(f.technology for f in rows)
        assert names == ["Belzutifan", "Pembrolizumab", "Pirtobrutinib", "Ritonavir", "Tirzepatide"]
        # La fila de total no nombra un producto: no entra.
        assert not any("Total" in f.title for f in rows)
        belzu = next(f for f in rows if f.technology == "Belzutifan")
        assert belzu.published_date == "2026-09-01"
        assert "Merck Canada Inc" in belzu.raw_content and belzu.url == SUR_URL
        assert db.query(Technology).filter(Technology.source_id == sid).count() == 5

    _scan(api, sid)
    with api.db() as db:
        rows = db.query(Finding).filter(Finding.source_id == sid).all()
        assert len(rows) == 5
        assert all((f.capture_count or 1) >= 2 for f in rows)


def test_fila_de_tabla_y_senal_existente_de_otro_enlace_son_la_misma(api, monkeypatch):
    other = api.add_source(title="Health Canada resumen", url="https://www.canada.example.ca/en/sur.html",
                           connector="html", connector_config={}, scan_profile=PROFILE)
    with api.db() as db:
        db.add(Finding(source_id=other, title="Belzutifan", technology="Belzutifan", url="https://www.canada.example.ca/x",
                       content_hash="h-belzu", name_key="belzutifan", status="nuevo"))
        db.commit()
    _serve(monkeypatch, {SUR_URL: _text("canada_sur.html")})
    sid = api.add_source(title="Health Canada SUR", url=SUR_URL, connector="html", connector_config={}, scan_profile=PROFILE)
    _scan(api, sid)
    with api.db() as db:
        assert db.query(Finding).filter(Finding.name_key == "belzutifan").count() == 1
        assert db.query(Finding).filter(Finding.source_id == sid).count() == 4


def test_las_filas_no_pasan_una_por_una_por_la_ia(api, monkeypatch):
    """Con la IA activa, las filas de la tabla se conservan sin llamarla por fila."""
    calls = []

    def fake_enrich(findings, **kwargs):
        calls.append(kwargs)
        keep = kwargs.get("keep_heuristic")
        return [f for f in findings if keep and keep(f)]

    monkeypatch.setattr(scraper, "_enrich_with_ai", fake_enrich)
    _serve(monkeypatch, {FDA_URL: _text("fda_breakthrough.html")})
    sid = api.add_source(title="FDA BDP", url=FDA_URL, connector="html", connector_config={},
                         scan_profile={**PROFILE, "ai": True, "table": {"technology_type": "dispositivo"}})
    _scan(api, sid)
    assert len(calls) == 1  # una sola llamada para toda la pagina
    with api.db() as db:
        rows = db.query(Finding).filter(Finding.source_id == sid).all()
        assert len(rows) == 6 and all(f.technology_type == "dispositivo" for f in rows)


def _count_finding_selects(api):
    counter = {"n": 0}

    def before(conn, cursor, statement, params, context, executemany):
        sql = statement.lower()
        if sql.lstrip().startswith("select") and "from findings" in sql:
            counter["n"] += 1

    return counter, before


def test_huellas_y_nombres_en_una_sola_consulta_no_una_por_fila(api, monkeypatch):
    rows = "".join(
        f"<tr><td>Molecula{i:03d}mab</td><td>Oncology</td><td>2026-{(i % 11) + 1:02d}</td><td>Pharma {i}</td><td>-</td></tr>"
        for i in range(120)
    )
    html = (
        "<html><body><table><tr><th>Medicinal Ingredient(s)</th><th>Therapeutic Area</th>"
        "<th>Year, Month Submission was Accepted into Review</th><th>Company Name</th><th>Class</th></tr>"
        f"{rows}</table></body></html>"
    )
    _serve(monkeypatch, {SUR_URL: html})
    sid = api.add_source(title="SUR grande", url=SUR_URL, connector="html", connector_config={}, scan_profile=PROFILE)
    counter, before = _count_finding_selects(api)
    engine = api.Session.kw["bind"]
    event.listen(engine, "before_cursor_execute", before)
    try:
        _scan(api, sid)
    finally:
        event.remove(engine, "before_cursor_execute", before)
    with api.db() as db:
        assert db.query(Finding).filter(Finding.source_id == sid).count() == 120
    assert counter["n"] < 15, counter  # constante: no crece con las 120 filas


# --------------------------------------------------------------------------- #
#  Archivos: enlace mas reciente, streaming y conectores
# --------------------------------------------------------------------------- #
def test_latest_link_toma_el_archivo_del_ultimo_mes():
    url = file_feed.latest_link(EMA_PAGE, r"medicines-output-medicines-report.*\.xlsx", html=_text("ema_listado.html"))
    assert url == "https://www.ema.example.eu/en/documents/report/medicines-output-medicines-report-2026-11_en.xlsx"


def test_latest_link_sin_fechas_toma_el_primero():
    html = '<a href="/a/listado_b.csv">B</a><a href="/a/listado_a.csv">A</a><a href="/a/otro.pdf">x</a>'
    assert file_feed.latest_link("https://x.example.org/p", r"listado_.*\.csv", html=html) == "https://x.example.org/a/listado_b.csv"


def _mock_client(monkeypatch, handler):
    monkeypatch.setattr(base, "_http_client", lambda url, timeout, headers: httpx.Client(
        transport=httpx.MockTransport(handler), headers=headers, follow_redirects=True, timeout=timeout))


def test_stream_bytes_usa_user_agent_honesto_y_respeta_el_tope(monkeypatch):
    seen = {}

    def handler(request):
        seen["ua"] = request.headers.get("user-agent")
        return httpx.Response(200, content=b"x" * 5000, headers={"content-type": "text/csv"})

    _mock_client(monkeypatch, handler)
    spool, ctype, final = base.stream_bytes("https://files.example.org/a.csv", max_bytes=10_000)
    with spool:
        assert spool.read() == b"x" * 5000
    assert seen["ua"] == base.HONEST_UA == scraper.HONEST_UA == "iets-horizon-scanning/1.0"
    assert ctype == "text/csv" and final == "https://files.example.org/a.csv"
    with pytest.raises(base.DownloadTooLarge):
        base.stream_bytes("https://files.example.org/a.csv", max_bytes=1000)


def _serve_files(monkeypatch, files: dict[str, bytes], content_types: dict[str, str] | None = None):
    content_types = content_types or {}
    requested = []

    def handler(request):
        url = str(request.url)
        requested.append((url, request.headers.get("user-agent")))
        if url not in files:
            return httpx.Response(404)
        return httpx.Response(200, content=files[url], headers={"content-type": content_types.get(url, "application/octet-stream")})

    _mock_client(monkeypatch, handler)
    return requested


LATEST_XLSX = "https://www.ema.example.eu/en/documents/report/medicines-output-medicines-report-2026-11_en.xlsx"


def test_file_feed_busca_el_ultimo_archivo_y_lee_el_xlsx(monkeypatch):
    requested = _serve_files(monkeypatch, {
        EMA_PAGE: _text("ema_listado.html").encode(),
        LATEST_XLSX: _bytes("ema_medicamentos_encabezado_fila15.xlsx"),
    }, {EMA_PAGE: "text/html"})
    result = file_feed.FileFeedConnector().fetch(config={
        "listing_url": EMA_PAGE,
        "latest_link_pattern": r"medicines-output-medicines-report.*\.xlsx",
        "table": {"filters": [{"column": "Category", "in": ["Human"]}, {"column": "Medicine status", "not_in": ["Withdrawn"]}]},
    })
    assert result.endpoint == LATEST_XLSX
    assert [r.title for r in result.records] == ["Ambelvist", "Lipfendra", "Secorzio", "Genericum"]
    amb = result.records[0]
    assert amb.manufacturer == "Ambel Pharma GmbH"
    assert amb.published_date == "2026-12-10"
    assert amb.url.startswith("https://www.ema.europa.eu/en/medicines/human/EPAR/ambelvist")
    assert "2 más antiguas que 365 días" in result.message and "1 repetidas" in result.message
    assert all(ua == base.HONEST_UA for _url, ua in requested)


def test_file_feed_csv_con_portada(monkeypatch):
    url = "https://files.example.org/dispositivos.csv"
    _serve_files(monkeypatch, {url: _bytes("dispositivos_preambulo.csv")}, {url: "text/csv"})
    result = file_feed.FileFeedConnector().fetch(config={"download_url": url, "table": {"technology_type": "dispositivo"}})
    titles = [r.title for r in result.records]
    assert titles[0] == "CardioMEMS HF System" and titles.count("CardioMEMS HF System") == 1
    assert "Old Stent XR" not in titles  # 2023: fuera de since_days
    assert result.records[0].technology_type == "dispositivo"


def test_ema_conector_lee_el_xlsx_del_mes(monkeypatch):
    _serve_files(monkeypatch, {
        EMA_PAGE: _text("ema_listado.html").encode(),
        LATEST_XLSX: _bytes("ema_medicamentos_encabezado_fila15.xlsx"),
    }, {EMA_PAGE: "text/html"})
    result = ema.EmaConnector().fetch(config={
        "listing_url": EMA_PAGE,
        "latest_link_pattern": r"medicines-output-medicines-report.*\.xlsx",
    })
    # Uso humano, vigente, no generico y con un hito en el ultimo ano; Ambelvist una sola vez.
    assert [r.title for r in result.records] == ["Ambelvist", "Lipfendra", "Secorzio"]
    assert result.records[0].inn_name == "ambelvistamab"
    assert result.records[0].indication == "Treatment of adult relapsed follicular lymphoma"
    assert "2 con último hito anterior a 365 días" in result.message


def _run_file_job(api, sid):
    from app import ingest_service

    with api.db() as db:
        source = db.get(Source, sid)
        job = IngestJob(source_id=sid, connector=source.connector, status="ejecutando", triggered_by="test")
        db.add(job)
        db.flush()
        out = ingest_service._run_adapter(db, source, job, source.connector)
        db.commit()
        return out


def test_conector_de_archivo_filtra_nombres_y_desduplica_por_lote(api, monkeypatch):
    url = "https://files.example.org/dispositivos.csv"
    _serve_files(monkeypatch, {url: _bytes("dispositivos_preambulo.csv")}, {url: "text/csv"})
    sid = api.add_source(title="Dispositivos", url=url, connector="file_feed", connector_config={"download_url": url},
                         scan_profile={"table": {"technology_type": "dispositivo"}})
    # Otro enlace de la misma organizacion ya tiene Eversense 365: no se crea de nuevo.
    other = api.add_source(title="Dispositivos noticias", url="https://files.example.org/noticias", connector="html",
                           connector_config={})
    with api.db() as db:
        db.add(Finding(source_id=other, title="Eversense 365", technology="Eversense 365", url="https://files.example.org/n/1",
                       content_hash="h-ever", name_key="eversense 365", status="nuevo"))
        db.commit()

    found, new, message, _partial = _run_file_job(api, sid)
    assert found == 3 and new == 1  # CardioMEMS; Eversense ya existia; el panorama no es un nombre
    assert "1 fila(s) sin nombre" in message
    with api.db() as db:
        assert [f.technology for f in db.query(Finding).filter(Finding.source_id == sid)] == ["CardioMEMS HF System"]
        ever = db.query(Finding).filter(Finding.name_key == "eversense 365").one()
        assert ever.capture_count == 2
        assert db.query(RawRecord).filter(RawRecord.source_id == sid).count() == 2

    # Segunda corrida: nada nuevo.
    assert _run_file_job(api, sid)[1] == 0
    with api.db() as db:
        assert db.query(Finding).filter(Finding.source_id == sid).count() == 1


def test_conector_de_archivo_since_days_por_fuente(api, monkeypatch):
    url = "https://files.example.org/dispositivos.csv"
    _serve_files(monkeypatch, {url: _bytes("dispositivos_preambulo.csv")}, {url: "text/csv"})
    sid = api.add_source(title="Dispositivos", url=url, connector="file_feed", connector_config={"download_url": url},
                         scan_profile={"table": {"since_days": 60}})
    _run_file_job(api, sid)
    with api.db() as db:
        # Solo CardioMEMS (20/11/2026) cae en los ultimos 60 dias.
        assert [f.technology for f in db.query(Finding).filter(Finding.source_id == sid)] == ["CardioMEMS HF System"]


def test_conector_de_archivo_consultas_constantes(api, monkeypatch):
    lines = ["Device name;Manufacturer;Approval date"] + [f"Device{i:03d} X{i};Maker {i};2026-10-{(i % 28) + 1:02d}" for i in range(150)]
    url = "https://files.example.org/grande.csv"
    _serve_files(monkeypatch, {url: "\n".join(lines).encode()}, {url: "text/csv"})
    sid = api.add_source(title="Grande", url=url, connector="file_feed", connector_config={"download_url": url})
    counter, before = _count_finding_selects(api)
    engine = api.Session.kw["bind"]
    event.listen(engine, "before_cursor_execute", before)
    try:
        found, new, _m, _p = _run_file_job(api, sid)
    finally:
        event.remove(engine, "before_cursor_execute", before)
    assert found == 150 and new == 150
    assert counter["n"] < 15, counter


def test_tope_por_corrida_pagina_por_fecha_en_html(api, monkeypatch):
    """`max_rows` limita las senales nuevas: la corrida siguiente toma las siguientes mas recientes."""
    _serve(monkeypatch, {FDA_URL: _text("fda_breakthrough.html")})
    sid = api.add_source(title="FDA BDP", url=FDA_URL, connector="html", connector_config={},
                         scan_profile={**PROFILE, "table": {"max_rows": 4}})
    first = _scan(api, sid)
    assert "2 filas de tabla más antiguas quedan para la próxima corrida" in first.message
    with api.db() as db:
        dates = sorted(f.published_date for f in db.query(Finding).filter(Finding.source_id == sid))
        assert dates == ["2026-03-15", "2026-06-11", "2026-06-26", "2026-09-02"]
    _scan(api, sid)
    with api.db() as db:
        dates = sorted(f.published_date for f in db.query(Finding).filter(Finding.source_id == sid))
        assert dates[:2] == ["2025-12-22", "2026-01-30"] and len(dates) == 6


def test_tope_por_corrida_pagina_por_fecha_en_archivo(api, monkeypatch):
    lines = ["Device name;Manufacturer;Approval date"] + [f"Device{i:03d} X{i};Maker {i};2026-{(i % 12) + 1:02d}-10" for i in range(12)]
    url = "https://files.example.org/doce.csv"
    _serve_files(monkeypatch, {url: "\n".join(lines).encode()}, {url: "text/csv"})
    sid = api.add_source(title="Doce", url=url, connector="file_feed", connector_config={"download_url": url},
                         scan_profile={"table": {"max_rows": 5, "since_days": 0}})
    # El cupo de la ingesta (50 por corrida) manda si es mayor que max_rows.
    from app import ingest_service

    monkeypatch.setattr(ingest_service, "get_param", lambda db, key, default=None: 1 if key == "ingest.max_records_per_run" else default)
    _found, new, message, _p = _run_file_job(api, sid)
    assert new == 5 and "7 fila(s) más antiguas quedan para la próxima corrida" in message
    with api.db() as db:
        first = sorted(f.published_date for f in db.query(Finding).filter(Finding.source_id == sid))
        assert first[0] == "2026-08-10"  # las cinco mas recientes: agosto a diciembre
    assert _run_file_job(api, sid)[1] == 5
    assert _run_file_job(api, sid)[1] == 2
    assert _run_file_job(api, sid)[1] == 0


def test_filtro_de_nombres_en_celdas_de_la_columna_de_producto():
    """D-03 sigue aplicando a las filas; la celda de nombre en minuscula no es una frase generica."""
    from app.scraper import name_noise_reason

    for name in ("Insulin efsitora alfa", "Cilastatin sodium, imipenem, relebactam", "Aminolevulinic acid hydrochloride"):
        assert name_noise_reason(name) == "frase_generica"  # como titulo suelto se sigue reteniendo
        assert name_noise_reason(name, from_table=True) == ""
    assert name_noise_reason("Equipos medicos con habilitacion de inteligencia artificial", from_table=True) == "frase_generica"
    assert name_noise_reason("Imperial Regulatory Readiness Level framework", from_table=True) != ""
