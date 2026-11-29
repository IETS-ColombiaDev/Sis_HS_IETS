"""Lo que el asistente sabe del propio sistema.

Tres piezas, todas calculadas con la base y los parametros vigentes (nada fijo
en el texto del modelo):

1. **Conceptos** (`CONCEPTS`): que es cada cosa y como se calcula (cribado,
   priorizacion P1-P6, horizonte, corroboracion, modelo analitico, ...). Los
   numeros salen de `methodology_params`, asi que si la coordinacion cambia un
   parametro, la explicacion cambia sola.
2. **Estado actual** (`live_facts`): cifras del dia tomadas del modelo de
   analitica (`analytics_insights.facts`) y del ciclo activo.
3. **Sugerencias** (`suggested_questions`, `followups`, `source_advice`): que
   preguntar, que seguir preguntando y que fuentes conviene activar o revisar.

Todo existe en español e ingles: con la IA apagada el asistente responde con
estos textos tal cual, en el idioma de la interfaz.
"""
from __future__ import annotations

import logging
import re
import unicodedata

from sqlalchemy.orm import Session

from . import methodology
from .models import PriorityCriterion, Source

log = logging.getLogger(__name__)

MAX_CONCEPTS = 3
MAX_FOLLOWUPS = 3
MAX_SUGGESTIONS = 6


def fold(text: str) -> str:
    """Minusculas y sin tildes, para comparar."""
    plain = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in plain if not unicodedata.combining(c)).lower()


def is_english(language: str | None) -> bool:
    return (language or "").strip().lower().startswith("en")


def _pick(language: str | None, es: str, en: str) -> str:
    return en if is_english(language) else es


class _Params:
    """Parametros metodologicos con valor de fabrica si alguno falta."""

    def __init__(self, db: Session):
        self.values = methodology.get_params(db)
        self.defaults = {row["key"]: row["value"] for row in methodology.PARAM_SEED}

    def __call__(self, key: str):
        value = self.values.get(key)
        return self.defaults.get(key, "") if value in (None, "") else value


# --------------------------------------------------------------------------- #
#  Conceptos
# --------------------------------------------------------------------------- #
def _cribado(db, p, lang):
    es = (
        f"El cribado es un puntaje de 0 a 100 que ordena la cola de señales capturadas para atender primero las que "
        f"probablemente merezcan entrar al ciclo. No es la priorización y no cambia el estado de ninguna señal.\n"
        f"Se calcula sumando puntos:\n"
        f"- Horizonte: {p('screening.points_inminente')} si es inminente, {p('screening.points_transicional')} si es "
        f"transicional, {p('screening.points_emergente')} si es emergente.\n"
        f"- Tipo de tecnología ({p('screening.tech_types')}): {p('screening.points_tech_type')}.\n"
        f"- Hito regulatorio o fase III: {p('screening.points_regulatory')}. Si no lo hay pero menciona fase II o un "
        f"ensayo: {p('screening.points_trial')}.\n"
        f"- Área terapéutica identificada: {p('screening.points_area')}.\n"
        f"- Resumen de al menos {p('screening.summary_min_chars')} caracteres: {p('screening.points_summary')}.\n"
        f"- Tecnología identificada aparte del título: {p('screening.points_identified')}.\n"
        f"Desde {p('screening.queue_threshold')} puntos la señal se destaca como cribado alto. Además, cada fuente "
        f"adicional que reporta la misma tecnología suma {p('corroboration.bonus_per_source')} puntos de orden, hasta "
        f"{p('corroboration.bonus_max')}.\n"
        f"Los puntos y las palabras clave se cambian en Configuración › Gobierno metodológico."
    )
    en = (
        f"Screening is a 0 to 100 score that orders the queue of captured signals so the ones most likely to deserve a "
        f"place in the cycle are handled first. It is not prioritisation and it never changes a signal's status.\n"
        f"It adds up points:\n"
        f"- Horizon: {p('screening.points_inminente')} if imminent, {p('screening.points_transicional')} if "
        f"transitional, {p('screening.points_emergente')} if emerging.\n"
        f"- Technology type ({p('screening.tech_types')}): {p('screening.points_tech_type')}.\n"
        f"- Regulatory milestone or phase III: {p('screening.points_regulatory')}. Otherwise, if it mentions phase II "
        f"or a trial: {p('screening.points_trial')}.\n"
        f"- Therapeutic area identified: {p('screening.points_area')}.\n"
        f"- Summary of at least {p('screening.summary_min_chars')} characters: {p('screening.points_summary')}.\n"
        f"- Technology identified separately from the title: {p('screening.points_identified')}.\n"
        f"From {p('screening.queue_threshold')} points the signal is highlighted as high screening. Each additional "
        f"source reporting the same technology adds {p('corroboration.bonus_per_source')} ordering points, up to "
        f"{p('corroboration.bonus_max')}.\n"
        f"Points and keywords are changed in Settings › Methodological governance."
    )
    return _pick(lang, es, en)


def _priorizacion(db, p, lang):
    rows = db.query(PriorityCriterion).order_by(PriorityCriterion.sort_order).all()
    criteria = [(r.code, r.short_label, r.prompt) for r in rows] or [
        (c["code"], c["short_label"], c["prompt"]) for c in methodology.PRIORITY_CRITERIA_SEED
    ]
    listed = "\n".join(f"- {code} · {label}: {prompt}" for code, label, prompt in criteria)
    total = p("priority.criteria_total")
    es = (
        f"La priorización usa la matriz oficial de {total} criterios (P1 a P6). Cada criterio se responde sí o no y "
        f"cada sí vale un punto:\n{listed}\n"
        f"Resultado: con {p('priority.points_prioritized')} puntos o más la tecnología queda PRIORIZADA; con "
        f"{p('priority.points_watch')} queda BAJO VIGILANCIA; con menos queda NO PRIORIZADA. El porcentaje %P es "
        f"puntos ÷ {total} × 100 (la interfaz muestra {p('priority.threshold_pct_label')} % como referencia).\n"
        f"P1, P5 y P6 se proponen con datos del sistema (novedad en INVIMA y agencias de referencia) y el evaluador "
        f"los confirma; P2, P3 y P4 los califica el evaluador clínico. Se hace en 2. Priorización."
    )
    en = (
        f"Prioritisation uses the official matrix of {total} criteria (P1 to P6). Each criterion is answered yes or "
        f"no and each yes is worth one point:\n{listed}\n"
        f"Result: with {p('priority.points_prioritized')} points or more the technology is PRIORITISED; with "
        f"{p('priority.points_watch')} it is UNDER WATCH; with fewer it is NOT PRIORITISED. The %P figure is "
        f"points ÷ {total} × 100 (the interface shows {p('priority.threshold_pct_label')} % as a reference).\n"
        f"P1, P5 and P6 are proposed from system data (novelty in INVIMA and reference agencies) and confirmed by the "
        f"evaluator; P2, P3 and P4 are rated by the clinical evaluator. It is done in 2. Prioritisation."
    )
    return _pick(lang, es, en)


