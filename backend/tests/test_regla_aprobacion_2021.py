"""D-07: fecha de aprobacion y descarte sugerido si es anterior a 2021 (R-08).

R-08 sigue en estado Propuesta: el sistema sugiere el descarte en la bandeja,
no descarta. Caso del piloto: OraQuick ADVANCE (aprobado en 2004).
"""
from datetime import date

import pytest
from frente_b_support import api  # noqa: F401  (fixture)

from app import discard_rules, scraper
from app.models import Finding, Source, Technology


@pytest.fixture(autouse=True)
def _sin_matriz_empaquetada(monkeypatch, tmp_path):
    from app import link_matrix, source_matrix

    monkeypatch.setattr(link_matrix, "DATA_FILE", tmp_path / "sin_matriz_enlaces.json")
    source_matrix._cache = None
    yield
    source_matrix._cache = None


def _info(text):
    return discard_rules.approval_info(texts=[text])


@pytest.mark.parametrize(
    "text,year,exact",
    [
        ("OraQuick ADVANCE Rapid HIV-1/2 Antibody Test. Approval Date: 03/26/2004.", 2004, "2004-03-26"),
        ("On March 26, 2004 the FDA approved OraQuick ADVANCE.", 2004, "2004-03-26"),
        ("In 2016, the FDA approved the Amplatzer occluder.", 2016, ""),
        ("Decision Date: 2016-10-05", 2016, "2016-10-05"),
        ("Sevoflurano, aprobado en 1995 para anestesia general.", 1995, ""),
        ("Fue aprobado por la FDA el 26 de marzo de 2004.", 2004, "2004-03-26"),
        ("FDA approved Drug X on June 3, 2024.", 2024, "2024-06-03"),
    ],
)
def test_reads_the_approval_date_from_the_text(text, year, exact):
    info = _info(text)
    assert info["latest_year"] == year
    assert info["approvals"][0]["date"] == exact


@pytest.mark.parametrize(
    "text",
    [
        "The company is seeking FDA approval, expected in 2019.",
        "Submitted for approval in 2018.",
        "Solicitud de aprobación presentada en 2019.",
        "Phase II results presented in 2018.",  # un anio sin aprobacion
        "P200049 ABBOTT MEDICAL Amplatzer Amulet Cardiovascular 08/14/2021",  # listado sin la palabra
    ],
)
def test_ignores_dates_that_are_not_an_approval(text):
    assert _info(text) is None


def test_old_approval_suggests_discard_with_the_rule():
    suggestion = discard_rules.approval_suggestion(_info("On March 26, 2004 the FDA approved OraQuick ADVANCE."))
    assert suggestion["reason"] == "Tecnología no nueva"
    assert suggestion["rule"] == "R-08" and suggestion["rule_state"] == "Propuesta"
    assert suggestion["year"] == 2004 and suggestion["agencies"] == ["FDA"]
    assert "2004" in suggestion["note"]


def test_recent_or_new_indication_does_not_suggest_discard():
    assert discard_rules.approval_suggestion(_info("FDA approved Drug X on June 3, 2024.")) is None
    assert discard_rules.approval_suggestion(_info("Approved in 2021 for adults.")) is None
    # Una aprobacion vieja y otra reciente (nueva indicacion): la senal puede servir.
    both = _info("El dispositivo fue aprobado por la FDA en marzo de 2004 y en 2024 se aprobó una nueva indicación.")
    assert [a["year"] for a in both["approvals"]] == [2004, 2024]
    assert discard_rules.approval_suggestion(both) is None


def test_connector_dates_count_too():
    info = discard_rules.approval_info(texts=[], fda_date=date(2016, 10, 5))
    assert discard_rules.approval_suggestion(info)["year"] == 2016
    assert discard_rules.approval_info(texts=[]) is None


def _scan(api, monkeypatch, sid, items):
    page = "<html><body><h2>Approvals</h2></body></html>"
    monkeypatch.setattr(scraper, "fetch_url", lambda url, timeout=None, retries=None: (200, "text/html", page, page.encode()))
    monkeypatch.setattr(scraper, "_enrich_with_ai", lambda *a, **k: [dict(i) for i in items])
    with api.db() as db:
        scraper.scrape_source(db, db.get(Source, sid), triggered_by="test")


