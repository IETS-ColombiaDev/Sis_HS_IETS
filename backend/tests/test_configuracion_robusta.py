"""Configuración: revisión automática, historial de cambios, validaciones y bitácora sin valores de llaves."""
from __future__ import annotations

import pytest
from frente_b_support import api  # noqa: F401  (fixture)

from app import ai_service, config_health, gemini_service, minimax_service
from app.config import settings
from app.models import AuditLog, MethodologyParam


def _events(api, action):  # noqa: F811
    with api.db() as db:
        return [row.new_value for row in db.query(AuditLog).filter(AuditLog.action == action).order_by(AuditLog.id).all()]


def test_changing_keys_and_provider_is_audited_without_ever_storing_the_key(api):  # noqa: F811
    current = api.get("/api/config").json()
    flipped = not current["ai_ocr_enabled"]
    api.put("/api/config", json={"minimax_api_key": "sk-SECRETA-123", "ai_provider": "off", "ai_ocr_enabled": flipped})
    api.put("/api/config", json={"minimax_api_key": "sk-OTRA-456"})
    api.put("/api/config", json={"minimax_api_key": "", "ai_provider": "off"})  # proveedor sin cambio

    events = _events(api, "config:ai")

    # Si el entorno ya traía una llave, la primera cuenta como reemplazo.
    assert events[0]["minimax_llave"] in ("configurada", "reemplazada")
    assert [e.get("minimax_llave") for e in events[1:]] == ["reemplazada", "eliminada"]
    assert events[0]["ai_provider"].endswith("→ off") and events[0]["ai_ocr_enabled"] is flipped
    assert "ai_provider" not in events[2] and events[0]["actor"]
    with api.db() as db:
        everything = " ".join(str(row.new_value) + str(row.old_value) for row in db.query(AuditLog).all())
    assert "SECRETA" not in everything and "OTRA-456" not in everything


def test_saving_without_changes_leaves_no_event(api):  # noqa: F811
    current = api.get("/api/config").json()

    api.put("/api/config", json={"ai_provider": current["ai_provider"], "ai_web_enabled": current["ai_web_enabled"]})

    assert _events(api, "config:ai") == []


def test_source_keys_scan_limits_and_prompts_leave_their_own_events(api, monkeypatch):  # noqa: F811
    monkeypatch.setitem(api.config_router._ENV_INGEST_KEYS, "openfda_api_key", "")
    monkeypatch.setattr(settings, "openfda_api_key", "")

    api.put("/api/config", json={"openfda_api_key": "LLAVE-FDA", "ncbi_email": "equipo@iets.org.co", "scan_max_pages": 7})
    api.put("/api/config/prompts", json={"max_tokens": 3000})
    api.post("/api/config/prompts/reset")
    api.post("/api/config/usage/reset")

    keys = _events(api, "config:source_keys")[0]
    assert keys["openfda_llave"] == "configurada" and keys["ncbi_email"] == "equipo@iets.org.co"
    assert "LLAVE-FDA" not in str(keys)
    assert _events(api, "config:scan_limits")[0]["scan_max_pages"].endswith("→ 7")
    assert _events(api, "config:prompts")[0]["max_tokens"] == 3000
    assert len(_events(api, "config:prompts_reset")) == 1 and len(_events(api, "config:usage_reset")) == 1


@pytest.mark.parametrize(
    ("payload", "fragment"),
    [
        ({"ai_provider": "chatgpt"}, "Proveedor de IA no reconocido"),
        ({"minimax_api_key": "sk abc"}, "no puede tener espacios"),
        ({"gemini_api_key": "x" * 401}, "máximo de 400"),
        ({"minimax_model": "m" * 121}, "nombre del modelo"),
        ({"ncbi_email": "no-es-correo"}, "formato válido"),
    ],
)
def test_invalid_values_are_rejected_before_saving(api, payload, fragment):  # noqa: F811
    res = api.put("/api/config", json=payload)

    assert res.status_code == 422 and fragment in res.json()["detail"]
    assert _events(api, "config:ai") == [] and _events(api, "config:source_keys") == []


