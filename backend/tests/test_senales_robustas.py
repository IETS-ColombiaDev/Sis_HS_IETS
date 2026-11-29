"""Señales capturadas: filtros, orden, desglose del cribado, historia con motivo, acciones en bloque y descarga."""
from __future__ import annotations

import datetime as dt

from frente_b_support import api  # noqa: F401  (fixture)

from app import priority
from app.models import AuditLog, Finding, Recommendation

LONG = "Resultados de un ensayo fase III con reducción sostenida de eventos y buena tolerancia en una cohorte amplia de pacientes adultos."


def _finding(api, source_id, title="Senal", **kw):  # noqa: F811
    res = api.post("/api/findings", json={"source_id": source_id, "title": title, **kw})
    assert res.status_code == 201, res.text
    return res.json()


def _titles(res):
    return [f["title"] for f in res.json()]


def test_filters_by_source_score_report_and_dates_and_searches_every_word(api):  # noqa: F811
    ema = api.add_source(title="Agencia Europea")
    fda = api.add_source(title="Agencia Americana")
    strong = _finding(api, ema, "Terapia génica cardiaca", horizon="inminente", technology_type="medicamento",
                      therapeutic_area="Cardiología", summary=LONG, technology="Genocor")
    weak = _finding(api, fda, "Nota de prensa", summary="corto")
    old = _finding(api, fda, "Dispositivo antiguo", technology_type="dispositivo")
    with api.db() as db:
        db.get(Finding, old["id"]).created_at = dt.datetime(2025, 1, 15, tzinfo=dt.timezone.utc)
        db.add(Recommendation(finding_id=strong["id"], title="Informe", content="x", impact="alto", status="borrador"))
        db.commit()

    by_source = api.get(f"/api/findings?source_id={fda}")
    high = api.get("/api/findings?min_score=70")
    with_report = api.get("/api/findings?has_report=true")
    without = api.get("/api/findings?has_report=false")
    recent = api.get("/api/findings?created_from=2026-01-01")
    until = api.get("/api/findings?created_to=2025-12-31")
    words = api.get("/api/findings?q=cardiologia+europea".replace("cardiologia", "cardiolog"))
    none = api.get("/api/findings?q=cardiolog+americana")

    assert sorted(_titles(by_source)) == ["Dispositivo antiguo", "Nota de prensa"] and by_source.headers["x-total-count"] == "2"
    assert _titles(high) == [strong["title"]] and strong["screening_score"] >= 70 > weak["screening_score"]
    assert _titles(with_report) == [strong["title"]] and len(without.json()) == 2
    assert "Dispositivo antiguo" not in _titles(recent) and _titles(until) == ["Dispositivo antiguo"]
    assert _titles(words) == [strong["title"]] and none.json() == []
    assert api.get("/api/findings?created_from=ayer").status_code == 422
    assert api.get("/api/findings?link_type=raro").status_code == 422


def test_sorts_by_score_title_and_age(api):  # noqa: F811
    sid = api.add_source()
    _finding(api, sid, "Beta", horizon="emergente")
    _finding(api, sid, "alfa", horizon="inminente", technology_type="medicamento")
    _finding(api, sid, "Gamma")

    assert _titles(api.get("/api/findings?sort=cribado"))[0] == "alfa"
    assert _titles(api.get("/api/findings?sort=titulo")) == ["alfa", "Beta", "Gamma"]
    assert _titles(api.get("/api/findings?sort=antiguas")) == ["Beta", "alfa", "Gamma"]
    assert _titles(api.get("/api/findings")) == ["Gamma", "alfa", "Beta"]
    assert api.get("/api/findings?sort=inventado").status_code == 422


def test_stats_offer_sources_horizons_types_and_stale_new_signals(api):  # noqa: F811
    a = api.add_source(title="Fuente A")
    b = api.add_source(title="Fuente B")
    _finding(api, a, "Uno", horizon="inminente", technology_type="medicamento")
    _finding(api, a, "Dos", horizon="emergente", technology_type="dispositivo")
    stale = _finding(api, b, "Tres")
    with api.db() as db:
        db.get(Finding, stale["id"]).created_at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=45)
        db.commit()

    stats = api.get("/api/findings/stats").json()
    narrowed = api.get(f"/api/findings/stats?source_id={a}").json()

    assert stats["sources"] == [{"id": a, "title": "Fuente A", "count": 2}, {"id": b, "title": "Fuente B", "count": 1}]
    assert stats["by_horizon"] == {"inminente": 1, "emergente": 1, "sin_horizonte": 1}
    assert stats["by_type"]["medicamento"] == 1 and stats["by_type"]["dispositivo"] == 1
    assert stats["stale_new"] == 1 and stats["stale_days"] == 30
    # Al filtrar por una fuente, el selector sigue ofreciendo las demás.
    assert narrowed["total"] == 2 and len(narrowed["sources"]) == 2


