"""Descartes sugeridos por las reglas de la calibracion del piloto (D-07).

Las reglas que siguen en estado "Propuesta" (R-07, R-08, R-12) no descartan:
dejan en la tecnologia una sugerencia (`Technology.discard_suggestion`) que el
equipo ve en la bandeja de entrada y confirma o ignora. El descarte lo hace
siempre una persona.

R-08: si la aprobacion es anterior a 2021, la senal no es pertinente por
antiguedad. La fecha sale de los conectores (FDA, EMA) o del texto de la fuente
("approved in 2004", "Approval Date: 03/26/2004", "aprobado en 2016"). Solo se
sugiere el descarte cuando la aprobacion mas reciente que se encontro es
anterior a 2021: si la fuente cuenta una aprobacion vieja y otra de 2024 (una
nueva indicacion, por ejemplo), la senal puede servir y no se sugiere nada.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date
from urllib.parse import unquote

# R-08: anio desde el que una aprobacion cuenta como reciente.
APPROVAL_CUTOFF_YEAR = 2021

REASON_NOT_NEW = "Tecnología no nueva"
RULE_APPROVAL = "R-08"
RULE_STATE = "Propuesta"

_MONTHS = {
    "january": 1, "jan": 1, "enero": 1, "ene": 1,
    "february": 2, "feb": 2, "febrero": 2,
    "march": 3, "mar": 3, "marzo": 3,
    "april": 4, "apr": 4, "abril": 4, "abr": 4,
    "may": 5, "mayo": 5,
    "june": 6, "jun": 6, "junio": 6,
    "july": 7, "jul": 7, "julio": 7,
    "august": 8, "aug": 8, "agosto": 8, "ago": 8,
    "september": 9, "sep": 9, "sept": 9, "septiembre": 9, "setiembre": 9,
    "october": 10, "oct": 10, "octubre": 10,
    "november": 11, "nov": 11, "noviembre": 11,
    "december": 12, "dec": 12, "diciembre": 12, "dic": 12,
}
_MONTH = r"(?P<mon>" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
_YEAR = r"(?P<y>(?:19[5-9]\d|20\d\d))"

# Formas de fecha, de la mas precisa a la menos precisa.
_DATE_FORMS = [
    r"\b(?P<a>\d{1,2})/(?P<b>\d{1,2})/" + _YEAR + r"\b",  # 03/26/2004 (EE. UU.) o 26/03/2004
    _YEAR + r"-(?P<m>\d{2})-(?P<d>\d{2})\b",  # 2004-03-26
    r"\b" + _MONTH + r"\s+(?P<d>\d{1,2}),?\s+" + _YEAR + r"\b",  # March 26, 2004
    r"\b(?P<d>\d{1,2})\s+(?:de\s+)?" + _MONTH + r",?\s+(?:de\s+|del\s+)?" + _YEAR + r"\b",  # 26 de marzo de 2004
    r"\b" + _MONTH + r",?\s+(?:de\s+|del\s+)?" + _YEAR + r"\b",  # March 2004, marzo de 2004
    r"\b" + _YEAR + r"\b",  # 2004
]
_DATE_FORMS = [re.compile(form, re.IGNORECASE) for form in _DATE_FORMS]

# Palabras que anuncian una aprobacion ya dada (ingles y espanol, sin tildes).
_APPROVAL = re.compile(
    r"\b(?:approv(?:ed|al|es)|clear(?:ed|ance)|authori[sz](?:ed|ation)|licensed|granted\s+(?:approval|clearance|marketing)"
    r"|aprobad[oa]s?|aprobacion|aprob(?:o|aron)|autorizad[oa]s?|autorizacion|decision\s+date|fecha\s+de\s+decision)\b",
    re.IGNORECASE,
)
# Lo que convierte la palabra en una aprobacion que todavia no existe.
_NOT_YET = re.compile(
    r"\b(?:pending|seek(?:s|ing)?|sought|submit(?:s|ted)?|submission|filed|fil(?:es|ing)|expected|anticipated|awaiting"
    r"|planned|plans?\s+to|potential|could|may|would|will|under\s+review|application\s+for|request(?:ed|s)?\s+for"
    r"|pendiente|solicitud|solicita\w*|espera\w*|podria|busca\w*|en\s+revision)\b",
    re.IGNORECASE,
)
# Distancia maxima, en caracteres, entre la palabra y la fecha.
_AFTER = 70
_BEFORE = 40


def _fold(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def _date_in(window: str, *, last: bool) -> tuple[date | None, int | None, int]:
    """Primera (o ultima) fecha de la ventana: (fecha exacta o None, anio, posicion)."""
    candidates = [(i, m) for i, form in enumerate(_DATE_FORMS) for m in form.finditer(window)]
    if not candidates:
        return None, None, -1
    # La fecha mas cercana a la palabra; si dos formas leen la misma, la mas precisa.
    if last:
        _i, match = min(candidates, key=lambda c: (-c[1].end(), c[0]))
    else:
        _i, match = min(candidates, key=lambda c: (c[1].start(), c[0]))
    groups = match.groupdict()
    year = int(groups["y"])
    exact: date | None = None
    try:
        if groups.get("a"):
            first, second = int(groups["a"]), int(groups["b"])
            month, day = (first, second) if first <= 12 else (second, first)
            exact = date(year, month, day)
        elif groups.get("m"):
            exact = date(year, int(groups["m"]), int(groups["d"]))
        elif groups.get("mon") and groups.get("d"):
            exact = date(year, _MONTHS[groups["mon"].lower()], int(groups["d"]))
    except ValueError:
        exact = None
    return exact, year, match.start()


def _agency(text: str) -> str:
    lowered = text.lower()
    if re.search(r"\bfda\b|\b510\(k\)|\bpma\b|\bde\s?novo\b", lowered):
        return "FDA"
    if re.search(r"\bema\b|\bchmp\b|european\s+commission|comision\s+europea", lowered):
        return "EMA"
    if "invima" in lowered:
        return "INVIMA"
    return ""


def find_approvals(text: str) -> list[dict]:
    """Aprobaciones con fecha que menciona el texto.

    Cada una: {"year", "date" (ISO o ""), "agency", "quote"}. Una fecha cuenta
    cuando esta pegada a una palabra de aprobacion en la misma frase, despues
    ("approved on March 26, 2004") o antes ("In 2004, FDA approved").
    """
    folded = _fold(text)
    found: list[dict] = []
    seen: set[tuple] = set()
    for word in _APPROVAL.finditer(folded):
        start, end = word.start(), word.end()
        before_text = folded[max(0, start - 60):start]
        if _NOT_YET.search(before_text[-35:]):
            continue
        sentence_end = re.search(r"[.;!?](?:\s|$)|\n", folded[end:end + _AFTER])
        after = folded[end:end + (sentence_end.start() if sentence_end else _AFTER)]
        exact, year, _pos = _date_in(after, last=False)
        if year is None:
            sentence_start = max(before_text.rfind(". "), before_text.rfind("\n"), before_text.rfind("; "))
            before = before_text[sentence_start + 1:][-_BEFORE:] if sentence_start >= 0 else before_text[-_BEFORE:]
            exact, year, _pos = _date_in(before, last=True)
        if year is None or year > date.today().year:
            continue
        context = folded[max(0, start - 60):end + _AFTER]
        key = (year, exact)
        if key in seen:
            continue
        seen.add(key)
        found.append(
            {
                "year": year,
                "date": exact.isoformat() if exact else "",
                "agency": _agency(context),
                "quote": " ".join(context.split())[:200],
            }
        )
    return found


def _fragment_text(url: str) -> str:
    """Texto del resaltado de la URL (`#:~:text=`), que suele citar la fuente."""
    if not url or "#:~:text=" not in url:
        return ""
    return unquote(url.split("#:~:text=", 1)[1]).replace(",", " ")


def approval_info(*, texts: list[str], fda_date: date | None = None, ema_date: date | None = None) -> dict | None:
    """Fechas de aprobacion de la senal: de los conectores y del texto de la fuente.

    Devuelve {"latest_year", "earliest_year", "approvals": [...]} o None si no
    hay ninguna.
    """
    approvals: list[dict] = []
    for text in texts:
        if text:
            approvals.extend({**a, "from": "texto"} for a in find_approvals(text))
    # Despues del texto: si la fecha del conector es la misma, queda la cita.
    for agency, value in (("FDA", fda_date), ("EMA", ema_date)):
        if isinstance(value, date):
            approvals.append(
                {"year": value.year, "date": value.isoformat(), "agency": agency, "quote": "", "from": "registro"}
            )
    if not approvals:
        return None
    unique: dict[tuple, dict] = {}
    for item in approvals:
        unique.setdefault((item["year"], item["date"], item["agency"]), item)
    ordered = sorted(unique.values(), key=lambda a: (a["year"], a["date"]))
    return {
        "latest_year": ordered[-1]["year"],
        "earliest_year": ordered[0]["year"],
        "approvals": ordered[:10],
    }


def approval_suggestion(info: dict | None) -> dict | None:
    """R-08: sugerencia de descarte si la aprobacion mas reciente es anterior a 2021."""
    if not info or int(info.get("latest_year") or 9999) >= APPROVAL_CUTOFF_YEAR:
        return None
    latest = info["latest_year"]
    agencies = sorted({a["agency"] for a in info.get("approvals", []) if a.get("agency")})
    by = f" por {' y '.join(agencies)}" if agencies else ""
    return {
        "reason": REASON_NOT_NEW,
        "rule": RULE_APPROVAL,
        "rule_state": RULE_STATE,
        "note": f"Aprobada{by} en {latest}, antes de {APPROVAL_CUTOFF_YEAR} (R-08).",
        "year": latest,
        "cutoff": APPROVAL_CUTOFF_YEAR,
        "agencies": agencies,
    }


def _signal_texts(tech, finding) -> list[str]:
    texts = [tech.commercial_name or "", tech.summary or ""]
    if finding is not None:
        texts += [finding.title or "", finding.summary or ""]
        evidence = finding.evidence if isinstance(getattr(finding, "evidence", None), dict) else {}
        texts.append(str(evidence.get("quote") or ""))
        texts.append(_fragment_text(finding.url or ""))
    texts.append(_fragment_text(tech.url or ""))
    # Sin repetir el mismo texto: un resumen igual al titulo no cuenta dos veces.
    return list(dict.fromkeys(t for t in texts if t))


def evaluate(tech, finding=None) -> tuple[dict | None, dict | None]:
    """(approval_info, discard_suggestion) de una tecnologia."""
    info = approval_info(
        texts=_signal_texts(tech, finding),
        fda_date=tech.fda_approval_date,
        ema_date=tech.ema_approval_date,
    )
    return info, approval_suggestion(info)


def apply(tech, finding=None) -> bool:
    """Guarda la fecha de aprobacion y la sugerencia en la tecnologia.

    Completa `fda_approval_date` o `ema_approval_date` solo si estan vacias y el
    texto trae la fecha exacta con la agencia. Devuelve True si algo cambio.
    """
    info, suggestion = evaluate(tech, finding)
    before = (tech.approval_info, tech.discard_suggestion, tech.fda_approval_date, tech.ema_approval_date)
    tech.approval_info = info
    tech.discard_suggestion = suggestion
    for approval in (info or {}).get("approvals", []):
        if not approval.get("date") or approval.get("from") != "texto":
            continue
        exact = date.fromisoformat(approval["date"])
        if approval["agency"] == "FDA" and tech.fda_approval_date is None:
            tech.fda_approval_date = exact
        elif approval["agency"] == "EMA" and tech.ema_approval_date is None:
            tech.ema_approval_date = exact
    after = (tech.approval_info, tech.discard_suggestion, tech.fda_approval_date, tech.ema_approval_date)
    return after != before
