"""D-09: la calibracion del piloto (calibracion_eh_v1.json) entra al prompt de clasificacion.

- Reglas e instruccion sugerida en el prompt; ejemplos completos como few-shot.
- De los parciales, solo los campos que no son null; los excluidos no se usan.
- La version del archivo es un parametro: pasar a la v2 no toca codigo.
- La IA devuelve la regla aplicada y una justificacion corta.
- El sistema deja de marcar Emergente o Nueva por defecto.
"""
from __future__ import annotations

import json

import pytest
from frente_b_support import api  # noqa: F401  (fixture)

from app import ai_service, calibration_set, intelligence
from app.classification import suggest_condition
from app.models import Cluster, Finding, Source, Technology, TechType
from app.technology_service import sync_technology_from_finding

V1 = calibration_set.DEFAULT_FILE


@pytest.fixture(autouse=True)
def _fresh_index():
    intelligence._invalidate()
    yield
    intelligence._invalidate()


def test_v1_file_is_packaged_and_loads():
    data = calibration_set.load(V1)
    assert data["version"] == "v1"
    assert len(data["reglas"]) == 16 and len(data["ejemplos"]) == 19
    assert len(data["ejemplos_parciales"]) == 14 and len(data["excluidos"]) == 12
    assert V1 in calibration_set.available()


def test_prompt_block_has_rules_catalogs_and_examples_but_not_excluded():
    data = calibration_set.load(V1)
    block = calibration_set.prompt_block(data)
    for rule in data["reglas"]:
        assert rule["id"] in block
    assert "Tecnología no nueva" in block and "Ninguna" in block
    for example in data["ejemplos"]:
        assert f"Ejemplo {example['id']}\n" in block
        assert example["senal"] in block
    for excluded in data["excluidos"]:
        assert f"Ejemplo {excluded['id']}\n" not in block
        assert f"Ejemplo parcial {excluded['id']} " not in block


def test_partial_examples_only_carry_known_fields():
    data = calibration_set.load(V1)
    partial = next(p for p in data["ejemplos_parciales"] if p.get("condicion") is None)
    text = calibration_set.examples_text({"ejemplos_parciales": [partial]})
    assert partial["senal"] in text
    assert "Condicion:" not in text
    assert "None" not in text and "null" not in text


def test_calibration_file_is_a_parameter(api, tmp_path):  # noqa: F811
    """Pasar a la v2 es cambiar el parametro: se acepta un archivo por su ruta."""
    v2 = json.loads(calibration_set.resolve(V1).read_text(encoding="utf-8"))
    v2["version"] = "v2"
    v2["ejemplos"] = v2["ejemplos"][:3]
    path = tmp_path / "calibracion_eh_v2.json"
    path.write_text(json.dumps(v2, ensure_ascii=False), encoding="utf-8")
    with api.db() as db:
        assert intelligence.load_config(db)["calibration_file"] == V1
        cfg = intelligence.save_config(db, {"calibration_file": str(path)})
        assert cfg["calibration_file"] == str(path)
    info = calibration_set.describe(str(path))
    assert info["loaded"] and info["version"] == "v2" and info["examples"] == 3
    status = api.get("/api/intelligence/status").json()
    assert status["calibration_set"]["version"] == "v2"


def _tech(api, name, summary):  # noqa: F811
    with api.db() as db:
        tech = Technology(commercial_name=name, summary=summary, status="capturada_no_asignada", source_channel="proactiva")
        db.add(tech)
        db.commit()
        return tech.id


def _names(api):  # noqa: F811
    with api.db() as db:
        cluster = db.query(Cluster).filter(Cluster.is_active == True).order_by(Cluster.sort_order).first()  # noqa: E712
        tech_type = db.query(TechType).filter(TechType.is_active == True).order_by(TechType.sort_order).first()  # noqa: E712
        return cluster.name, tech_type.name


