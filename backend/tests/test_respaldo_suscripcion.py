"""Fuentes E en respaldo por requerir suscripcion (Modulo 0, fase 2).

Las fuentes E que exigen una suscripcion que hoy no se tiene (Scopus, CINAHL,
IHSI, Synapse, Reuters) se dejan en respaldo: no se borran ni salen cada dia
como pendientes, y se pueden reactivar.
"""
from __future__ import annotations

import csv
import io

from frente_b_support import api  # noqa: F401  (fixture)
from openpyxl import load_workbook

from app import manual_review
from app.models import AuditLog, Source

SUB = "requiere_suscripcion"


def _manual(api, title="Scopus", **kw) -> int:  # noqa: F811
    data = {"title": title, "url": "https://www.scopus.com/", "connector": "manual", "access_level": "E",
            "scrape_enabled": False, "sync_frequency": "semanal", "connector_config": {}}
    data.update(kw)
    return api.add_source(**data)


def _to_backup(api, sid: int, note="Licencia Elsevier no contratada") -> None:  # noqa: F811
    res = api.post(f"/api/sources/{sid}/manual-review", role="evaluador_tecnico", json={"outcome": SUB, "note": note})
    assert res.status_code == 200, res.text


def test_subscription_requires_a_note(api):  # noqa: F811
    sid = _manual(api)
    for note in ("", "abc"):
        res = api.post(f"/api/sources/{sid}/manual-review", json={"outcome": SUB, "note": note})
        assert res.status_code == 422 and "suscripción" in res.json()["detail"]
    with api.db() as db:
        assert not manual_review.in_backup(db.get(Source, sid))
    # Mismo permiso que registrar la validacion.
    res = api.post(f"/api/sources/{sid}/manual-review", role="tomador_decisiones", json={"outcome": SUB, "note": "Sin licencia"})
    assert res.status_code == 403


def test_subscription_moves_the_source_to_backup(api):  # noqa: F811
    sid = _manual(api, "Scopus", tags="bases")
    other = _manual(api, "Embase")
    _to_backup(api, sid)
    _to_backup(api, sid)  # repetir no duplica la etiqueta

    with api.db() as db:
        src = db.get(Source, sid)
        assert [t.strip() for t in src.tags.split(",")] == ["bases", "suscripcion"]
        assert src.usage_restrictions == "Licencia Elsevier no contratada"
        assert src.next_review_due is None
        log = (
            db.query(AuditLog)
            .filter(AuditLog.action == "manual_review", AuditLog.entity_id == str(sid))
            .order_by(AuditLog.id.desc())
            .first()
        )
        assert log.new_value["outcome"] == SUB

    data = api.get("/api/sources/manual-review").json()
    assert data["due"] == 1 and data["total"] == 1
    assert [i["id"] for i in data["items"]] == [other]
    assert data["in_backup"] == 1
    assert data["backup"][0]["id"] == sid and data["backup"][0]["note"] == "Licencia Elsevier no contratada"
    assert data["outcomes"][SUB] == "Requiere suscripción · respaldo para fase 2"
    history = api.get(f"/api/sources/{sid}/manual-review/history").json()
    assert history[0]["outcome_label"] == "Requiere suscripción · respaldo para fase 2"
    # La bandeja de trabajo solo cuenta la pendiente.
    work = api.get("/api/dashboard/my-work", role="evaluador_tecnico").json()
    assert next(i for i in work["items"] if i["key"] == "manual_sources")["count"] == 1


