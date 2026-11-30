"""Páginas públicas administrables: encendido, textos, campos, logo y enlaces, aplicados en el servidor."""
from __future__ import annotations

import datetime as dt

import pytest
from frente_b_support import api  # noqa: F401  (fixture)

from app import public_site
from app.models import AuditLog, Cycle, EvaluationDoc, Technology
from app.routers import public_catalog, submissions

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
P = "/api/config/public-site"


@pytest.fixture(autouse=True)
def _limits():
    public_catalog._hits.clear()
    submissions._hits.clear()
    yield
    public_catalog._hits.clear()
    submissions._hits.clear()


def _fiche(api):  # noqa: F811
    with api.db() as db:
        today = dt.date.today()
        cycle = Cycle(code="C-PUB", year=today.year, opened_on=today, data_cutoff_on=today, bulletin_due_on=today, status="cerrado_consolidado")
        tech = Technology(commercial_name="Genocor", inn_name="genocorgene", status="publicada", indication="Insuficiencia cardiaca")
        db.add_all([cycle, tech])
        db.flush()
        db.add(EvaluationDoc(
            cycle_id=cycle.id, technology_id=tech.id, title="Genocor", status="publicado", confidential=False,
            published_at=dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc),
            body={"health_condition": "Condición", "mechanism": "Mecanismo", "narrative": "Narrativa", "comparators_sgsss": "Reservado"},
        ))
        db.commit()
        return tech.id


def _submission(**extra):
    return {
        "commercial_name": "Postulada", "indication": "Indicación propuesta", "evidence_links": ["https://ejemplo.org/estudio"],
        "submitter_email": "persona@ejemplo.org", "coi_accepted": True, **extra,
    }


def test_the_panel_lists_every_page_with_its_link_and_what_can_be_configured(api):  # noqa: F811
    data = api.get(P).json()

    pages = {p["key"]: p for p in data["pages"]}
    assert set(pages) == {"expedientes", "ficha", "transparencia", "postular", "revisar"}
    assert pages["expedientes"]["url"].endswith("/expedientes") and pages["expedientes"]["shareable"] is True
    assert pages["revisar"]["can_disable"] is False and pages["ficha"]["shareable"] is False
    assert all(data["config"]["pages"][key]["enabled"] for key in pages)
    assert "comparators_sgsss" not in {f["key"] for f in data["fiche_fields"]}
    assert "Comparadores posibles en el SGSSS" in data["never_public"]
    assert {f["key"] for f in data["submit_fields"]} == set(public_site.SUBMIT_FIELDS)
    assert data["submit_modes"] == ["opcional", "obligatorio", "oculto"]
    assert api.get(P, role="evaluador_tecnico").status_code == 403


def test_switching_a_page_off_closes_its_public_routes_for_real(api):  # noqa: F811
    tech_id = _fiche(api)
    assert api.client.get("/api/public/strategy/stats").status_code == 200

    res = api.put(P, json={"pages": {"transparencia": {"enabled": False}, "postular": {"enabled": False}}})

    assert res.status_code == 200 and res.json()["config"]["pages"]["transparencia"]["enabled"] is False
    assert api.client.get("/api/public/strategy/stats").status_code == 404
    assert api.client.post("/api/public/submissions", json=_submission()).status_code == 404
    # Las demás siguen abiertas.
    assert api.client.get("/api/public/technologies").status_code == 200
    assert api.client.get(f"/api/public/technologies/{tech_id}").status_code == 200
    site = api.client.get("/api/public/site").json()
    assert site["pages"]["transparencia"]["enabled"] is False and site["pages"]["expedientes"]["enabled"] is True

    api.put(P, json={"pages": {"transparencia": {"enabled": True}}})
    assert api.client.get("/api/public/strategy/stats").status_code == 200


def test_the_search_and_the_record_depend_on_each_other_and_the_reviewer_portal_stays_on(api):  # noqa: F811
    tech_id = _fiche(api)

    only_fiche = api.put(P, json={"pages": {"ficha": {"enabled": False}}})
    both = api.put(P, json={"pages": {"ficha": {"enabled": False}, "expedientes": {"enabled": False}}})
    portal = api.put(P, json={"pages": {"revisar": {"enabled": False}}})

    assert only_fiche.status_code == 422 and "apague también el buscador" in only_fiche.json()["detail"]
    assert both.status_code == 200
    assert api.client.get("/api/public/technologies").status_code == 404
    assert api.client.get(f"/api/public/technologies/{tech_id}").status_code == 404
    assert api.client.get(f"/api/public/technologies/{tech_id}/export").status_code == 404
    assert portal.status_code == 422 and "no se puede apagar" in portal.json()["detail"]

    # Solo el buscador apagado: la ficha abre por enlace directo y no enlaza a otras.
    api.put(P, json={"pages": {"ficha": {"enabled": True}}})
    fiche = api.client.get(f"/api/public/technologies/{tech_id}")
    assert fiche.status_code == 200 and fiche.json()["related"] == []


