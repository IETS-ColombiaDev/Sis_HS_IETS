"""Sugerir con IA: reglas, modelo del sistema y modelo de IA en equipo, y aprendizaje de lo que se acepta."""
from __future__ import annotations

import json

import pytest
from frente_b_support import api  # noqa: F401  (fixture)

from app import ai_service, field_assist, intelligence
from app.models import AuditLog, Cycle, EvaluationDoc, Finding, Technology
from app.routers import assist

CARDIO = "dispositivo implantable para insuficiencia cardiaca, valvula aortica, marcapasos y fraccion de eyeccion"


@pytest.fixture(autouse=True)
def _fresh_index():
    intelligence._invalidate()
    yield
    intelligence._invalidate()


def _signal(api, title, summary, **fields):  # noqa: F811
    """Una señal ya guardada por el equipo, con su tecnología (entra a la base de conocimiento)."""
    with api.db() as db:
        sid = fields.pop("source_id", None)
        finding = Finding(source_id=sid, title=title, summary=summary, content_hash=f"h-{title}", technology=title, **fields)
        db.add(finding)
        db.flush()
        db.add(Technology(commercial_name=title, summary=summary, finding_id=finding.id, source_id=sid, status="capturada_no_asignada"))
        db.commit()
        return finding.id


def _corpus(api):  # noqa: F811
    sid = api.add_source()
    for i in range(4):
        _signal(api, f"Cardiodev {i}", f"{CARDIO} modelo {i}", source_id=sid, technology_type="dispositivo",
                horizon="transicional", therapeutic_area="Cardiología")
    return sid


def _suggest(api, values, role="superadmin", **extra):  # noqa: F811
    return api.post("/api/assist/suggest", role=role, json={"entity": "finding", "values": values, **extra})


def _by_field(res):
    return {s["field"]: s for s in res.json()["suggestions"]}


def test_without_ai_the_system_model_and_the_rules_propose_values(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_service, "is_enabled", lambda: False)
    _corpus(api)

    res = _suggest(api, {"title": "Nuevo marcapasos", "summary": f"{CARDIO}. Ensayo fase III en curso."})

    data = res.json()
    fields = _by_field(res)
    assert res.status_code == 200 and data["ai_used"] is False and data["neighbors"] == 4
    assert fields["therapeutic_area"]["value"] == "Cardiología" and fields["therapeutic_area"]["origin"] == "modelo"
    assert "4 señales parecidas" in fields["therapeutic_area"]["reason"]
    assert fields["phase"]["value"] == "Fase III" and fields["phase"]["origin"] == "reglas"
    # El tipo lo dicen las reglas («dispositivo») y el modelo aprendido: coinciden.
    assert fields["technology_type"]["value"] == "dispositivo"
    assert fields["technology_type"]["agreed"] == ["Modelo del sistema", "Reglas"]
    assert data["note"].startswith("Sin modelo de IA")


def test_only_what_differs_is_proposed_and_empty_fields_come_first(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_service, "is_enabled", lambda: False)
    _corpus(api)

    res = _suggest(api, {"title": "Otro marcapasos", "summary": CARDIO, "technology_type": "dispositivo",
                         "therapeutic_area": "Neurología"})

    items = res.json()["suggestions"]
    fields = {s["field"]: s for s in items}
    assert "technology_type" not in fields  # ya coincide
    assert fields["therapeutic_area"]["fills_empty"] is False and fields["therapeutic_area"]["current"] == "Neurología"
    assert [s["fills_empty"] for s in items] == sorted((s["fills_empty"] for s in items), reverse=True)