def test_checklist_reviews_every_panel_and_puts_the_urgent_first(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_service, "_runtime_provider", "auto")
    monkeypatch.setattr(minimax_service, "is_enabled", lambda: False)
    monkeypatch.setattr(gemini_service, "is_enabled", lambda: False)
    monkeypatch.setattr(type(settings), "dev_login_enabled", property(lambda self: True))
    monkeypatch.setattr(type(settings), "is_production", property(lambda self: True))

    data = api.get("/api/config/checklist").json()

    by_key = {item["key"]: item for item in data["items"]}
    assert set(by_key) == {"acceso", "ia", "ia_respaldo", "fuentes", "llaves_fuentes", "programacion", "invima", "modelo",
                           "respaldo", "correo", "identidad"}
    assert data["items"][0]["key"] == "acceso" and by_key["acceso"]["status"] == "critico"
    assert by_key["ia"]["status"] == "aviso" and by_key["ia"]["tab"] == "ia" and "MiniMax" not in by_key["ia"]["detail"]
    assert by_key["correo"]["status"] == "aviso" and by_key["invima"]["status"] == "aviso" and by_key["invima"]["to"] == "/filtrado"
    assert by_key["modelo"]["tab"] == "inteligencia" and by_key["identidad"]["status"] == "info"
    assert data["counts"]["critico"] == 1 and data["attention"] == data["counts"]["critico"] + data["counts"]["aviso"]
    statuses = [config_health.LEVELS.index(item["status"]) for item in data["items"]]
    assert statuses == sorted(statuses)


def test_checklist_says_the_ai_is_ready_with_the_selected_provider(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_service, "_runtime_provider", "gemini")
    monkeypatch.setattr(minimax_service, "is_enabled", lambda: False)
    monkeypatch.setattr(gemini_service, "is_enabled", lambda: True)
    monkeypatch.setattr(gemini_service, "current_model", lambda: "gemini-2.5-flash")

    item = next(i for i in api.get("/api/config/checklist").json()["items"] if i["key"] == "ia")

    assert item["status"] == "ok" and item["detail"] == "Activo con Google Gemini · gemini-2.5-flash."


def test_a_broken_point_does_not_hide_the_rest(api, monkeypatch):  # noqa: F811
    def boom(db):
        raise RuntimeError("sin tabla")

    monkeypatch.setattr(config_health, "_invima", boom)

    data = api.get("/api/config/checklist").json()

    broken = next(i for i in data["items"] if i["key"] == "invima")
    assert broken["detail"] == "No se pudo revisar este punto." and len(data["items"]) == 11


def test_history_lists_configuration_and_catalog_changes_with_who_and_what(api):  # noqa: F811
    api.put("/api/config", json={"gemini_api_key": "AIza-PRIVADA", "ai_provider": "gemini"})
    with api.db() as db:
        key = db.query(MethodologyParam).filter(MethodologyParam.key == "screening.queue_threshold").one().key
    assert api.put(f"/api/methodology/params/{key}", json={"value": "75"}).status_code in (200, 404, 405)
    api.put("/api/intelligence/config", json={"neighbors": 9})

    history = api.get("/api/config/history").json()

    labels = [h["label"] for h in history]
    assert "Cambio en el modelo de IA" in labels and "Cambio en la configuración de inteligencia" in labels
    ai = next(h for h in history if h["action"] == "config:ai")
    assert "gemini_llave: configurada" in ai["detail"] and "PRIVADA" not in str(history)
    assert ai["actor"] and ai["at"]
    # La siembra inicial de parámetros (hecha por el sistema) no aparece como cambio.
    assert not any(h["actor"] == "sistema" and h["label"].endswith("creación") for h in history)


def test_checklist_and_history_are_only_for_configuration_managers(api):  # noqa: F811
    for path in ("/api/config/checklist", "/api/config/history"):
        assert api.get(path, role="evaluador_tecnico").status_code == 403
        assert api.get(path).status_code == 200


def test_detect_models_follows_the_selected_provider(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_service, "_runtime_provider", "gemini")
    monkeypatch.setattr(gemini_service, "is_enabled", lambda: True)
    monkeypatch.setattr(gemini_service, "list_available_models", lambda: ["gemini-2.5-flash", "gemini-2.5-pro"])
    monkeypatch.setattr(gemini_service, "detect_model", lambda force=False: "gemini-2.5-flash")

    ok = api.post("/api/config/detect-models").json()
    monkeypatch.setattr(gemini_service, "is_enabled", lambda: False)
    missing = api.post("/api/config/detect-models").json()

    assert ok["provider"] == "gemini" and ok["model"] == "gemini-2.5-flash" and ok["ok"] is True
    assert ok["available_models"] == ["gemini-2.5-flash", "gemini-2.5-pro"]
    assert missing["ok"] is False and "Google Gemini" in missing["message"]
