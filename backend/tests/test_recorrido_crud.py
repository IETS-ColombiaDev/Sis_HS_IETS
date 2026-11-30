"""Recorrido de CRUD: cada entidad que el equipo administra se crea, se lee, se edita y se elimina.

Incluye lo que faltaba: corregir y eliminar postulaciones, y eliminar un expediente abierto por error.
"""
from __future__ import annotations

import pytest
from frente_a_helpers import Harness
from frente_b_support import api  # noqa: F401  (fixture)

from app import evaluation as catalog
from app.models import AuditLog, CycleTechnology, EvaluationDoc, EvaluationVersion, ReviewAssignment, Submission, Technology
from app.routers import evaluation, review_portal, submissions, technologies


@pytest.fixture(autouse=True)
def _limits():
    submissions._hits.clear()
    yield
    submissions._hits.clear()


def _ok(res, *codes):
    assert res.status_code in (codes or (200, 201, 204)), f"{res.request.method} {res.request.url.path}: {res.status_code} {res.text[:300]}"
    return res.json() if res.content and res.status_code != 204 else None


# --------------------------------------------------------------------------- #
#  Entidades con CRUD completo
# --------------------------------------------------------------------------- #
def test_sources_crud(api):  # noqa: F811
    created = _ok(api.post("/api/sources", json={"title": "Fuente del recorrido", "url": "https://recorrido.example.org", "category": "Agencias regulatorias"}))
    assert _ok(api.get(f"/api/sources/{created['id']}"))["title"] == "Fuente del recorrido"
    assert _ok(api.put(f"/api/sources/{created['id']}", json={"title": "Fuente editada"}))["title"] == "Fuente editada"
    _ok(api.delete(f"/api/sources/{created['id']}"))
    assert api.get(f"/api/sources/{created['id']}").status_code == 404


def test_signals_crud(api):  # noqa: F811
    sid = api.add_source()
    created = _ok(api.post("/api/findings", json={"source_id": sid, "title": "Señal del recorrido"}))
    assert _ok(api.get(f"/api/findings/{created['id']}"))["status"] == "nuevo"
    assert _ok(api.put(f"/api/findings/{created['id']}", json={"summary": "Corregida"}))["summary"] == "Corregida"
    _ok(api.delete(f"/api/findings/{created['id']}"))
    assert api.get(f"/api/findings/{created['id']}").status_code == 404


def test_notes_crud(api):  # noqa: F811
    created = _ok(api.post("/api/notes", json={"title": "Nota del recorrido", "content": "Contenido", "entity_type": "general"}))
    assert any(n["id"] == created["id"] for n in _ok(api.get("/api/notes")))
    assert _ok(api.put(f"/api/notes/{created['id']}", json={"content": "Editada"}))["content"] == "Editada"
    _ok(api.delete(f"/api/notes/{created['id']}"))
    assert all(n["id"] != created["id"] for n in _ok(api.get("/api/notes")))


def test_reports_of_dissemination_crud(api):  # noqa: F811
    created = _ok(api.post("/api/recommendations", json={"title": "Informe del recorrido", "content": "Texto", "impact": "medio"}))
    assert _ok(api.get(f"/api/recommendations/{created['id']}"))["title"] == "Informe del recorrido"
    assert _ok(api.put(f"/api/recommendations/{created['id']}", json={"impact": "alto"}))["impact"] == "alto"
    _ok(api.delete(f"/api/recommendations/{created['id']}"))
    assert api.get(f"/api/recommendations/{created['id']}").status_code == 404


def test_users_crud(api):  # noqa: F811
    created = _ok(api.post("/api/users", json={"email": "recorrido@iets.org.co", "name": "Recorrido", "role": "evaluador_clinico"}))
    user = created.get("user", created)
    assert _ok(api.get(f"/api/users/{user['id']}"))["email"] == "recorrido@iets.org.co"
    assert _ok(api.put(f"/api/users/{user['id']}", json={"name": "Recorrido Editado"}))["name"] == "Recorrido Editado"
    _ok(api.delete(f"/api/users/{user['id']}"))
    assert api.get(f"/api/users/{user['id']}").status_code == 404


def test_assistant_memory_crud(api):  # noqa: F811
    created = _ok(api.post("/api/chat/memory", json={"title": "Dato del recorrido", "content": "El comité se reúne los martes."}))
    assert any(m["id"] == created["id"] for m in _ok(api.get("/api/chat/memory"))["items"])
    assert _ok(api.put(f"/api/chat/memory/{created['id']}", json={"content": "El comité se reúne los jueves."}))["content"].endswith("jueves.")
    _ok(api.delete(f"/api/chat/memory/{created['id']}"))
    assert all(m["id"] != created["id"] for m in _ok(api.get("/api/chat/memory"))["items"])