def _horizonte(db, p, lang):
    es = (
        f"El horizonte (time-to-market) estima en cuántos meses la tecnología llegaría al mercado. Se toma la fecha de "
        f"cierre de la fase III y se le suman {p('ttm.regulatory_review_days')} días de revisión regulatoria.\n"
        f"- Inminente: hasta {p('ttm.inminente_months_max')} meses.\n"
        f"- Transición: hasta {p('ttm.transicion_months_max')} meses.\n"
        f"- Emergente: hasta {p('ttm.emergente_months_max')} meses.\n"
        f"Sin fecha de fase III el sistema dice «Sin dato suficiente». Los topes se cambian en Configuración."
    )
    en = (
        f"The horizon (time-to-market) estimates in how many months the technology would reach the market. It takes "
        f"the phase III completion date and adds {p('ttm.regulatory_review_days')} days of regulatory review.\n"
        f"- Imminent: up to {p('ttm.inminente_months_max')} months.\n"
        f"- Transition: up to {p('ttm.transicion_months_max')} months.\n"
        f"- Emerging: up to {p('ttm.emergente_months_max')} months.\n"
        f"Without a phase III date the system says 'Not enough data'. The limits are changed in Settings."
    )
    return _pick(lang, es, en)


def _ciclo(db, p, lang):
    labels = methodology.CYCLE_STATUS_LABELS
    order = " → ".join(labels[s] for s in methodology.CYCLE_STATUSES)
    es = (
        f"Un ciclo de escaneo es la ventana formal de trabajo. Hay hasta {p('cycle.max_per_year')} por año y cada uno "
        f"dura entre {p('cycle.window_weeks_min')} y {p('cycle.window_weeks_max')} semanas.\n"
        f"Avanza por estados: {order}. Retroceder exige una justificación que queda en la bitácora. Al cerrar, las "
        f"tecnologías sin decidir se pueden arrastrar al ciclo siguiente. Se gestiona en Ciclos de escaneo."
    )
    en = (
        f"A scanning cycle is the formal working window. There are up to {p('cycle.max_per_year')} per year and each "
        f"lasts between {p('cycle.window_weeks_min')} and {p('cycle.window_weeks_max')} weeks.\n"
        f"It moves through these states (names as shown in the system): {order}. Moving backwards requires a "
        f"justification kept in the audit log. On closing, undecided technologies can be carried over to the next "
        f"cycle. It is managed in Scanning cycles."
    )
    return _pick(lang, es, en)


def _estados(db, p, lang):
    labels = "; ".join(methodology.TECHNOLOGY_STATUS_LABELS.values())
    es = (
        f"Una tecnología pasa por estos estados: {labels}.\n"
        f"Entra como capturada desde la vigilancia o una postulación; se clasifica (clúster y tipología) en la Bandeja "
        f"de entrada; se asigna a un ciclo; en Filtrado se decide si es apta o se excluye con un motivo; en "
        f"Priorización se califica con la matriz P1–P6; las priorizadas pasan a Evaluación y, al publicarse el "
        f"informe, quedan publicadas."
    )
    en = (
        f"A technology goes through these states (names as shown in the system): {labels}.\n"
        f"It enters as captured from surveillance or a submission; it is classified (cluster and type) in the Inbox; "
        f"it is assigned to a cycle; in Filtering it is found eligible or excluded with a reason; in Prioritisation it "
        f"is rated with the P1–P6 matrix; prioritised ones move to Evaluation and become published when the report is."
    )
    return _pick(lang, es, en)


def _corroboracion(db, p, lang):
    es = (
        f"La corroboración cuenta cuántas fuentes distintas reportan la misma tecnología. Cada fuente adicional suma "
        f"{p('corroboration.bonus_per_source')} puntos al orden de la bandeja, con tope de {p('corroboration.bonus_max')}.\n"
        f"Para saber si dos señales son la misma tecnología se compara su texto: desde "
        f"{p('dedup.similarity_threshold')} % de similitud se consideran duplicadas y se unen."
    )
    en = (
        f"Corroboration counts how many different sources report the same technology. Each additional source adds "
        f"{p('corroboration.bonus_per_source')} points to the inbox order, capped at {p('corroboration.bonus_max')}.\n"
        f"To tell whether two signals are the same technology their text is compared: from "
        f"{p('dedup.similarity_threshold')} % similarity they are treated as duplicates and merged."
    )
    return _pick(lang, es, en)


def _novedad(db, p, lang):
    es = (
        f"La novedad (criterio P1) responde si la tecnología ya está disponible en Colombia. El sistema busca el "
        f"nombre en el índice local de registros sanitarios del INVIMA: desde {p('invima.match_threshold')} % de "
        f"similitud considera que ya tiene registro vigente. El índice se considera desactualizado a los "
        f"{methodology.INVIMA_STALE_DAYS} días; se sincroniza desde la Bandeja de trabajo o Configuración. El evaluador "
        f"confirma el resultado y debe justificar cuando marca una opción distinta a la propuesta."
    )
    en = (
        f"Novelty (criterion P1) answers whether the technology is already available in Colombia. The system looks the "
        f"name up in the local index of INVIMA marketing authorisations: from {p('invima.match_threshold')} % "
        f"similarity it treats it as already authorised. The index is considered stale after "
        f"{methodology.INVIMA_STALE_DAYS} days; it is synchronised from the Work tray or Settings. The evaluator "
        f"confirms the result and must justify choosing an option other than the proposed one."
    )
    return _pick(lang, es, en)


