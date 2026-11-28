"""Portal del revisor externo: privacidad, respuesta del equipo, declinar y correcciones."""
from __future__ import annotations

import pytest

from frente_a_helpers import Harness

from app import evaluation as catalog, evaluation_service
from app.models import AuditLog, EvaluationDoc, ReviewAssignment
from app.routers import evaluation, review_portal, technologies

P = "/api/public/reviews"


@pytest.fixture()
def h():
    harness = Harness(evaluation, review_portal, technologies)
    harness.db.query(AuditLog).delete()
    harness.db.commit()
    yield harness
    harness.close()


def _doc(h, *, external=True):
    cycle = h.cycle(status="en_evaluacion")
    tech = h.tech("Lutecio-177 dotatate")
    h.entry(cycle, tech, "priorizada", priority_points=5, priority_pct=83.3)
    doc_id = h.client.post("/api/reports", json={"cycle_id": cycle.id, "technology_id": tech.id}).json()["id"]
    h.client.post(f"/api/reports/{doc_id}/coi", json={"accepted": True})
    body = {key: f"Contenido de {key}" for key in catalog.required_fields("mini_hta")}
    assert h.client.put(f"/api/reports/{doc_id}", json={"body": body, "product_level": "ficha"}).status_code == 200
    if external:
        for target in ("revision_interna", "revision_externa"):
            assert h.client.post(f"/api/reports/{doc_id}/transition", json={"status": target}).status_code == 200
    return doc_id


def _invite(h, doc_id, email="par@universidad.edu", name="Par Uno"):
    res = h.client.post(
        f"/api/reports/{doc_id}/invite", json={"kind": "externo", "reviewer_name": name, "reviewer_email": email}
    )
    assert res.status_code == 200, res.text
    return res.json()


def test_reviewer_only_sees_their_own_observations_and_never_internal_emails(h):
    doc_id = _doc(h)
    one = _invite(h, doc_id)["token"]
    two = _invite(h, doc_id, "otro@universidad.edu", "Par Dos")["token"]
    for token in (one, two):
        h.client.post(f"{P}/{token}/coi", json={"accepted": True})
    mine = h.client.post(f"{P}/{one}/comments", json={"body": "Falta la cifra del DANE"}).json()
    h.client.post(f"{P}/{two}/comments", json={"body": "Observación del otro par"})
    h.client.post(f"/api/reports/{doc_id}/comments", json={"body": "Nota interna del equipo"})
    h.client.post(f"/api/reports/{doc_id}/comments/{mine['id']}/resolve", json={"note": "Se agregó la cifra."})

    access = h.client.get(f"{P}/{one}").json()

    assert [c["body"] for c in access["comments"]] == ["Falta la cifra del DANE"]
    only = access["comments"][0]
    assert only["resolved_at"] and only["resolution_note"] == "Se agregó la cifra."
    assert only["resolved_by"] == review_portal.TEAM_LABEL
    assert "iets.org.co" not in str(access)
    assert access["comment_summary"] == {"total": 1, "open": 0, "resolved": 1}


def test_first_opening_is_recorded_once_and_shown_to_the_coordination(h):
    doc_id = _doc(h)
    invite = _invite(h, doc_id)

    h.client.get(f"{P}/{invite['token']}")
    h.client.get(f"{P}/{invite['token']}")

    opened = h.db.query(AuditLog).filter(AuditLog.action == "review:opened").count()
    doc = h.client.get(f"/api/reports/{doc_id}").json()
    row = next(a for a in doc["assignments"] if a["id"] == invite["assignment"]["id"])
    assert opened == 1
    assert row["first_opened_at"]


def test_reviewer_declines_and_the_invitation_stops_counting(h):
    doc_id = _doc(h)
    invite = _invite(h, doc_id)
    token = invite["token"]
    h.client.post(f"{P}/{token}/coi", json={"accepted": True})
    assert evaluation_service.can_publish(h.db, h.db.get(EvaluationDoc, doc_id))[0] is True

    res = h.client.post(f"{P}/{token}/decline", json={"reason": "No tengo tiempo este mes"})

    assert res.status_code == 200
    data = res.json()
    assert data["access"] == "declined" and data["body"] is None
    assert data["decline_reason"] == "No tengo tiempo este mes"
    h.db.expire_all()
    row = h.db.get(ReviewAssignment, invite["assignment"]["id"])
    assert row.status == "declinado" and row.declined_at is not None
    ok, reason = evaluation_service.can_publish(h.db, h.db.get(EvaluationDoc, doc_id))
    assert ok is False and "externo" in reason
    # Ya no escribe, y la coordinacion ve el motivo.
    assert h.client.post(f"{P}/{token}/comments", json={"body": "x"}).status_code == 409
    assert h.client.post(f"{P}/{token}/submit", json={"verdict": "aprobado"}).status_code == 409
    doc = h.client.get(f"/api/reports/{doc_id}").json()
    shown = next(a for a in doc["assignments"] if a["id"] == invite["assignment"]["id"])
    assert shown["decline_reason"] == "No tengo tiempo este mes"
    assert h.db.query(AuditLog).filter(AuditLog.action == "review:decline").count() == 1
    assert evaluation_service.queue_facts(h.db, h.db.get(EvaluationDoc, doc_id).cycle_id)[doc_id]["reviews_pending"] == 0


