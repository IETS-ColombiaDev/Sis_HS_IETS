"""Lector de tablas (D-04): cada fila de una tabla publicada es una senal candidata.

Las fuentes regulatorias publican sus listados como tablas HTML (FDA
Breakthrough Devices, Health Canada SUR) o como archivos XLSX/CSV (EMA). El
lector generico de la pagina solo mira titulos, enlaces e items de lista, y el
texto de las tablas llegaba a la IA cortado en 80 filas. Aqui se lee la tabla
como datos:

1. se ubica la fila de encabezados (la EMA la pone despues de varias filas de
   portada; un archivo exportado a mano puede traerla en la fila 15);
2. se reconoce la columna del nombre del producto o la molecula y, si existen,
   las de fecha, fabricante, indicacion y area terapeutica (en ingles, espanol
   y frances; el catalogo puede forzar cualquiera);
3. cada fila es un candidato con el texto de la fila como evidencia;
4. se descartan las filas mas antiguas que `since_days` (365 por defecto), se
   juntan las filas repetidas (mismo nombre) y se ordena de lo mas reciente a lo
   mas antiguo antes de aplicar el tope `max_rows`: lo nuevo nunca queda cortado.

No hay IA por fila: el filtro de nombres (`scraper.name_noise_reason`) y la
desduplicacion (`signal_dedup`) se aplican despues, igual que a las demas senales.
Todo es configurable por fuente en `scan_profile.table` (catalogo o matriz).
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timedelta
from urllib.parse import urljoin

# --------------------------------------------------------------------------- #
#  Configuracion por fuente
# --------------------------------------------------------------------------- #
DEFAULT_SINCE_DAYS = 365
DEFAULT_MAX_ROWS = 150
MAX_ROWS_CAP = 400
# Una tabla con menos filas de datos no es un listado (tablas de criterios, contacto).
MIN_TABLE_ROWS = 3
HEADER_SCAN_ROWS = 30

TABLE_DEFAULTS: dict = {
    "enabled": "auto",          # auto: toda tabla con columna de nombre; True/False fuerza
    "name_column": "",          # encabezado (o parte) o numero de columna (0 = primera)
    "date_column": "",          # una o varias, separadas por "|"; vacio = las reconocidas
    "manufacturer_column": "",
    "indication_column": "",
    "area_column": "",
    "header_row": 0,            # 0 = deteccion automatica; n = fila n (1 = primera)
    "max_rows": DEFAULT_MAX_ROWS,
    "since_days": DEFAULT_SINCE_DAYS,  # 0 = sin limite de antiguedad
    "technology_type": "",      # medicamento / dispositivo / ... si la tabla es de un solo tipo
    "filters": [],              # [{"column": "Category", "in": ["Human"]}, {"column": "...", "not_in": [...]}]
}
_COLUMN_KEYS = ("name_column", "date_column", "manufacturer_column", "indication_column", "area_column")


def normalize_config(raw) -> dict:
    """Configuracion completa con valores saneados (lo que guarda `scan_profile.table`)."""
    data = raw if isinstance(raw, dict) else {}
    out = dict(TABLE_DEFAULTS)
    out["filters"] = []
    enabled = data.get("enabled", "auto")
    if isinstance(enabled, str):
        enabled = enabled.strip().lower()
        out["enabled"] = True if enabled in ("si", "sí", "true", "1", "yes") else False if enabled in ("no", "false", "0") else "auto"
    else:
        out["enabled"] = bool(enabled) if enabled is not None else "auto"
    for key in _COLUMN_KEYS:
        value = data.get(key, "")
        out[key] = value if isinstance(value, int) and not isinstance(value, bool) else str(value or "").strip()[:200]
    out["header_row"] = _int(data.get("header_row"), 0, 0, 200)
    out["max_rows"] = _int(data.get("max_rows"), DEFAULT_MAX_ROWS, 1, MAX_ROWS_CAP)
    out["since_days"] = _int(data.get("since_days"), DEFAULT_SINCE_DAYS, 0, 36500)
    out["technology_type"] = str(data.get("technology_type") or "").strip()[:40]
    filters = data.get("filters") or []
    if isinstance(filters, list):
        for item in filters[:10]:
            if not isinstance(item, dict) or not str(item.get("column") or "").strip():
                continue
            clean = {"column": str(item["column"]).strip()[:200]}
            for op in ("in", "not_in"):
                values = item.get(op)
                if isinstance(values, (list, tuple)):
                    clean[op] = [str(v).strip()[:120] for v in values if str(v).strip()][:40]
            if "in" in clean or "not_in" in clean:
                out["filters"].append(clean)
    return out


def _today() -> date:
    """Fecha de corte de `since_days` (las pruebas la fijan)."""
    return date.today()


def _int(value, default: int, low: int, high: int) -> int:
    if value in (None, ""):
        return default
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------- #
#  Encabezados
# --------------------------------------------------------------------------- #
def fold(text) -> str:
    raw = unicodedata.normalize("NFKD", str(text or ""))
    raw = "".join(ch for ch in raw if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", raw).strip().lower()


# Alias por campo, en orden de preferencia (el primero que aparece gana).
NAME_ALIASES = (
    "trade name", "brand name", "proprietary name", "name of medicine", "medicine name", "product name",
    "device name", "drug name", "nombre comercial", "nombre del producto", "nombre del medicamento",
    "nombre del dispositivo", "nom du produit", "nom commercial", "medicinal ingredient", "ingredient medicinal",
    "international non-proprietary name", "active substance", "active ingredient", "principio activo",
    "molecula", "denominacion comun", "technology", "tecnologia", "medicamento", "dispositivo",
    "medicine", "device", "product", "producto", "drug", "molecule", "name", "nombre",
)
# Nunca es la columna del nombre: identificadores, codigos y numeros.
_NOT_NAME = re.compile(r"\b(number|numero|no\.|code|codigo|id|control|class|clase|status|estado|type|tipo|category|categoria|url|link)\b")

# Fechas de novedad: aprobacion, decision, opinion, inicio o cierre de la revision.
DATE_ALIASES = (
    "decision date", "date submission concluded", "concluded", "marketing authorisation date",
    "marketing authorization date", "authorisation date", "authorization date", "approval date", "date approved",
    "opinion adopted date", "start of evaluation date", "start of rolling review date", "accepted into review",
    "date granted", "designation date", "fecha de aprobacion", "fecha de autorizacion", "fecha de decision",
    "fecha de registro", "date de decision", "date d'approbation", "year, month",
)
# Solo si no hay ninguna de las anteriores.
GENERIC_DATE_ALIASES = ("date", "fecha", "published", "publicado", "year", "ano")
# Fechas que cambian con cualquier tramite administrativo o que marcan la salida del mercado.
_NOT_NOVELTY_DATE = re.compile(
    r"last updated|updated|revision|withdraw|expiry|expiration|refusal|suspension|revocation|lapse|"
    r"european commission decision|first published|actualiz|retiro|vencimiento"
)
MANUFACTURER_ALIASES = (
    "manufacturer", "marketing authorisation developer", "marketing authorisation holder", "marketing authorization holder",
    "company", "applicant", "holder", "sponsor", "sponsor name", "fabricante", "empresa", "titular", "laboratorio",
    "compania", "fabricant", "entreprise",
)
INDICATION_ALIASES = (
    "therapeutic indication", "indication", "indications", "intended use", "indicacion", "uso previsto",
    "condition", "disease", "enfermedad", "condicion",
)
AREA_ALIASES = (
    "therapeutic area", "area terapeutica", "therapeutic class", "pharmacotherapeutic group", "domaine therapeutique",
)
_FIELD_ALIASES = {
    "name": NAME_ALIASES,
    "manufacturer": MANUFACTURER_ALIASES,
    "indication": INDICATION_ALIASES,
    "area": AREA_ALIASES,
}


def _contains(header: str, alias: str) -> bool:
    return re.search(r"(?<![a-z-])" + re.escape(alias) + r"(?![a-z-])", header) is not None


def _alias_rank(header: str, aliases) -> int:
    for rank, alias in enumerate(aliases):
        if _contains(header, alias):
            return rank
    return -1


def _override_index(headers: list[str], value) -> int:
    """Columna forzada por el catalogo: numero (0 = primera) o encabezado exacto o parcial."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value if 0 <= value < len(headers) else -1
    wanted = fold(value)
    if not wanted:
        return -1
    if wanted.isdigit():
        index = int(wanted)
        return index if index < len(headers) else -1
    folded = [fold(h) for h in headers]
    for i, h in enumerate(folded):
        if h == wanted:
            return i
    for i, h in enumerate(folded):
        if wanted in h:
            return i
    return -1


