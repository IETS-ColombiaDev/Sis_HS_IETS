"""Paginas publicas: buscador sin tildes, conteos, orden, descarga, ficha y transparencia."""
from __future__ import annotations

import datetime as dt

import pytest

from frente_a_helpers import Harness

from app.models import Cluster, EvaluationDoc, TechType, Technology
from app.routers import public_catalog

P = "/api/public"


@pytest.fixture()
def h():
    harness = Harness(public_catalog)
    public_catalog._hits.clear()
    yield harness
    public_catalog._hits.clear()
    harness.close()


def _seed(h):
    cycle = h.cycle(status="cerrado_consolidado")
    clusters = h.db.query(Cluster).order_by(Cluster.id).all()
    types = h.db.query(TechType).order_by(TechType.id).all()
    y25 = dt.datetime(2025, 6, 1, tzinfo=dt.timezone.utc)
    y26 = dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc)
    specs = [
        ("Alfa oncológico", "alfamab", clusters[0], types[0], "Fase III", y26, False, "Cáncer de pulmón avanzado", ["NCT01234567"]),
        ("Beta cardiaco", "betaxol", clusters[1], types[0], "Phase 2", y26 + dt.timedelta(days=5), False, "Insuficiencia cardíaca", []),
        ("Gamma dispositivo", "", clusters[1], types[1], "", y25, False, "Monitoreo remoto", []),
        ("Secreto confidencial", "secretmab", clusters[0], types[0], "Fase III", y26, True, "Cáncer de pulmón", []),
    ]
    out = {}
    for name, inn, cluster, kind, phase, when, secret, indication, ncts in specs:
        tech = Technology(
            commercial_name=name, inn_name=inn, cluster_id=cluster.id, tech_type_id=kind.id,
            development_phase=phase, status="publicada", indication=indication, nct_ids=ncts,
            manufacturer="Laboratorio Ñandú",
        )
        h.db.add(tech)
        h.db.flush()
        h.db.add(
            EvaluationDoc(
                cycle_id=cycle.id, technology_id=tech.id, status="publicado", confidential=secret, published_at=when,
                title=name, confidential_fields=["narrative"],
                body={"narrative": "Texto reservado", "mechanism": "Mecanismo público", "health_condition": indication},
            )
        )
        out[name.split()[0]] = tech
    h.db.commit()
    return out, clusters, types


def _names(res):
    return [i["commercial_name"].split()[0] for i in res.json()]


def test_search_ignores_accents_and_matches_every_word_across_fields(h):
    _seed(h)

    assert _names(h.client.get(f"{P}/technologies", params={"q": "CANCER pulmon"})) == ["Alfa"]
    assert _names(h.client.get(f"{P}/technologies", params={"q": "nct01234567"})) == ["Alfa"]
    assert set(_names(h.client.get(f"{P}/technologies", params={"q": "nandu"}))) == {"Alfa", "Beta", "Gamma"}
    assert _names(h.client.get(f"{P}/technologies", params={"q": "cardiaca alfa"})) == []
    assert "Secreto" not in _names(h.client.get(f"{P}/technologies", params={"q": "pulmon"}))


def test_list_items_carry_cluster_type_phase_and_excerpt_and_can_be_sorted(h):
    techs, clusters, types = _seed(h)

    recent = h.client.get(f"{P}/technologies")
    oldest = h.client.get(f"{P}/technologies", params={"sort": "antiguos"})
    by_name = h.client.get(f"{P}/technologies", params={"sort": "nombre"})
    bad = h.client.get(f"{P}/technologies", params={"sort": "inventado"})

    assert _names(recent) == ["Beta", "Alfa", "Gamma"]
    assert _names(oldest) == ["Gamma", "Alfa", "Beta"]
    assert _names(by_name) == ["Alfa", "Beta", "Gamma"]
    assert bad.status_code == 422
    alfa = next(i for i in recent.json() if i["id"] == techs["Alfa"].id)
    assert alfa["cluster"] == clusters[0].name and alfa["tech_type"] == types[0].name
    assert alfa["phase_code"] == "fase_iii" and alfa["phase_label"] == "Fase III"
    assert alfa["indication"] == "Cáncer de pulmón avanzado"
    assert recent.headers["x-total-count"] == "3"