def _evaluacion(db, p, lang):
    es = (
        f"En Evaluación se redacta el expediente de cada tecnología priorizada. El nivel del documento se sugiere por "
        f"los puntos de la matriz: {p('evaluation.mini_hta_min_points')} o más, Mini-HTA; "
        f"{p('evaluation.informe_min_points')} o más, informe de evaluación temprana; menos, ficha.\n"
        f"El documento pasa por: borrador → revisión interna → revisión externa por pares → (con observaciones) → "
        f"aprobado por comité → publicado. Para publicar hace falta un revisor interno y uno externo con declaración de "
        f"conflicto de interés firmada. El revisor externo entra sin cuenta, con un enlace personal que dura "
        f"{p('evaluation.reviewer_token_days')} días."
    )
    en = (
        f"In Evaluation the dossier of each prioritised technology is drafted. The document level is suggested by the "
        f"matrix points: {p('evaluation.mini_hta_min_points')} or more, Mini-HTA; "
        f"{p('evaluation.informe_min_points')} or more, early assessment report; fewer, a brief.\n"
        f"The document goes through: draft → internal review → external peer review → (with comments) → approved by "
        f"committee → published. Publishing needs one internal and one external reviewer with a signed conflict of "
        f"interest declaration. The external reviewer enters without an account, through a personal link valid for "
        f"{p('evaluation.reviewer_token_days')} days."
    )
    return _pick(lang, es, en)


def _fuentes(db, p, lang):
    es = (
        f"Las fuentes son los sitios y bases que la vigilancia revisa (agencias regulatorias, registros de ensayos, "
        f"agencias de evaluación, fabricantes). Cada una tiene un tipo de acceso de A a E: de la A, que entrega datos "
        f"por API, a la E, que hay que validar a mano.\n"
        f"Si una fuente falla {p('ingest.circuit_failures')} veces seguidas se pausa "
        f"{p('ingest.circuit_cooldown_hours')} horas para no frenar a las demás. Una corrida procesa "
        f"{p('ingest.parallel_jobs')} fuentes a la vez y hasta {p('ingest.max_records_per_run')} registros por fuente.\n"
        f"Analítica marca como «ruidosa» una fuente cuando casi todo lo que entrega se descarta, y como «silenciosa» "
        f"cuando está activa pero no ha entregado señales. Se gestionan en Catálogo de fuentes."
    )
    en = (
        f"Sources are the sites and databases that surveillance checks (regulators, trial registries, assessment "
        f"agencies, manufacturers). Each has an access type from A to E: from A, which delivers data through an API, "
        f"to E, which must be validated by hand.\n"
        f"If a source fails {p('ingest.circuit_failures')} times in a row it is paused for "
        f"{p('ingest.circuit_cooldown_hours')} hours so it does not hold the others up. A run processes "
        f"{p('ingest.parallel_jobs')} sources at a time and up to {p('ingest.max_records_per_run')} records per source.\n"
        f"Analytics flags a source as 'noisy' when almost everything it delivers is discarded, and as 'silent' when "
        f"it is active but has delivered no signals. They are managed in the Source catalogue."
    )
    return _pick(lang, es, en)


def _modelo(db, p, lang):
    from . import intelligence

    cfg = intelligence.load_config(db)
    es = (
        f"El modelo analítico sugiere el clúster y la tipología de cada señal nueva y aprende de lo que el equipo "
        f"decide. Combina tres cosas: las reglas del catálogo (palabras clave, CIE-10, MeSH), el voto de las "
        f"{cfg['neighbors']} señales más parecidas que el equipo ya clasificó y, si está encendido, el modelo de IA "
        f"como árbitro. Siempre muestra la confianza y la evidencia; el evaluador confirma.\n"
        f"Empieza a aprender con {intelligence.MIN_LABELED_TO_LEARN} señales clasificadas y se puede calibrar con "
        f"{intelligence.MIN_LABELED_TO_CALIBRATE}. Calibrar es medir, con las decisiones reales, cuánto acierta cada "
        f"método dejando una señal por fuera cada vez, y ajustar el número de vecinos y la confianza mínima. "
        f"Se ve y se ajusta en Configuración › Inteligencia."
    )
    en = (
        f"The analytical model suggests the cluster and type of each new signal and learns from what the team "
        f"decides. It combines three things: the catalogue rules (keywords, ICD-10, MeSH), the vote of the "
        f"{cfg['neighbors']} most similar signals the team has already classified and, if switched on, the AI model "
        f"as an arbiter. It always shows confidence and evidence; the evaluator confirms.\n"
        f"It starts learning with {intelligence.MIN_LABELED_TO_LEARN} classified signals and can be calibrated with "
        f"{intelligence.MIN_LABELED_TO_CALIBRATE}. Calibrating means measuring, against real decisions, how often each "
        f"method is right by leaving one signal out each time, and adjusting the number of neighbours and the minimum "
        f"confidence. It is viewed and adjusted in Settings › Intelligence."
    )
    return _pick(lang, es, en)


def _analitica(db, p, lang):
    es = (
        "Analítica lee los datos del sistema con cuatro lentes: descriptivo (qué hay: señales capturadas, por "
        "clasificar, clúster con más señales), diagnóstico (por qué: tasa de descarte, fuentes ruidosas, calidad de "
        "los enlaces), predictivo (qué viene: tendencia de captura y semanas para vaciar la bandeja al ritmo actual) y "
        "prescriptivo (qué hacer: acciones concretas con su enlace). Si el modelo de IA está encendido, redacta además "
        "una lectura ejecutiva con esas mismas cifras. Está en Tablero estratégico › Analítica."
    )
    en = (
        "Analytics reads the system's data through four lenses: descriptive (what there is: captured signals, pending "
        "classification, cluster with most signals), diagnostic (why: discard rate, noisy sources, link quality), "
        "predictive (what is coming: capture trend and weeks to clear the inbox at the current pace) and prescriptive "
        "(what to do: concrete actions with their link). If the AI model is on, it also writes an executive reading "
        "from those same figures. It is in Strategic dashboard › Analytics."
    )
    return _pick(lang, es, en)