def map_columns(headers: list, cfg: dict | None = None) -> dict:
    """{campo: indice} para name, manufacturer, indication, area y {"date": [indices]}."""
    cfg = cfg or TABLE_DEFAULTS
    folded = [fold(h) for h in headers]
    out: dict = {}
    used: set[int] = set()
    for field in ("name", "manufacturer", "indication", "area"):
        forced = _override_index(headers, cfg.get(f"{field}_column", ""))
        if forced >= 0:
            out[field] = forced
            used.add(forced)
            continue
        best, best_rank = -1, 10_000
        for i, h in enumerate(folded):
            if not h or i in used:
                continue
            if field == "name" and _NOT_NAME.search(h):
                continue
            rank = _alias_rank(h, _FIELD_ALIASES[field])
            if 0 <= rank < best_rank:
                best, best_rank = i, rank
        if best >= 0:
            out[field] = best
            used.add(best)
    forced_dates = [
        i for i in (_override_index(headers, part.strip()) for part in str(cfg.get("date_column") or "").split("|") if part.strip())
        if i >= 0
    ]
    if forced_dates:
        out["date"] = forced_dates
    else:
        dates = [i for i, h in enumerate(folded) if h and not _NOT_NOVELTY_DATE.search(h) and _alias_rank(h, DATE_ALIASES) >= 0]
        if not dates:
            dates = [i for i, h in enumerate(folded) if h and not _NOT_NOVELTY_DATE.search(h) and _alias_rank(h, GENERIC_DATE_ALIASES) >= 0]
        out["date"] = [i for i in dates if i != out.get("name")]
    return out


