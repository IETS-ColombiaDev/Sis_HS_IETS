"""TEMPORAL: piloto de muestreo de la bandeja de entrada.

Saca una muestra estratificada y reproducible de señales de la bandeja para que
el equipo técnico la evalúe a ciegas en Excel. La sugerencia del sistema va en
una hoja oculta (veryHidden) para comparar después sin sesgar a quien evalúa.

- Población: misma consulta base de /staging (sin asignar, no legacy; las
  descartadas ya no están en ese estado). Las señales que la corroboración une
  («En N fuentes») cuentan una sola vez: queda el id menor de cada grupo.
- Estratos: tipología (tech_type_id; las que no tienen forman su propio estrato).
- Asignación: mínimo por estrato y el resto proporcional al tamaño con mayor
  residuo; un estrato con menos señales que su cuota entra completo y lo que
  sobra se reparte entre los demás.
- Sorteo: población ordenada por id y random.Random(seed). Dentro del estrato,
  las fuentes prioritarias pesan el doble (Efraimidis-Spirakis).
- Peso muestral de cada señal = N_estrato / n_estrato.
"""
from __future__ import annotations

import io
import logging
import random
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from . import __version__
from .models import Cluster, Source, TechType, Technology

log = logging.getLogger(__name__)

SAMPLE_ACTION = "staging:sample"
STAGING_STATUS = "capturada_no_asignada"
PRIORITY_FACTOR = 2.0
NO_TYPE_KEY = 0
NO_TYPE_LABEL = "Sin tipología"
DESIGN_VERSION = "piloto-muestreo-1"

YES_NO = ["Sí", "No"]
LINK_CHOICES = ["Sí", "Parcial", "No"]
SIGNAL_CHOICES = ["Sí", "Nueva indicación", "No"]
CONDITION_CHOICES = ["Emergente", "Nueva", "Ninguna"]

ORIGIN_BY_METHOD = {
    "reglas": "reglas",
    "aprendizaje": "conocimiento",
    "aprendizaje_debil": "conocimiento",
    "reglas_y_aprendizaje": "conocimiento",
    "ia": "IA",
    "ia_confirma": "IA",
    "sin_evidencia": "sin evidencia",
}


# --------------------------------------------------------------------------- #
#  Población y duplicados
# --------------------------------------------------------------------------- #
def population(db: Session) -> list[Technology]:
    """Señales de la bandeja de pendientes, como /staging, ordenadas por id."""
    from . import corroboration

    corroboration.refresh_for_read(db)
    return (
        db.query(Technology)
        .filter(Technology.status == STAGING_STATUS, Technology.legacy.isnot(True))
        .order_by(Technology.id)
        .all()
    )


def representatives(techs: list[Technology]) -> tuple[list[Technology], dict[int, list[int]]]:
    """Un representante (id menor) por grupo de corroboración dentro de la población.

    Devuelve los representantes ordenados por id y, para cada uno, los ids del grupo.
    """
    ids = {t.id for t in techs}
    parent = {i: i for i in ids}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for tech in techs:
        for match in tech.corroborating or []:
            other = match.get("technology_id") if isinstance(match, dict) else None
            if other in ids:
                a, b = find(tech.id), find(other)
                if a != b:
                    parent[max(a, b)] = min(a, b)

    groups: dict[int, list[int]] = {}
    for i in sorted(ids):
        groups.setdefault(find(i), []).append(i)
    by_id = {t.id: t for t in techs}
    reps = [by_id[root] for root in sorted(groups)]
    return reps, {root: members for root, members in groups.items()}