def _alertas(db, p, lang):
    es = (
        f"Las alertas tempranas avisan cuando algo importante cambia: una tecnología con alto riesgo presupuestal "
        f"({p('alerts.high_budget_points')} puntos o más en la matriz) cambia de fase, o aparece un ensayo fase III "
        f"asociado a Colombia. Cada persona se suscribe a todas o a un clúster, las marca como leídas y puede "
        f"descargarlas. Están en Alertas tempranas."
    )
    en = (
        f"Early alerts warn when something important changes: a technology with high budget risk "
        f"({p('alerts.high_budget_points')} points or more in the matrix) changes phase, or a phase III trial linked "
        f"to Colombia appears. Each person subscribes to all or to one cluster, marks them as read and can download "
        f"them. They are in Early alerts."
    )
    return _pick(lang, es, en)


def _diseminacion(db, p, lang):
    es = (
        "La diseminación es la fase 4: llevar los resultados a quienes deciden. Incluye los informes de recomendación "
        "por tecnología, el boletín del ciclo (se compila con lo publicado, se aprueba y se publica; se puede enviar "
        "por correo) y las páginas públicas: el buscador de expedientes, la ficha de cada tecnología y Transparencia. "
        "Lo público nunca muestra presupuestos, comparadores ni campos o expedientes confidenciales."
    )
    en = (
        "Dissemination is phase 4: taking the results to decision makers. It includes the recommendation reports per "
        "technology, the cycle bulletin (compiled from what was published, approved and published; it can be emailed) "
        "and the public pages: the dossier search, each technology's record and Transparency. Public pages never show "
        "budgets, comparators or confidential fields or dossiers."
    )
    return _pick(lang, es, en)


def _asistente(db, p, lang):
    es = (
        "El asistente responde con lo que hay en el sistema. Puede: explicar cualquier concepto o cálculo (cribado, "
        "priorización, horizonte, modelo analítico); dar las cifras del día; trabajar con lo que usted adjunte "
        "(señales, tecnologías, fuentes, informes, expedientes, notas, boletines) para resumir, comparar o redactar; "
        "y sugerir fuentes que conviene activar o revisar. Si marca una respuesta como útil o la guarda en la memoria, "
        "la tendrá en cuenta en las próximas preguntas de todo el equipo. También puede pasar una respuesta a una nota."
    )
    en = (
        "The assistant answers from what is in the system. It can: explain any concept or calculation (screening, "
        "prioritisation, horizon, analytical model); give today's figures; work with what you attach (signals, "
        "technologies, sources, reports, dossiers, notes, bulletins) to summarise, compare or draft; and suggest "
        "sources worth activating or reviewing. If you mark an answer as useful or save it to memory, it will take it "
        "into account in the whole team's future questions. An answer can also be turned into a note."
    )
    return _pick(lang, es, en)


