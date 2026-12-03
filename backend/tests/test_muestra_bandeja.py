"""TEMPORAL: piloto de muestreo de la bandeja (POST /api/technologies/staging/sample)."""
from __future__ import annotations

import io

import pytest
from openpyxl import load_workbook

from app import staging_sample
from app.models import AuditLog, Source, TechType, Technology
from frente_b_support import api  # noqa: F401  (fixture)

URL = "/api/technologies/staging/sample"


def _seed_inbox(api, per_type=(40, 25, 8, 3), without_type=6) -> dict[int, list[int]]:
    """Señales en la bandeja repartidas por tipología. Devuelve {tech_type_id: [ids]}."""
    out: dict[int, list[int]] = {}
    with api.db() as db:
        types = db.query(TechType).order_by(TechType.id).all()
        assert len(types) >= len(per_type)
        src = Source(title="Fuente A", url="https://a.example.org")
        db.add(src)
        db.flush()
        for tt, count in zip(types, per_type):
            for i in range(count):
                t = Technology(
                    commercial_name=f"{tt.name} {i}", status="capturada_no_asignada",
                    tech_type_id=tt.id, source_id=src.id, url=f"https://a.example.org/{tt.id}/{i}",
                )
                db.add(t)
                db.flush()
                out.setdefault(tt.id, []).append(t.id)
        for i in range(without_type):
            t = Technology(commercial_name=f"Sin tipo {i}", status="capturada_no_asignada")
            db.add(t)
            db.flush()
            out.setdefault(0, []).append(t.id)
        db.commit()
    return out


def _sample(api, role="superadmin", **body):
    return api.post(URL, role=role, json={"n": 30, **body})


def _ids(res) -> list[int]:
    wb = load_workbook(io.BytesIO(res.content))
    ws = wb["Evaluación"]
    return [row[0] for row in ws.iter_rows(min_row=2, values_only=True) if row[0] is not None]


@pytest.fixture(autouse=True)
def _no_corroboration_refresh(monkeypatch):
    """Los grupos de duplicados se fijan a mano: la corroboración real no los recalcula."""
    from app import corroboration

    monkeypatch.setattr(corroboration, "refresh_for_read", lambda db: {})


def test_same_seed_same_ids_and_audit(api):
    _seed_inbox(api)
    a = _sample(api, seed=7)
    b = _sample(api, seed=7)
    c = _sample(api, seed=8)
    assert a.status_code == 200, a.text
    assert a.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert _ids(a) == _ids(b)
    assert _ids(a) != _ids(c)
    with api.db() as db:
        logs = db.query(AuditLog).filter(AuditLog.action == "staging:sample").order_by(AuditLog.id).all()
        assert len(logs) == 3
        assert logs[0].new_value["params"]["seed"] == 7
        assert logs[0].new_value["ids"] == _ids(a)


def test_allocation_sums_to_n_and_respects_minimum():
    sizes = {1: 400, 2: 120, 3: 30, 4: 3, 0: 12}
    alloc = staging_sample.allocate(sizes, 95, 5)
    assert sum(alloc.values()) == 95
    assert alloc[4] == 3  # estrato pequeño: entra completo
    assert all(alloc[k] >= min(5, sizes[k]) for k in sizes)
    assert all(alloc[k] <= sizes[k] for k in sizes)
    assert alloc[1] > alloc[2] > alloc[3]
    # Mínimo imposible de cumplir en todos: se reduce parejo y la suma sigue siendo n.
    many = {k: 50 for k in range(1, 13)}
    tight = staging_sample.allocate(many, 10, 5)
    assert sum(tight.values()) == 10
    # Muestra más grande que la población: todas.
    assert staging_sample.allocate({1: 4, 2: 3}, 50, 5) == {1: 4, 2: 3}