# --------------------------------------------------------------------------- #
#  Asignación por estrato
# --------------------------------------------------------------------------- #
def allocate(sizes: dict[int, int], n: int, minimum: int) -> dict[int, int]:
    """Asignación proporcional con mínimo por estrato y redondeo por mayor residuo.

    - La suma es exactamente min(n, total).
    - Cada estrato recibe al menos min(minimum, N_h) si alcanza la muestra; si no
      alcanza para el mínimo en todos, el mínimo se reduce parejo (n // estratos).
    - Ningún estrato recibe más señales de las que tiene; lo que sobra se reparte.
    """
    keys = sorted(k for k, v in sizes.items() if v > 0)
    total = sum(sizes[k] for k in keys)
    n = min(n, total)
    alloc = {k: 0 for k in sizes}
    if n <= 0 or not keys:
        return alloc
    floor_min = min(minimum, n // len(keys)) if minimum * len(keys) > n else minimum
    for k in keys:
        alloc[k] = min(sizes[k], floor_min)
    remaining = n - sum(alloc.values())
    # Si el mínimo reducido dejó un sobrante menor que el número de estratos, se
    # reparte igual que el resto: proporcional y por mayor residuo.
    while remaining > 0:
        open_keys = [k for k in keys if alloc[k] < sizes[k]]
        if not open_keys:
            break
        weight = sum(sizes[k] for k in open_keys)
        exact = {k: remaining * sizes[k] / weight for k in open_keys}
        share = {k: int(exact[k]) for k in open_keys}
        leftover = remaining - sum(share.values())
        for k in sorted(open_keys, key=lambda k: (-(exact[k] - share[k]), -sizes[k], k))[:leftover]:
            share[k] += 1
        given = 0
        for k in open_keys:
            take = min(share[k], sizes[k] - alloc[k])
            alloc[k] += take
            given += take
        remaining -= given
        if given == 0:  # no debería pasar; evita un ciclo infinito
            break
    return alloc


def _weighted_pick(rng: random.Random, items: list[Technology], k: int, priority: set[int]) -> list[Technology]:
    """k elementos sin reposición, con peso 2 a las fuentes prioritarias (Efraimidis-Spirakis)."""
    if k >= len(items):
        return list(items)
    keyed = []
    for tech in items:  # items ya va ordenado por id: el orden de consumo del rng es estable
        weight = PRIORITY_FACTOR if tech.source_id in priority else 1.0
        keyed.append((rng.random() ** (1.0 / weight), tech))
    keyed.sort(key=lambda kv: (-kv[0], kv[1].id))
    return sorted((t for _key, t in keyed[:k]), key=lambda t: t.id)


def _subdesign(
    strata: dict[int, list[Technology]],
    chosen: list[tuple[Technology, int]],
    priority: set[int],
    type_names: dict[int, str],
) -> tuple[list[dict], dict[tuple[int, bool], float | None]]:
    """Pesos por subestrato tipología × fuente prioritaria (sí/no): peso = N_sub / n_sub.

    Las prioritarias salen con el doble de probabilidad, así que el peso del
    estrato entero las sobrerrepresentaría; por subestrato cada señal pesa lo que
    representa. Si un subestrato no tuvo ninguna señal sorteada, su N se suma al
    otro subestrato del mismo estrato (se colapsa) para que la suma de pesos siga
    siendo N.
    """
    picked: dict[tuple[int, bool], int] = {}
    for tech, key in chosen:
        sub = (key, tech.source_id in priority)
        picked[sub] = picked.get(sub, 0) + 1

    design: list[dict] = []
    weights: dict[tuple[int, bool], float | None] = {}
    for key in sorted(strata):
        label = type_names.get(key, NO_TYPE_LABEL) if key else NO_TYPE_LABEL
        big = {flag: sum(1 for t in strata[key] if (t.source_id in priority) == flag) for flag in (True, False)}
        small = {flag: picked.get((key, flag), 0) for flag in (True, False)}
        # Colapso: el subestrato sin sorteadas aporta su N al que sí tiene.
        for flag in (True, False):
            if big[flag] and not small[flag] and small[not flag]:
                big[not flag] += big[flag]
                big[flag] = 0
        for flag in (True, False):
            if not big[flag] and not small[flag]:
                continue
            weight = round(big[flag] / small[flag], 6) if small[flag] else None
            weights[(key, flag)] = weight
            design.append({
                "key": key,
                "tech_type_id": key or None,
                "label": label,
                "priority": flag,
                "N": big[flag],
                "n": small[flag],
                "weight": weight,
            })
    return design, weights


def draw(
    db: Session,
    *,
    n: int,
    seed: int,
    min_per_stratum: int,
    double_review: int,
    priority_sources: list[int] | None = None,
) -> dict:
    """Sorteo reproducible. No escribe nada."""
    priority = set(priority_sources or [])
    pop = population(db)
    reps, groups = representatives(pop)

    strata: dict[int, list[Technology]] = {}
    for tech in reps:
        strata.setdefault(tech.tech_type_id or NO_TYPE_KEY, []).append(tech)
    sizes = {k: len(v) for k, v in strata.items()}
    alloc = allocate(sizes, n, min_per_stratum)

    rng = random.Random(seed)
    chosen: list[tuple[Technology, int]] = []
    for key in sorted(strata):
        for tech in _weighted_pick(rng, strata[key], alloc.get(key, 0), priority):
            chosen.append((tech, key))
    chosen.sort(key=lambda pair: pair[0].id)
    ids = [t.id for t, _k in chosen]

    double = set(random.Random(seed).sample(ids, min(double_review, len(ids)))) if ids else set()
    type_names = dict(db.query(TechType.id, TechType.name).all())
    design, weights = _subdesign(strata, chosen, priority, type_names)
    rows = [
        {
            "tech": tech,
            "stratum": key,
            "stratum_label": type_names.get(key, NO_TYPE_LABEL) if key else NO_TYPE_LABEL,
            "priority": tech.source_id in priority,
            "weight": weights[(key, tech.source_id in priority)],
            "double": tech.id in double,
            "group": groups.get(tech.id, [tech.id]),
        }
        for tech, key in chosen
    ]
    return {
        "rows": rows,
        "ids": ids,
        "double_ids": sorted(double),
        "design": design,
        "population": len(pop),
        "representatives": len(reps),
        "allocation": {str(k): v for k, v in alloc.items()},
    }


# --------------------------------------------------------------------------- #
#  Sugerencia del sistema
# --------------------------------------------------------------------------- #
def ai_would_run(db: Session) -> bool:
    """La sugerencia llamaría a la IA (lenta): entonces se arma en segundo plano."""
    from . import ai_service, intelligence

    cfg = intelligence.load_config(db)
    return cfg.get("ai_mode") != "nunca" and ai_service.enabled_for("suggest") and intelligence.ai_available()


def suggestions(db: Session, techs: list[Technology], progress=None) -> dict[int, dict]:
    """intelligence.suggest para cada señal, respetando ai_tuning («suggest» apagado = sin IA).

    record=False: la muestra no cuenta como sugerencia mostrada al equipo, así no
    altera la tasa de aceptación ni la calibración del modelo.
    """
    from . import ai_service, intelligence

    use_ai = None if ai_service.enabled_for("suggest") else False
    out: dict[int, dict] = {}
    for i, tech in enumerate(techs, 1):
        try:
            s = intelligence.suggest(db, tech, use_ai=use_ai, record=False)
        except Exception as exc:  # noqa: BLE001 - una señal sin sugerencia no frena la muestra
            log.warning("Muestra: sin sugerencia para %s: %s", tech.id, exc)
            s = {}
        method = s.get("cluster_method") or ""
        out[tech.id] = {
            "cluster": s.get("cluster_name") or "",
            "tech_type": s.get("tech_type_name") or "",
            "condition": s.get("condition") or "",
            "confidence": s.get("cluster_confidence"),
            "tech_type_confidence": s.get("tech_type_confidence"),
            "origin": ORIGIN_BY_METHOD.get(method, method or "sin evidencia"),
            "method": method,
        }
        if progress:
            progress(i, len(techs))
    return out


# --------------------------------------------------------------------------- #
#  Excel
# --------------------------------------------------------------------------- #
# Hoja «Instrucciones»: colores IETS y textos.
IETS_BLUE = "428ABB"
IETS_DARK = "082836"
IETS_SOFT = "EEF4FA"
IETS_YELLOW = "FFC000"
NOTE_FILL = "FFF1C2"
SUBTITLE_GREY = "5B6B78"
INS_COLUMNS = {"A": 30, "B": 14, "C": 14, "D": 14, "E": 14, "F": 24}  # 110 de ancho: cabe en A4 vertical
COLOMBIA_TZ = timezone(timedelta(hours=-5))

INS_TITLE = "Prueba piloto · Señales de la Bandeja de entrada"
INS_PURPOSE_TITLE = "¿Para qué sirve?"
INS_PURPOSE = [
    "Esta prueba piloto evalúa cómo funciona hoy la plataforma con señales reales, siguiendo el plan de "
    "desarrollo y el cronograma del proyecto. Con sus respuestas medimos:",
    "•  Módulo 0, captura: si el enlace lleva a la señal exacta y si la señal es pertinente.",
    "•  Módulo 1, clasificación: si el clúster, la tipología y la condición que sugiere el sistema coinciden "
    "con su criterio experto.",
    "•  Módulo 2, filtrado: si es la tecnología correcta, si es una nueva indicación y si hay duplicados.",
    "Los resultados nos dirán qué ajustar en cada módulo y en qué campos la IA puede ayudar a preclasificar "
    "el resto de la bandeja.",
]
INS_STEPS_TITLE = "Cómo evaluar"
INS_STEPS = [
    "Por favor evalúe solo en la pestaña «Evaluación». Cada fila es una señal sorteada. Le pedimos que no la "
    "busque en el sistema para ver cómo la clasificó, ya que esto sesgaría la muestra.",
    "Escriba su nombre en «Evaluadora» en cada fila que revise.",
    "Abra la «URL exacta» y responda las tres preguntas con las listas desplegables (ver tabla abajo).",
    "Clasifique Clúster, Tipología y Condición con las listas del catálogo, según su criterio y no según la "
    "tipología del estrato.",
    "Use «Comentario» para dudas, los motivos de un «No» o lo que el equipo deba saber.",
    "Las filas con «Doble revisión = Sí» las evalúan dos personas por separado. No comparta sus respuestas "
    "hasta que ambas terminen.",
]
INS_TABLE_TITLE = "Cómo responder"
INS_TABLE_HEAD = ["Pregunta", "Sí", "Parcial / Nueva indicación", "No"]
INS_TABLE = [
    ["¿El enlace lleva a la señal exacta?", "Abre la página de la señal",
     "Parcial: abre la fuente pero hay que buscarla", "No la encuentra o el enlace falla"],
    ["¿Es la tecnología que dice?", "El nombre y la descripción corresponden a lo que muestra la fuente",
     "—", "No corresponden"],
    ["¿Sirve como señal?", "Tecnología nueva o emergente pertinente",
     "Nueva indicación: tecnología conocida con una indicación nueva", "Ruido, noticia general, duplicado, etc."],
]
# Columnas de la tabla dentro de A:F: Pregunta = A, Sí = B:C, Parcial = D:E, No = F.
INS_TABLE_SPANS = [(1, 1), (2, 3), (4, 5), (6, 6)]
INS_NOTE_LEAD = "Importante: "
INS_NOTE = (
    "no cambie el ID, no borre filas ni reordene columnas, porque el análisis cruza por ID. La hoja «Diseño» "
    "explica cómo se sacó la muestra: estratos, tamaños, pesos y semilla."
)


def _text_height(text: str, width_chars: float, size: float = 11, padding: float = 8) -> float:
    """Alto de fila aproximado para texto ajustado (openpyxl no calcula el alto solo)."""
    per_line = max(8, int(width_chars * 11 / size * 0.95))
    lines = 0
    for paragraph in str(text).split("\n"):
        words, line_len, count = paragraph.split(), 0, 1
        for word in words:
            extra = len(word) + (1 if line_len else 0)
            if line_len + extra > per_line and line_len:
                count += 1
                line_len = len(word)
            else:
                line_len += extra
        lines += count
    return round(lines * size * 1.32 + padding, 1)


def _write_instructions(ws, *, seed: int, n: int, generated_at: datetime) -> None:
    from openpyxl.cell.rich_text import CellRichText, TextBlock
    from openpyxl.cell.text import InlineFont
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.worksheet.properties import PageSetupProperties

    solid = lambda color: PatternFill("solid", fgColor=color)  # noqa: E731
    thin = Side(style="thin", color="9FB3C2")
    wrap = Alignment(wrap_text=True, vertical="top")
    widths = list(INS_COLUMNS.values())
    full = sum(widths)

    ws.sheet_view.showGridLines = False
    for col, width in INS_COLUMNS.items():
        ws.column_dimensions[col].width = width

    def band(row: int, value, *, fill=None, font=None, align=None, left=None, border=None, height=None, size=11) -> None:
        """Fila combinada A:F con estilo en todas sus celdas (los bordes de una combinada van celda por celda)."""
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=6)
        ws.cell(row=row, column=1, value=value)
        for c in range(1, 7):
            cell = ws.cell(row=row, column=c)
            if fill:
                cell.fill = fill
            if border:
                cell.border = border(c)
            elif left and c == 1:
                cell.border = Border(left=left)
        head = ws.cell(row=row, column=1)
        head.alignment = align or Alignment(wrap_text=True, vertical="top", indent=1)
        if font:
            head.font = font
        plain = value if isinstance(value, str) else str(value)
        ws.row_dimensions[row].height = height or _text_height(plain, full - 2, size)

    r = 1
    band(r, INS_TITLE, fill=solid(IETS_DARK), font=Font(bold=True, size=18, color="FFFFFF"),
         align=Alignment(vertical="center", indent=1), height=36)
    r += 1
    day = generated_at.astimezone(COLOMBIA_TZ).strftime("%d-%m-%Y")
    band(r, f"Semilla {seed} · {n} señales · generado el {day}", font=Font(size=11, color=SUBTITLE_GREY),
         align=Alignment(vertical="center", indent=1), height=22)
    r += 2

    # b) ¿Para qué sirve?
    accent = Side(style="thick", color=IETS_BLUE)
    band(r, INS_PURPOSE_TITLE, fill=solid(IETS_SOFT), left=accent, font=Font(bold=True, size=13, color=IETS_DARK),
         align=Alignment(vertical="center", indent=1), height=24)
    r += 1
    for i, text in enumerate(INS_PURPOSE):
        bullet = text.startswith("•")
        band(r, text, fill=solid(IETS_SOFT), left=accent,
             align=Alignment(wrap_text=True, vertical="top", indent=3 if bullet else 1))
        if i == len(INS_PURPOSE) - 1:
            ws.row_dimensions[r].height += 6
        r += 1
    r += 1

    # c) Cómo evaluar
    band(r, INS_STEPS_TITLE, fill=solid(IETS_BLUE), font=Font(bold=True, size=13, color="FFFFFF"),
         align=Alignment(vertical="center", indent=1), height=24)
    r += 1
    for i, text in enumerate(INS_STEPS, 1):
        band(r, f"{i}.  {text}", align=Alignment(wrap_text=True, vertical="top", indent=1))
        r += 1
    r += 1

    # d) Cómo responder
    band(r, INS_TABLE_TITLE, fill=solid(IETS_BLUE), font=Font(bold=True, size=13, color="FFFFFF"),
         align=Alignment(vertical="center", indent=1), height=24)
    r += 1
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    for k, row_values in enumerate([INS_TABLE_HEAD, *INS_TABLE]):
        header = k == 0
        height = 0.0
        for (first, last), value in zip(INS_TABLE_SPANS, row_values):
            if last > first:
                ws.merge_cells(start_row=r, start_column=first, end_row=r, end_column=last)
            for c in range(first, last + 1):
                cell = ws.cell(row=r, column=c)
                cell.border = box
                if header:
                    cell.fill = solid(IETS_DARK)
            cell = ws.cell(row=r, column=first, value=value)
            cell.alignment = Alignment(wrap_text=True, vertical="center" if header else "top",
                                       horizontal="center" if header or value == "—" else "left")
            if header:
                cell.font = Font(bold=True, color="FFFFFF")
            elif first == 1:
                cell.font = Font(bold=True, color=IETS_DARK)
            span = sum(widths[first - 1:last])
            height = max(height, _text_height(value, span - 1))
        ws.row_dimensions[r].height = max(height, 22)
        r += 1
    r += 1

    # e) Nota
    edge = Side(style="medium", color=IETS_YELLOW)

    def note_border(c: int) -> Border:
        return Border(top=edge, bottom=edge, left=edge if c == 1 else None, right=edge if c == 6 else None)

    rich = CellRichText(TextBlock(InlineFont(b=True), INS_NOTE_LEAD), INS_NOTE)
    band(r, rich, fill=solid(NOTE_FILL), border=note_border,
         align=Alignment(wrap_text=True, vertical="center", indent=1))
    ws.row_dimensions[r].height = _text_height(INS_NOTE_LEAD + INS_NOTE, full - 2) + 8

    # Impresión: vertical, una página de ancho.
    ws.print_area = f"A1:F{r}"
    ws.page_setup.orientation = "portrait"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.page_margins.left = ws.page_margins.right = 0.5
    ws.page_margins.top = ws.page_margins.bottom = 0.6
    ws.print_options.horizontalCentered = True