# id, titulos, pregunta sugerida, palabras que lo activan (sin tildes), pantalla y conceptos vecinos.
CONCEPTS: list[dict] = [
    {"id": "cribado", "es": "Cribado", "en": "Screening", "build": _cribado, "to": "/filtrado",
     "q_es": "¿Qué es el cribado y cómo se calcula?", "q_en": "What is screening and how is it calculated?",
     "keys": ("cribado", "screening", "puntaje de cribado", "cola de senales", "cribado alto"),
     "related": ("priorizacion", "corroboracion", "horizonte")},
    {"id": "priorizacion", "es": "Priorización P1–P6", "en": "P1–P6 prioritisation", "build": _priorizacion, "to": "/priorizacion",
     "q_es": "¿Cómo se calcula la priorización P1–P6?", "q_en": "How is the P1–P6 prioritisation calculated?",
     "keys": ("priorizacion", "priorizar", "prioriza", "prioritisation", "prioritization", "prioritise", "prioritize",
              "matriz", "matrix", "p1", "p2", "p3", "p4", "p5", "p6", "%p", "bajo vigilancia", "under watch", "criterio"),
     "related": ("cribado", "novedad", "evaluacion")},
    {"id": "horizonte", "es": "Horizonte (time-to-market)", "en": "Horizon (time-to-market)", "build": _horizonte, "to": "/dashboards",
     "q_es": "¿Cómo se estima el horizonte de una tecnología?", "q_en": "How is a technology's horizon estimated?",
     "keys": ("horizonte", "horizon", "time-to-market", "time to market", "ttm", "inminente", "imminent", "emergente",
              "emerging", "transicion", "transicional", "transition"),
     "related": ("cribado", "alertas")},
    {"id": "ciclo", "es": "Ciclo de escaneo", "en": "Scanning cycle", "build": _ciclo, "to": "/ciclos",
     "q_es": "¿Qué es un ciclo de escaneo y cómo avanza?", "q_en": "What is a scanning cycle and how does it progress?",
     "keys": ("ciclo", "ciclos", "cycle", "cycles", "ventana", "arrastre", "carry over", "cerrar el ciclo"),
     "related": ("estados", "diseminacion")},
    {"id": "estados", "es": "Estados de una tecnología", "en": "Technology states", "build": _estados, "to": "/senales",
     "q_es": "¿Por qué estados pasa una tecnología?", "q_en": "Which states does a technology go through?",
     "keys": ("estados pasa", "estados de una", "estado de una tecnologia", "estados de la tecnologia", "states does",
              "technology states", "flujo", "workflow", "capturada", "excluida", "apta", "bandeja de entrada", "inbox",
              "filtrado", "filtering"),
     "related": ("ciclo", "priorizacion")},
    {"id": "corroboracion", "es": "Corroboración y duplicados", "en": "Corroboration and duplicates", "build": _corroboracion, "to": "/bandeja-entrada",
     "q_es": "¿Qué es la corroboración y cómo se detectan duplicados?", "q_en": "What is corroboration and how are duplicates detected?",
     "keys": ("corroboracion", "corroboration", "corroborada", "duplicad", "duplicate", "similitud", "similarity", "dedup"),
     "related": ("cribado", "fuentes")},
    {"id": "novedad", "es": "Novedad e INVIMA", "en": "Novelty and INVIMA", "build": _novedad, "to": "/priorizacion",
     "q_es": "¿Cómo se verifica la novedad frente al INVIMA?", "q_en": "How is novelty checked against INVIMA?",
     "keys": ("novedad", "novelty", "invima", "registro sanitario", "marketing authorisation", "disponible en el pais"),
     "related": ("priorizacion",)},
    {"id": "evaluacion", "es": "Evaluación y revisión por pares", "en": "Evaluation and peer review", "build": _evaluacion, "to": "/evaluacion",
     "q_es": "¿Cómo funciona la evaluación y la revisión por pares?", "q_en": "How do evaluation and peer review work?",
     "keys": ("evaluacion", "evaluation", "expediente", "dossier", "mini-hta", "mini hta", "informe", "revisor",
              "reviewer", "revision por pares", "peer review", "conflicto de interes", "conflict of interest", "coi"),
     "related": ("priorizacion", "diseminacion")},
    {"id": "fuentes", "es": "Fuentes y vigilancia", "en": "Sources and surveillance", "build": _fuentes, "to": "/fuentes",
     "q_es": "¿Cómo funcionan las fuentes y la vigilancia?", "q_en": "How do sources and surveillance work?",
     "keys": ("fuente", "fuentes", "source", "sources", "vigilancia", "surveillance", "escaneo de fuentes", "rastreador",
              "crawler", "ruidosa", "noisy", "silenciosa", "silent", "cobertura", "coverage", "tipo de acceso"),
     "related": ("corroboracion", "analitica")},
    {"id": "modelo", "es": "Modelo analítico y calibración", "en": "Analytical model and calibration", "build": _modelo, "to": "/configuracion",
     "q_es": "¿Cómo aprende el modelo analítico y qué es calibrarlo?", "q_en": "How does the analytical model learn and what does calibrating it mean?",
     "keys": ("modelo analitico", "analytical model", "calibr", "aprende", "aprendizaje", "learn", "sugerencia",
              "suggestion", "clasificador", "classifier", "vecinos", "neighbours", "neighbors", "confianza", "confidence",
              "base de conocimiento", "knowledge base", "inteligencia", "intelligence"),
     "related": ("analitica", "fuentes")},
    {"id": "analitica", "es": "Analítica", "en": "Analytics", "build": _analitica, "to": "/dashboards",
     "q_es": "¿Qué muestra Analítica y cómo se lee?", "q_en": "What does Analytics show and how is it read?",
     "keys": ("analitica", "analytics", "descriptivo", "diagnostico", "predictivo", "prescriptivo", "descriptive",
              "diagnostic", "predictive", "prescriptive", "tendencia", "trend", "tablero", "dashboard", "lectura ejecutiva"),
     "related": ("modelo", "fuentes")},
    {"id": "alertas", "es": "Alertas tempranas", "en": "Early alerts", "build": _alertas, "to": "/alertas",
     "q_es": "¿Cuándo se genera una alerta temprana?", "q_en": "When is an early alert raised?",
     "keys": ("alerta", "alertas", "alert", "alerts", "suscripcion", "subscription", "riesgo presupuestal", "budget risk"),
     "related": ("horizonte", "priorizacion")},
    {"id": "diseminacion", "es": "Diseminación y páginas públicas", "en": "Dissemination and public pages", "build": _diseminacion, "to": "/diseminacion",
     "q_es": "¿Qué incluye la diseminación?", "q_en": "What does dissemination include?",
     "keys": ("diseminacion", "dissemination", "boletin", "bulletin", "recomendacion", "recommendation", "transparencia",
              "transparency", "ficha publica", "public record", "pagina publica", "public page"),
     "related": ("evaluacion", "ciclo")},
    {"id": "asistente", "es": "Qué puede hacer el asistente", "en": "What the assistant can do", "build": _asistente, "to": "/chat",
     "q_es": "¿Qué te puedo preguntar?", "q_en": "What can I ask you?",
     "keys": ("que puedes hacer", "que te puedo preguntar", "que sabes", "para que sirves", "ayuda", "what can you do",
              "what can i ask", "help", "asistente", "assistant", "memoria", "memory"),
     "related": ("cribado", "modelo")},
]
_BY_ID = {c["id"]: c for c in CONCEPTS}


def title(concept: dict, language: str | None) -> str:
    return concept["en"] if is_english(language) else concept["es"]


def question(concept: dict, language: str | None) -> str:
    return concept["q_en"] if is_english(language) else concept["q_es"]


def match(text: str, limit: int = MAX_CONCEPTS) -> list[dict]:
    """Conceptos de los que habla la pregunta, el mas mencionado primero."""
    low = f" {fold(text)} "
    scored = []
    for order, concept in enumerate(CONCEPTS):
        hits = 0
        for key in concept["keys"]:
            # Las claves cortas (p1, ttm, coi) solo cuentan como palabra completa.
            if len(key) <= 3:
                hits += bool(re.search(rf"(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])", low))
            else:
                hits += key in low
        if hits:
            scored.append((-hits, order, concept))
    scored.sort()
    return [concept for _hits, _order, concept in scored[:limit]]


def explain(db: Session, concepts: list[dict], language: str | None = None) -> str:
    """Explicacion de los conceptos con los parametros vigentes, lista para el contexto o para mostrar."""
    if not concepts:
        return ""
    params = _Params(db)
    parts = []
    for concept in concepts:
        try:
            body = concept["build"](db, params, language)
        except Exception:  # noqa: BLE001
            log.exception("No se pudo armar el concepto %s", concept["id"])
            continue
        parts.append(f"**{title(concept, language)}**\n{body}")
    return "\n\n".join(parts)


def concept_refs(concepts: list[dict], language: str | None = None) -> list[dict]:
    """Referencias para mostrar bajo la respuesta: de que parte del sistema salio la explicacion."""
    label = _pick(language, "Concepto del sistema", "System concept")
    return [
        {"type": "concept", "id": index + 1, "key": c["id"], "title": title(c, language), "type_label": label,
         "to": c["to"], "origin": "sistema"}
        for index, c in enumerate(concepts)
    ]


def topics(language: str | None = None) -> list[dict]:
    return [{"id": c["id"], "title": title(c, language), "question": question(c, language), "to": c["to"]} for c in CONCEPTS]


