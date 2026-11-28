"""Asistente que conoce el sistema: conceptos con parametros vigentes, cifras de hoy, fuentes y sugerencias."""
from __future__ import annotations

import pytest

from frente_a_helpers import Harness

from app import ai_service, minimax_service, gemini_service, system_knowledge
from app.models import MethodologyParam, Source
from app.routers import chat


@pytest.fixture()
def h(monkeypatch):
    harness = Harness(chat)
    harness.seen = []

    def fake(question, context, history, language=None, fallback=""):
        harness.seen.append({"context": context, "fallback": fallback, "language": language})
        return f"Respuesta a: {question}", "prueba"

    monkeypatch.setattr(ai_service, "chat_answer", fake)
    yield harness
    harness.close()


@pytest.fixture()
def plain(monkeypatch):
    """Sin modelo de IA: el asistente responde con lo que el sistema sabe."""
    harness = Harness(chat)
    monkeypatch.setattr(ai_service, "_runtime_provider", "off")
    monkeypatch.setattr(minimax_service, "is_enabled", lambda: False)
    monkeypatch.setattr(gemini_service, "is_enabled", lambda: False)
    yield harness
    harness.close()


def _send(h, message, language="es"):
    res = h.client.post("/api/chat/send", json={"message": message}, headers={"X-UI-Language": language})
    assert res.status_code == 200, res.text
    return res.json()


def test_concepts_are_matched_in_spanish_and_english_without_false_hits():
    ids = lambda text: [c["id"] for c in system_knowledge.match(text)]  # noqa: E731

    assert ids("¿Qué es el cribado y cómo se calcula?") == ["cribado"]
    assert ids("How is the P1–P6 prioritisation calculated?")[0] == "priorizacion"
    assert ids("¿Cómo aprende el modelo analítico y qué es calibrarlo?")[0] == "modelo"
    assert ids("What is the horizon of a technology?") == ["horizonte"]
    assert ids("Terapia génica para hemofilia") == []
    # Una clave corta solo cuenta como palabra completa.
    assert "priorizacion" not in ids("El ensayo NCT0p1234 terminó")


def test_screening_is_explained_with_the_current_parameters(h):
    row = h.db.get(MethodologyParam, "screening.points_inminente")
    row.value = "41"
    h.db.commit()

    data = _send(h, "¿Qué es el cribado y cómo se calcula?")

    context = h.seen[-1]["context"]
    assert "CÓMO FUNCIONA EL SISTEMA" in context and "41 si es inminente" in context
    assert "No es la priorización" in context
    refs = [r for r in data["answer"]["refs"] if r["type"] == "concept"]
    assert refs and refs[0]["title"] == "Cribado" and refs[0]["to"] == "/filtrado" and refs[0]["origin"] == "sistema"
    assert data["suggestions"] and "¿Cómo se calcula la priorización P1–P6?" in data["suggestions"]


def test_prioritisation_lists_the_six_criteria_and_the_thresholds(h):
    _send(h, "¿Cómo se calcula la priorización?")

    context = h.seen[-1]["context"]
    for code in ("P1", "P2", "P3", "P4", "P5", "P6"):
        assert f"- {code} ·" in context
    assert "con 4 puntos o más la tecnología queda PRIORIZADA" in context
    assert "con 3 queda BAJO VIGILANCIA" in context


def test_every_answer_carries_todays_figures(h):
    h.tech("Pendiente uno")
    h.tech("Pendiente dos")

    _send(h, "Hola")

    context = h.seen[-1]["context"]
    assert "ESTADO ACTUAL DEL SISTEMA" in context
    assert "Señales: 2 capturadas" in context and "Modelo analítico:" in context and "Ciclo activo:" in context


def test_in_english_the_knowledge_and_the_suggestions_are_in_english(h):
    data = _send(h, "What is screening and how is it calculated?", language="en-GB")

    context = h.seen[-1]["context"]
    assert "HOW THE SYSTEM WORKS" in context and "Screening is a 0 to 100 score" in context
    assert "CURRENT STATE OF THE SYSTEM" in context
    assert [r["title"] for r in data["answer"]["refs"] if r["type"] == "concept"] == ["Screening"]
    assert "How is the P1–P6 prioritisation calculated?" in data["suggestions"]


