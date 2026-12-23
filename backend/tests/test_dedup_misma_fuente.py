"""D-02: la misma senal capturada en distintas fechas en la misma fuente entra una sola vez.

Casos tomados de la revision de la matriz (Lorena, 10 de 26 fuentes con
repetidos): Abbott, Amgen, AstraZeneca, GE, Gilead y J&J.
"""
from datetime import datetime, timedelta, timezone

import pytest
from frente_b_support import api  # noqa: F401  (fixture)

from app import scraper, signal_dedup
from app.models import Cluster, Finding, MergeProposal, Note, Recommendation, Source, Technology, TechType

# (fuente, captura del primer dia, captura del segundo dia): misma senal escrita distinto.
CASOS = [
    ("abbott", "FreeStyle Libre 3 Plus", "FreeStyle Libre® 3 Plus"),
    ("amgen", "Imdelltra (tarlatamab)", "IMDELLTRA  (tarlatamab)"),
    ("astrazeneca", "Datroway™", "DATROWAY"),
    ("ge", "Flyrcado (flurpiridaz F 18)", "Flyrcado (Flurpiridaz F-18)"),
    ("gilead", "Yeztugo (lenacapavir)", "Yeztugo® (lenacapavír)"),
    ("jnj", "Tremfya (guselkumab)", "TREMFYA® (guselkumab)"),
]


@pytest.fixture(autouse=True)
def _sin_matriz_empaquetada(monkeypatch, tmp_path):
    from app import link_matrix, source_matrix

    monkeypatch.setattr(link_matrix, "DATA_FILE", tmp_path / "sin_matriz_enlaces.json")
    source_matrix._cache = None
    yield
    source_matrix._cache = None


def test_name_key_ignores_case_accents_trademarks_and_spacing():
    assert signal_dedup.name_key("  FreeStyle Libre®  3 Plus ") == "freestyle libre 3 plus"
    assert signal_dedup.name_key("Datroway™") == signal_dedup.name_key("DATROWAY")
    assert signal_dedup.name_key("Yeztugo (lenacapavír)") == "yeztugo lenacapavir"
    assert signal_dedup.name_key("Alinity m HR-HPV") == signal_dedup.name_key("Alinity m HR HPV")
    assert signal_dedup.name_key("Kardia(TM) Mobile") == "kardia mobile"
    assert signal_dedup.name_key("") == ""


def test_different_products_keep_different_keys():
    assert signal_dedup.name_key("Alinity i TBI") != signal_dedup.name_key("i-STAT TBI")
    assert signal_dedup.name_key("Keytruda") != signal_dedup.name_key("Keytruda Qlex")


def _scan(api, monkeypatch, sid, items):
    page = "<html><body><h2>Pipeline</h2></body></html>"
    monkeypatch.setattr(scraper, "fetch_url", lambda url, timeout=None, retries=None: (200, "text/html", page, page.encode()))
    monkeypatch.setattr(scraper, "_enrich_with_ai", lambda *a, **k: [dict(i) for i in items])
    with api.db() as db:
        scraper.scrape_source(db, db.get(Source, sid), triggered_by="test")


def _item(name, url, area=""):
    return {"title": name, "technology": name, "technology_type": "medicamento", "therapeutic_area": area,
            "summary": "", "url": url, "horizon": ""}


@pytest.mark.parametrize("org,first,second", CASOS, ids=[c[0] for c in CASOS])
def test_repeated_capture_keeps_one_signal_with_the_last_date(api, monkeypatch, org, first, second):
    base = f"https://www.{org}.example.com"
    sid = api.add_source(url=base, connector="html", connector_config={},
                         scan_profile={"web_search": False, "ocr": False, "max_pages": 1})
    _scan(api, monkeypatch, sid, [_item(first, f"{base}/news/2026-12-01")])
    with api.db() as db:
        original = db.query(Finding).filter(Finding.source_id == sid).one()
        first_id, first_created = original.id, original.created_at

    # Otra corrida, otra URL y el nombre escrito distinto: es la misma senal.
    _scan(api, monkeypatch, sid, [_item(second, f"{base}/news/2026-12-15?utm=x")])
    with api.db() as db:
        rows = db.query(Finding).filter(Finding.source_id == sid).all()
        assert len(rows) == 1
        kept = rows[0]
        assert kept.id == first_id and kept.created_at == first_created
        assert kept.capture_count == 2
        assert kept.last_seen_at is not None
        assert db.query(Technology).filter(Technology.source_id == sid).count() == 1