# --------------------------------------------------------------------------- #
#  Estado actual
# --------------------------------------------------------------------------- #
def facts(db: Session) -> dict:
    """Cifras del dia del modelo de analitica; diccionario vacio si no se pueden calcular."""
    from . import analytics_insights

    try:
        return analytics_insights.facts(db)
    except Exception:  # noqa: BLE001
        log.exception("El asistente no pudo leer las cifras de analitica")
        db.rollback()
        return {}


def _cycle_line(db: Session, language: str | None) -> str:
    from . import cycle_service

    try:
        cycle = cycle_service.get_active_cycle(db)
    except Exception:  # noqa: BLE001
        cycle = None
    if cycle is None:
        return _pick(language, "Ciclo activo: ninguno.", "Active cycle: none.")
    status = methodology.CYCLE_STATUS_LABELS.get(cycle.status, cycle.status)
    due = f"{cycle.bulletin_due_on:%d/%m/%Y}" if getattr(cycle, "bulletin_due_on", None) else "-"
    return _pick(
        language,
        f"Ciclo activo: {cycle.code}, estado «{status}», boletín previsto para el {due}.",
        f"Active cycle: {cycle.code}, state '{status}', bulletin due on {due}.",
    )


def live_facts(db: Session, language: str | None = None, f: dict | None = None) -> str:
    """Resumen del estado del sistema hoy, para que el asistente responda con cifras reales."""
    f = facts(db) if f is None else f
    lines = [_cycle_line(db, language)]
    if not f:
        return "\n".join(f"- {line}" for line in lines)
    en = is_english(language)
    cal = {
        "ok": ("calibrado", "calibrated"),
        "insuficiente": ("sin datos suficientes para calibrar", "not enough data to calibrate"),
        "sin_calibrar": ("sin calibrar", "not calibrated"),
    }.get(f.get("calibration_status"), ("sin calibrar", "not calibrated"))[1 if en else 0]
    accuracy = f.get("calibration_accuracy")
    accepted = f.get("suggestions_accepted")
    weeks = f.get("weeks_to_clear")
    top = (f.get("top_clusters") or [{}])[0]
    if en:
        lines += [
            f"Signals: {f['total']} captured; {f['inbox']} in the inbox, {f['pending']} still to classify, "
            f"{f['in_cycle']} in cycles, {f['discarded']} discarded ({f['discard_rate']} %).",
            f"Last 30 days: {f['last30']} captured, {f['classified_last30']} classified. "
            + (f"At this pace the inbox clears in about {weeks} weeks." if weeks else "No steady classification pace yet."),
            f"Backlog: median wait {f['backlog_median_days']} days; {f['backlog_old']} waiting longer than the alert threshold.",
            (f"Cluster with most signals: {top.get('name')} ({top.get('signals')} signals, {top.get('share')} %)." if top else ""),
            f"Sources: {f['active_sources']} active, {f['silent_sources']} silent, {len(f.get('noisy_sources') or [])} noisy, "
            f"{f.get('no_access_sources', 0)} without access in the last run.",
            f"Analytical model: {f['kb_documents']} signals in the knowledge base, {f['kb_classified']} classified by the team; {cal}"
            + (f", accuracy {accuracy} %" if accuracy is not None else "")
            + (f"; the team accepted {accepted} % of {f['suggestions_decided']} suggestions." if accepted is not None else "."),
        ]
    else:
        lines += [
            f"Señales: {f['total']} capturadas; {f['inbox']} en la bandeja de entrada, {f['pending']} por clasificar, "
            f"{f['in_cycle']} en ciclos, {f['discarded']} descartadas ({f['discard_rate']} %).",
            f"Últimos 30 días: {f['last30']} capturadas, {f['classified_last30']} clasificadas. "
            + (f"A este ritmo la bandeja se vacía en unas {weeks} semanas." if weeks else "Aún no hay un ritmo estable de clasificación."),
            f"Atraso: espera mediana de {f['backlog_median_days']} días; {f['backlog_old']} llevan más del umbral de alerta.",
            (f"Clúster con más señales: {top.get('name')} ({top.get('signals')} señales, {top.get('share')} %)." if top else ""),
            f"Fuentes: {f['active_sources']} activas, {f['silent_sources']} silenciosas, {len(f.get('noisy_sources') or [])} ruidosas, "
            f"{f.get('no_access_sources', 0)} sin acceso en la última corrida.",
            f"Modelo analítico: {f['kb_documents']} señales en la base de conocimiento, {f['kb_classified']} clasificadas por el equipo; {cal}"
            + (f", acierto {accuracy} %" if accuracy is not None else "")
            + (f"; el equipo aceptó el {accepted} % de {f['suggestions_decided']} sugerencias." if accepted is not None else "."),
        ]
    lines.append(calibration_advice(db, language))
    # En lista: asi se lee igual en el contexto del modelo y cuando se muestra tal cual.
    return "\n".join(f"- {line}" for line in lines if line)


