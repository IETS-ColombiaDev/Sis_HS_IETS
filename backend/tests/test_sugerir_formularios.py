"""«Sugerir con IA» en postulaciones, fuentes, notas e informes de diseminación."""
from __future__ import annotations

import json

import pytest
from frente_b_support import api  # noqa: F401  (fixture)

from app import ai_service, intelligence
from app.models import AuditLog, Finding, Recommendation, Source, Submission, Technology
from app.routers import assist

CARDIO = "dispositivo implantable para insuficiencia cardiaca, valvula aortica, marcapasos y fraccion de eyeccion"


@pytest.fixture(autouse=True)
def _fresh_index():
    intelligence._invalidate()
    yield
    intelligence._invalidate()


@pytest.fixture
def no_ai(monkeypatch):
    monkeypatch.setattr(ai_service, "is_enabled", lambda: False)


def _fake_ai(monkeypatch, payload: dict, seen: dict | None = None):
    def fake(prompt, **kwargs):
        if seen is not None:
            seen["prompt"] = prompt
        return json.dumps(payload), "modelo-de-prueba"

    monkeypatch.setattr(ai_service, "is_enabled", lambda: True)
    monkeypatch.setattr(ai_service, "generate", fake)


def _suggest(api, entity, values, role="superadmin", **extra):  # noqa: F811
    return api.post("/api/assist/suggest", role=role, json={"entity": entity, "values": values, **extra})


def _by_field(res):
    assert res.status_code == 200, res.text
    return {s["field"]: s for s in res.json()["suggestions"]}


def _signal(api, title, summary, source_id, **fields):  # noqa: F811
    with api.db() as db:
        finding = Finding(source_id=source_id, title=title, summary=summary, content_hash=f"h-{title}", technology=title, **fields)
        db.add(finding)
        db.flush()
        db.add(Technology(commercial_name=title, summary=summary, finding_id=finding.id, source_id=source_id, status="capturada_no_asignada"))
        db.commit()
        return finding.id


# --------------------------------------------------------------------------- #
#  Postulaciones
# --------------------------------------------------------------------------- #
def _submission(api, **fields):  # noqa: F811
    with api.db() as db:
        row = Submission(status="recibida", **fields)
        db.add(row)
        db.commit()
        return row.id


def test_submission_takes_what_is_already_registered_and_the_phase_from_the_text(api, no_ai):  # noqa: F811
    with api.db() as db:
        db.add(Technology(commercial_name="Cardiox", inn_name="cardioxumab", manufacturer="Laboratorio Andino",
                          development_phase="Fase II", status="capturada_no_asignada"))
        db.commit()
    sid = _submission(api, commercial_name="Cardiox", indication="Insuficiencia cardiaca")

    fields = _by_field(_suggest(api, "submission", {"commercial_name": "CARDIOX", "indication": "Insuficiencia cardiaca. Ensayo fase III."},
                                entity_id=sid))

    assert fields["inn_name"]["value"] == "cardioxumab" and fields["inn_name"]["origin"] == "modelo"
    assert fields["manufacturer"]["value"] == "Laboratorio Andino"
    # La regla lee «fase III» en la indicación; el registro dice Fase II: no coinciden, gana el modelo y la regla queda de alternativa.
    assert fields["development_phase"]["alternatives"] and "ya está registrada" in fields["development_phase"]["reason"]


def test_submission_ai_gives_its_reason_and_a_missing_one_is_called_generic(api, monkeypatch):  # noqa: F811
    sid = _submission(api, commercial_name="Neurox", indication="Migraña crónica")
    seen = {}
    _fake_ai(monkeypatch, {"inn_name": "neuroxumab", "mechanism": "Anticuerpo anti-CGRP.",
                           "reasons": {"inn_name": "El enlace de la postulación lo nombra así."}}, seen)

    fields = _by_field(_suggest(api, "submission", {"commercial_name": "Neurox", "indication": "Migraña crónica"}, entity_id=sid))

    assert fields["inn_name"]["reason"] == "El enlace de la postulación lo nombra así." and fields["inn_name"]["origin"] == "ia"
    assert "no dio una razón" in fields["mechanism"]["reason"]
    assert "No inventes" in seen["prompt"] and "Neurox" in seen["prompt"]


def test_submission_needs_an_existing_submission(api, no_ai):  # noqa: F811
    assert _suggest(api, "submission", {"commercial_name": "X"}).status_code == 422
    assert _suggest(api, "submission", {"commercial_name": "X"}, entity_id=999999).status_code == 404


# --------------------------------------------------------------------------- #
#  Fuentes
# --------------------------------------------------------------------------- #
def test_source_rules_read_the_url(api, no_ai):  # noqa: F811
    fields = _by_field(_suggest(api, "source", {"title": "Registro de ensayos", "url": "https://clinicaltrials.gov/api/v2",
                                                "connector": "html", "access_level": "D", "category": "Agencias regulatorias",
                                                "language": "Inglés"}))

    assert fields["connector"]["value"] == "clinicaltrials" and fields["access_level"]["value"] == "A"
    assert fields["category"]["value"] == "Registros de ensayos clinicos" and fields["country"]["value"] == "Estados Unidos"
    # En una fuente nueva, los valores por omisión del formulario cuentan como vacíos.
    assert fields["connector"]["fills_empty"] is True
    assert "language" not in fields  # ya dice Inglés


