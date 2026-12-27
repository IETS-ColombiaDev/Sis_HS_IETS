"""Ubica una senal en el corpus que leyo el sistema y arma el enlace preciso.

El corpus que recibe la IA junta varias paginas (`## Pagina: URL`), items de un
canal (`## Canal: URL`, una linea `- titulo | url` por item) y fragmentos de
la busqueda web (`- titulo | url | fragmento`). Con la cita textual de la IA se
encuentra el bloque exacto donde esta y, con el, la URL de esa pagina o item:
asi «Abrir fuente original» lleva a la ficha de la senal, no a la portada.

`text_fragment` arma el sufijo `#:~:text=` (Text Fragments): Chrome, Edge,
Safari y Firefox abren la pagina desplazada a la cita y la resaltan. Si el
texto ya no coincide, el navegador simplemente abre la pagina.
"""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import quote

_ITEM_URL = re.compile(r"\|\s*(https?://[^\s|]+)")
_HEADER = re.compile(r"^## (Pagina|Canal): (\S+)")
_SEARCH_HEADER = "## Resultados de busqueda web"
# Enlaces que no conservan el fragmento: redirecciones y visores.
_NO_FRAGMENT_HOSTS = ("news.google.com",)
# Un canal RSS o Atom es XML: el navegador no resalta nada en el.
_FEED_URL = re.compile(r"/(feed|rss|atom)/?(\?|$)|\.(rss|atom|xml)(\?|$)|[?&]\w+=(rss2?|atom)(&|$)", re.I)
MIN_QUOTE_CHARS = 12
# Nombre de la tecnologia usado como resaltado cuando la senal no trae cita textual.
MIN_NAME_CHARS = 4
MAX_NAME_CHARS = 80
FRAGMENT_WORDS = 5


def _norm_with_map(text: str) -> tuple[str, list[int]]:
    """Texto plegado (minusculas, sin tildes ni puntuacion) y el indice original de cada caracter."""
    out: list[str] = []
    idx: list[int] = []
    prev_space = True
    for i, ch in enumerate(text or ""):
        base = unicodedata.normalize("NFKD", ch)
        base = "".join(c for c in base if not unicodedata.combining(c)).lower()
        for c in base or " ":
            if c.isalnum():
                out.append(c)
                idx.append(i)
                prev_space = False
            elif not prev_space:
                out.append(" ")
                idx.append(i)
                prev_space = True
    while out and out[-1] == " ":
        out.pop()
        idx.pop()
    return "".join(out), idx


def norm(text: str) -> str:
    return _norm_with_map(text)[0]


def segments(corpus: str, default_url: str) -> list[dict]:
    """Bloques del corpus con la URL a la que pertenecen (pagina, item de canal o resultado)."""
    segs: list[dict] = []
    current: dict | None = None
    section = "pagina"
    section_url = default_url

    def start(url: str, kind: str) -> dict:
        seg = {"url": url, "kind": kind, "lines": []}
        segs.append(seg)
        return seg

    current = start(default_url, "pagina")
    for line in (corpus or "").splitlines():
        head = _HEADER.match(line)
        if head:
            section = "pagina" if head.group(1) == "Pagina" else "canal"
            section_url = head.group(2)
            current = start(section_url, section)
            continue
        if line.startswith(_SEARCH_HEADER):
            section, section_url = "busqueda", default_url
            current = start(section_url, section)
            continue
        if section in ("canal", "busqueda") and line.startswith("- "):
            m = _ITEM_URL.search(line)
            current = start(m.group(1) if m else section_url, section)
        current["lines"].append(line)
    out = []
    for seg in segs:
        text = "\n".join(seg.pop("lines")).strip()
        if text:
            seg["text"] = text
            out.append(seg)
    return out