def test_the_ai_sees_the_similar_signals_and_the_system_proposals(api, monkeypatch):  # noqa: F811
    _corpus(api)
    seen = {}

    def fake(prompt, **kwargs):
        seen["prompt"] = prompt
        return json.dumps({
            "technology": "CardioPace X", "technology_type": "dispositivo", "horizon": "inminente", "phase": "",
            "therapeutic_area": "Cardiología", "summary": "Marcapasos sin cables para insuficiencia cardiaca.",
            "reasons": {"horizon": "El texto dice que ya tiene aprobación."},
        }), "modelo-de-prueba"

    monkeypatch.setattr(ai_service, "is_enabled", lambda: True)
    monkeypatch.setattr(ai_service, "generate", fake)

    res = _suggest(api, {"title": "Nuevo marcapasos", "summary": CARDIO})

    data = res.json()
    fields = _by_field(res)
    assert data["ai_used"] is True and data["model"] == "modelo-de-prueba"
    assert "Cardiodev 0" in seen["prompt"] and "PROPUESTAS DEL SISTEMA" in seen["prompt"] and "(modelo aprendido)" in seen["prompt"]
    assert fields["technology"]["value"] == "CardioPace X" and fields["technology"]["origin"] == "ia"
    assert fields["summary"]["origin"] == "ia"
    # IA y modelo del sistema coinciden en el área: se dice.
    assert fields["therapeutic_area"]["agreed"][:2] == ["Modelo de IA", "Modelo del sistema"]
    # En el horizonte no coinciden: gana la IA y la otra queda como alternativa.
    assert fields["horizon"]["value"] == "inminente" and fields["horizon"]["reason"] == "El texto dice que ya tiene aprobación."
    assert fields["horizon"]["alternatives"] == [{"origin": "modelo", "label": "Modelo del sistema", "value": "transicional"}]


def test_an_ai_value_outside_the_catalogue_is_ignored_and_a_failed_ai_falls_back(api, monkeypatch):  # noqa: F811
    _corpus(api)
    monkeypatch.setattr(ai_service, "is_enabled", lambda: True)
    monkeypatch.setattr(ai_service, "generate", lambda *a, **k: (json.dumps({"technology_type": "robot", "horizon": "pronto"}), "m"))
    odd = _by_field(_suggest(api, {"title": "Nuevo marcapasos", "summary": CARDIO}))
    assert odd["technology_type"]["value"] == "dispositivo" and odd["horizon"]["origin"] == "modelo"

    monkeypatch.setattr(ai_service, "generate", lambda *a, **k: ("[Error del modelo de IA (MiniMax): no respondió.]", "m"))
    failed = _suggest(api, {"title": "Nuevo marcapasos", "summary": CARDIO}).json()
    assert failed["ai_used"] is False and failed["suggestions"] and failed["note"].startswith("El modelo de IA no respondió")


def test_the_system_learns_whom_to_trust_from_what_the_team_applies(api, monkeypatch):  # noqa: F811
    _corpus(api)
    monkeypatch.setattr(ai_service, "is_enabled", lambda: True)
    monkeypatch.setattr(ai_service, "generate", lambda *a, **k: (json.dumps({"horizon": "inminente"}), "m"))
    before = _by_field(_suggest(api, {"title": "Nuevo marcapasos", "summary": CARDIO}))["horizon"]

    # El equipo descarta el horizonte de la IA y aplica el del modelo del sistema, varias veces.
    for _ in range(field_assist.TRUST_MIN_DECISIONS):
        for origin, action in (("ia", "descartada"), ("modelo", "aplicada")):
            res = api.post("/api/assist/feedback", json={"entity": "finding", "field": "horizon", "origin": origin, "action": action})
            assert res.status_code == 204
    after = _by_field(_suggest(api, {"title": "Nuevo marcapasos", "summary": CARDIO}))["horizon"]
    stats = api.get("/api/assist/stats").json()

    assert before["origin"] == "ia" and before["value"] == "inminente"
    assert after["origin"] == "modelo" and after["value"] == "transicional" and after["learned_preference"] is True
    assert after["alternatives"] == [{"origin": "ia", "label": "Modelo de IA", "value": "inminente"}]
    assert stats["decided"] == 16 and stats["applied"] == 8
    assert {o["origin"]: o["rate"] for o in stats["by_origin"]}["modelo"] == 1.0
    assert api.get("/api/intelligence/status").json()["field_assist"]["decided"] == 16


def test_nothing_is_saved_and_each_request_is_audited(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_service, "is_enabled", lambda: False)
    sid = _corpus(api)
    fid = _signal(api, "Marcapasos en blanco", CARDIO, source_id=sid)

    res = _suggest(api, {"title": "Marcapasos en blanco", "summary": CARDIO}, entity_id=fid)

    assert res.json()["suggestions"]
    with api.db() as db:
        row = db.get(Finding, fid)
        assert (row.therapeutic_area or "") == "" and (row.horizon or "") == ""
        event = db.query(AuditLog).filter(AuditLog.action == "assist:suggest").one()
        assert event.new_value["entity"] == "finding" and event.entity_id == str(fid)