def test_same_url_again_only_updates_the_last_date(api, monkeypatch):
    base = "https://www.abbott.example.com"
    sid = api.add_source(url=base, connector="html", connector_config={},
                         scan_profile={"web_search": False, "ocr": False, "max_pages": 1})
    item = _item("TriClip G5", f"{base}/products/triclip")
    _scan(api, monkeypatch, sid, [item])
    with api.db() as db:
        first_seen = db.query(Finding).filter(Finding.source_id == sid).one().last_seen_at
    _scan(api, monkeypatch, sid, [item])
    with api.db() as db:
        row = db.query(Finding).filter(Finding.source_id == sid).one()
        assert row.capture_count == 2
        assert row.last_seen_at.replace(tzinfo=None) >= first_seen.replace(tzinfo=None)


def test_repeated_rows_in_one_run_add_the_indication_without_duplicating(api, monkeypatch):
    base = "https://www.amgen.example.com"
    sid = api.add_source(url=base, connector="html", connector_config={},
                         scan_profile={"web_search": False, "ocr": False, "max_pages": 1})
    _scan(api, monkeypatch, sid, [
        _item("Tarlatamab", f"{base}/pipeline#1", "Small cell lung cancer"),
        _item("TARLATAMAB", f"{base}/pipeline#2", "Neuroendocrine prostate cancer"),
        _item("tarlatamab", f"{base}/pipeline#3", "Small cell lung cancer"),
    ])
    with api.db() as db:
        row = db.query(Finding).filter(Finding.source_id == sid).one()
        assert "Small cell lung cancer" in row.therapeutic_area
        assert "Neuroendocrine prostate cancer" in row.therapeutic_area
        assert row.capture_count == 1


def test_other_link_of_the_same_organization_is_the_same_source(api, monkeypatch):
    news = api.add_source(url="https://www.gilead.example.com/news", connector="html", connector_config={},
                          scan_profile={"web_search": False, "ocr": False, "max_pages": 1})
    pipe = api.add_source(url="https://www.gilead.example.com/pipeline", connector="html", connector_config={},
                          scan_profile={"web_search": False, "ocr": False, "max_pages": 1})
    _scan(api, monkeypatch, news, [_item("Yeztugo", "https://www.gilead.example.com/news/yeztugo")])
    _scan(api, monkeypatch, pipe, [_item("YEZTUGO®", "https://www.gilead.example.com/pipeline/hiv")])
    with api.db() as db:
        assert db.query(Finding).filter(Finding.source_id.in_([news, pipe])).count() == 1


def _legacy(db, sid, name, url, created, status="nuevo"):
    finding = Finding(source_id=sid, title=name, technology=name, url=url, content_hash=f"h-{url}",
                      status=status, created_at=created)
    db.add(finding)
    db.flush()
    db.add(Technology(finding_id=finding.id, source_id=sid, commercial_name=name,
                      status="capturada_no_asignada", source_channel="proactiva"))
    return finding


def test_old_duplicates_are_joined_in_the_next_capture(api, monkeypatch):
    """Lo que entro repetido antes de D-02 se junta en la siguiente corrida de la fuente."""
    base = "https://www.astrazeneca.example.com"
    sid = api.add_source(url=base, connector="html", connector_config={},
                         scan_profile={"web_search": False, "ocr": False, "max_pages": 1})
    day = datetime(2026, 11, 1, tzinfo=timezone.utc)
    with api.db() as db:
        first = _legacy(db, sid, "Datroway", f"{base}/a", day)
        _legacy(db, sid, "DATROWAY™", f"{base}/b", day + timedelta(days=3))
        _legacy(db, sid, "Datroway", f"{base}/c", day + timedelta(days=9))
        db.commit()
        first_id = first.id
    _scan(api, monkeypatch, sid, [])
    with api.db() as db:
        rows = db.query(Finding).filter(Finding.source_id == sid).all()
        assert [r.id for r in rows] == [first_id]
        assert rows[0].capture_count == 3
        assert rows[0].last_seen_at.replace(tzinfo=None) == (day + timedelta(days=9)).replace(tzinfo=None)
        assert db.query(Technology).filter(Technology.source_id == sid).count() == 1