def test_the_score_is_explained_criterion_by_criterion(api):  # noqa: F811
    sid = api.add_source()
    item = _finding(api, sid, "Terapia X fase III", horizon="inminente", technology_type="medicamento", summary="breve")

    data = api.get(f"/api/findings/{item['id']}/score").json()

    by_key = {i["key"]: i for i in data["items"]}
    assert data["score"] == item["screening_score"] == sum(i["points"] for i in data["items"])
    assert by_key["horizonte"]["earned"] and by_key["horizonte"]["points"] == 35
    assert by_key["regulatorio"]["earned"] and "fase iii" in by_key["regulatorio"]["detail"]
    assert not by_key["ensayo"]["earned"] and "ya sumó" in by_key["ensayo"]["detail"]
    assert not by_key["resumen"]["earned"] and "5 caracteres (mínimo 120)" in by_key["resumen"]["detail"]
    assert not by_key["area"]["earned"] and by_key["area"]["max"] == 8
    assert data["threshold"] == 70 and data["highlighted"] is False
    assert api.get("/api/findings/999999/score").status_code == 404
    # El desglose y el puntaje guardado salen del mismo cálculo.
    sample = {"horizon": "transicional", "technology_type": "digital", "summary": LONG, "technology": "Zeta", "title": "Otra"}
    assert priority.compute_screening_score(**sample) == sum(i["points"] for i in priority.explain_screening_score(**sample))


def test_history_tells_the_capture_the_edits_and_each_status_change_with_its_reason(api):  # noqa: F811
    sid = api.add_source()
    item = _finding(api, sid, "Señal con historia")

    api.put(f"/api/findings/{item['id']}", json={"summary": "Resumen corregido", "phase": "Fase II"})
    api.put(f"/api/findings/{item['id']}", json={"status": "descartado", "reason": "Es una nota de prensa sin tecnología"})
    api.put(f"/api/findings/{item['id']}", json={"status": "descartado"})  # sin cambio: no deja evento

    history = api.get(f"/api/findings/{item['id']}/history").json()

    assert [h["label"] for h in history] == ["Cambio de estado", "Señal editada", "Señal capturada"]
    assert history[0]["detail"] == "nuevo → descartado · Motivo: Es una nota de prensa sin tecnología"
    assert history[1]["detail"] == "Cambió: resumen, fase"
    assert history[0]["actor"]
    with api.db() as db:
        assert db.query(AuditLog).filter(AuditLog.action == "finding:status").count() == 1


def test_bulk_status_changes_many_signals_once_and_reports_what_happened(api):  # noqa: F811
    sid = api.add_source()
    ids = [_finding(api, sid, f"Ruido {i}")["id"] for i in range(3)]
    api.put(f"/api/findings/{ids[0]}", json={"status": "descartado"})

    res = api.post("/api/findings/bulk-status", json={"ids": [*ids, ids[1], 999999], "status": "descartado", "reason": "Ruido de la fuente"})
    denied = api.post("/api/findings/bulk-status", role="tomador_decisiones", json={"ids": ids, "status": "nuevo"})
    invalid = api.post("/api/findings/bulk-status", json={"ids": ids, "status": "inventado"})
    empty = api.post("/api/findings/bulk-status", json={"ids": [], "status": "nuevo"})

    assert res.status_code == 200
    assert res.json() == {"requested": 4, "found": 3, "changed": 2, "unchanged": 1, "missing": 1, "status": "descartado"}
    assert denied.status_code == 403 and invalid.status_code == 422 and empty.status_code == 422
    assert api.get("/api/findings/stats").json()["by_status"] == {"descartado": 3}
    assert "Motivo: Ruido de la fuente" in api.get(f"/api/findings/{ids[2]}/history").json()[0]["detail"]
    with api.db() as db:
        summary = db.query(AuditLog).filter(AuditLog.action == "finding:bulk_status").one()
        assert summary.new_value["changed"] == 2 and summary.new_value["reason"] == "Ruido de la fuente"


def test_export_respects_the_filters_neutralises_formulas_and_is_audited(api):  # noqa: F811
    sid = api.add_source(title="Fuente CSV")
    _finding(api, sid, "=HYPERLINK(\"http://malo\")", horizon="inminente")
    _finding(api, sid, "Otra señal", horizon="emergente")

    res = api.get("/api/findings/export?horizon=inminente")

    text = res.content.decode("utf-8-sig")
    lines = text.strip().split("\n")
    assert res.status_code == 200 and res.headers["content-type"].startswith("text/csv")
    assert lines[0].startswith("Título;Tecnología;Tipo;Horizonte") and len(lines) == 2
    assert lines[1].startswith("\"'=HYPERLINK") and "Fuente CSV" in lines[1]
    with api.db() as db:
        log = db.query(AuditLog).filter(AuditLog.action == "finding:export").one()
        assert log.new_value == {"rows": 1, "filters": {"horizon": "inminente"}}


def test_too_long_values_are_rejected_with_a_clear_message(api):  # noqa: F811
    sid = api.add_source()
    item = _finding(api, sid, "Corta")

    long_title = api.put(f"/api/findings/{item['id']}", json={"title": "x" * 601})
    long_reason = api.put(f"/api/findings/{item['id']}", json={"status": "revisado", "reason": "y" * 501})

    assert long_title.status_code == 422 and "600 caracteres" in long_title.json()["detail"]
    assert long_reason.status_code == 422