def test_permissions_and_validation(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_service, "is_enabled", lambda: False)

    assert _suggest(api, {"title": "x"}, role="tomador_decisiones").status_code == 403
    assert _suggest(api, {}).status_code == 422
    assert api.post("/api/assist/suggest", json={"entity": "usuario", "values": {}}).status_code == 422
    assert _suggest(api, {"title": "x"}, entity_id=999999).status_code == 404
    bad = api.post("/api/assist/feedback", json={"entity": "finding", "field": "status", "origin": "ia", "action": "aplicada"})
    assert bad.status_code == 422
    assert assist.ENTITY_PERMISSION["evaluation_doc"] == "report:write"


def _doc(api):  # noqa: F811
    with api.db() as db:
        cycle = db.query(Cycle).first()
        if cycle is None:
            import datetime as dt

            today = dt.date.today()
            cycle = Cycle(code="C-AS", year=today.year, opened_on=today, data_cutoff_on=today, bulletin_due_on=today, status="en_evaluacion")
            db.add(cycle)
            db.flush()
        tech = Technology(commercial_name="Genocor", inn_name="genocorgene", indication="Insuficiencia cardiaca avanzada",
                          development_phase="Fase III", nct_ids=["NCT01234567"], status="en_evaluacion", summary=CARDIO)
        db.add(tech)
        db.flush()
        doc = EvaluationDoc(cycle_id=cycle.id, technology_id=tech.id, title="Genocor", status="borrador", product_level="informe",
                            body={"mechanism": "Ya escrito por el equipo."})
        db.add(doc)
        db.commit()
        return doc.id


def test_dossier_without_ai_only_fills_what_comes_from_recorded_data(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_service, "is_enabled", lambda: False)
    doc_id = _doc(api)

    res = api.post("/api/assist/suggest", json={"entity": "evaluation_doc", "entity_id": doc_id, "values": {"mechanism": "Ya escrito por el equipo."}})

    data = res.json()
    fields = {s["field"]: s for s in data["suggestions"]}
    assert set(fields) == {"health_condition", "evidence_phases"}
    assert fields["health_condition"]["value"] == "Insuficiencia cardiaca avanzada" and fields["health_condition"]["origin"] == "reglas"
    assert "NCT01234567" in fields["evidence_phases"]["value"] and data["note"].startswith("Sin modelo de IA")


def test_dossier_with_ai_drafts_empty_fields_but_never_budget_or_reserved_ones(api, monkeypatch):  # noqa: F811
    doc_id = _doc(api)
    seen = {}

    def fake(prompt, **kwargs):
        seen["prompt"] = prompt
        return json.dumps({"mechanism": "No debe usarse", "target_population_co": "Adultos con insuficiencia cardiaca.",
                           "budget_year_1": "COP 1.000 millones", "narrative": "Por completar: falta evidencia de eficacia."}), "m"

    monkeypatch.setattr(ai_service, "is_enabled", lambda: True)
    monkeypatch.setattr(ai_service, "generate", fake)

    res = api.post("/api/assist/suggest", json={"entity": "evaluation_doc", "entity_id": doc_id, "values": {"mechanism": "Ya escrito por el equipo."}})
    reserved = api.post("/api/assist/suggest", json={"entity": "evaluation_doc", "entity_id": doc_id, "values": {}, "fields": ["budget_year_1"]})

    fields = {s["field"]: s for s in res.json()["suggestions"]}
    assert "mechanism" not in fields and "budget_year_1" not in fields  # lo escrito no se toca; lo presupuestal no se sugiere
    assert fields["target_population_co"]["origin"] == "ia" and fields["narrative"]["value"].startswith("Por completar")
    assert "budget_year_1" not in seen["prompt"] and "Genocor" in seen["prompt"] and "No inventes" in seen["prompt"]
    assert reserved.status_code == 422 and "presupuestales" in reserved.json()["detail"]


def test_a_published_dossier_does_not_accept_suggestions(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_service, "is_enabled", lambda: False)
    doc_id = _doc(api)
    with api.db() as db:
        db.get(EvaluationDoc, doc_id).status = "publicado"
        db.commit()

    res = api.post("/api/assist/suggest", json={"entity": "evaluation_doc", "entity_id": doc_id, "values": {}})

    assert res.status_code == 409