def _item(name, url, summary):
    return {"title": name, "technology": name, "technology_type": "dispositivo", "therapeutic_area": "HIV",
            "summary": summary, "url": url, "horizon": ""}


def _source(api, org):
    return api.add_source(url=f"https://www.{org}.example.com", connector="html", connector_config={},
                          scan_profile={"web_search": False, "ocr": False, "max_pages": 1})


def test_oraquick_arrives_with_suggested_discard_and_stays_in_the_inbox(api, monkeypatch):
    sid = _source(api, "fda")
    _scan(api, monkeypatch, sid, [
        _item("OraQuick ADVANCE Rapid HIV-1/2 Antibody Test", "https://www.fda.example.com/oraquick",
              "Rapid HIV test. Approval Date: 03/26/2004. Added labeling claim for oral fluid."),
        _item("Lenacapavir twice-yearly", "https://www.fda.example.com/yeztugo",
              "FDA approved lenacapavir for PrEP on June 18, 2025."),
    ])
    with api.db() as db:
        techs = {t.commercial_name: t for t in db.query(Technology).filter(Technology.source_id == sid)}
        oraquick = techs["OraQuick ADVANCE Rapid HIV-1/2 Antibody Test"]
        # No descarta: queda en la bandeja con la sugerencia.
        assert oraquick.status == "capturada_no_asignada"
        assert oraquick.discard_suggestion["reason"] == "Tecnología no nueva"
        assert oraquick.approval_info["latest_year"] == 2004
        assert techs["Lenacapavir twice-yearly"].discard_suggestion is None
        oraquick_id = oraquick.id

    items = api.get("/api/technologies/staging").json()
    shown = next(i for i in items if i["id"] == oraquick_id)
    assert shown["discard_suggestion"]["rule"] == "R-08"
    assert shown["approval_info"]["approvals"][0]["date"] == "2004-03-26"


def test_fda_date_from_the_text_fills_the_empty_field(api, monkeypatch):
    sid = _source(api, "fda2")
    _scan(api, monkeypatch, sid, [
        _item("Amplatzer PFO Occluder", "https://www.fda2.example.com/pfo",
              "On October 28, 2016 the FDA approved the Amplatzer PFO Occluder."),
    ])
    with api.db() as db:
        tech = db.query(Technology).filter(Technology.source_id == sid).one()
        assert tech.fda_approval_date == date(2016, 10, 28)
        assert tech.discard_suggestion["agencies"] == ["FDA"]


def test_editing_the_approval_date_recalculates_the_suggestion(api, monkeypatch):
    sid = _source(api, "edit")
    _scan(api, monkeypatch, sid, [_item("Device Z", "https://www.edit.example.com/z", "A new device.")])
    with api.db() as db:
        tech_id = db.query(Technology).filter(Technology.source_id == sid).one().id
    assert api.get(f"/api/technologies/{tech_id}").json()["discard_suggestion"] is None

    out = api.put(f"/api/technologies/{tech_id}", json={"fda_approval_date": "2012-05-01"}).json()
    assert out["discard_suggestion"]["year"] == 2012

    out = api.put(f"/api/technologies/{tech_id}", json={"fda_approval_date": "2023-05-01"}).json()
    assert out["discard_suggestion"] is None


def test_reprocess_fills_the_suggestion_of_what_is_already_in_the_inbox(api, monkeypatch):
    sid = _source(api, "old")
    _scan(api, monkeypatch, sid, [_item("Sevoflurano", "https://www.old.example.com/s", "Anestésico inhalado.")])
    with api.db() as db:
        tech = db.query(Technology).filter(Technology.source_id == sid).one()
        finding = db.get(Finding, tech.finding_id)
        # Como si la senal hubiera entrado antes de D-07, con el texto ya corregido.
        finding.summary = "Anestésico inhalado, aprobado en 1995."
        tech.discard_suggestion = None
        tech.approval_info = None
        db.commit()
        tech_id = tech.id

    preview = api.post("/api/ingest/reprocess", params={"target": "descarte_sugerido"}).json()
    assert any(c["technology_id"] == tech_id for c in preview[0]["changes"])
    with api.db() as db:
        assert db.get(Technology, tech_id).discard_suggestion is None  # la vista previa no escribe

    api.post("/api/ingest/reprocess", params={"target": "descarte_sugerido", "apply": True})
    with api.db() as db:
        assert db.get(Technology, tech_id).discard_suggestion["year"] == 1995