def test_endpoint_allocation_matches_design(api):
    _seed_inbox(api)
    res = _sample(api, n=30, min_por_estrato=5, seed=3)
    wb = load_workbook(io.BytesIO(res.content))
    assert len(_ids(res)) == 30
    with api.db() as db:
        log = db.query(AuditLog).filter(AuditLog.action == "staging:sample").one()
        alloc = log.new_value["allocation"]
    assert sum(alloc.values()) == 30
    assert min(alloc.values()) >= 3  # el estrato de 3 señales entra completo
    assert wb["Diseño"]["B1"].value == 3  # semilla


def test_duplicates_counted_once(api):
    groups = _seed_inbox(api, per_type=(10,), without_type=0)
    ids = groups[next(iter(groups))]
    keep, dup1, dup2 = ids[0], ids[1], ids[2]
    with api.db() as db:
        for tid, others in ((keep, [dup1, dup2]), (dup1, [keep]), (dup2, [keep])):
            db.get(Technology, tid).corroborating = [{"technology_id": o} for o in others]
        db.commit()
        reps, members = staging_sample.representatives(
            db.query(Technology).filter(Technology.status == "capturada_no_asignada").all()
        )
    assert len(reps) == 8
    assert members[keep] == sorted([keep, dup1, dup2])
    res = _sample(api, n=10, min_por_estrato=0)
    got = _ids(res)
    assert len(got) == 8 and keep in got and dup1 not in got and dup2 not in got


def test_four_sheets_and_hidden_suggestion(api):
    _seed_inbox(api)
    res = _sample(api, n=20, doble_revision=5)
    wb = load_workbook(io.BytesIO(res.content))
    assert {"Instrucciones", "Evaluación", "Diseño", "Sugerencia_sistema"} <= set(wb.sheetnames)
    assert wb["Sugerencia_sistema"].sheet_state == "veryHidden"
    for name in ("Instrucciones", "Evaluación", "Diseño"):
        assert wb[name].sheet_state == "visible"
    ev = wb["Evaluación"]
    headers = [c.value for c in ev[1]]
    assert "Sugerencia" not in " ".join(str(h) for h in headers)
    double = [r[5] for r in ev.iter_rows(min_row=2, values_only=True)]
    assert double.count("Sí") == 5
    assert len(ev.data_validations.dataValidation) == 6
    sug_ids = [r[0] for r in wb["Sugerencia_sistema"].iter_rows(min_row=2, values_only=True)]
    assert sug_ids == _ids(res)


def test_priority_sources_are_oversampled(api):
    with api.db() as db:
        tt = db.query(TechType).order_by(TechType.id).first()
        a, b = Source(title="A", url="https://a.org"), Source(title="B", url="https://b.org")
        db.add_all([a, b])
        db.flush()
        for i in range(100):
            db.add(Technology(commercial_name=f"x{i}", status="capturada_no_asignada", tech_type_id=tt.id,
                              source_id=a.id if i % 2 else b.id))
        db.commit()
        src_a, src_b = a.id, b.id
        hits_plain = hits_prior = 0
        for seed in range(20):
            plain = staging_sample.draw(db, n=20, seed=seed, min_per_stratum=0, double_review=0)
            prior = staging_sample.draw(db, n=20, seed=seed, min_per_stratum=0, double_review=0, priority_sources=[src_a])
            hits_plain += sum(1 for r in plain["rows"] if r["tech"].source_id == src_a)
            hits_prior += sum(1 for r in prior["rows"] if r["tech"].source_id == src_a)
    assert hits_prior > hits_plain
    assert src_b


def test_forbidden_without_permission(api):
    _seed_inbox(api)
    res = _sample(api, role="revisor_pares")
    assert res.status_code == 403
    assert api.get(f"{URL}/state", role="revisor_pares").status_code == 403


@pytest.mark.parametrize("body", [{"n": 5}, {"n": 301}])
def test_n_out_of_range(api, body):
    assert api.post(URL, json=body).status_code == 422


def test_empty_inbox(api):
    assert _sample(api).status_code == 422