def test_cycles_crud(api):  # noqa: F811
    listed = _ok(api.get("/api/cycles"))
    year = max([c["year"] for c in listed] or [2026]) + 3
    created = _ok(api.post("/api/cycles", json={
        "code": f"Ciclo recorrido - {year}", "year": year, "opened_on": f"{year}-01-10", "data_cutoff_on": f"{year}-03-20",
        "bulletin_due_on": f"{year}-04-10",
    }))
    assert _ok(api.get(f"/api/cycles/{created['id']}"))["year"] == year
    assert _ok(api.put(f"/api/cycles/{created['id']}", json={"notes": "Editado en el recorrido"}))["notes"] == "Editado en el recorrido"
    _ok(api.delete(f"/api/cycles/{created['id']}"))
    assert api.get(f"/api/cycles/{created['id']}").status_code == 404


# --------------------------------------------------------------------------- #
#  Postulaciones: corregir en moderación y eliminar las rechazadas
# --------------------------------------------------------------------------- #
def _submit(api, **extra):  # noqa: F811
    body = {"commercial_name": "Postulda con error", "indication": "Indicación", "evidence_links": ["https://ejemplo.org/a"],
            "submitter_email": "persona@ejemplo.org", "submitter_name": "Persona", "coi_accepted": True, **extra}
    return _ok(api.client.post("/api/public/submissions", json=body))["id"]


def test_a_moderator_corrects_the_technology_data_but_not_the_submitter(api):  # noqa: F811
    sid = _submit(api)

    edited = api.put(f"/api/submissions/{sid}", json={
        "commercial_name": "Postulada corregida", "development_phase": "Fase III",
        "evidence_links": ["https://ejemplo.org/a", "https://ejemplo.org/b", "https://ejemplo.org/a"], "note": "Error de digitación",
    })
    no_change = api.put(f"/api/submissions/{sid}", json={"commercial_name": "Postulada corregida"})
    empty_name = api.put(f"/api/submissions/{sid}", json={"commercial_name": "", "inn_name": ""})
    bad_link = api.put(f"/api/submissions/{sid}", json={"evidence_links": ["ftp://malo"]})
    denied = api.put(f"/api/submissions/{sid}", role="tomador_decisiones", json={"commercial_name": "x"})

    data = _ok(edited)
    assert data["commercial_name"] == "Postulada corregida" and data["development_phase"] == "Fase III"
    assert data["evidence_links"] == ["https://ejemplo.org/a", "https://ejemplo.org/b"]
    assert data["submitter_email"] == "persona@ejemplo.org" and data["submitter_name"] == "Persona"
    assert no_change.status_code == 422 and empty_name.status_code == 422 and bad_link.status_code == 422
    assert denied.status_code == 403
    history = _ok(api.get(f"/api/submissions/{sid}/history"))
    entry = next(h for h in history if h["action"] == "submission_edited")
    assert entry["detail"] == "Cambió: nombre comercial, fase, enlaces · Error de digitación"


def test_only_submissions_under_moderation_are_corrected(api):  # noqa: F811
    sid = _submit(api)
    _ok(api.post(f"/api/submissions/{sid}/reject", json={"reason": "duplicada", "note": ""}))

    res = api.put(f"/api/submissions/{sid}", json={"commercial_name": "Tarde"})

    assert res.status_code == 409 and "en moderación" in res.json()["detail"]


def test_only_rejected_submissions_are_deleted_and_the_reason_is_kept(api):  # noqa: F811
    sid = _submit(api)

    pending = api.delete(f"/api/submissions/{sid}?note=Ruido")
    _ok(api.post(f"/api/submissions/{sid}/reject", json={"reason": "duplicada", "note": ""}))
    no_reason = api.delete(f"/api/submissions/{sid}")
    denied = api.delete(f"/api/submissions/{sid}?note=Ruido", role="tomador_decisiones")
    removed = api.delete(f"/api/submissions/{sid}?note=Correo%20basura")

    assert pending.status_code == 409 and "Solo se eliminan postulaciones rechazadas" in pending.json()["detail"]
    assert no_reason.status_code == 422 and denied.status_code == 403
    data = _ok(removed)
    assert data["deleted"] is True and data["tracking_code"].startswith("POS-")
    assert api.get(f"/api/submissions/{sid}").status_code == 404
    with api.db() as db:
        assert db.get(Submission, sid) is None
        event = db.query(AuditLog).filter(AuditLog.action == "submission_deleted").one()
        assert event.new_value["note"] == "Correo basura" and event.new_value["tracking_code"] == data["tracking_code"]
        assert "persona@ejemplo.org" not in str(event.new_value)