def test_source_learns_from_other_sources_of_the_same_domain(api, no_ai):  # noqa: F811
    with api.db() as db:
        for i in range(2):
            db.add(Source(title=f"MinSalud {i}", url=f"https://www.minsalud.gov.co/p{i}", category="Agencias regulatorias",
                          access_level="C", sync_frequency="semanal", country="Colombia", language="Español", connector="html"))
        db.commit()

    fields = _by_field(_suggest(api, "source", {"title": "MinSalud boletines", "url": "https://minsalud.gov.co/boletines"}))

    assert fields["access_level"]["value"] == "C" and fields["access_level"]["origin"] == "modelo"
    assert fields["sync_frequency"]["value"] == "semanal"
    assert fields["country"]["value"] == "Colombia" and fields["country"]["agreed"]  # dominio .co y fuentes hermanas coinciden


def test_source_ai_values_outside_the_catalogue_are_ignored(api, monkeypatch):  # noqa: F811
    _fake_ai(monkeypatch, {"category": "Blogs", "access_level": "Z", "sync_frequency": "Semanal",
                           "description": "Publica alertas de seguridad de dispositivos.", "reasons": {}})

    fields = _by_field(_suggest(api, "source", {"title": "Alertas", "url": "https://alertas.example.org"}))

    assert "access_level" not in fields and fields.get("category", {}).get("origin") != "ia"
    assert fields["sync_frequency"]["value"] == "semanal" and fields["description"]["origin"] == "ia"


# --------------------------------------------------------------------------- #
#  Notas
# --------------------------------------------------------------------------- #
def test_note_proposes_a_title_and_the_signal_it_talks_about(api, no_ai):  # noqa: F811
    sid = api.add_source()
    fid = _signal(api, "Marcapasos sin cables", CARDIO, sid)
    _signal(api, "Vacuna contra dengue", "vacuna tetravalente contra el dengue en niños", sid)

    content = f"Revisar el {CARDIO}. Pedir al fabricante la evidencia de seguimiento a dos años."
    fields = _by_field(_suggest(api, "note", {"content": content, "entity_type": "general"}))

    assert fields["title"]["origin"] == "reglas" and len(fields["title"]["value"]) <= 80
    assert fields["link"]["value"] == f"finding:{fid}" and fields["link"]["display"].startswith("Señal: Marcapasos")


def test_note_link_is_not_proposed_when_editing_or_already_linked(api, no_ai):  # noqa: F811
    sid = api.add_source()
    _signal(api, "Marcapasos sin cables", CARDIO, sid)
    content = f"Revisar el {CARDIO}."

    linked = _by_field(_suggest(api, "note", {"content": content, "entity_type": "finding", "entity_id": "3"}))
    assert "link" not in linked
    assert _suggest(api, "note", {"content": "corta"}).status_code == 422


# --------------------------------------------------------------------------- #
#  Informes de diseminación
# --------------------------------------------------------------------------- #
def test_recommendation_takes_the_impact_of_reports_on_similar_signals(api, no_ai):  # noqa: F811
    sid = api.add_source()
    ids = [_signal(api, f"Cardiodev {i}", f"{CARDIO} modelo {i}", sid) for i in range(3)]
    with api.db() as db:
        for fid in ids[1:]:
            db.add(Recommendation(finding_id=fid, title="x", content="x", impact="alto"))
        db.commit()

    fields = _by_field(_suggest(api, "recommendation", {"finding_id": str(ids[0]), "title": "", "content": "", "impact": ""}))

    assert fields["impact"]["value"] == "alto" and fields["impact"]["origin"] == "modelo"
    assert fields["title"]["value"] == "Recomendación sobre Cardiodev 0" and fields["title"]["origin"] == "reglas"
    assert "content" not in fields  # sin IA no se redacta el contenido


def test_recommendation_ai_drafts_content_only_when_empty(api, monkeypatch):  # noqa: F811
    sid = api.add_source()
    fid = _signal(api, "Genocor", CARDIO, sid)
    seen = {}
    _fake_ai(monkeypatch, {"title": "Genocor para insuficiencia cardiaca", "impact": "medio", "content": "## Síntesis\nPor completar.",
                           "reasons": {"impact": "Población pequeña."}}, seen)

    empty = _by_field(_suggest(api, "recommendation", {"finding_id": str(fid), "content": ""}))
    assert empty["content"]["origin"] == "ia" and empty["impact"]["reason"] == "Población pequeña."
    assert '"content"' in seen["prompt"]

    written = _by_field(_suggest(api, "recommendation", {"finding_id": str(fid), "content": "Ya escrito."}))
    assert "content" not in written and '"content"' not in seen["prompt"]


# --------------------------------------------------------------------------- #
#  Comunes
# --------------------------------------------------------------------------- #
def test_permissions_feedback_and_audit(api, no_ai):  # noqa: F811
    assert assist.ENTITY_PERMISSION["source"] == "source:write" and assist.ENTITY_PERMISSION["note"] == "note:write"
    assert _suggest(api, "source", {"title": "x"}, role="tomador_decisiones").status_code == 403
    assert _suggest(api, "recommendation", {"title": "x"}, entity_id=999999).status_code == 404

    ok = api.post("/api/assist/feedback", json={"entity": "source", "field": "connector", "origin": "reglas", "action": "aplicada"})
    bad = api.post("/api/assist/feedback", json={"entity": "note", "field": "pinned", "origin": "ia", "action": "aplicada"})
    assert ok.status_code == 204 and bad.status_code == 422

    _suggest(api, "source", {"title": "Registro", "url": "https://clinicaltrials.gov"})
    with api.db() as db:
        event = db.query(AuditLog).filter(AuditLog.action == "assist:suggest").one()
        assert event.new_value["entity"] == "source" and "connector" in event.new_value["fields"]
    assert api.get("/api/assist/stats").json()["by_field"]["source.connector"]["reglas"] == {"decided": 1, "applied": 1}
