"""Modelo de IA: nombre segun el proveedor elegido, idioma de salida y nada en chino."""
from __future__ import annotations

import pytest

from app import ai_service, gemini_service, minimax_service


@pytest.fixture()
def provider(monkeypatch):
    """Deja activo el proveedor indicado, con un modelo fijo."""

    def use(name: str):
        monkeypatch.setattr(ai_service, "_runtime_provider", name)
        monkeypatch.setattr(minimax_service, "is_enabled", lambda: name == "minimax")
        monkeypatch.setattr(gemini_service, "is_enabled", lambda: name == "gemini")
        monkeypatch.setattr(minimax_service, "current_model", lambda: "MiniMax-M3")
        monkeypatch.setattr(gemini_service, "current_model", lambda: "gemini-2.5-flash")

    return use


def test_the_label_follows_the_selected_provider(provider):
    provider("minimax")
    assert ai_service.describe() == {
        "provider": "minimax", "provider_name": "MiniMax", "model": "MiniMax-M3", "label": "MiniMax · MiniMax-M3",
    }
    provider("gemini")
    assert ai_service.describe()["label"] == "Google Gemini · gemini-2.5-flash"
    provider("off")
    assert ai_service.describe() == {"provider": "", "provider_name": "", "model": "", "label": ""}


def test_every_generation_carries_the_language_rule(provider, monkeypatch):
    provider("minimax")
    seen = []

    def fake(prompt, system=None, **_kwargs):
        seen.append(system)
        return "Respuesta en orden.", "MiniMax-M3"

    monkeypatch.setattr(minimax_service, "generate", fake)

    ai_service.generate("Resume", system="Eres analista.")
    ai_service.generate("Summarise", system="Eres analista.", language="en-GB")
    ai_service.generate("Sin sistema")

    assert "exclusivamente en espanol" in seen[0] and "chinos" in seen[0]
    assert "British English" in seen[1] and "Chinese" in seen[1] and "exclusivamente en espanol" not in seen[1]
    assert "exclusivamente en espanol" in seen[2]


def test_an_answer_with_chinese_is_asked_again_and_then_cleaned(provider, monkeypatch):
    provider("minimax")
    answers = iter(["La terapia (基因疗法) avanza a fase III.", "La terapia génica avanza a fase III."])
    prompts = []

    def fake(prompt, **_kwargs):
        prompts.append(prompt)
        return next(answers), "MiniMax-M3"

    monkeypatch.setattr(minimax_service, "generate", fake)

    text, model = ai_service.generate("Resume la señal")

    assert text == "La terapia génica avanza a fase III."
    assert len(prompts) == 2 and "Reescribe la respuesta completa" in prompts[1]
    assert model == "MiniMax-M3"


def test_leftover_chinese_is_stripped_and_a_mostly_chinese_answer_becomes_an_error(provider, monkeypatch):
    provider("minimax")
    monkeypatch.setattr(minimax_service, "generate", lambda *a, **k: ("La señal (信号) sigue en fase II, sin cambios.", "MiniMax-M3"))
    text, _ = ai_service.generate("Resume")
    assert text == "La señal sigue en fase II, sin cambios."
    assert not ai_service.has_foreign_script(text)

    monkeypatch.setattr(minimax_service, "generate", lambda *a, **k: ("这是一个完全用中文写的回答，没有西班牙语。ok", "MiniMax-M3"))
    text, _ = ai_service.generate("Resume")
    assert text.startswith("[Error del modelo de IA (MiniMax)") and "idioma no admitido" in text
    assert not ai_service.has_foreign_script(text)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('[Error MiniMax HTTP 401: {"message":"invalid api key"}]', "la llave no es válida o no tiene permiso (HTTP 401)"),
        ("[Error MiniMax HTTP 402: 余额不足 insufficient balance]", "el plan no tiene saldo o cupo disponible (HTTP 402)"),
        ("[Error MiniMax HTTP 429: 请求过于频繁]", "se alcanzó el límite de consultas"),
        ("[Error al consultar MiniMax: The read operation timed out]", "tardó demasiado en responder"),
        ("[Error MiniMax HTTP 503: 服务不可用]", "el servicio del proveedor no está disponible (HTTP 503)"),
        ("[Error MiniMax: algo raro]", "no respondió"),
    ],
)
def test_provider_errors_are_explained_in_spanish_without_the_raw_text(provider, monkeypatch, raw, expected):
    provider("minimax")
    monkeypatch.setattr(minimax_service, "generate", lambda *a, **k: (raw, "MiniMax-M3"))

    text, _ = ai_service.generate("Hola")

    assert text.startswith("[Error del modelo de IA (MiniMax): ") and expected in text
    assert not ai_service.has_foreign_script(text)


def test_errors_name_the_provider_that_is_selected(provider, monkeypatch):
    provider("gemini")
    monkeypatch.setattr(gemini_service, "_generate", lambda *a, **k: ("[Error al consultar Gemini: 429 quota]", "gemini-2.5-flash"))

    text, _ = ai_service.generate("Hola")

    assert text.startswith("[Error del modelo de IA (Google Gemini): ")


def test_fallback_texts_do_not_name_a_provider():
    class Thing:
        title = technology = "Terapia X"
        technology_type = horizon = ""

    class Source:
        title = "Fuente"

    texts = [
        ai_service._fallback_chat("¿Qué hay?", ""),
        ai_service._fallback_chat("¿Qué hay?", "contexto"),
        ai_service._fallback_recommendation(Thing(), Source()),
    ]
    for text in texts:
        assert "MiniMax" not in text and "Gemini" not in text and "modelo de IA" in text


def test_connection_message_is_cleaned(provider, monkeypatch):
    provider("minimax")
    monkeypatch.setattr(
        minimax_service, "test_connection", lambda api_key=None: {"ok": False, "message": "[Error MiniMax HTTP 401: 无效的密钥]", "model": ""}
    )

    result = ai_service.test_connection("minimax")

    assert result["provider_name"] == "MiniMax"
    assert "la llave no es válida" in result["message"] and not ai_service.has_foreign_script(result["message"])