def test_duplicates_with_team_work_are_never_removed(api):
    base = "https://www.ge.example.com"
    sid = api.add_source(url=base, connector="html", connector_config={})
    day = datetime(2026, 11, 1, tzinfo=timezone.utc)
    with api.db() as db:
        _legacy(db, sid, "Flyrcado", f"{base}/a", day)
        reviewed = _legacy(db, sid, "Flyrcado", f"{base}/b", day + timedelta(days=1), status="revisado").id
        db.commit()
        state = signal_dedup.consolidate(db, [sid])
        db.commit()
        # La revisada se conserva y la que nadie toco se junta en ella.
        assert state["removed"] == 1 and state["kept_with_work"] == 0
        kept = db.query(Finding).filter(Finding.source_id == sid).one()
        assert kept.id == reviewed and kept.status == "revisado" and kept.capture_count == 2


DAY = datetime(2026, 11, 1, tzinfo=timezone.utc)


def _three_copies(api, org):
    """Tres capturas de la misma senal, como las deja la captura: con tipologia y condicion automaticas."""
    base = f"https://www.{org}.example.com"
    sid = api.add_source(url=base, connector="html", connector_config={})
    with api.db() as db:
        kind = db.query(TechType).order_by(TechType.id).first()
        rows = [_legacy(db, sid, "Flyrcado", f"{base}/{n}", DAY + timedelta(days=n)) for n in range(3)]
        db.flush()
        for row in rows:
            tech = db.query(Technology).filter(Technology.finding_id == row.id).one()
            tech.tech_type_id, tech.condition = kind.id, "emergente"
        db.commit()
        ids = [r.id for r in rows]
        techs = [db.query(Technology.id).filter(Technology.finding_id == i).scalar() for i in ids]
    return sid, ids, techs


def _consolidate(api, sid):
    with api.db() as db:
        state = signal_dedup.consolidate(db, [sid])
        db.commit()
        left = db.query(Finding).filter(Finding.source_id == sid).order_by(Finding.id).all()
        kept_id = next(iter(state["index"].values())).id
        return state, kept_id, {f.id: f.capture_count for f in left}


def test_the_classified_copy_is_kept_and_absorbs_the_others(api):
    """Tres copias y la segunda clasificada (sigue en la bandeja): queda la clasificada, no la mas antigua."""
    sid, ids, techs = _three_copies(api, "ge")
    with api.db() as db:
        cluster, kind = db.query(Cluster).first().id, db.query(TechType).order_by(TechType.id.desc()).first().id
    body = {"cluster_id": cluster, "tech_type_id": kind, "condition": "nueva"}
    assert api.put(f"/api/technologies/{techs[1]}", json=body).status_code == 200

    state, kept_id, left = _consolidate(api, sid)
    assert state["removed"] == 2 and state["kept_with_work"] == 0
    assert kept_id == ids[1] and left == {ids[1]: 3}
    with api.db() as db:
        kept = db.get(Finding, ids[1])
        assert kept.last_seen_at.replace(tzinfo=None) == (DAY + timedelta(days=2)).replace(tzinfo=None)
        tech = db.query(Technology).filter(Technology.source_id == sid).one()
        assert (tech.id, tech.cluster_id, tech.tech_type_id, tech.condition) == (techs[1], cluster, kind, "nueva")
        assert tech.status == "capturada_no_asignada"


def test_automatic_type_and_condition_are_not_team_work(api):
    """La captura llena sola tipologia y condicion: eso no puede apagar la desduplicacion."""
    sid, ids, _techs = _three_copies(api, "abbott")
    state, kept_id, left = _consolidate(api, sid)
    assert state["removed"] == 2 and kept_id == ids[0] and left == {ids[0]: 3}