def test_background_when_ai_would_run(api, monkeypatch):
    """Con IA la sugerencia es lenta: 202, avance en /state y archivo en /file."""
    import threading

    from app import database

    _seed_inbox(api)
    monkeypatch.setattr(staging_sample, "ai_would_run", lambda db: True)
    monkeypatch.setattr(database, "SessionLocal", api.Session)
    res = _sample(api, n=20, seed=11)
    assert res.status_code == 202, res.text
    assert res.json()["background"] is True
    for thread in threading.enumerate():
        if thread.name == "staging-sample":
            thread.join(timeout=60)
    state = api.get(f"{URL}/state").json()
    assert state["ready"] and not state["error"], state
    file = api.get(f"{URL}/file")
    assert file.status_code == 200
    wb = load_workbook(io.BytesIO(file.content))
    assert wb["Sugerencia_sistema"].sheet_state == "veryHidden"
    with api.db() as db:
        log = db.query(AuditLog).filter(AuditLog.action == "staging:sample").one()
    assert [r[0] for r in wb["Evaluación"].iter_rows(min_row=2, values_only=True)] == log.new_value["ids"]


def test_weights_by_substratum_sum_to_population(api):
    """Con fuentes prioritarias el peso va por tipología × prioritaria: Σ pesos = N."""
    with api.db() as db:
        types = db.query(TechType).order_by(TechType.id).limit(2).all()
        a, b = Source(title="A", url="https://a.org"), Source(title="B", url="https://b.org")
        db.add_all([a, b])
        db.flush()
        for tt, count in zip(types, (60, 25)):
            for i in range(count):
                db.add(Technology(commercial_name=f"{tt.name} {i}", status="capturada_no_asignada",
                                  tech_type_id=tt.id, source_id=a.id if i % 3 == 0 else b.id))
        for i in range(7):
            db.add(Technology(commercial_name=f"Sin tipo {i}", status="capturada_no_asignada", source_id=a.id))
        db.commit()
        for seed in (1, 2, 2026):
            drawn = staging_sample.draw(db, n=30, seed=seed, min_per_stratum=5, double_review=0, priority_sources=[a.id])
            assert sum(r["weight"] for r in drawn["rows"]) == pytest.approx(drawn["representatives"])
            assert sum(d["N"] for d in drawn["design"]) == drawn["representatives"] == 92
            # Dentro de una tipología con ambas fuentes, las prioritarias pesan menos (salen el doble).
            subs = {(d["key"], d["priority"]): d["weight"] for d in drawn["design"] if d["n"]}
            first = types[0].id
            if (first, True) in subs and (first, False) in subs:
                assert subs[(first, True)] < subs[(first, False)]


def test_instructions_sheet_layout(api):
    _seed_inbox(api)
    res = _sample(api, n=20, seed=44)
    ws = load_workbook(io.BytesIO(res.content))["Instrucciones"]
    assert ws["A1"].value == "Prueba piloto · Señales de la Bandeja de entrada"
    assert "A1:F1" in {str(r) for r in ws.merged_cells.ranges}
    assert ws["A1"].fill.fgColor.rgb.endswith("082836") and ws["A1"].font.color.rgb.endswith("FFFFFF")
    assert ws["A2"].value.startswith("Semilla 44 · 20 señales · generado el ")
    assert ws.sheet_view.showGridLines is False
    assert ws.page_setup.orientation == "portrait"
    texts = [str(c.value) for row in ws.iter_rows() for c in row if c.value]
    joined = "\n".join(texts)
    for expected in ("¿Para qué sirve?", "Cómo evaluar", "Cómo responder", "Parcial / Nueva indicación",
                     "1.  Por favor evalúe solo en la pestaña «Evaluación».", "Importante:"):
        assert expected in joined
    assert max(c.column for row in ws.iter_rows() for c in row if c.value) <= 6
    assert all(ws.row_dimensions[r].height for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value)