def test_filters_report_how_many_fiches_each_option_has(h):
    _techs, clusters, _types = _seed(h)

    res = h.client.get(f"{P}/technologies/filters")
    data = res.json()

    assert data["total"] == 3
    assert {c["id"]: c["count"] for c in data["clusters"]} == {clusters[0].id: 1, clusters[1].id: 2}
    assert {p["code"]: p["count"] for p in data["phases"]} == {"fase_ii": 1, "fase_iii": 1, "sin_fase": 1}
    assert data["year_counts"] == {"2026": 2, "2025": 1}
    assert "max-age" in res.headers["cache-control"]


def test_catalog_download_applies_filters_and_never_carries_restricted_data(h):
    _techs, clusters, _types = _seed(h)

    res = h.client.get(f"{P}/technologies/export", params={"cluster_id": clusters[1].id})

    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/csv")
    text = res.content.decode("utf-8-sig")
    lines = text.strip().split("\n")
    assert lines[0].startswith("Título;Nombre comercial")
    assert len(lines) == 3 and "Beta cardiaco" in text and "Gamma dispositivo" in text
    assert "/expedientes/" in lines[1]
    assert "Secreto" not in text and "reservado" not in text.lower()


def test_fiche_orders_the_body_hides_reserved_fields_and_suggests_related(h):
    techs, clusters, types = _seed(h)

    res = h.client.get(f"{P}/technologies/{techs['Beta'].id}")
    secret = h.client.get(f"{P}/technologies/{techs['Secreto'].id}")

    assert res.status_code == 200 and secret.status_code == 404
    data = res.json()
    assert list(data["body"]) == ["health_condition", "mechanism"]
    assert "Texto reservado" not in str(data)
    assert data["cluster"] == clusters[1].name and data["tech_type"] == types[0].name
    assert data["phase_label"] == "Fase II" and data["version_label"].startswith("v")
    assert [r["id"] for r in data["related"]] == [techs["Gamma"].id]
    html = h.client.get(f"{P}/technologies/{techs['Beta'].id}/export").text
    assert "Publicada el 06/03/2026" in html and "Texto reservado" not in html


def test_stats_break_down_by_phase_year_and_type_without_confidential_fiches(h):
    techs, clusters, _types = _seed(h)

    data = h.client.get(f"{P}/strategy/stats").json()

    assert data["published"] == 3
    assert {c["id"]: c["value"] for c in data["by_cluster"]} == {clusters[0].id: 1, clusters[1].id: 2}
    assert [(p["code"], p["value"]) for p in data["by_phase"]] == [("fase_ii", 1), ("fase_iii", 1), ("sin_fase", 1)]
    assert [(y["year"], y["value"]) for y in data["by_year"]] == [(2025, 1), (2026, 2)]
    assert sum(t["value"] for t in data["by_type"]) == 3
    assert data["last_published_at"].startswith("2026-03-06")
    assert [r["id"] for r in data["recent"]][0] == techs["Beta"].id
    assert "Secreto" not in str(data) and "budget" not in str(data).lower()


def test_rate_limit_counts_each_visitor_behind_the_proxy_separately(h, monkeypatch):
    _seed(h)
    monkeypatch.setattr(public_catalog, "MAX_HITS", 3)

    one = [h.client.get(f"{P}/technologies", headers={"X-Forwarded-For": "200.1.1.1"}).status_code for _ in range(4)]
    other = h.client.get(f"{P}/technologies", headers={"X-Forwarded-For": "200.2.2.2"})
    blocked = h.client.get(f"{P}/technologies", headers={"X-Forwarded-For": "200.1.1.1"})

    assert one == [200, 200, 200, 429]
    assert other.status_code == 200
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) >= 1