# --------------------------------------------------------------------------- #
#  Expedientes: eliminar un borrador abierto por error
# --------------------------------------------------------------------------- #
@pytest.fixture()
def h():
    harness = Harness(evaluation, review_portal, technologies)
    yield harness
    harness.close()


def _dossier(h):
    cycle = h.cycle(status="en_evaluacion")
    tech = h.tech("Abierta por error")
    entry = h.entry(cycle, tech, "priorizada", priority_points=5, priority_pct=83.3)
    doc_id = _ok(h.client.post("/api/reports", json={"cycle_id": cycle.id, "technology_id": tech.id}))["id"]
    return doc_id, tech, entry


def test_a_draft_opened_by_mistake_is_deleted_and_the_technology_goes_back_to_prioritised(h):
    doc_id, tech, entry = _dossier(h)
    assert h.refresh(entry).status == "en_evaluacion"

    no_reason = h.client.delete(f"/api/reports/{doc_id}")
    removed = h.client.delete(f"/api/reports/{doc_id}", params={"reason": "Se abrió sobre la tecnología equivocada"})

    assert no_reason.status_code == 422
    assert _ok(removed) == {"deleted": True, "technology_id": tech.id}
    h.db.expire_all()
    assert h.db.get(EvaluationDoc, doc_id) is None
    assert h.db.query(ReviewAssignment).filter(ReviewAssignment.doc_id == doc_id).count() == 0
    assert h.db.query(EvaluationVersion).filter(EvaluationVersion.doc_id == doc_id).count() == 0
    assert h.refresh(entry).status == "priorizada" and h.db.get(Technology, tech.id).status == "priorizada"
    event = h.db.query(AuditLog).filter(AuditLog.action == "report:delete").one()
    assert event.new_value["reason"] == "Se abrió sobre la tecnología equivocada" and event.old_value["technology_id"] == tech.id
    # Se puede volver a abrir.
    assert h.client.post("/api/reports", json={"cycle_id": entry.cycle_id, "technology_id": tech.id}).status_code == 200


def test_a_dossier_that_moved_on_or_has_reviewers_or_comments_is_kept(h):
    doc_id, _tech, _entry = _dossier(h)
    h.client.post(f"/api/reports/{doc_id}/coi", json={"accepted": True})
    invite = _ok(h.client.post(f"/api/reports/{doc_id}/invite", json={"kind": "externo", "reviewer_name": "Par", "reviewer_email": "par@u.edu"}))

    with_reviewer = h.client.delete(f"/api/reports/{doc_id}", params={"reason": "x"})
    _ok(h.client.post(f"/api/reports/{doc_id}/assignments/{invite['assignment']['id']}/revoke"))
    _ok(h.client.post(f"/api/reports/{doc_id}/comments", json={"body": "Una observación"}))
    with_comment = h.client.delete(f"/api/reports/{doc_id}", params={"reason": "x"})

    assert with_reviewer.status_code == 409 and "revisores externos" in with_reviewer.json()["detail"]
    assert with_comment.status_code == 409 and "observaciones" in with_comment.json()["detail"]

    other_id, _t, _e = _dossier_other(h)
    body = {key: f"Contenido de {key}" for key in catalog.required_fields("mini_hta")}
    h.client.post(f"/api/reports/{other_id}/coi", json={"accepted": True})
    _ok(h.client.put(f"/api/reports/{other_id}", json={"body": body, "product_level": "ficha"}))
    _ok(h.client.post(f"/api/reports/{other_id}/transition", json={"status": "revision_interna"}))
    advanced = h.client.delete(f"/api/reports/{other_id}", params={"reason": "x"})
    assert advanced.status_code == 409 and "en borrador" in advanced.json()["detail"]
    assert h.as_role("evaluador_clinico").client.delete(f"/api/reports/{other_id}", params={"reason": "x"}).status_code == 403


def _dossier_other(h):
    cycle = h.db.query(CycleTechnology).first().cycle_id
    tech = h.tech("Otra tecnología")
    from app.models import Cycle

    entry = h.entry(h.db.get(Cycle, cycle), tech, "priorizada", priority_points=5, priority_pct=83.3)
    doc_id = _ok(h.client.post("/api/reports", json={"cycle_id": cycle, "technology_id": tech.id}))["id"]
    return doc_id, tech, entry
