"""Ajustes finos de la IA, traducción de títulos, buscadores y limpieza de registros."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from frente_b_support import api  # noqa: F401  (fixture)

from app import ai_service, ai_tuning, audit, database, public_site, retention, translation_service
from app.ingest_service import slim_payload
from app.models import AlertEvent, AuditLog, ContentTranslation, IngestJob, ScrapeLog, Source


@pytest.fixture(autouse=True)
def _fresh(api, monkeypatch):  # noqa: F811
    # Las cachés de ajustes leen la base global: en la prueba, la de la prueba.
    monkeypatch.setattr(database, "SessionLocal", api.Session)
    ai_tuning.invalidate()
    public_site._index_cache = None
    yield
    ai_tuning.invalidate()
    public_site._index_cache = None


def _fake_ai(monkeypatch, answer: dict | str, calls: list | None = None):
    def fake(prompt, **kwargs):
        if calls is not None:
            calls.append({"prompt": prompt, **kwargs})
        return (answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)), "modelo-de-prueba"

    monkeypatch.setattr(ai_service, "is_enabled", lambda: True)
    monkeypatch.setattr(ai_service, "_dispatch", lambda who, prompt, system, temperature, images, max_tokens, timeout, top_p=None: fake(
        prompt, temperature=temperature, max_tokens=max_tokens, timeout=timeout, top_p=top_p))
    monkeypatch.setattr(ai_service, "active_provider", lambda: "minimax")


# --------------------------------------------------------------------------- #
#  Ajustes de la IA
# --------------------------------------------------------------------------- #
def test_tuning_validates_and_audits(api):  # noqa: F811
    assert api.get("/api/config/ai-tuning", role="tomador_decisiones").status_code == 403
    base = api.get("/api/config/ai-tuning").json()
    assert base["features"]["chat"] == {"enabled": True, "temperature": 0.3}
    assert {c["key"] for c in base["catalog"]} >= {"chat", "nav", "suggest", "translation"}

    bad = api.put("/api/config/ai-tuning", json={"features": {"chat": {"temperature": 3}}})
    assert bad.status_code == 422 and "Temperatura" in bad.json()["detail"]
    assert api.put("/api/config/ai-tuning", json={"features": {"inventado": {"enabled": False}}}).status_code == 422

    out = api.put("/api/config/ai-tuning", json={"features": {"nav": {"enabled": False}}, "top_p": 0.8}).json()
    assert out["features"]["nav"]["enabled"] is False and out["features"]["chat"]["enabled"] is True and out["top_p"] == 0.8
    with api.db() as db:
        event = db.query(AuditLog).filter(AuditLog.action == "config:ai_tuning").one()
        assert event.new_value["nav.encendido"] is False

    status = api.client.get("/api/status").json()
    assert status["ai_features"]["nav"] is False and status["translation_mode"] == "otras_escrituras"
    assert api.post("/api/config/ai-tuning/reset").json()["features"]["nav"]["enabled"] is True


def test_generate_uses_the_purpose_temperature_and_respects_switched_off_uses(api, monkeypatch):  # noqa: F811
    calls: list = []
    _fake_ai(monkeypatch, "respuesta", calls)
    api.put("/api/config/ai-tuning", json={"features": {"writing": {"temperature": 0.9}, "nav": {"enabled": False}},
                                         "max_output_tokens": 1000, "top_p": 0.7})

    text, _ = ai_service.generate("hola", temperature=0.2, max_tokens=5000, purpose="writing")
    assert text == "respuesta"
    assert calls[-1]["temperature"] == 0.9 and calls[-1]["max_tokens"] == 1000 and calls[-1]["top_p"] == 0.7

    assert ai_service.generate("hola", purpose="nav") == ("", "")
    assert not ai_service.enabled_for("nav") and ai_service.enabled_for("chat")
    nav = api.post("/api/chat/navigate", json={"question": "¿dónde están las fuentes?", "context": "- Fuentes (/fuentes)"})
    assert nav.json()["ai_used"] is False

    # La vigilancia tiene su propio tope de tokens: el común no la recorta.
    ai_service.generate("hola", max_tokens=4096, purpose="scan")
    assert calls[-1]["max_tokens"] == 4096


# --------------------------------------------------------------------------- #
#  Traducción de títulos
# --------------------------------------------------------------------------- #
def test_detection_of_what_needs_translation():
    assert translation_service.needs_translation("デジタル印象採得装置", "es", "otras_escrituras")
    assert not translation_service.needs_translation("Stent coronario liberador de fármaco", "en", "otras_escrituras")
    assert translation_service.needs_translation("Listado de productos aprobados por la agencia", "en", "todo")
    assert not translation_service.needs_translation("List of the approved products for the agency", "en", "todo")
    assert not translation_service.needs_translation("デジタル印象採得装置", "es", "apagada")


def test_translate_once_and_reuse(api, monkeypatch):  # noqa: F811
    calls: list = []
    _fake_ai(monkeypatch, {"1": "Dispositivo digital de toma de impresiones", "2": "Programa de planificación de radioterapia"}, calls)
    texts = ["デジタル印象採得装置", "放射線治療計画プログラム", "Marcapasos sin cables"]

    first = api.post("/api/translate", json={"texts": texts, "lang": "es"}).json()
    assert first["translations"] == {texts[0]: "Dispositivo digital de toma de impresiones", texts[1]: "Programa de planificación de radioterapia"}
    assert first["ai_used"] and len(calls) == 1 and "Marcapasos" not in calls[0]["prompt"]

    again = api.post("/api/translate", json={"texts": texts[:2]}).json()
    assert again["translations"][texts[0]].startswith("Dispositivo") and len(calls) == 1  # salió de la caché
    with api.db() as db:
        assert db.query(ContentTranslation).count() == 2


def test_translate_without_ai_or_switched_off_returns_only_what_is_saved(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_service, "is_enabled", lambda: False)
    out = api.post("/api/translate", json={"texts": ["放射線治療計画プログラム"]}).json()
    assert out["translations"] == {} and out["pending"] == ["放射線治療計画プログラム"]
    assert api.client.post("/api/translate", json={"texts": ["x"]}).status_code == 401


# --------------------------------------------------------------------------- #
#  Buscadores
# --------------------------------------------------------------------------- #
def test_robots_blocks_everything_until_the_admin_allows_public_pages(api):  # noqa: F811
    blocked = api.client.get("/robots.txt")
    assert blocked.text == "User-agent: *\nDisallow: /\n"
    assert api.client.get("/api/health").headers["X-Robots-Tag"] == "noindex, nofollow"

    api.put("/api/config/public-site", json={"search_indexing": True, "pages": {"postular": {"enabled": False}}})
    allowed = api.client.get("/robots.txt").text
    assert "Allow: /expedientes" in allowed and "Allow: /transparencia" in allowed and "/postular" not in allowed
    assert allowed.strip().endswith("Disallow: /")
    assert public_site.may_index("/expedientes/12") and not public_site.may_index("/revisar/abc")
    with api.db() as db:
        assert db.query(AuditLog).filter(AuditLog.action == "config:public_site").one().new_value["buscadores"] == "permitidos"


# --------------------------------------------------------------------------- #
#  Espacio
# --------------------------------------------------------------------------- #
def test_housekeeping_updates_do_not_fill_the_audit_log(api):  # noqa: F811
    sid = api.add_source()
    with api.db() as db:
        before = db.query(AuditLog).count()
        source = db.get(Source, sid)
        source.last_probe_at = datetime.now(timezone.utc)
        source.last_probe_detail = {"status": 200}
        db.commit()
        assert db.query(AuditLog).count() == before
        source.title = "Nuevo título"
        source.last_scraped_at = datetime.now(timezone.utc)
        db.commit()
        event = db.query(AuditLog).order_by(AuditLog.id.desc()).first()
        assert set(event.new_value) == {"title"}
    assert "last_probe_at" in audit.TELEMETRY_FIELDS


def test_retention_removes_only_old_operational_rows(api):  # noqa: F811
    sid = api.add_source()
    uid = api.user("superadmin").id
    old = datetime.now(timezone.utc) - timedelta(days=400)
    with api.db() as db:
        db.add_all([
            ScrapeLog(source_id=sid, started_at=old), ScrapeLog(source_id=sid),
            IngestJob(connector="x", status="ok", created_at=old), IngestJob(connector="x", status="pendiente", created_at=old),
            AlertEvent(user_id=uid, kind="x", title="leído", read_at=old, created_at=old),
            AlertEvent(user_id=uid, kind="x", title="sin leer", created_at=old),
        ])
        db.commit()
        removed = retention.purge(db)
        assert removed["scrape_logs"] == 1 and removed["ingest_jobs"] == 1 and removed["alert_events"] == 1
        assert db.query(IngestJob).one().status == "pendiente"


def test_slim_payload_keeps_simple_values_only():
    payload = {"drug_code": 123, "url": "https://x", "protocolSection": {"a": 1}, "long": "x" * 1000, "flag": True}
    assert slim_payload(payload) == {"drug_code": 123, "url": "https://x", "flag": True}