def calibration_advice(db: Session, language: str | None = None) -> str:
    """Si conviene calibrar el modelo ahora, con el motivo y lo que hara el sistema."""
    from . import intelligence

    try:
        health = intelligence.calibration_health(db)
    except Exception:  # noqa: BLE001
        log.exception("El asistente no pudo leer la salud de la calibracion")
        db.rollback()
        return ""
    reason = (health.get("reasons") or [{}])[0]
    code = reason.get("code")
    texts = {
        "deriva": (
            f"el equipo confirmó {reason.get('accepted_pct')} % de las últimas {reason.get('decided')} sugerencias y la calibración esperaba {reason.get('expected_pct')} %",
            f"the team confirmed {reason.get('accepted_pct')} % of the last {reason.get('decided')} suggestions and the calibration expected {reason.get('expected_pct')} %",
        ),
        "nuevas": (
            f"hay {reason.get('n')} clasificaciones nuevas desde la última calibración",
            f"there are {reason.get('n')} new classifications since the last calibration",
        ),
        "antigua": (
            f"la última calibración tiene {reason.get('days')} días y hay {reason.get('n')} clasificaciones nuevas",
            f"the last calibration is {reason.get('days')} days old and there are {reason.get('n')} new classifications",
        ),
        "nunca": (
            f"ya hay {reason.get('labeled')} señales clasificadas y el modelo nunca se ha calibrado",
            f"there are already {reason.get('labeled')} classified signals and the model has never been calibrated",
        ),
        "variedad": (
            "la última calibración no tuvo clústeres suficientes",
            "the last calibration did not have enough clusters",
        ),
    }
    if health["recommend"] and code in texts:
        es, en = texts[code]
        auto_es = (" El sistema la hará solo en la próxima revisión automática." if health["auto"] and code != "variedad"
                   else " La calibración automática está apagada: debe lanzarla un superadministrador.")
        auto_en = (" The system will run it by itself at the next automatic check." if health["auto"] and code != "variedad"
                   else " Automatic calibration is off: a superadministrator must run it.")
        return _pick(
            language,
            f"CALIBRACIÓN DEL MODELO: conviene calibrar ahora porque {es}.{auto_es} Se hace en Configuración › Inteligencia › Calibrar ahora.",
            f"MODEL CALIBRATION: it is worth calibrating now because {en}.{auto_en} It is done in Settings › Intelligence › Calibrate now.",
        )
    if code == "faltan":
        return _pick(
            language,
            f"CALIBRACIÓN DEL MODELO: todavía no se puede calibrar; faltan {reason.get('n')} señales clasificadas (hay {reason.get('labeled')}).",
            f"MODEL CALIBRATION: it cannot be calibrated yet; {reason.get('n')} more classified signals are needed (there are {reason.get('labeled')}).",
        )
    if code == "un_cluster":
        return _pick(
            language,
            "CALIBRACIÓN DEL MODELO: no se puede calibrar todavía; casi todas las señales clasificadas están en un solo clúster.",
            "MODEL CALIBRATION: it cannot be calibrated yet; almost all classified signals are in a single cluster.",
        )
    if code == "al_dia":
        return _pick(
            language,
            f"CALIBRACIÓN DEL MODELO: al día. Última hace {reason.get('days')} día(s); {reason.get('n')} clasificaciones nuevas desde entonces"
            + (f" (se repite sola al llegar a {health['every']})." if health["auto"] else "."),
            f"MODEL CALIBRATION: up to date. Last run {reason.get('days')} day(s) ago; {reason.get('n')} new classifications since then"
            + (f" (it repeats by itself on reaching {health['every']})." if health["auto"] else "."),
        )
    return ""


_DATA_WORDS = (
    "cuant", "how many", "estado actual", "como vamos", "como va", "resumen", "summary", "pendiente", "pending",
    "conviene calibrar", "worth calibrating", "calibrar ahora", "calibrate now",
    "atraso", "backlog", "cifra", "figure", "indicador", "today", "hoy", "que falta", "what is left", "en que va",
)


def asks_for_data(text: str) -> bool:
    low = fold(text)
    return any(word in low for word in _DATA_WORDS)


# --------------------------------------------------------------------------- #
#  Fuentes: que activar y que revisar
# --------------------------------------------------------------------------- #
_SOURCE_WORDS = ("fuente", "source", "donde buscar", "where to look", "cobertura", "coverage", "vigilar", "monitor")


def asks_about_sources(text: str) -> bool:
    low = fold(text)
    return any(word in low for word in _SOURCE_WORDS)


def source_advice(db: Session, text: str, language: str | None = None, f: dict | None = None, limit: int = 5) -> tuple[str, list[dict]]:
    """Fuentes que conviene activar o revisar segun la pregunta. Devuelve (texto, referencias)."""
    f = facts(db) if f is None else f
    low = fold(text)
    words = [w for w in re.findall(r"[a-z0-9]{5,}", low) if w not in {"fuente", "fuentes", "source", "sources", "sobre", "about", "cuales", "which", "deberia", "should"}]
    off = db.query(Source).filter(Source.scrape_enabled == False).limit(400).all()  # noqa: E712
    matched = []
    for source in off:
        blob = fold(" ".join([source.title or "", source.category or "", source.tags or "", source.description or ""]))
        hits = sum(1 for w in words if w[:6] in blob)
        if hits:
            matched.append((-hits, source.id, source))
    matched.sort(key=lambda item: item[:2])
    lines: list[str] = []
    refs: list[dict] = []
    label = _pick(language, "Fuente", "Source")

    def add(source_id: int, title_: str) -> None:
        refs.append({"type": "source", "id": source_id, "title": (title_ or "")[:200], "type_label": label, "to": "/fuentes", "origin": "sugerido"})

    if matched:
        lines.append(_pick(language, "FUENTES DEL CATÁLOGO APAGADAS QUE TRATAN EL TEMA (se pueden activar):",
                           "CATALOGUE SOURCES SWITCHED OFF THAT COVER THE TOPIC (they can be activated):"))
        for _hits, _id, source in matched[:limit]:
            lines.append(f"- {source.title} [{source.category or '-'}] ({source.url})")
            add(source.id, source.title)
    noisy = (f or {}).get("noisy_sources") or []
    if noisy:
        lines.append(_pick(language, "FUENTES RUIDOSAS (casi todo lo que entregan se descarta; conviene ajustarlas o pausarlas):",
                           "NOISY SOURCES (almost everything they deliver is discarded; adjust or pause them):"))
        for row in noisy[:limit]:
            lines.append(_pick(language,
                               f"- {row['title']}: {row['discarded']} de {row['signals']} señales descartadas ({row['rate']} %)",
                               f"- {row['title']}: {row['discarded']} of {row['signals']} signals discarded ({row['rate']} %)"))
            if row.get("source_id"):
                add(row["source_id"], row["title"])
    top = (f or {}).get("top_sources") or []
    if top:
        lines.append(_pick(language, "FUENTES QUE MÁS SEÑALES ÚTILES ENTREGAN:", "SOURCES DELIVERING THE MOST USEFUL SIGNALS:"))
        for row in top[:limit]:
            lines.append(_pick(language, f"- {row['title']}: {row['signals']} señales no descartadas",
                               f"- {row['title']}: {row['signals']} signals not discarded"))
    if f:
        lines.append(_pick(
            language,
            f"Hay {f['silent_sources']} fuentes activas que no han entregado señales y {f.get('no_access_sources', 0)} sin acceso en la "
            f"última corrida. Las fuentes nuevas se buscan y se agregan desde el Catálogo de fuentes.",
            f"There are {f['silent_sources']} active sources that have delivered no signals and {f.get('no_access_sources', 0)} "
            f"without access in the last run. New sources are searched for and added from the Source catalogue.",
        ))
    return "\n".join(lines), refs