def _header_score(cells: list) -> tuple[int, bool]:
    folded = [fold(c) for c in cells]
    has_name = any(h and not _NOT_NAME.search(h) and len(h) < 120 and _alias_rank(h, NAME_ALIASES) >= 0 for h in folded)
    score = 0
    for h in folded:
        if not h or len(h) > 160:
            continue
        if any(_alias_rank(h, aliases) >= 0 for aliases in _FIELD_ALIASES.values()) or _alias_rank(h, DATE_ALIASES + GENERIC_DATE_ALIASES) >= 0:
            score += 1
    return score, has_name


def detect_header_row(rows: list[list], cfg: dict | None = None, max_scan: int = HEADER_SCAN_ROWS) -> int:
    """Indice (desde 0) de la fila de encabezados, o -1 si no se reconoce ninguna.

    Gana la primera fila, entre las `max_scan` primeras, que nombra una columna de
    producto y al menos otra columna conocida. `header_row` del catalogo la fuerza.
    """
    forced = int((cfg or {}).get("header_row") or 0)
    if forced:
        return forced - 1 if forced - 1 < len(rows) else -1
    fallback = -1
    for i, row in enumerate(rows[:max_scan]):
        cells = [c for c in row if str(c or "").strip()]
        if len(cells) < 2:
            continue
        score, has_name = _header_score(list(row))
        if has_name and score >= 2:
            return i
        if fallback < 0 and score >= 3:
            fallback = i
    return fallback