EVAL_HEADERS = [
    "ID", "Señal", "Fuente", "URL exacta", "Tipología del estrato", "Doble revisión", "Evaluadora",
    "¿El enlace lleva a la señal exacta?", "¿Es la tecnología que dice?", "¿Sirve como señal?",
    "Clúster", "Tipología", "Condición", "Comentario",
]
EVAL_WIDTHS = [8, 48, 30, 50, 24, 14, 18, 20, 18, 20, 30, 30, 16, 40]


def build_workbook(
    db: Session,
    drawn: dict,
    suggested: dict[int, dict],
    params: dict,
    *,
    actor: str = "",
    generated_at: datetime | None = None,
) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    from . import reliability_service

    generated_at = generated_at or datetime.now(timezone.utc)
    bold = Font(bold=True)
    header_fill = PatternFill("solid", fgColor="DCE6F1")
    input_fill = PatternFill("solid", fgColor="FFF9E5")
    wrap = Alignment(wrap_text=True, vertical="top")

    wb = Workbook()
    ins = wb.active
    ins.title = "Instrucciones"
    _write_instructions(ins, seed=params["seed"], n=len(drawn["ids"]), generated_at=generated_at)

    # ---- Diseño (con las listas del catálogo para las validaciones) ----
    dis = wb.create_sheet("Diseño")
    meta = [
        ("Semilla", params["seed"]),
        ("Tamaño pedido (n)", params["n"]),
        ("Tamaño obtenido", len(drawn["ids"])),
        ("Mínimo por estrato", params["min_per_stratum"]),
        ("Doble revisión", len(drawn["double_ids"])),
        ("Fuentes prioritarias (x2)", ", ".join(str(s) for s in params.get("priority_sources") or []) or "ninguna"),
        ("Población de la bandeja", drawn["population"]),
        ("Señales tras unir duplicados (N)", drawn["representatives"]),
        ("Fecha (UTC)", generated_at.strftime("%Y-%m-%d %H:%M")),
        ("Versión del sistema", __version__),
        ("Versión del diseño", DESIGN_VERSION),
        ("Generada por", actor),
    ]
    for r, (label, value) in enumerate(meta, 1):
        dis.cell(row=r, column=1, value=label).font = bold
        dis.cell(row=r, column=2, value=value)
    start = len(meta) + 2
    heads = ["Estrato (tipología)", "Fuente prioritaria", "N subestrato", "n subestrato", "Peso (N/n)"]
    for c, head in enumerate(heads, 1):
        cell = dis.cell(row=start, column=c, value=head)
        cell.font = bold
        cell.fill = header_fill
    for r, d in enumerate(drawn["design"], start + 1):
        dis.cell(row=r, column=1, value=d["label"])
        dis.cell(row=r, column=2, value="Sí" if d["priority"] else "No")
        dis.cell(row=r, column=3, value=d["N"])
        dis.cell(row=r, column=4, value=d["n"])
        dis.cell(row=r, column=5, value=d["weight"]).number_format = "0.000"
    total_row = start + len(drawn["design"]) + 1
    dis.cell(row=total_row, column=1, value="Total").font = bold
    dis.cell(row=total_row, column=3, value=sum(d["N"] for d in drawn["design"])).font = bold
    dis.cell(row=total_row, column=4, value=sum(d["n"] for d in drawn["design"])).font = bold
    note = dis.cell(
        row=total_row + 2, column=1,
        value="Asignación: mínimo por estrato (tipología) y resto proporcional por mayor residuo. Los duplicados "
              "«En N fuentes» cuentan una vez. Dentro de cada tipología, las fuentes prioritarias tienen el doble de "
              "probabilidad de salir; por eso el peso se calcula por subestrato tipología × fuente prioritaria (sí/no): "
              "peso = N del subestrato / n del subestrato, y la suma de los pesos de la muestra es N. Si un subestrato "
              "no tuvo ninguna señal sorteada, su N se suma al otro subestrato de la misma tipología.",
    )
    note.alignment = Alignment(wrap_text=True, vertical="top")
    dis.merge_cells(start_row=total_row + 2, start_column=1, end_row=total_row + 2, end_column=5)
    dis.row_dimensions[total_row + 2].height = 75

    clusters = [c.name for c in db.query(Cluster).filter(Cluster.is_active == True).order_by(Cluster.name).all()]  # noqa: E712
    types = [t.name for t in db.query(TechType).filter(TechType.is_active == True).order_by(TechType.name).all()]  # noqa: E712
    lists = {
        "H": ("Clústeres", clusters),
        "I": ("Tipologías", types),
        "J": ("Condición", CONDITION_CHOICES),
        "K": ("Enlace", LINK_CHOICES),
        "L": ("Sí/No", YES_NO),
        "M": ("Sirve como señal", SIGNAL_CHOICES),
    }
    ranges: dict[str, str] = {}
    for col, (title, values) in lists.items():
        dis[f"{col}1"] = title
        dis[f"{col}1"].font = bold
        dis[f"{col}1"].fill = header_fill
        for r, value in enumerate(values, 2):
            dis[f"{col}{r}"] = value
        last = max(2, len(values) + 1)
        ranges[col] = f"'Diseño'!${col}$2:${col}${last}"
        dis.column_dimensions[col].width = 32
    for col, width in zip("ABCDE", (34, 22, 14, 14, 12)):
        dis.column_dimensions[col].width = width

    # ---- Evaluación ----
    ev = wb.create_sheet("Evaluación", 1)
    for c, head in enumerate(EVAL_HEADERS, 1):
        cell = ev.cell(row=1, column=c, value=head)
        cell.font = bold
        cell.fill = header_fill
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    for c, width in enumerate(EVAL_WIDTHS, 1):
        ev.column_dimensions[ev.cell(row=1, column=c).column_letter].width = width
    ev.freeze_panes = "B2"

    source_titles = dict(db.query(Source.id, Source.title).all())
    for r, row in enumerate(drawn["rows"], 2):
        tech: Technology = row["tech"]
        try:
            url = reliability_service.signal_link(db, tech) or tech.url or ""
        except Exception:  # noqa: BLE001
            url = tech.url or ""
        values = [
            tech.id,
            tech.commercial_name or tech.inn_name or f"Tecnología {tech.id}",
            source_titles.get(tech.source_id) or ("Postulación (canal reactivo)" if tech.source_channel == "reactiva" else "Sin fuente"),
            url,
            row["stratum_label"],
            "Sí" if row["double"] else "No",
        ]
        for c, value in enumerate(values, 1):
            cell = ev.cell(row=r, column=c, value=value)
            cell.alignment = wrap
        if url:
            ev.cell(row=r, column=4).hyperlink = url
            ev.cell(row=r, column=4).style = "Hyperlink"
            ev.cell(row=r, column=4).alignment = wrap
        for c in range(7, len(EVAL_HEADERS) + 1):
            ev.cell(row=r, column=c).fill = input_fill

    last_row = max(2, len(drawn["rows"]) + 1)

    def validate(col_letter: str, source_range: str) -> None:
        dv = DataValidation(type="list", formula1=f"={source_range}", allow_blank=True)
        dv.error = "Elija un valor de la lista."
        dv.errorTitle = "Valor no válido"
        dv.showErrorMessage = True
        ev.add_data_validation(dv)
        dv.add(f"{col_letter}2:{col_letter}{last_row}")

    validate("H", ranges["K"])  # enlace: Sí/Parcial/No
    validate("I", ranges["L"])  # tecnología: Sí/No
    validate("J", ranges["M"])  # sirve: Sí/Nueva indicación/No
    validate("K", ranges["H"])  # clúster
    validate("L", ranges["I"])  # tipología
    validate("M", ranges["J"])  # condición
    ev.auto_filter.ref = f"A1:{ev.cell(row=1, column=len(EVAL_HEADERS)).column_letter}{last_row}"

    # ---- Sugerencia del sistema (oculta para evaluar a ciegas) ----
    sug = wb.create_sheet("Sugerencia_sistema")
    heads = ["ID", "Clúster", "Tipología", "Condición", "Confianza", "Origen"]
    for c, head in enumerate(heads, 1):
        sug.cell(row=1, column=c, value=head).font = bold
    for r, tech_id in enumerate(drawn["ids"], 2):
        s = suggested.get(tech_id, {})
        for c, value in enumerate(
            [tech_id, s.get("cluster", ""), s.get("tech_type", ""), s.get("condition", ""), s.get("confidence"), s.get("origin", "")],
            1,
        ):
            sug.cell(row=r, column=c, value=value)
    sug.sheet_state = "veryHidden"

    wb.active = 1  # abre en «Evaluación»
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def filename(seed: int, when: datetime | None = None) -> str:
    when = when or datetime.now(timezone.utc)
    return f"muestra_bandeja_semilla{seed}_{when.strftime('%Y%m%d_%H%M')}.xlsx"