class Index:
    """Corpus partido en bloques y normalizado una sola vez.

    Normalizar caracter a caracter es lo caro: con 20 senales por pagina se hacia
    20 veces sobre el mismo texto (segundos de CPU en Render).
    """

    def __init__(self, corpus: str, default_url: str):
        landing = (default_url or "").rstrip("/")
        segs = segments(corpus, default_url)
        # Ficha o item especifico antes que la pagina de entrada.
        segs.sort(key=lambda seg: 1 if seg["url"].rstrip("/") == landing else 0)
        for seg in segs:
            seg["norm"], seg["idx"] = _norm_with_map(seg["text"])
            seg["words"] = set(seg["norm"].split())
        self.segs = segs

    def exact(self, needle_norm: str) -> tuple[dict, str] | None:
        for seg in self.segs:
            pos = seg["norm"].find(needle_norm)
            if pos >= 0:
                idx = seg["idx"]
                end = pos + len(needle_norm) - 1
                return seg, seg["text"][idx[pos] : idx[end] + 1].strip()
        return None

    def locate(self, evidence: str = "", hints: tuple[str, ...] = ()) -> dict:
        """Donde esta la senal: {"url", "quote", "kind", "how"}; url vacia si no se encontro.

        Prioridad: la cita exacta; luego la cita aproximada (>=85 % de palabras);
        luego el nombre de la tecnologia o el titulo tal cual. Entre varios bloques
        que coinciden gana el mas especifico (una ficha antes que la portada).
        """
        none = {"url": "", "quote": "", "kind": "", "how": ""}
        if not self.segs:
            return none
        needle = norm(evidence)
        if len(needle) >= MIN_QUOTE_CHARS:
            hit = self.exact(needle)
            if hit:
                return {"url": hit[0]["url"], "quote": hit[1], "kind": hit[0]["kind"], "how": "cita"}
            words = [w for w in needle.split() if len(w) >= 4]
            best, best_score = None, 0.0
            for seg in self.segs if words else []:
                score = sum(1 for w in words if w in seg["words"]) / len(words)
                if score > best_score:
                    best, best_score = seg, score
            if best is not None and best_score >= 0.85:
                return {"url": best["url"], "quote": "", "kind": best["kind"], "how": "cita_aproximada"}
        for hint in hints:
            h = norm(hint)
            if len(h) < 6:
                continue
            hit = self.exact(h)
            if hit:
                return {"url": hit[0]["url"], "quote": hit[1], "kind": hit[0]["kind"], "how": "nombre"}
        return none


def locate(corpus: str, default_url: str, evidence: str = "", hints: tuple[str, ...] = ()) -> dict:
    """Atajo para una sola consulta (ver `Index.locate`)."""
    return Index(corpus, default_url).locate(evidence, hints)


def _enc(text: str) -> str:
    # En Text Fragments la coma, el guion y el ampersand son sintaxis: van codificados.
    return quote(text, safe="").replace("-", "%2D")


def text_fragment(quote_text: str) -> str:
    """Sufijo `#:~:text=` para abrir la pagina sobre la cita ('' si no aplica)."""
    words = re.sub(r"\s+", " ", (quote_text or "")).strip().split(" ")
    words = [w for w in words if w]
    if not words or len(" ".join(words)) < 4 or any(w in {"...", "…"} for w in words):
        return ""
    if len(words) <= FRAGMENT_WORDS * 2:
        return "#:~:text=" + _enc(" ".join(words))
    start = " ".join(words[:FRAGMENT_WORDS])
    end = " ".join(words[-FRAGMENT_WORDS:])
    return f"#:~:text={_enc(start)},{_enc(end)}"


def with_fragment(url: str, quote_text: str) -> str:
    """La URL con el fragmento de la cita, salvo PDF, canales, redirecciones o si ya trae fragmento."""
    if not url or not quote_text or "#" in url:
        return url
    low = url.lower()
    if any(h in low for h in _NO_FRAGMENT_HOSTS) or low.split("?")[0].endswith(".pdf") or _FEED_URL.search(url):
        return url
    return url + text_fragment(quote_text)


_CITE = re.compile(r"Cita de la fuente: \u00ab([^\u00bb]{4,600})\u00bb")
_ROW_PREFIX = "Fila original del pipeline: "  # = ingest.pipeline_rows.ROW_PREFIX


def quote_from_raw(raw_content: str, name: str = "") -> str:
    """Texto de la senal tal como esta en la pagina: la cita de la IA o, en un pipeline, el producto."""
    raw = raw_content or ""
    m = _CITE.search(raw)
    if m:
        return m.group(1).strip()
    if raw.startswith(_ROW_PREFIX):
        name = (name or "").strip()
        return name if len(name) >= 4 else ""
    return ""


def signal_link(url: str, raw_content: str = "", name: str = "") -> str:
    """URL precisa de la senal con el resaltado de su cita o, si no hay cita, de su nombre.

    Sin cita textual el enlace igual abre la ficha, pero el evaluador no veia donde
    estaba la senal (RF-001-A). El nombre de la tecnologia se pide como resaltado:
    si la pagina lo trae, el navegador lo marca; si no, abre la pagina como siempre.
    """
    if not url:
        return ""
    quote_text = quote_from_raw(raw_content, name)
    if not quote_text:
        name = re.sub(r"\s+", " ", name or "").strip()
        # "TECELRA (afamitresgene autoleucel)": la pagina puede escribir la aclaracion
        # de otra forma; la marca sola si esta.
        head = name.split(" (", 1)[0].strip()
        if len(head) >= MIN_NAME_CHARS:
            name = head
        quote_text = name if MIN_NAME_CHARS <= len(name) <= MAX_NAME_CHARS else ""
    return with_fragment(url, quote_text)