def test_sources_are_suggested_when_the_question_is_about_sources(h):
    h.db.add_all(
        [
            Source(title="Registro de terapias avanzadas", url="https://atmp.example", category="Registros", tags="terapia genica", scrape_enabled=False),
            Source(title="Boletín de cardiología", url="https://cardio.example", category="Revistas", tags="cardiologia", scrape_enabled=False),
        ]
    )
    h.db.commit()

    data = _send(h, "¿Qué fuentes debería activar para terapia génica?")

    context = h.seen[-1]["context"]
    assert "FUENTES DEL CATÁLOGO APAGADAS QUE TRATAN EL TEMA" in context
    assert "Registro de terapias avanzadas" in context and "Boletín de cardiología" not in context
    suggested = [r for r in data["answer"]["refs"] if r["origin"] == "sugerido"]
    assert [r["title"] for r in suggested] == ["Registro de terapias avanzadas"]


def test_the_inbox_question_lists_what_to_classify_first(h):
    h.tech("Poco reportada", cluster_id=None, tech_type_id=None, corroboration_count=1)
    h.tech("Muy reportada", cluster_id=None, tech_type_id=None, corroboration_count=4)
    h.tech("Ya clasificada")

    data = _send(h, "Hay 2 señales por clasificar. ¿Por cuáles conviene empezar?")

    context = h.seen[-1]["context"]
    assert "PRIMERAS EN LA COLA DE LA BANDEJA" in context
    assert context.index("Muy reportada: 4 fuente(s)") < context.index("Poco reportada: 1 fuente(s)")
    assert "Ya clasificada:" not in context
    suggested = [r["title"] for r in data["answer"]["refs"] if r["origin"] == "sugerido"]
    assert suggested == ["Muy reportada", "Poco reportada"]


def test_without_an_ai_model_the_assistant_answers_from_the_system(plain):
    answer = _send(plain, "¿Qué es el cribado y cómo se calcula?")["answer"]["content"]
    english = _send(plain, "How is a technology's horizon estimated?", language="en-US")["answer"]["content"]
    state = _send(plain, "¿Cómo vamos hoy? Dame un resumen del estado del sistema.")["answer"]["content"]

    assert "**Cribado**" in answer and "35 si es inminente" in answer
    assert "Modo sin IA" in answer and "MiniMax" not in answer
    assert "**Horizon (time-to-market)**" in english and "No-AI mode" in english
    assert "**Estado actual del sistema**" in state and "Señales:" in state


def test_suggestions_endpoint_offers_data_questions_then_the_ones_for_the_screen(h):
    h.tech("Por clasificar", cluster_id=None, tech_type_id=None)

    res = h.client.get("/api/chat/suggestions", params={"path": "/priorizacion"})
    english = h.client.get("/api/chat/suggestions", headers={"X-UI-Language": "en-GB"})

    assert res.status_code == 200
    data = res.json()
    texts = [q["text"] for q in data["questions"]]
    assert texts[0] == "Hay 1 señales por clasificar. ¿Por cuáles conviene empezar?"
    assert "¿Conviene calibrar el modelo analítico ahora?" in texts
    assert "¿Cómo se calcula la priorización P1–P6?" in texts
    assert len(texts) <= system_knowledge.MAX_SUGGESTIONS
    assert {t["id"] for t in data["topics"]} >= {"cribado", "priorizacion", "modelo", "fuentes"}
    assert set(data["ai"]) == {"provider", "provider_name", "model", "label"}
    assert english.json()["topics"][0]["title"] == "Screening"
    assert h.as_role("revisor_pares").client.get("/api/chat/suggestions").status_code == 200


def test_every_concept_builds_in_both_languages(h):
    for language in ("es", "en-GB"):
        text = system_knowledge.explain(h.db, system_knowledge.CONCEPTS, language)
        assert text.count("**") == 2 * len(system_knowledge.CONCEPTS)
        assert "{" not in text and "None" not in text
