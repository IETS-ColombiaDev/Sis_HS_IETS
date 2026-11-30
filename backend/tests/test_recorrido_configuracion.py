"""Recorrido de Configuración: cada panel se lee, se guarda tal cual, se cambia y se restaura sin errores.

No prueba reglas finas (cada panel tiene sus pruebas): comprueba que ningún panel
esté roto de punta a punta y que guardar lo que el propio servidor entrega nunca falle.
"""
from __future__ import annotations

import pytest
from frente_b_support import api  # noqa: F401  (fixture)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64

# Paneles que se leen y se guardan con el mismo cuerpo: (nombre, GET, PUT, llave que envuelve la configuración o None).
ROUND_TRIPS = [
    ("parámetros de fuentes", "/api/config/source-options", "/api/config/source-options", None),
    ("búsqueda web", "/api/config/web-search", "/api/config/web-search", None),
    ("reglas de horizonte", "/api/config/horizon-rules", "/api/config/horizon-rules", None),
    ("prompts de vigilancia", "/api/config/prompts", "/api/config/prompts", None),
    ("inteligencia", "/api/intelligence/status", "/api/intelligence/config", "config"),
    ("páginas públicas", "/api/config/public-site", "/api/config/public-site", "config"),
]


@pytest.mark.parametrize(("name", "read", "write", "wrap"), ROUND_TRIPS, ids=[r[0] for r in ROUND_TRIPS])
def test_saving_what_the_server_returned_never_fails_and_changes_nothing(api, name, read, write, wrap):  # noqa: F811
    first = api.get(read)
    assert first.status_code == 200, f"{name}: no se pudo leer ({first.status_code}) {first.text[:300]}"
    body = first.json()[wrap] if wrap else first.json()

    saved = api.put(write, json=body)

    assert saved.status_code == 200, f"{name}: guardar lo leído falló ({saved.status_code}) {saved.text[:400]}"
    again = api.get(read).json()
    assert (again[wrap] if wrap else again) == body, f"{name}: guardar sin cambios alteró la configuración"


def test_general_configuration_reads_and_saves_every_field_it_shows(api):  # noqa: F811
    cfg = api.get("/api/config").json()

    res = api.put("/api/config", json={
        "ai_provider": cfg["ai_provider"], "ai_ocr_enabled": cfg["ai_ocr_enabled"], "ai_web_enabled": cfg["ai_web_enabled"],
        "minimax_model": cfg["minimax_model"], "gemini_model": cfg["gemini_model"], "ncbi_email": cfg["ncbi_email"],
        "scan_max_tokens": cfg["scan_max_tokens"], "scan_max_pages": cfg["scan_max_pages"],
        "scan_fetch_timeout": cfg["scan_fetch_timeout"], "scan_child_timeout": cfg["scan_child_timeout"],
        "scan_ai_timeout": cfg["scan_ai_timeout"], "scan_retries": cfg["scan_retries"], "scan_pause_ms": cfg["scan_pause_ms"],
    })

    assert res.status_code == 200, res.text[:400]
    after = res.json()
    for key in ("ai_provider", "scan_max_pages", "scan_retries", "scan_pause_ms", "ncbi_email"):
        assert after[key] == cfg[key], key


def test_every_reset_and_action_endpoint_answers(api, monkeypatch):  # noqa: F811
    from app import browser_backup

    # La copia en el navegador abre su propia sesión contra la base del servidor: que lea la de la prueba
    # (en CI la base del servidor es un archivo vacío y en el equipo de desarrollo es la base real).
    monkeypatch.setattr(browser_backup, "SessionLocal", api.Session)
    for path in ("/api/config/source-options/reset", "/api/config/web-search/reset", "/api/config/prompts/reset",
                 "/api/intelligence/config/reset", "/api/config/public-site/reset", "/api/config/usage/reset",
                 "/api/config/scan-traces/clear", "/api/config/web-search/cooldowns/clear", "/api/intelligence/reindex"):
        res = api.post(path)
        assert res.status_code == 200, f"{path}: {res.status_code} {res.text[:300]}"
    for path in ("/api/config/usage", "/api/config/scan-traces", "/api/config/checklist", "/api/config/history",
                 "/api/config/schedule", "/api/config/schedule/runs", "/api/intelligence/health",
                 "/api/intelligence/calibration/history", "/api/intelligence/insights", "/api/intelligence/window",
                 "/api/methodology/params", "/api/methodology/enums", "/api/priority/criteria", "/api/backup/info", "/api/backup/firebase"):
        res = api.get(path)
        assert res.status_code == 200, f"{path}: {res.status_code} {res.text[:300]}"