def test_catalog_filter_and_downloads(api):  # noqa: F811
    sid = _manual(api, "CINAHL")
    _manual(api, "Embase")
    _to_backup(api, sid, note="EBSCO sin suscripción")

    only = api.get("/api/sources", params={"subscription": True}).json()
    assert [s["id"] for s in only] == [sid]
    assert "suscripcion" in only[0]["tags"]
    rest = api.get("/api/sources", params={"subscription": False}).json()
    assert sid not in [s["id"] for s in rest] and rest

    text = api.get("/api/sources/export").content.decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(text), delimiter=";"))
    row = next(r for r in rows if r["titulo"] == "CINAHL")
    assert row["etiqueta_respaldo"] == "suscripcion" and row["nota_suscripcion"] == "EBSCO sin suscripción"
    assert next(r for r in rows if r["titulo"] == "Embase")["etiqueta_respaldo"] == ""

    wb = load_workbook(io.BytesIO(api.get("/api/sources/export.xlsx").content))
    ws = wb["Fuentes"]
    headers = [c.value for c in ws[2]]
    tag_col, note_col = headers.index("Respaldo") + 1, headers.index("Nota de suscripción") + 1
    row = next(r for r in range(3, ws.max_row + 1) if ws.cell(row=r, column=2).value == "CINAHL")
    assert ws.cell(row=row, column=tag_col).value == "suscripcion"
    assert ws.cell(row=row, column=note_col).value == "EBSCO sin suscripción"
    manual = wb["Consulta manual (tipo E)"]
    states = {manual.cell(row=r, column=1).value: manual.cell(row=r, column=3).value for r in range(3, manual.max_row + 1)}
    assert states["CINAHL"] == "En respaldo (suscripción)" and states["Embase"] == "Por validar"


def test_reactivate_puts_it_back_as_pending(api):  # noqa: F811
    sid = _manual(api, "Synapse")
    _to_backup(api, sid)
    assert api.post(f"/api/sources/{sid}/manual-review/reactivate", role="tomador_decisiones").status_code == 403

    res = api.post(f"/api/sources/{sid}/manual-review/reactivate", role="evaluador_tecnico")
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["in_backup"] == 0 and data["due"] == 1
    assert data["items"][0]["id"] == sid and data["items"][0]["due"] is True
    with api.db() as db:
        assert not manual_review.in_backup(db.get(Source, sid))
        assert db.query(AuditLog).filter(
            AuditLog.action == "manual_review_reactivate", AuditLog.entity_id == str(sid)
        ).count() == 1
    # Ya no esta en respaldo: reactivar otra vez no tiene sentido.
    assert api.post(f"/api/sources/{sid}/manual-review/reactivate").status_code == 409


def test_detect_subscription_in_previous_validations(api):  # noqa: F811
    old = _manual(api, "IHSI")
    fine = _manual(api, "Reuters")
    with api.db() as db:
        manual_review.record(db, db.get(Source, old), outcome="no_accesible", note="Descartado, SUSCRIPCIÓN", actor="ana@iets.org.co")
        manual_review.record(db, db.get(Source, fine), outcome="sin_novedades", note="sin novedades", actor="ana@iets.org.co")

    assert api.get("/api/sources/manual-review/subscription-candidates", role="tomador_decisiones").status_code == 403
    preview = api.get("/api/sources/manual-review/subscription-candidates", role="evaluador_tecnico").json()
    assert [c["id"] for c in preview] == [old]
    assert preview[0]["note"] == "Descartado, SUSCRIPCIÓN" and preview[0]["by"] and preview[0]["at"]
    with api.db() as db:  # la vista previa no escribe nada
        assert not manual_review.in_backup(db.get(Source, old))

    res = api.post("/api/sources/manual-review/subscription-candidates/apply", role="evaluador_tecnico",
                   json={"source_ids": [old, fine]})
    assert res.status_code == 200, res.text
    assert res.json() == {"applied": [old], "skipped": [fine]}
    with api.db() as db:
        src = db.get(Source, old)
        assert manual_review.in_backup(src) and src.usage_restrictions == "Descartado, SUSCRIPCIÓN"
        assert src.next_review_due is None
        assert not manual_review.in_backup(db.get(Source, fine))

    # Idempotente: ya no aparece y aplicar de nuevo no hace nada.
    assert api.get("/api/sources/manual-review/subscription-candidates").json() == []
    again = api.post("/api/sources/manual-review/subscription-candidates/apply", json={"source_ids": [old]}).json()
    assert again == {"applied": [], "skipped": [old]}
    with api.db() as db:
        assert db.get(Source, old).tags.count("suscripcion") == 1

    # Reactivada despues de la validacion, la deteccion no la vuelve a proponer.
    api.post(f"/api/sources/{old}/manual-review/reactivate")
    assert api.get("/api/sources/manual-review/subscription-candidates").json() == []
