"""Listado de la cola de moderacion: filtro de antiguas, limite, busqueda literal y duplicados."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from frente_b_support import api  # noqa: F401  (fixture)

from app import submission_service
from app.models import Submission


def _add(api, **kw) -> int:
    data = {"commercial_name": "Producto", "inn_name": "", "submitter_email": "a@example.org", "status": "recibida"}
    data.update(kw)
    with api.db() as db:
        row = Submission(**data)
        db.add(row)
        db.commit()
        return row.id


def test_stale_filter_runs_before_limit(api):
    old = _add(api, commercial_name="Antigua", created_at=datetime.now(timezone.utc) - timedelta(days=10))
    _add(api, commercial_name="Antigua decidida", status="aceptada", created_at=datetime.now(timezone.utc) - timedelta(days=20))
    for i in range(5):
        _add(api, commercial_name=f"Reciente {i}")
    # Antes se tomaban las 3 mas recientes y despues se filtraban: la antigua nunca salia.
    res = api.get("/api/submissions", params={"stale": "true", "limit": 3})
    assert res.status_code == 200
    assert [r["id"] for r in res.json()] == [old]


def test_limit_must_be_between_1_and_300(api):
    assert api.get("/api/submissions", params={"limit": 0}).status_code == 422
    assert api.get("/api/submissions", params={"limit": -5}).status_code == 422
    assert api.get("/api/submissions", params={"limit": 301}).status_code == 422
    assert api.get("/api/submissions", params={"limit": 1}).status_code == 200


def test_search_treats_percent_and_underscore_literally(api):
    pct = _add(api, commercial_name="Crema 100% natural")
    _add(api, commercial_name="Crema 100 natural")
    under = _add(api, commercial_name="gen_x")
    _add(api, commercial_name="genax")

    res = api.get("/api/submissions", params={"q": "100%"})
    assert [r["id"] for r in res.json()] == [pct]
    res = api.get("/api/submissions", params={"q": "gen_x"})
    assert [r["id"] for r in res.json()] == [under]
    # Un solo comodin ya no lo devuelve todo.
    res = api.get("/api/submissions", params={"q": "%"})
    assert [r["id"] for r in res.json()] == [pct]


def test_list_looks_for_duplicates_only_among_name_or_inn_candidates(api, monkeypatch):
    listed = _add(api, commercial_name="Novamab", inn_name="nova-mab", status="recibida")
    by_name = _add(api, commercial_name="NOVAMAB ", status="rechazada", submitter_email="b@example.org")
    by_inn = _add(api, commercial_name="Otro nombre", inn_name="Nova MAB", status="aceptada")
    unrelated = _add(api, commercial_name="Ajeno", inn_name="ajenol", status="aceptada")

    seen_pools: list[list[int]] = []
    original = submission_service.duplicates_of

    def spy(db, row, pool=None):
        assert pool is not None, "el listado debe pasar un conjunto de candidatos"
        seen_pools.append([p.id for p in pool])
        return original(db, row, pool)

    monkeypatch.setattr(submission_service, "duplicates_of", spy)
    res = api.get("/api/submissions", params={"status": "recibida"})
    assert res.status_code == 200
    body = res.json()
    assert [r["id"] for r in body] == [listed]
    assert sorted(d["id"] for d in body[0]["duplicates"]) == sorted([by_name, by_inn])
    assert seen_pools and unrelated not in seen_pools[0]
