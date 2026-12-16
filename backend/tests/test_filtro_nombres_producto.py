"""D-03: a la bandeja solo entran nombres de producto o de molecula, no frases del texto.

Casos del piloto de 45 senales (615, 1070, 1166, 1260 no eran tecnologias) y de
la revision de la matriz (Abbott y GE devolvian frases como "Equipos medicos con
habilitacion de inteligencia artificial por la FDA").
"""
import pytest
from frente_b_support import api  # noqa: F401  (fixture)

from app import reprocess_service, scraper
from app.models import Finding, Source, Technology

# Senales del piloto que nombran un producto o una molecula (sirvan o no por otra razon).
NOMBRES = [
    "Glucerna", "AZD7003", "Sevoflurano", "Cyclophosphamide", "PRUCALOPRIDE", "CadAI-B Dx", "lemiretprocel",
    "Pirtobrutinib", "AZD9574", "Blood Product Questionnaire Module v2.0.0",
    "OraQuick ADVANCE Rapid HIV-1/2 Antibody Test", "Amplatzer Amulet Left Atrial Appendage Occluder",
    "Alinity m HR HPV", "Hernexeos", "ECG-AI Pulmonary Hypertension (PH) 12-Lead Algorithm (1020)",
    "HistoSonics Planning Tool", "Head Auto Views", "Voluson E6", "ENFLONSIA (MK-1654)", "DC-90",
    "Sequencing by expansion (SBX)", "Digital Twin of the heart", "Organ Care System Heart", "Atom5", "Hugo RAS",
    "LigaSure RAS", "QiYuan Critical Care Medicine LLM", "PF-07261271", "AngioVac", "Stealth AXiS Surgical System",
    "DWH213", "AZD0120", "Lunit INSIGHT MMG", "ViewPoint 6", "KardiaMobile", "Symplicity Spyral",
    "NEO implantable wireless brain-computer interface system", "Wegovy (semaglutide)", "Tremfya (guselkumab)",
    "i-STAT TBI", "VIDAS TBI", "Tarlatamab",
]

# Frases que no nombran nada: piloto (615, 1070, 1166, 1260), Abbott, GE y variantes.
FRASES = [
    "Imperial Regulatory Readiness Level (RRL) framework",
    "Emerging medical technologies",
    "Quality Authentication System on Children's Favorite Food",
    "Colección SEP de PATENTSCOPE con datos ETSI Family Extension",
    "Equipos médicos con habilitación de inteligencia artificial por la FDA",
    "Artificial intelligence-enabled medical devices",
    "Medical devices with AI approved by the FDA",
    "Dispositivos médicos aprobados recientemente",
]


@pytest.mark.parametrize("name", NOMBRES)
def test_product_and_molecule_names_pass(name):
    assert scraper.name_noise_reason(name) == ""


@pytest.mark.parametrize("name", FRASES)
def test_phrases_without_a_product_are_held(name):
    code = scraper.name_noise_reason(name)
    assert code and code in scraper.NOISE_LABELS


def test_reasons_use_the_discard_catalog():
    assert "Contenido general sin tecnología específica" in scraper.NOISE_LABELS[scraper.name_noise_reason("Emerging medical technologies")]
    food = scraper.name_noise_reason("Quality Authentication System on Children's Favorite Food")
    assert "No corresponde a tecnología en salud" in scraper.NOISE_LABELS[food]


@pytest.fixture(autouse=True)
def _sin_matriz_empaquetada(monkeypatch, tmp_path):
    from app import link_matrix, source_matrix

    monkeypatch.setattr(link_matrix, "DATA_FILE", tmp_path / "sin_matriz_enlaces.json")
    source_matrix._cache = None
    yield
    source_matrix._cache = None


def _item(name, url, title=None):
    return {"title": title or name, "technology": name, "technology_type": "dispositivo", "therapeutic_area": "",
            "summary": "", "url": url, "horizon": ""}


def test_ai_proposals_without_a_product_name_do_not_reach_the_inbox(api, monkeypatch):
    """La IA decide que leer, pero el nombre que llega a la bandeja tambien pasa el filtro."""
    base = "https://www.gehealthcare.example.com"
    sid = api.add_source(url=base, connector="html", connector_config={},
                         scan_profile={"web_search": False, "ocr": False, "max_pages": 1})
    items = [_item(n, f"{base}/n/{i}") for i, n in enumerate(FRASES)] + [
        _item("Head Auto Views", f"{base}/p/1"),
        _item("ViewPoint 6", f"{base}/p/2"),
        _item("Voluson E6", f"{base}/p/3"),
        # El titular es una frase, pero la tecnologia trae el nombre: entra.
        _item("Sonic DL", f"{base}/p/4", title="FDA clears new AI-enabled deep learning reconstruction"),
    ]
    page = "<html><body><h2>Innovation</h2></body></html>"
    monkeypatch.setattr(scraper, "fetch_url", lambda url, timeout=None, retries=None: (200, "text/html", page, page.encode()))
    monkeypatch.setattr(scraper, "_enrich_with_ai", lambda *a, **k: [dict(i) for i in items])
    with api.db() as db:
        scraper.scrape_source(db, db.get(Source, sid), triggered_by="test")
        names = sorted(f.technology for f in db.query(Finding).filter(Finding.source_id == sid))
        assert names == ["Head Auto Views", "Sonic DL", "ViewPoint 6", "Voluson E6"]
        log_message = db.get(Source, sid).scrape_logs[-1].message
        assert f"{len(FRASES)} sin nombre de producto" in log_message


def test_held_share_meets_the_closing_criterion():
    """Criterio de cierre: en la muestra, menos del 10 % cae en no tecnologia o contenido general.

    Sobre el piloto: de lo que el filtro deja pasar, ninguna senal es de esas dos categorias.
    """
    sample = NOMBRES + FRASES
    passed = [n for n in sample if not scraper.name_noise_reason(n)]
    noise = [n for n in passed if n in FRASES]
    assert len(noise) / len(passed) < 0.10


def test_noise_reprocess_flags_generic_names_already_in_the_inbox(api):
    sid = api.add_source(url="https://www.abbott.example.com", connector="html", connector_config={})
    with api.db() as db:
        rows = {}
        for name in ("Equipos médicos con habilitación de inteligencia artificial por la FDA", "TriClip G5"):
            finding = Finding(source_id=sid, title=name, technology=name, url="https://www.abbott.example.com/x",
                              content_hash=f"h-{name}", status="nuevo")
            db.add(finding)
            db.flush()
            tech = Technology(finding_id=finding.id, source_id=sid, commercial_name=name,
                              status="capturada_no_asignada", source_channel="proactiva")
            db.add(tech)
            db.flush()
            rows[name] = tech.id
        db.commit()
        result = reprocess_service.reprocess_noise(db, apply=False)
        flagged = {c["technology_id"] for c in result["changes"]}
        assert rows["Equipos médicos con habilitación de inteligencia artificial por la FDA"] in flagged
        assert rows["TriClip G5"] not in flagged