def test_ai_sees_the_calibration_and_returns_rule_and_justification(api, monkeypatch):  # noqa: F811
    cluster, tech_type = _names(api)
    tid = _tech(api, "KardiaMobile", "Electrocardiograma personal con registro sanitario INVIMA vigente")
    with api.db() as db:
        intelligence.save_config(db, {"ai_mode": "siempre"})
    seen = {}

    def fake_generate(prompt, system=None, **kw):
        seen["prompt"], seen["system"] = prompt, system
        answer = {
            "sirve": "No", "motivo_descarte": "Tecnología no nueva", "cluster": cluster, "tipologia": tech_type,
            "condicion": "ninguna", "confianza": 80, "regla": "R-04",
            "justificacion": "Tiene registro sanitario INVIMA, así que ya está en Colombia (R-04).",
        }
        return json.dumps(answer, ensure_ascii=False), "modelo-prueba"

    monkeypatch.setattr(intelligence, "ai_available", lambda: True)
    monkeypatch.setattr(ai_service, "generate", fake_generate)
    body = api.post(f"/api/technologies/{tid}/suggest-classification").json()

    data = calibration_set.load(V1)
    assert seen["system"].startswith(data["instruccion_sugerida_para_el_prompt"][:60])
    assert "JSON" in seen["system"]
    assert "R-08" in seen["prompt"] and "Glucerna" in seen["prompt"] and "KardiaMobile" in seen["prompt"]
    assert '"regla"' in seen["prompt"] and '"justificacion"' in seen["prompt"]
    assert body["condition"] == "ninguna"
    assert body["rule"] == "R-04" and "INVIMA" in body["justification"]
    assert body["serves"] == "No" and body["discard_reason"] == "Tecnología no nueva"
    assert body["calibration_version"] == "v1"


def test_without_calibration_the_prompt_is_the_factory_one(api, monkeypatch):  # noqa: F811
    tid = _tech(api, "Producto X", "producto en investigacion")
    with api.db() as db:
        intelligence.save_config(db, {"ai_mode": "siempre", "calibration_file": ""})
    seen = {}

    def fake_generate(prompt, system=None, **kw):
        seen["prompt"], seen["system"] = prompt, system
        return '{"cluster": "", "tipologia": "", "confianza": 10}', "m"

    monkeypatch.setattr(intelligence, "ai_available", lambda: True)
    monkeypatch.setattr(ai_service, "generate", fake_generate)
    api.post(f"/api/technologies/{tid}/suggest-classification")
    assert seen["system"] == intelligence.CLASSIFY_SYSTEM_PROMPT
    assert "Calibracion vigente" not in seen["prompt"]


@pytest.mark.parametrize("horizon", ["emergente", "transicional", "inminente"])
def test_horizon_alone_no_longer_sets_the_condition(horizon):
    assert suggest_condition(phase="", summary="Nuevo producto del portafolio", title="Voluson E6", horizon=horizon) == ""


def test_condition_still_comes_from_text_evidence():
    assert suggest_condition(title="FDA approval of Hernexeos") == "nueva"
    assert suggest_condition(phase="Phase 3", title="Tarlatamab") == "emergente"


def test_captured_signal_without_evidence_has_no_default_condition(api):  # noqa: F811
    sid = api.add_source(url="https://www.ge.example.com", connector="html", connector_config={})
    with api.db() as db:
        finding = Finding(source_id=sid, title="Voluson E6", technology="Voluson E6", content_hash="h-voluson",
                          horizon="emergente", summary="Ecógrafo del portafolio")
        db.add(finding)
        db.flush()
        tech = sync_technology_from_finding(db, finding, captured_by="test")
        db.commit()
        assert tech.condition == ""


def test_ninguna_is_a_valid_condition_for_the_evaluator(api):  # noqa: F811
    tid = _tech(api, "Sevoflurano", "anestésico inhalado")
    response = api.put(f"/api/technologies/{tid}", json={"condition": "ninguna"})
    assert response.status_code == 200, response.text
    with api.db() as db:
        assert db.get(Technology, tid).condition == "ninguna"