def record(db: Session, drawn: dict, params: dict, actor: str) -> None:
    """Bitácora: semilla, parámetros e ids sorteados (sin tabla nueva)."""
    from . import audit

    audit.record_action(
        db,
        entity_type="staging_sample",
        entity_id=params["seed"],
        action=SAMPLE_ACTION,
        new_value={
            "params": params,
            "ids": drawn["ids"],
            "double_review_ids": drawn["double_ids"],
            "allocation": drawn["allocation"],
            "population": drawn["population"],
            "representatives": drawn["representatives"],
            "design_version": DESIGN_VERSION,
            "actor": actor,
        },
    )
    db.commit()


# --------------------------------------------------------------------------- #
#  Segundo plano (mismo patrón que link_resolver: hilo + estado en memoria)
# --------------------------------------------------------------------------- #
_lock = threading.Lock()
_state: dict = {"running": False, "done": 0, "total": 0, "error": "", "filename": "", "started_at": None, "finished_at": None}
_file: dict = {"content": b"", "filename": ""}


def state() -> dict:
    with _lock:
        out = dict(_state)
    out["ready"] = bool(_file["content"]) and not out["running"]
    return out


def result() -> tuple[bytes, str]:
    with _lock:
        return _file["content"], _file["filename"]


def _run(session_factory, drawn_ids: list[int], drawn_meta: dict, params: dict, actor: str) -> None:
    try:
        with session_factory() as db:
            by_id = {t.id: t for t in db.query(Technology).filter(Technology.id.in_(drawn_ids)).all()}
            techs = [by_id[i] for i in drawn_ids if i in by_id]
            for row in drawn_meta["rows"]:
                row["tech"] = by_id.get(row["tech_id"])
            drawn_meta["rows"] = [r for r in drawn_meta["rows"] if r["tech"] is not None]

            def progress(done: int, total: int) -> None:
                with _lock:
                    _state.update(done=done, total=total)

            suggested = suggestions(db, techs, progress)
            content = build_workbook(db, drawn_meta, suggested, params, actor=actor)
        with _lock:
            _file.update(content=content, filename=_state["filename"])
    except Exception as exc:  # noqa: BLE001
        log.exception("Muestra de la bandeja en segundo plano")
        with _lock:
            _state["error"] = f"{type(exc).__name__}: {exc}"[:240]
    finally:
        with _lock:
            _state.update(running=False, finished_at=datetime.now(timezone.utc).isoformat())


def start_background(session_factory, drawn: dict, params: dict, actor: str) -> dict:
    """Arma la sugerencia y el Excel en un hilo; el archivo se baja después."""
    with _lock:
        if _state["running"]:
            return {**_state, "ready": False}
        _state.update(
            running=True, done=0, total=len(drawn["ids"]), error="",
            filename=filename(params["seed"]), started_at=datetime.now(timezone.utc).isoformat(), finished_at=None,
        )
        _file.update(content=b"", filename="")
    # Las filas viajan sin el objeto ORM: el hilo abre su propia sesión.
    meta = {**drawn, "rows": [{**{k: v for k, v in r.items() if k != "tech"}, "tech_id": r["tech"].id} for r in drawn["rows"]]}
    threading.Thread(
        target=_run, args=(session_factory, list(drawn["ids"]), meta, params, actor), name="staging-sample", daemon=True
    ).start()
    return state()