# --------------------------------------------------------------------------- #
#  Fechas
# --------------------------------------------------------------------------- #
_MONTHS = {
    m: i + 1
    for i, names in enumerate(
        (
            ("jan", "january", "ene", "enero", "janv", "janvier"),
            ("feb", "february", "febrero", "fev", "fevr", "fevrier"),
            ("mar", "march", "marzo", "mars"),
            ("apr", "april", "abr", "abril", "avr", "avril"),
            ("may", "mayo", "mai"),
            ("jun", "june", "junio", "juin"),
            ("jul", "july", "julio", "juil", "juillet"),
            ("aug", "august", "ago", "agosto", "aout"),
            ("sep", "sept", "september", "septiembre", "setiembre", "septembre"),
            ("oct", "october", "octubre", "octobre"),
            ("nov", "november", "noviembre", "novembre"),
            ("dec", "december", "dic", "diciembre", "decembre"),
        )
    )
    for m in names
}
_ISO = re.compile(r"\b(\d{4})-(\d{1,2})(?:-(\d{1,2}))?\b")
_SLASH = re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b")
_YMD_SLASH = re.compile(r"\b(\d{4})/(\d{1,2})/(\d{1,2})\b")
_COMPACT = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_WORDY = re.compile(r"\b(?:(\d{1,2})(?:st|nd|rd|th)?\s+(?:de\s+)?)?([a-z]{3,10})\.?\s+(?:(\d{1,2})(?:st|nd|rd|th)?,?\s+)?(?:de\s+)?(\d{4})\b")


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def parse_date(value, *, dayfirst: bool | None = None) -> date | None:
    """Fecha de una celda: objetos de Excel, ISO, 2026-08, dd/mm/aaaa, mm/dd/aaaa, 'Jan 5, 2026'.

    Con barra, `dayfirst` decide si es dd/mm (EMA) o mm/dd (FDA); sin indicacion,
    un primer numero mayor que 12 es dia y un segundo mayor que 12 es mes cambiado.
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = fold(value)
    if not text:
        return None
    m = _COMPACT.match(text)
    if m:
        return _safe_date(int(m[1]), int(m[2]), int(m[3]))
    m = _ISO.search(text)
    if m:
        return _safe_date(int(m[1]), int(m[2]), int(m[3] or 1))
    m = _YMD_SLASH.search(text)
    if m:
        return _safe_date(int(m[1]), int(m[2]), int(m[3]))
    m = _SLASH.search(text)
    if m:
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        if a > 12:
            dayfirst = True
        elif b > 12:
            dayfirst = False
        elif dayfirst is None:
            dayfirst = False  # ambigua y sin pista de la columna: mm/dd
        return _safe_date(y, b, a) if dayfirst else _safe_date(y, a, b)
    for m in _WORDY.finditer(text):
        month = _MONTHS.get(m[2])
        if month:
            day = int(m[1] or m[3] or 1)
            return _safe_date(int(m[4]), month, day)
    return None


_MONTH_ONLY = re.compile(r"^\s*\d{4}-\d{1,2}\s*$|^\s*[^\W\d_]{3,10}\.?\s+\d{4}\s*$")


def _period_end(raw, parsed: date) -> date:
    """Ultimo dia que cubre la celda: una fecha con solo mes y ano vale hasta fin de mes."""
    if isinstance(raw, (date, datetime)) or not _MONTH_ONLY.match(str(raw or "")):
        return parsed
    following = date(parsed.year + (parsed.month == 12), parsed.month % 12 + 1, 1)
    return following - timedelta(days=1)


def _column_dayfirst(values: list) -> bool | None:
    """True si la columna usa dd/mm, False si mm/dd, None si no se puede saber."""
    for value in values:
        if not isinstance(value, str):
            continue
        m = _SLASH.search(value)
        if not m:
            continue
        if int(m[1]) > 12:
            return True
        if int(m[2]) > 12:
            return False
    return None


# --------------------------------------------------------------------------- #
#  Filas -> candidatos
# --------------------------------------------------------------------------- #
def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        return (value.date() if isinstance(value, datetime) else value).isoformat()
    text = str(value).replace("&nbsp;", " ")
    return re.sub(r"\s+", " ", text).strip()


def _mostly_dates(rows: list[list], index: int, sample: int = 400) -> bool:
    """La columna trae fechas en al menos la mitad de sus celdas con valor.

    Un encabezado como "Company Name (available for submissions accepted into
    review ...)" nombra una fecha, pero sus celdas son nombres de empresa.
    """
    values = [r[index] for r in rows[:sample] if index < len(r) and _cell(r[index])]
    if not values:
        return False
    return sum(1 for v in values if parse_date(v)) * 2 >= len(values)


# Filas de totales o notas al pie de la tabla: no nombran un producto.
_SUMMARY_ROW = re.compile(r"^\s*(total|totals|subtotal|grand total|totales?|suma|note|nota|notes|\*)\b", re.I)


def _passes_filters(headers: list, row: list, filters: list[dict]) -> bool:
    for rule in filters or []:
        index = _override_index(headers, rule.get("column", ""))
        if index < 0:
            continue
        value = fold(row[index] if index < len(row) else "")
        if "in" in rule and value not in {fold(v) for v in rule["in"]}:
            return False
        if "not_in" in rule and any(value.startswith(fold(v)) for v in rule["not_in"]):
            return False
    return True


def _name_key(name: str) -> str:
    from .signal_dedup import name_key

    return name_key(name)


class TableStats(dict):
    """Conteos de una lectura: filas, antiguas, repetidas, filtradas, cortadas por tope y que quedan."""


def rows_to_items(
    headers: list,
    rows: list[list],
    cfg: dict | None = None,
    *,
    page_url: str = "",
    links: list[str] | None = None,
    today: date | None = None,
    columns: dict | None = None,
) -> tuple[list[dict], TableStats]:
    """Filas de datos (sin el encabezado) -> candidatos ordenados de lo mas reciente a lo mas antiguo.

    `links[i]` es el enlace de la fila i (la celda del nombre en HTML), si lo hay.
    Cada candidato trae `_table_row` (marca interna) y `_date` (fecha ISO o "").
    """
    cfg = normalize_config(cfg)
    headers = [_cell(h) for h in headers]
    columns = columns or map_columns(headers, cfg)
    stats = TableStats(rows=0, old=0, repeated=0, filtered=0, unnamed=0, cut=0, kept=0)
    name_i = columns.get("name", -1)
    if name_i < 0:
        return [], stats
    named = {columns.get(f, -1) for f in ("name", "manufacturer", "indication", "area")}
    date_cols = [i for i in columns.get("date") or [] if i not in named and _mostly_dates(rows, i)]
    dayfirst = {i: _column_dayfirst([r[i] for r in rows[:200] if i < len(r)]) for i in date_cols}
    cutoff = None
    if cfg.get("since_days"):
        cutoff = (today or _today()) - timedelta(days=int(cfg["since_days"]))

    by_key: dict[str, dict] = {}
    order: list[str] = []
    for n, raw in enumerate(rows):
        row = list(raw)
        if not any(_cell(c) for c in row):
            continue
        stats["rows"] += 1
        if not _passes_filters(headers, row, cfg.get("filters") or []):
            stats["filtered"] += 1
            continue
        name = _cell(row[name_i]) if name_i < len(row) else ""
        key = _name_key(name)
        if not key or not re.search(r"[^\W\d_]", name) or _SUMMARY_ROW.match(name):
            stats["unnamed"] += 1
            continue
        when = None
        until = None  # fin del periodo: "2025-12" cubre todo diciembre
        for i in date_cols:
            if i < len(row):
                parsed = parse_date(row[i], dayfirst=dayfirst.get(i))
                if parsed and (when is None or parsed > when):
                    when = parsed
                    until = _period_end(row[i], parsed)
        if cutoff and until and until < cutoff:
            stats["old"] += 1
            continue

        def col(field: str) -> str:
            i = columns.get(field, -1)
            return _cell(row[i]) if 0 <= i < len(row) else ""

        maker, indication, area = col("manufacturer"), col("indication"), col("area")
        evidence = " | ".join(f"{h or f'col {i + 1}'}: {_cell(v)}" for i, (h, v) in enumerate(zip(headers, row)) if _cell(v))
        link = (links[n] if links and n < len(links) else "") or ""
        item = {
            "title": name[:590],
            "technology": name[:390],
            "url": (link or page_url)[:1020],
            "summary": "",
            "published_date": when.isoformat() if when else "",
            "therapeutic_area": (area or indication)[:290],
            "raw_content": ("Fila de la tabla: " + evidence)[:5000],
            "phase": "",
            "_table_row": True,
            "_date": when.isoformat() if when else "",
            "_manufacturer": maker[:300],
            "_indication": indication[:1500],
            "_row": n,
        }
        if cfg.get("technology_type"):
            item["technology_type"] = cfg["technology_type"]
        item["summary"] = _summary(item, area)
        previous = by_key.get(key)
        if previous is None:
            by_key[key] = item
            order.append(key)
            continue
        # Fila repetida (otro suplemento, otra presentacion): queda la mas reciente
        # y se suman las indicaciones distintas como evidencia.
        stats["repeated"] += 1
        newer, older = (item, previous) if item["_date"] > previous["_date"] else (previous, item)
        if newer["title"].isupper() and not older["title"].isupper():
            # Mismo nombre escrito en mayusculas: queda la grafia normal.
            newer["title"], newer["technology"] = older["title"], older["technology"]
        extra = older["_indication"] or older["therapeutic_area"]
        if extra and extra not in newer["summary"]:
            newer["summary"] = (newer["summary"] + f" Otra fila: {extra}")[:1000]
        newer["raw_content"] = (newer["raw_content"] + "\nFila repetida: " + older["raw_content"].removeprefix("Fila de la tabla: "))[:5000]
        by_key[key] = newer

    items = [by_key[k] for k in order]
    # Lo fechado primero y de lo mas reciente a lo mas antiguo; lo que no tiene fecha al final.
    items.sort(key=lambda it: it["_date"] or "", reverse=True)
    limit = int(cfg.get("max_rows") or DEFAULT_MAX_ROWS)
    stats["cut"] = max(0, len(items) - limit)
    items = items[:limit]
    stats["kept"] = len(items)
    return items, stats


def _summary(item: dict, area: str) -> str:
    parts = []
    if item["_manufacturer"]:
        parts.append(f"Fabricante: {item['_manufacturer']}.")
    if item["_indication"]:
        parts.append(f"Indicación: {item['_indication']}.")
    elif area:
        parts.append(f"Área terapéutica: {area}.")
    if item["_date"]:
        parts.append(f"Fecha: {item['_date']}.")
    return " ".join(parts)[:1000]


def strip_private(item: dict) -> dict:
    """El candidato sin las marcas internas (`_...`) que no son columnas de la senal."""
    return {k: v for k, v in item.items() if not k.startswith("_")}


# --------------------------------------------------------------------------- #
#  Tablas HTML
# --------------------------------------------------------------------------- #
def _row_cells(tr) -> list:
    return tr.find_all(["th", "td"], recursive=False) or tr.find_all(["th", "td"])


def html_table_items(html: str, page_url: str, cfg: dict | None = None, *, today: date | None = None) -> tuple[list[dict], dict]:
    """Candidatos de todas las tablas de la pagina que tienen columna de nombre."""
    cfg = normalize_config(cfg)
    summary = {"tables": 0, "rows": 0, "old": 0, "repeated": 0, "filtered": 0, "unnamed": 0, "cut": 0, "kept": 0}
    if not html or cfg["enabled"] is False or "<table" not in html.lower():
        return [], summary
    from bs4 import BeautifulSoup

    from .scraper import _is_chrome

    soup = BeautifulSoup(html, "lxml")
    collected: list[dict] = []
    for table in soup.find_all("table"):
        if table.find_parent("table") is not None or _is_chrome(table):
            continue
        trs = table.find_all("tr")
        grid = [[c.get_text(" ", strip=True) for c in _row_cells(tr)] for tr in trs]
        header_i = detect_header_row(grid, cfg)
        if header_i < 0:
            continue
        headers = grid[header_i]
        columns = map_columns(headers, cfg)
        name_i = columns.get("name", -1)
        if name_i < 0:
            continue
        body_trs = trs[header_i + 1 :]
        body = grid[header_i + 1 :]
        if cfg["enabled"] == "auto" and len([r for r in body if any(r)]) < MIN_TABLE_ROWS:
            continue
        links: list[str] = []
        for tr in body_trs:
            cells = _row_cells(tr)
            target = cells[name_i] if name_i < len(cells) else None
            a = (target.find("a", href=True) if target is not None else None) or tr.find("a", href=True)
            href = (a.get("href") or "").strip() if a else ""
            links.append(urljoin(page_url, href) if href and not href.startswith(("#", "javascript:", "mailto:")) else "")
        items, stats = rows_to_items(headers, body, cfg, page_url=page_url, links=links, today=today, columns=columns)
        summary["tables"] += 1
        for key in ("rows", "old", "repeated", "filtered", "unnamed", "cut"):
            summary[key] += stats[key]
        collected.extend(items)
    collected.sort(key=lambda it: it["_date"] or "", reverse=True)
    limit = cfg["max_rows"]
    if len(collected) > limit:
        summary["cut"] += len(collected) - limit
        collected = collected[:limit]
    summary["kept"] = len(collected)
    return collected, summary


# --------------------------------------------------------------------------- #
#  Archivos (XLSX / CSV)
# --------------------------------------------------------------------------- #
def trim_row(row) -> list:
    """Fila sin las celdas vacias del final (la EMA declara 1024 columnas)."""
    cells = list(row)
    while cells and (cells[-1] is None or str(cells[-1]).strip() == ""):
        cells.pop()
    return cells


def split_header(rows_iter, cfg: dict | None = None) -> tuple[list, list[list], object]:
    """Lee hasta la fila de encabezados. Devuelve (encabezados, filas leidas despues, iterador restante).

    Solo se guardan en memoria las primeras `HEADER_SCAN_ROWS` filas; el resto del
    archivo se sigue leyendo del iterador fila a fila.
    """
    head: list[list] = []
    for row in rows_iter:
        head.append(trim_row(row))
        if len(head) >= HEADER_SCAN_ROWS:
            break
    index = detect_header_row(head, cfg)
    if index < 0:
        return [], [], iter(())
    return [_cell(h) for h in head[index]], head[index + 1 :], rows_iter


def dict_rows(headers: list, rows) -> list[dict]:
    """Filas como diccionarios {encabezado: valor} (lo que leen los conectores)."""
    names = [h or f"col_{i}" for i, h in enumerate(headers)]
    out = []
    for row in rows:
        row = trim_row(row)
        item = {names[i]: ("" if row[i] is None else row[i]) for i in range(min(len(names), len(row)))}
        if any(str(v).strip() for v in item.values()):
            out.append(item)
    return out