def test_schedule_is_saved_and_read_back(api):  # noqa: F811
    current = api.get("/api/config/schedule").json()
    payload = {key: value for key, value in current.items() if key.endswith(("_enabled", "_hours"))}
    assert payload, f"El panel de tareas no expone campos editables: {sorted(current)}"

    res = api.put("/api/config/schedule", json=payload)

    assert res.status_code == 200, res.text[:400]
    assert {k: res.json()[k] for k in payload} == payload


def test_methodology_parameters_are_edited_and_restored(api):  # noqa: F811
    params = api.get("/api/methodology/params").json()
    assert len(params) >= 20
    numeric = next(p for p in params if p["key"] == "screening.queue_threshold")

    changed = api.put(f"/api/methodology/params/{numeric['key']}", json={"value": "75"})
    restored = api.put(f"/api/methodology/params/{numeric['key']}", json={"value": numeric["value"]})

    assert changed.status_code == 200 and changed.json()["value"] == "75", changed.text[:300]
    assert restored.status_code == 200 and restored.json()["value"] == numeric["value"]
    # Guardar cada parámetro con su propio valor nunca debe fallar.
    for param in params:
        res = api.put(f"/api/methodology/params/{param['key']}", json={"value": param["value"]})
        assert res.status_code == 200, f"{param['key']}: {res.status_code} {res.text[:200]}"


@pytest.mark.parametrize("catalog", ["clusters", "tech-types"])
def test_catalogues_have_full_crud(api, catalog):  # noqa: F811
    listed = api.get(f"/api/{catalog}")
    assert listed.status_code == 200 and listed.json()
    sample = listed.json()[0]

    created = api.post(f"/api/{catalog}", json={"code": "ZZ_RECORRIDO", "name": "Recorrido de prueba"})
    assert created.status_code in (200, 201), f"{catalog}: crear falló {created.status_code} {created.text[:300]} (ejemplo: {sample})"
    item = created.json()
    edited = api.put(f"/api/{catalog}/{item['id']}", json={"name": "Recorrido editado"})
    assert edited.status_code == 200 and edited.json()["name"] == "Recorrido editado", edited.text[:300]
    removed = api.delete(f"/api/{catalog}/{item['id']}")
    assert removed.status_code in (200, 204), removed.text[:300]
    assert all(row["id"] != item["id"] for row in api.get(f"/api/{catalog}").json())


def test_branding_logo_is_uploaded_served_and_removed(api):  # noqa: F811
    up = api.put("/api/config/branding", files={"file": ("logo.png", PNG, "image/png")})
    assert up.status_code == 200, up.text[:300]
    assert api.client.get("/api/branding").json()["logo"].startswith("data:image/png")
    assert api.delete("/api/config/branding").status_code == 200
    assert api.client.get("/api/branding").json()["logo"] == ""


def test_signal_window_is_set_and_cleared(api):  # noqa: F811
    current = api.get("/api/intelligence/window").json()

    res = api.put("/api/intelligence/window", json={"scope": "all", "year_from": 2020, "year_to": 2030})
    back = api.put("/api/intelligence/window", json={"scope": "all", "year_from": None, "year_to": None})

    assert res.status_code == 200, res.text[:300]
    assert back.status_code == 200, f"No se pudo volver a todos los años: {back.text[:300]} (estado inicial: {current})"


def test_ai_connection_test_and_model_detection_answer_without_a_key(api):  # noqa: F811
    for path, body in (("/api/config/test", {"provider": "minimax"}), ("/api/config/test", {"provider": "gemini"}),
                       ("/api/config/detect-models", None)):
        res = api.post(path, json=body) if body is not None else api.post(path)
        assert res.status_code == 200, f"{path} {body}: {res.status_code} {res.text[:300]}"
        assert isinstance(res.json()["ok"], bool) and res.json()["message"]