def test_texts_are_saved_cleaned_and_limited(api):  # noqa: F811
    ok = api.put(P, json={"pages": {"expedientes": {"title": "  Tecnologías   en evaluación ", "lead": "Consulte las fichas."}}, "footer": "IETS · 2026"})
    html = api.put(P, json={"pages": {"expedientes": {"lead": "<script>alert(1)</script>"}}})
    long_title = api.put(P, json={"pages": {"postular": {"title": "x" * 161}}})
    unknown = api.put(P, json={"pages": {"inventada": {"enabled": False}}})

    assert ok.status_code == 200
    site = api.client.get("/api/public/site").json()
    assert site["pages"]["expedientes"]["title"] == "Tecnologías en evaluación" and site["footer"] == "IETS · 2026"
    assert html.status_code == 422 and "HTML" in html.json()["detail"]
    assert long_title.status_code == 422 and "160" in long_title.json()["detail"]
    assert unknown.status_code == 422
    # Lo que falló no cambió nada.
    assert api.client.get("/api/public/site").json()["pages"]["expedientes"]["lead"] == "Consulte las fichas."


def test_the_record_only_shows_the_chosen_fields_and_never_the_reserved_ones(api):  # noqa: F811
    tech_id = _fiche(api)
    before = api.client.get(f"/api/public/technologies/{tech_id}").json()

    chosen = api.put(P, json={"fiche_fields": ["health_condition", "narrative"]})
    reserved = api.put(P, json={"fiche_fields": ["health_condition", "comparators_sgsss"]})
    empty = api.put(P, json={"fiche_fields": []})

    after = api.client.get(f"/api/public/technologies/{tech_id}").json()
    html = api.client.get(f"/api/public/technologies/{tech_id}/export").text
    assert list(before["body"]) == ["health_condition", "mechanism", "narrative"]
    assert chosen.status_code == 200 and list(after["body"]) == ["health_condition", "narrative"]
    assert set(after["field_labels"]) == {"health_condition", "narrative"}
    assert "Mecanismo" not in html and "Narrativa" in html and "Reservado" not in html
    assert reserved.status_code == 422 and "no se pueden publicar" in reserved.json()["detail"]
    assert empty.status_code == 422 and "al menos un campo" in empty.json()["detail"]


def test_the_submission_form_requires_and_hides_what_the_panel_says(api):  # noqa: F811
    api.put(P, json={"submit_fields": {"manufacturer": "obligatorio", "submitter_org": "oculto"}})

    missing = api.client.post("/api/public/submissions", json=_submission())
    sent = api.client.post("/api/public/submissions", json=_submission(manufacturer="Laboratorio X", submitter_org="No debe guardarse"))
    bad_mode = api.put(P, json={"submit_fields": {"manufacturer": "a veces"}})

    assert missing.status_code == 422 and "«Fabricante o desarrollador» es obligatorio" in missing.json()["detail"]
    assert sent.status_code == 201
    row = api.get("/api/submissions").json()[0]
    assert row["manufacturer"] == "Laboratorio X" and row["submitter_org"] == ""
    assert bad_mode.status_code == 422
    assert api.client.get("/api/public/site").json()["submit_fields"]["manufacturer"] == "obligatorio"


def test_public_logo_is_validated_and_falls_back_to_none(api):  # noqa: F811
    bad = api.put(f"{P}/logo", files={"file": ("logo.svg", b"<svg></svg>", "image/svg+xml")})
    ok = api.put(f"{P}/logo", files={"file": ("logo.png", PNG, "image/png")})

    assert bad.status_code == 422 and "PNG, JPG o WebP" in bad.json()["detail"]
    assert ok.status_code == 200 and ok.json()["logo"].startswith("data:image/png;base64,")
    assert api.client.get("/api/public/site").json()["logo"]["version"] == ok.json()["version"]
    removed = api.delete(f"{P}/logo")
    assert removed.status_code == 200 and removed.json()["logo"] == ""
    assert api.put(f"{P}/logo", role="evaluador_tecnico", files={"file": ("l.png", PNG, "image/png")}).status_code == 403


def test_changes_are_audited_and_reset_brings_everything_back(api):  # noqa: F811
    api.put(P, json={"pages": {"postular": {"enabled": False, "lead": "Cerrado por ahora."}}, "submit_fields": {"mechanism": "oculto"}})

    with api.db() as db:
        event = db.query(AuditLog).filter(AuditLog.action == "config:public_site").one().new_value
    assert event["postular.encendida"] is False and event["postular.textos"] == "lead"
    assert event["campos_postulacion"] == "mechanism: oculto" and "Cerrado" not in str(event)
    assert any(h["action"] == "config:public_site" for h in api.get("/api/config/history").json())

    reset = api.post(f"{P}/reset")
    assert reset.status_code == 200 and reset.json()["config"] == public_site.defaults()
    assert api.client.post("/api/public/submissions", json=_submission()).status_code == 201


def test_a_corrupt_stored_configuration_falls_back_to_the_defaults(api):  # noqa: F811
    from app import settings_store

    with api.db() as db:
        settings_store.set_value(db, public_site.SITE_KEY, "{no es json")
        assert public_site.load(db) == public_site.defaults()
        settings_store.set_value(db, public_site.SITE_KEY, '{"pages": {"revisar": {"enabled": false}}, "fiche_fields": ["budget_year_1"]}')
        loaded = public_site.load(db)
    # Lo inválido guardado a mano se ignora: el portal sigue encendido y lo reservado no se publica.
    assert loaded["pages"]["revisar"]["enabled"] is True and "budget_year_1" not in loaded["fiche_fields"]
