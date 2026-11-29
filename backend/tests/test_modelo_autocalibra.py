"""Modelo analitico que avisa cuando calibrar, se calibra solo y guarda el historial."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from frente_b_support import api  # noqa: F401  (fixture)
from test_inteligencia import CARDIO, ONCO, _catalog, _fresh_index, _labeled, _tech  # noqa: F401  (ayudantes y fixture)

from app import analytics_insights, intelligence, settings_store, system_knowledge
from app.models import AuditLog, Technology
from app.routers import dashboard

import json


def _health(api):  # noqa: F811
    with api.db() as db:
        intelligence.sync(db)
        return intelligence.calibration_health(db)


def test_without_enough_classified_signals_the_system_says_how_many_are_missing(api):  # noqa: F811
    _labeled(api, 2)

    health = _health(api)

    assert health["level"] == "sin_datos" and health["recommend"] is False
    assert health["reasons"] == [{"code": "faltan", "n": 14, "labeled": 6}]
    assert intelligence.health_summary(health) == "Faltan 14 señales clasificadas para poder calibrar."


def test_with_enough_data_and_no_calibration_the_system_recommends_it(api):  # noqa: F811
    _labeled(api, 9)

    health = _health(api)

    assert health["level"] == "recomendada" and health["recommend"] is True
    assert health["reasons"][0] == {"code": "nunca", "labeled": 27}


def test_after_calibrating_it_is_up_to_date_until_enough_new_classifications_arrive(api):  # noqa: F811
    (c1, _c2, _c3), (t1, _t2) = _labeled(api, 9)
    with api.db() as db:
        intelligence.save_config(db, {"auto_calibrate_every": 5})
        intelligence.calibrate(db, actor="prueba")
    fresh = _health(api)
    for i in range(5):
        _tech(api, f"Oncomab nuevo {i}", f"{ONCO} cohorte {i}", cluster=c1, tech_type=t1)

    due = _health(api)

    assert fresh["level"] == "ok" and fresh["reasons"][0]["code"] == "al_dia" and fresh["until_auto"] == 5
    assert due["level"] == "recomendada" and due["new_labeled"] == 5
    assert due["reasons"][0] == {"code": "nuevas", "n": 5, "every": 5}


def test_drift_is_urgent_when_the_team_confirms_far_less_than_expected(api):  # noqa: F811
    (_c1, c2, c3), (_t1, t2) = _labeled(api, 9)
    with api.db() as db:
        intelligence.save_config(db, {"ai_mode": "nunca"})
        intelligence.calibrate(db, actor="prueba")
    ids = [_tech(api, f"Cardionuevo {i}", f"{CARDIO} serie {i}") for i in range(10)]
    for tid in ids:
        api.post(f"/api/technologies/{tid}/suggest-classification")
    with api.db() as db:
        for tid in ids:
            tech = db.get(Technology, tid)
            # El equipo decide otro clúster que el sugerido.
            tech.cluster_id, tech.tech_type_id = c3, t2
        db.commit()

    health = _health(api)

    assert health["level"] == "urgente" and health["recommend"] is True
    reason = next(r for r in health["reasons"] if r["code"] == "deriva")
    assert reason["decided"] == 10 and reason["accepted_pct"] == 0 and reason["expected_pct"] >= 80
    assert "esperaba" in intelligence.health_summary(health)
    assert intelligence.auto_maintain(api.Session) == "calibrada"
    with api.db() as db:
        assert intelligence.calibration_history(db)[0]["trigger"] == "deriva"


def test_an_old_calibration_with_new_work_is_recommended(api):  # noqa: F811
    (c1, _c2, _c3), (t1, _t2) = _labeled(api, 9)
    with api.db() as db:
        intelligence.calibrate(db, actor="prueba")
        cal = intelligence.load_calibration(db)
        cal["at"] = (datetime.now(timezone.utc) - timedelta(days=120)).isoformat()
        settings_store.set_value(db, intelligence.CALIBRATION_KEY, json.dumps(cal))
        db.commit()
    for i in range(5):
        _tech(api, f"Oncomab tardío {i}", f"{ONCO} seguimiento {i}", cluster=c1, tech_type=t1)

    health = _health(api)

    assert health["level"] == "recomendada"
    assert health["reasons"][0]["code"] == "antigua" and health["reasons"][0]["days"] >= 119


def test_one_cluster_only_is_not_nagged_again_until_there_is_new_data(api):  # noqa: F811
    (c1, c2, _c3), (t1, t2) = _catalog(api)
    for i in range(22):
        _tech(api, f"Oncomab {i}", f"{ONCO} estudio {i}", cluster=c1, tech_type=t1)

    assert intelligence.auto_maintain(api.Session) == "calibrada"  # lo intenta una vez
    stuck = _health(api)
    assert intelligence.auto_maintain(api.Session) == ""  # y no insiste con los mismos datos
    _tech(api, "Cardiodev", f"{CARDIO} modelo", cluster=c2, tech_type=t2)
    again = _health(api)

    assert stuck["level"] == "sin_datos" and stuck["reasons"][0]["code"] == "un_cluster" and stuck["recommend"] is False
    assert again["level"] == "recomendada" and again["reasons"][0]["code"] == "variedad"


def test_every_calibration_is_kept_in_the_history_with_its_trigger_and_change(api):  # noqa: F811
    _labeled(api, 9)
    with api.db() as db:
        first = intelligence.calibrate(db, actor="ana@iets.org.co")
        second = intelligence.calibrate(db, actor="sistema (automático)", trigger="automatica")
        history = intelligence.calibration_history(db)

    assert first["delta_combined"] is None and second["delta_combined"] == 0
    assert [h["trigger"] for h in history] == ["automatica", "manual"]
    assert history[1]["actor"] == "ana@iets.org.co" and history[0]["applied"] is True
    assert history[0]["labeled"] == 27 and history[0]["combined_cluster_accuracy"] == second["combined_cluster_accuracy"]
    assert api.get("/api/intelligence/calibration/history").json()[0]["trigger"] == "automatica"


def test_an_automatic_calibration_that_gets_worse_is_not_applied(api):  # noqa: F811
    _labeled(api, 9)
    with api.db() as db:
        intelligence.calibrate(db, actor="prueba")
        cal = intelligence.load_calibration(db)
        cal["combined_cluster_accuracy"] = 1.5  # la anterior «era mejor» que cualquier resultado posible
        settings_store.set_value(db, intelligence.CALIBRATION_KEY, json.dumps(cal))
        intelligence.save_config(db, {"neighbors": 4, "min_confidence": 0.77})
        held = intelligence.calibrate(db, actor="sistema (automático)", trigger="automatica")
        cfg_after_auto = intelligence.load_config(db)
        cal["combined_cluster_accuracy"] = 1.5
        settings_store.set_value(db, intelligence.CALIBRATION_KEY, json.dumps(cal))
        db.commit()
        manual = intelligence.calibrate(db, actor="ana@iets.org.co")
        log = db.query(AuditLog).filter(AuditLog.action == "intelligence:calibrate").order_by(AuditLog.id.desc()).first()

    assert held["held"] is True and held["applied"] is False and held["previous_combined"] == 1.5
    assert (cfg_after_auto["neighbors"], cfg_after_auto["min_confidence"]) == (4, 0.77)
    # A mano sí se aplica: quien calibra decide.
    assert manual["held"] is False and manual["applied"] is True
    assert log.new_value["trigger"] == "manual"


def test_the_status_and_health_endpoints_expose_it_to_every_profile(api):  # noqa: F811
    _labeled(api, 9)

    status = api.get("/api/intelligence/status").json()
    health = api.get("/api/intelligence/health").json()

    assert status["health"]["level"] == "recomendada" and status["history"] == []
    assert health["summary"] == "Ya hay 27 señales clasificadas y el modelo nunca se ha calibrado."


def test_the_work_tray_analytics_and_the_assistant_all_suggest_calibrating(api):  # noqa: F811
    _labeled(api, 9)
    with api.db() as db:
        intelligence.sync(db)
        card = dashboard._item_calibration(db)
        facts = analytics_insights.facts(db)
        actions = [i["title"] for lens in analytics_insights.framework(facts) for i in lens["items"]]
        advice_es = system_knowledge.calibration_advice(db)
        advice_en = system_knowledge.calibration_advice(db, "en-GB")
        questions = [q["text"] for q in system_knowledge.suggested_questions(db, None, "", facts)]
        intelligence.calibrate(db, actor="prueba")
        after = dashboard._item_calibration(db)
        calm = system_knowledge.calibration_advice(db)

    assert card.label == "Modelo analítico por calibrar" and card.count == 27 and card.to == "/configuracion?tab=inteligencia"
    assert facts["calibration_recommended"] is True and "Calibrar el clasificador" in actions
    assert "conviene calibrar ahora porque ya hay 27 señales clasificadas" in advice_es
    assert "El sistema la hará solo" in advice_es
    assert "it is worth calibrating now" in advice_en
    assert "¿Conviene calibrar el modelo analítico ahora?" in questions
    assert after is None and "al día" in calm