def test_a_submitted_review_cannot_be_declined(h):
    doc_id = _doc(h)
    token = _invite(h, doc_id)["token"]
    h.client.post(f"{P}/{token}/coi", json={"accepted": True})
    assert h.client.post(f"{P}/{token}/submit", json={"verdict": "aprobado"}).status_code == 200

    res = h.client.post(f"{P}/{token}/decline", json={"reason": "tarde"})

    assert res.status_code == 409


def test_reviewer_corrects_and_removes_only_open_observations_of_their_own(h):
    doc_id = _doc(h)
    one = _invite(h, doc_id)["token"]
    two = _invite(h, doc_id, "otro@universidad.edu", "Par Dos")["token"]
    for token in (one, two):
        h.client.post(f"{P}/{token}/coi", json={"accepted": True})
    first = h.client.post(f"{P}/{one}/comments", json={"body": "Primera"}).json()
    second = h.client.post(f"{P}/{one}/comments", json={"body": "Segunda"}).json()

    edited = h.client.put(f"{P}/{one}/comments/{first['id']}", json={"body": "Primera corregida", "field_key": "narrative"})
    foreign = h.client.put(f"{P}/{two}/comments/{first['id']}", json={"body": "Ajena"})
    bad_field = h.client.put(f"{P}/{one}/comments/{first['id']}", json={"body": "x", "field_key": "no_existe"})
    h.client.post(f"/api/reports/{doc_id}/comments/{second['id']}/resolve", json={"note": "Listo"})
    locked = h.client.delete(f"{P}/{one}/comments/{second['id']}")
    removed = h.client.delete(f"{P}/{one}/comments/{first['id']}")

    assert edited.status_code == 200 and edited.json()["body"] == "Primera corregida"
    assert edited.json()["field_key"] == "narrative"
    assert foreign.status_code == 404
    assert bad_field.status_code == 422
    assert locked.status_code == 409
    assert removed.status_code == 204
    assert [c["body"] for c in h.client.get(f"{P}/{one}").json()["comments"]] == ["Segunda"]
    actions = {a.action for a in h.db.query(AuditLog).all()}
    assert {"review:comment", "review:comment_edit", "review:comment_delete"} <= actions


def test_returning_with_observations_requires_saying_which(h):
    doc_id = _doc(h)
    token = _invite(h, doc_id)["token"]
    h.client.post(f"{P}/{token}/coi", json={"accepted": True})

    empty = h.client.post(f"{P}/{token}/submit", json={"verdict": "observado"})
    h.client.post(f"{P}/{token}/comments", json={"body": "Revisar la PICO"})
    with_comment = h.client.post(f"{P}/{token}/submit", json={"verdict": "observado"})

    assert empty.status_code == 409 and "al menos una observación" in empty.json()["detail"]
    assert with_comment.status_code == 200
    assert with_comment.json()["assignment_status"] == "observado"


def test_reviewer_sees_what_changed_after_their_review(h):
    doc_id = _doc(h)
    token = _invite(h, doc_id)["token"]
    h.client.post(f"{P}/{token}/coi", json={"accepted": True})
    sent = h.client.post(f"{P}/{token}/submit", json={"verdict": "observado", "note": "Ajustar la narrativa"}).json()
    assert sent["updated_since_review"] is False

    body = dict(h.client.get(f"/api/reports/{doc_id}").json()["body"])
    body["narrative"] = "Narrativa corregida tras la revisión"
    assert h.client.put(f"/api/reports/{doc_id}", json={"body": body}).status_code == 200

    access = h.client.get(f"{P}/{token}").json()

    assert access["updated_since_review"] is True
    assert access["changed_since_review"] == ["narrative"]
    assert list(access["body"])[0] == next(k for k in catalog.FIELD_LABELS if k in access["body"])


def test_published_document_closes_the_portal_for_writing(h):
    doc_id = _doc(h)
    token = _invite(h, doc_id)["token"]
    h.client.post(f"{P}/{token}/coi", json={"accepted": True})
    comment = h.client.post(f"{P}/{token}/comments", json={"body": "Antes de publicar"}).json()
    doc = h.db.get(EvaluationDoc, doc_id)
    doc.status = "publicado"
    h.db.commit()

    access = h.client.get(f"{P}/{token}").json()

    assert access["can_comment"] is False and access["can_submit"] is False
    assert h.client.post(f"{P}/{token}/comments", json={"body": "Tarde"}).status_code == 409
    assert h.client.delete(f"{P}/{token}/comments/{comment['id']}").status_code == 409


def test_conflict_must_be_described_and_long_notes_are_rejected(h):
    doc_id = _doc(h)
    token = _invite(h, doc_id)["token"]

    missing = h.client.post(f"{P}/{token}/coi", json={"accepted": True, "has_conflict": True})
    signed = h.client.post(f"{P}/{token}/coi", json={"accepted": True, "has_conflict": True, "statement": "Asesoré al fabricante"})
    long_note = h.client.post(f"{P}/{token}/submit", json={"verdict": "aprobado", "note": "x" * 4001})

    assert missing.status_code == 422
    assert signed.status_code == 200 and signed.json()["coi_has_conflict"] is True
    assert long_note.status_code == 422