# --------------------------------------------------------------------------- #
#  Bandeja: por cuales empezar
# --------------------------------------------------------------------------- #
_QUEUE_WORDS = ("por clasificar", "to classify", "empezar", "start with", "cuales primero", "which first", "bandeja de entrada", "inbox")


def asks_about_queue(text: str) -> bool:
    low = fold(text)
    return any(word in low for word in _QUEUE_WORDS)


def queue_advice(db: Session, language: str | None = None, limit: int = 5) -> tuple[str, list[dict]]:
    """Señales sin clasificar que conviene atender primero: las mas corroboradas y, entre ellas, las mas antiguas."""
    from .intelligence import STAGING_STATUS
    from .models import Technology

    rows = (
        db.query(Technology)
        .filter(Technology.status == STAGING_STATUS)
        .filter((Technology.cluster_id.is_(None)) | (Technology.tech_type_id.is_(None)))
        .order_by(Technology.corroboration_count.desc(), Technology.captured_at.asc())
        .limit(limit)
        .all()
    )
    if not rows:
        return "", []
    label = _pick(language, "Tecnología", "Technology")
    lines = [_pick(
        language,
        "PRIMERAS EN LA COLA DE LA BANDEJA (sin clasificar; primero las que reportan más fuentes y, entre ellas, las más antiguas):",
        "FIRST IN THE INBOX QUEUE (unclassified; first those reported by more sources and, among them, the oldest):",
    )]
    refs = []
    for tech in rows:
        name = tech.commercial_name or tech.inn_name or f"#{tech.id}"
        sources = int(tech.corroboration_count or 1)
        since = f"{tech.captured_at:%d/%m/%Y}" if tech.captured_at else "-"
        lines.append(_pick(language, f"- {name}: {sources} fuente(s), capturada el {since}", f"- {name}: {sources} source(s), captured on {since}"))
        refs.append({"type": "technology", "id": tech.id, "title": name[:200], "type_label": label, "to": "/bandeja-entrada", "origin": "sugerido"})
    lines.append(_pick(
        language,
        "Se clasifican en Bandeja de entrada: el modelo analítico propone clúster y tipología y el evaluador confirma.",
        "They are classified in the Inbox: the analytical model proposes cluster and type and the evaluator confirms.",
    ))
    return "\n".join(lines), refs


# --------------------------------------------------------------------------- #
#  Que preguntar
# --------------------------------------------------------------------------- #
# Pantalla desde la que se abre el asistente -> conceptos que mas ayudan ahi.
_PATH_CONCEPTS = {
    "/filtrado": ("cribado", "estados"),
    "/bandeja-entrada": ("corroboracion", "modelo"),
    "/senales": ("cribado", "estados"),
    "/priorizacion": ("priorizacion", "novedad"),
    "/evaluacion": ("evaluacion",),
    "/diseminacion": ("diseminacion",),
    "/boletines": ("diseminacion",),
    "/fuentes": ("fuentes",),
    "/vigilancia": ("fuentes",),
    "/dashboards": ("analitica", "horizonte"),
    "/alertas": ("alertas",),
    "/ciclos": ("ciclo",),
    "/configuracion": ("modelo",),
}
_DEFAULT_CONCEPTS = ("asistente", "cribado", "priorizacion")


def suggested_questions(db: Session, language: str | None = None, path: str = "", f: dict | None = None) -> list[dict]:
    """Preguntas para ofrecer: primero las que salen de los datos de hoy, luego las de la pantalla."""
    f = facts(db) if f is None else f
    out: list[dict] = []

    def add(kind: str, es: str, en: str) -> None:
        text = _pick(language, es, en)
        if text not in {item["text"] for item in out}:
            out.append({"kind": kind, "text": text})

    if f:
        if f.get("pending"):
            add("datos", f"Hay {f['pending']} señales por clasificar. ¿Por cuáles conviene empezar?",
                f"There are {f['pending']} signals to classify. Which should I start with?")
        if f.get("calibration_recommended") or f.get("calibration_status") != "ok":
            add("datos", "¿Conviene calibrar el modelo analítico ahora?", "Is it worth calibrating the analytical model now?")
        if f.get("noisy_sources") or f.get("silent_sources"):
            add("datos", "¿Qué fuentes debería activar, ajustar o pausar?", "Which sources should I activate, adjust or pause?")
        add("datos", "¿Cómo vamos hoy? Dame un resumen del estado del sistema.", "How are we doing today? Give me a summary of the system's status.")
    for concept_id in (*_PATH_CONCEPTS.get(path or "", ()), *_DEFAULT_CONCEPTS):
        concept = _BY_ID[concept_id]
        add("concepto", concept["q_es"], concept["q_en"])
    return out[:MAX_SUGGESTIONS]


def followups(concepts: list[dict], asked: str, language: str | None = None, f: dict | None = None) -> list[str]:
    """Que seguir preguntando despues de una respuesta."""
    asked_low = fold(asked)
    out: list[str] = []

    def add(text: str) -> None:
        if text and text not in out and fold(text) != asked_low:
            out.append(text)

    seen = {c["id"] for c in concepts}
    for concept in concepts:
        for other_id in concept["related"]:
            if other_id not in seen:
                seen.add(other_id)
                add(question(_BY_ID[other_id], language))
    if asks_about_sources(asked):
        add(_pick(language, "¿Cómo funcionan las fuentes y la vigilancia?", "How do sources and surveillance work?"))
    if f and f.get("pending") and not asks_for_data(asked):
        add(_pick(language, "¿Cómo vamos hoy? Dame un resumen del estado del sistema.",
                  "How are we doing today? Give me a summary of the system's status."))
    if not out:
        add(question(_BY_ID["asistente"], language))
        add(question(_BY_ID["cribado"], language))
    return out[:MAX_FOLLOWUPS]