@pytest.mark.parametrize("work", ["cluster", "tipologia", "condicion", "texto", "senal", "nota", "informe", "distintas"])
def test_any_team_work_protects_the_copy(api, work):
    sid, ids, techs = _three_copies(api, "amgen")
    with api.db() as db:
        cluster, kind = db.query(Cluster).first().id, db.query(TechType).order_by(TechType.id.desc()).first().id
    edits = {"cluster": {"cluster_id": cluster}, "tipologia": {"tech_type_id": kind},
             "condicion": {"condition": "ninguna"}, "texto": {"manufacturer": "GE HealthCare"}}
    if work in edits:
        assert api.put(f"/api/technologies/{techs[1]}", json=edits[work]).status_code == 200
    elif work == "senal":
        assert api.put(f"/api/findings/{ids[1]}", json={"summary": "Corregido por el equipo"}).status_code == 200
    else:
        with api.db() as db:
            if work == "nota":
                db.add(Note(entity_type="finding", entity_id=ids[1], content="Revisar con cardiología"))
            elif work == "informe":
                db.add(Recommendation(finding_id=ids[1], title="Informe"))
            else:
                other = Technology(commercial_name="Otra")
                db.add(other)
                db.flush()
                db.add(MergeProposal(technology_a_id=techs[1], technology_b_id=other.id, status="descartada"))
            db.commit()
    _state, kept_id, left = _consolidate(api, sid)
    assert kept_id == ids[1] and left == {ids[1]: 3}


def test_two_worked_copies_both_stay(api):
    sid, ids, techs = _three_copies(api, "gilead")
    for tech_id, maker in ((techs[1], "A"), (techs[2], "B")):
        assert api.put(f"/api/technologies/{tech_id}", json={"manufacturer": maker}).status_code == 200
    state, kept_id, left = _consolidate(api, sid)
    assert state["removed"] == 1 and state["kept_with_work"] == 1
    assert kept_id == ids[1] and left == {ids[1]: 2, ids[2]: 1}


def test_a_discarded_copy_does_not_swallow_the_live_signal(api):
    """La descartada se deja, pero no absorbe a la viva: desapareceria de la bandeja."""
    sid, ids, techs = _three_copies(api, "jnj")
    with api.db() as db:
        db.get(Technology, techs[1]).status = "excluida"
        db.commit()
    state, kept_id, left = _consolidate(api, sid)
    assert state["removed"] == 1 and kept_id == ids[0] and left == {ids[0]: 2, ids[1]: 1}


def test_the_next_capture_keeps_the_classification(api, monkeypatch):
    """El caso reportado, de punta a punta: la vigilancia vuelve a traer la senal clasificada."""
    sid, ids, techs = _three_copies(api, "bayer")
    with api.db() as db:
        cluster = db.query(Cluster).first().id
    assert api.put(f"/api/technologies/{techs[1]}", json={"cluster_id": cluster}).status_code == 200
    _scan(api, monkeypatch, sid, [_item("FLYRCADO®", "https://www.bayer.example.com/nuevo")])
    with api.db() as db:
        row = db.query(Finding).filter(Finding.source_id == sid).one()
        assert row.id == ids[1] and row.capture_count == 4
        assert db.get(Technology, techs[1]).cluster_id == cluster


def test_full_run_leaves_no_two_signals_with_same_name_and_source(api, monkeypatch):
    """Criterio de cierre de D-02 sobre una corrida con todos los casos."""
    for org, first, second in CASOS:
        base = f"https://www.{org}.example.net"
        sid = api.add_source(url=base, connector="html", connector_config={},
                             scan_profile={"web_search": False, "ocr": False, "max_pages": 1})
        _scan(api, monkeypatch, sid, [_item(first, f"{base}/1"), _item(second, f"{base}/2")])
        _scan(api, monkeypatch, sid, [_item(second, f"{base}/3"), _item(first, f"{base}/4")])
    with api.db() as db:
        pairs = [(f.source_id, signal_dedup.name_key(signal_dedup.signal_name(f))) for f in db.query(Finding).all()]
        assert len(pairs) == len(set(pairs))
