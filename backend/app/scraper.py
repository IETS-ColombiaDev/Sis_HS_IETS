"""Servicio de web scraping para el escaneo de horizonte.

Extrae de cada fuente los items candidatos (tecnologias / briefings / titulares)
relacionados con escaneo de horizonte, los clasifica heuristicamente por horizonte
y tipo de tecnologia, y los persiste como 'hallazgos' (Finding), evitando duplicados
mediante un hash de contenido.
"""
from __future__ import annotations

import hashlib
import io
import logging
import html as html_lib
import re
from datetime import datetime, timezone
from urllib.parse import quote_plus, urljoin, urlparse, urlunparse
import threading
import time
import unicodedata
import warnings

import httpx
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
from sqlalchemy.orm import Session

from . import settings_store
from .models import Finding, ScrapeLog, Source
from .scan_progress import ACCESS_VIA_LABELS
from .priority import compute_screening_score, screening_weights
from .technology_service import sync_technology_from_finding

try:  # extraccion robusta de contenido principal de paginas web
    import trafilatura

    _TRAFILATURA = True
except Exception:  # noqa: BLE001
    trafilatura = None  # type: ignore
    _TRAFILATURA = False

try:  # extraccion de texto de documentos PDF
    from pypdf import PdfReader

    _PYPDF = True
except Exception:  # noqa: BLE001
    PdfReader = None  # type: ignore
    _PYPDF = False

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
BROWSER_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf;q=0.8,*/*;q=0.7",
    "Accept-Language": "es-CO,es;q=0.9,en;q=0.8",
    "Cache-Control": "no-cache",
}
# Sitios que dejan colgada la peticion cuando el User-Agent dice "Chrome" pero el
# saludo TLS no es de Chrome (cortafuegos de canada.ca). Con un User-Agent honesto
# responden de inmediato: se usa ese desde el primer intento, sin esperar el tiempo.
from .ingest.base import HONEST_UA  # noqa: E402  (un solo User-Agent honesto para todo el escaner)
HONEST_UA_HOSTS = ("canada.ca",)
MAX_BODY_BYTES = 8_000_000
MAX_HTML_CHARS = 1_500_000
RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}

MAX_ITEMS_PER_SOURCE = 40

# --------------------------------------------------------------------------- #
#  Heuristicas de clasificacion
# --------------------------------------------------------------------------- #
# Horizonte: palabras clave editables en Configuracion > Reglas de horizonte
# (settings_store.HORIZON_RULES). Aqui se convierten a regex y se guardan en
# cache por proceso; `refresh_horizon_rules` recompila cuando cambia el token
# de version guardado en la BD, de modo que api y worker se enteran del cambio.
def _fold_accents(text: str) -> str:
    """Quita tildes y diacriticos (conserva mayusculas: se compara con re.I)."""
    raw = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in raw if not unicodedata.combining(ch))


def horizon_term_pattern(term: str) -> str:
    """Palabra o frase simple -> regex: escapada, palabra completa, sin tildes;
    un espacio entre palabras admite cualquier espacio en blanco."""
    words = _fold_accents(term).split()
    return r"\b" + r"\s+".join(re.escape(w) for w in words) + r"\b"


def compile_horizon_rules(rules: dict) -> dict:
    """{nivel: regex compilado} en orden de prioridad + `default` + `any`."""
    patterns: dict[str, re.Pattern] = {}
    for level in settings_store.HORIZON_LEVELS:
        alternatives = "|".join(horizon_term_pattern(t) for t in rules[level])
        patterns[level] = re.compile(f"(?:{alternatives})", re.I)
    return {
        "patterns": patterns,
        "any": re.compile("|".join(p.pattern for p in patterns.values()), re.I),
        "default": rules.get("default", ""),
    }


_HORIZON_CACHE: dict = {"version": None, **compile_horizon_rules(settings_store.default_horizon_rules())}


def refresh_horizon_rules(db: Session, *, force: bool = False) -> bool:
    """Recompila las reglas si la version de la BD difiere de la del proceso.

    Cuesta una lectura de una fila; se llama al inicio de cada escaneo de fuente.
    """
    version = settings_store.horizon_rules_version(db)
    if not force and version == _HORIZON_CACHE["version"]:
        return False
    compiled = compile_horizon_rules(settings_store.load_horizon_rules(db))
    _HORIZON_CACHE.update(compiled, version=version)
    return True


# Sufijos tipicos de denominaciones comunes internacionales (INN) de medicamentos.
_DRUG_SUFFIX = re.compile(
    r"\b\w+(mab|nib|tinib|ciclib|gepant|zumab|ximab|parib|vir|stat|prazole|gliflozin|glutide|sertib|lisib|degib|denib|afenib|racetam|sen|tide|limus|ase|kinra|cel|gene)\b",
    re.I,
)
_TYPE_DISPOSITIVO = re.compile(
    # Raices seguidas de \w*: "devices", "implants", "monitoring" (con \b final no coincidian).
    r"\b(device|dispositiv|implant|wearable|sensor|equipo|medtech|instrument|catheter|cat[eé]ter|robot|imaging|imagen|scanner|prosthes|pr[oó]tesis|stent|pump|monitor|diagnostic kit)\w*",
    re.I,
)
_TYPE_DIGITAL = re.compile(
    r"\b(digital|artificial intelligence|inteligencia artificial|\bai\b|\bia\b|software|algorithm|algoritmo|machine learning|deep learning|telemedic|telehealth|teleconsult|\bapp\b|mobile health|mhealth|plataforma digital|chatbot|dtx|digital therapeutic)\b",
    re.I,
)
_TYPE_MEDICAMENTO = re.compile(
    # Raices seguidas de \w*: "therapy", "vaccines", "drugs" (con \b final no coincidian).
    r"\b(drug|medicine|medicament|therap|terapia|treatment|tratamiento|vaccin|vacuna|antibod|anticuerp|inhibitor|inhibidor|biolog|farmac|f[aá]rmac|monoclonal|cell therapy|terapia celular|gene therapy|terapia g[eé]nica|car-?t\b|oncolog|molecul)\w*",
    re.I,
)

# Patron fuerte de "tecnologia": "<X> for/para <indicacion>", propio de briefings.
_TECH_PATTERN = re.compile(
    r"\b(for (the )?(treat|prevent|manag|treating|treatment|prevention)|para (el |la )?(tratamiento|prevenci[oó]n|manejo)|in (patients|adults|children)|en pacientes)\b",
    re.I,
)

_HS_RELEVANCE = re.compile(
    r"(horizon|escaneo|emerg|briefing|dashboard|technolog|tecnolog|innovat|innovac|medic|device|dispositiv|drug|therap|terapia|trial|ensayo|scan|watch|pipeline|alert|cancer|c[aá]ncer|disease|enfermedad|treatment|tratamiento)",
    re.I,
)

# Textos que son navegacion / secciones y NO tecnologias.
_JUNK = re.compile(
    r"^(home|inicio|in[ií]cio|menu|men[uú]|contact|contacto|contato|about|acerca|log ?in|iniciar|sign in|register|regist|search|buscar|pesquisar|cookie|privacy|privacid|privacidade|terms|t[eé]rminos|subscribe|suscri|inscreva|read more|leer m[aá]s|ver m[aá]s|veja mais|saiba mais|leia mais|acesse|find out more|learn more|next|previous|anterior|siguiente|pr[oó]xim|skip to|volver|voltar|share|compartir|compartilh|links de|redes sociais|follow us|s[ií]guenos|newsletter|bolet[ií]n|get in touch|fale conosco|our (team|mission|values|networks|work|stakeholders)|meet the team|who we are|what we do|latest|resources|events|news|not[ií]cias|explore|engage|mapa do site|ouvidoria|acessibilidade|p[aá]gina (inicial|principal))\b",
    re.I,
)
# Frases-etiqueta genericas de seccion de horizon scanning que no son un hallazgo.
_SECTION_LABEL = re.compile(
    r"^(emerging|transitional|imminent|near)?\s*horizon(s)?$|"
    r"^(emerging|transitional|imminent) horizon$|"
    r"^horizon scanning( facility| initiative)?$|"
    r"^what is horizon scanning\??$|"
    r"^a world leading",
    re.I,
)
# Paginas de error / desafio de bot / mensajes tecnicos que no son hallazgos.
_BLOCK = re.compile(
    r"(please try again|try again later|enable javascript|javascript is (disabled|required)|"
    r"habilit[ae] javascript|javascript (esta|está) (desactivad|deshabilitad)|"
    r"access denied|are you a (robot|human)|just a moment|un momento|aguarde um momento|"
    r"checking your browser|comprobando tu navegador|verificando (tu|su) navegador|verificando o navegador|"
    r"verifying you are human|verificando que eres humano|"
    r"403 forbidden|\b404\b|page not found|not found|cloudflare|captcha|recaptcha|"
    r"error occurred|ha ocurrido un error|ocorreu um erro|sin conexi|no se encontr|acceso denegado|"
    r"too many requests|rate limit|loading\.\.\.|cargando|redirecting|redireccionando)",
    re.I,
)

_DATE_RE = re.compile(
    r"\b(january|february|march|april|may|june|july|august|september|october|november|december|"
    r"enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre)\s+\d{4}\b"
    r"|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b",
    re.I,
)

# Los canales RSS se recorren tambien con el analizador HTML (enlaces, texto): es intencional.
warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)


def _classify_horizon(text: str) -> str:
    folded = _fold_accents(text)
    for level, pattern in _HORIZON_CACHE["patterns"].items():  # prioridad fija
        if pattern.search(folded):
            return level
    return _HORIZON_CACHE["default"]


def _classify_type(text: str) -> str:
    if _TYPE_DIGITAL.search(text):
        return "digital"
    if _TYPE_DISPOSITIVO.search(text):
        return "dispositivo"
    if _TYPE_MEDICAMENTO.search(text) or _DRUG_SUFFIX.search(text):
        return "medicamento"
    # "<X> for treating/prevention of <indicacion>" sin dispositivo/digital => medicamento.
    if _TECH_PATTERN.search(text):
        return "medicamento"
    return "otro"


def _relevance_score(text: str) -> int:
    """Puntua que tan probable es que un texto sea una tecnologia/senal real."""
    if _JUNK.match(text) or _SECTION_LABEL.match(text) or _BLOCK.search(text):
        return -100
    words = text.split()
    if len(words) < 3 or len(words) > 45:
        return -100
    score = 0
    if _TECH_PATTERN.search(text):
        score += 5
    if _DRUG_SUFFIX.search(text):
        score += 4
    if _TYPE_MEDICAMENTO.search(text) or _TYPE_DISPOSITIVO.search(text) or _TYPE_DIGITAL.search(text):
        score += 2
    if _HORIZON_CACHE["any"].search(_fold_accents(text)):
        score += 2
    if _HS_RELEVANCE.search(text):
        score += 1
    # Titulos capitalizados tipo nombre propio (probable tecnologia).
    if re.match(r"^[A-Z][a-z]+", text) and len(words) >= 4:
        score += 1
    return score


def _hash(*parts: str) -> str:
    norm = "|".join(re.sub(r"\s+", " ", (p or "").strip().lower()) for p in parts)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:32]


def _is_general_url(url: str, *bases: str) -> bool:
    """True si la URL es la portada de la fuente (o vacia): no lleva a la senal."""
    if not url:
        return True
    key = _normalize_url(url)
    if any(b and key == _normalize_url(b) for b in bases):
        return True
    return urlparse(url).path in ("", "/")


def _general_url_match(db: Session, source: Source, landing_url: str, data: dict) -> Finding | None:
    """Senal ya guardada con el mismo titulo y una URL general, si esta corrida trae la exacta."""
    if _is_general_url(data.get("url") or "", landing_url, source.url):
        return None
    title = (data.get("title") or "").strip()
    if not title:
        return None
    for old in db.query(Finding).filter(Finding.source_id == source.id, Finding.title == title).all():
        # `query_url`: la pagina consultada entonces pudo ser otra (p. ej. el canal RSS de respaldo).
        if _is_general_url(old.url, landing_url, source.url, old.query_url):
            return old
    return None


def _upgrade_general_url(db: Session, source: Source, landing_url: str, data: dict) -> bool:
    """Una senal ya guardada con la URL general recibe la URL exacta de esta corrida.

    Evita duplicarla (la huella incluye la URL) y corrige las capturas viejas
    que apuntaban a la portada de la fuente. Lo que el equipo ya trabajo no se toca.
    """
    old = _general_url_match(db, source, landing_url, data)
    if old is None:
        return False
    from . import signal_dedup, signal_links

    if signal_dedup.worked_ids(db, [old]):
        return False
    if not old.query_url:
        old.query_url = (landing_url or source.url or "")[:1024]
    signal_links.set_url(db, old, source, data["url"][:1020])
    if data.get("raw_content") and "Cita de la fuente:" in data["raw_content"]:
        old.raw_content = data["raw_content"]
    return True


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


# --------------------------------------------------------------------------- #
#  Descarga
# --------------------------------------------------------------------------- #
def _decode_body(raw: bytes, content_type: str, declared: str = "") -> str:
    if not raw:
        return ""
    candidates = [declared, "utf-8", "latin-1", "cp1252"]
    if "charset=" in (content_type or ""):
        candidates.insert(0, content_type.split("charset=", 1)[-1].split(";")[0].strip(" \"'"))
    seen: set[str] = set()
    for enc in candidates:
        name = (enc or "").strip().lower()
        if not name or name in seen:
            continue
        seen.add(name)
        try:
            return raw.decode(name)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


# Descargas simultaneas a un mismo sitio, sumando todas las fuentes en curso. El
# inventario tiene varios enlaces de un mismo sitio (FDA, BD, Abbott): tres fuentes
# a la vez abrian doce fichas de fda.gov, el sitio dejaba de responder y las tres
# se quedaban minutos esperando.
HOST_MAX_CONCURRENT = 2
_host_slots: dict[str, threading.BoundedSemaphore] = {}
_host_slots_lock = threading.Lock()


def _host_slot(url: str) -> threading.BoundedSemaphore:
    host = (urlparse(url or "").hostname or "").lower().removeprefix("www.")
    # fda.gov y accessdata.fda.gov son el mismo proveedor: comparten el tope.
    labels = host.split(".")
    key = ".".join(labels[-2:]) if len(labels) > 2 and len(labels[-1]) > 2 else host
    with _host_slots_lock:
        slot = _host_slots.get(key)
        if slot is None:
            slot = _host_slots[key] = threading.BoundedSemaphore(HOST_MAX_CONCURRENT)
        return slot


def fetch_url(url: str, timeout: float | None = None, retries: int | None = None) -> tuple[int, str, str, bytes]:
    """Descarga con reintentos y con tope de descargas simultaneas por sitio."""
    with _host_slot(url):
        return _fetch_url(url, timeout, retries)


def _fetch_url(url: str, timeout: float | None = None, retries: int | None = None) -> tuple[int, str, str, bytes]:
    """Descarga por la mejor ruta: cliente normal y, si el sitio lo rechaza, cliente compatible con navegador.

    Un sitio que solo respondio por la segunda ruta se recuerda unas horas: sus
    paginas siguientes van directo por ella. `access_routes.last_via()` dice cual se uso.
    """
    from . import access_routes

    access_routes.set_via("directo")
    if access_routes.prefers_browser(url):
        alt = access_routes.browser_get(url, float(timeout or 25.0))
        if 0 < alt[0] < 400:
            access_routes.set_via("navegador")
            return alt
    result = _fetch_plain(url, timeout, retries)
    if access_routes.available() and access_routes.looks_blocked(result[0], result[1], result[2]):
        alt = access_routes.browser_get(url, float(timeout or 25.0), quick=result[0] == 0)
        better = 0 < alt[0] < 400 and (not (0 < result[0] < 400) or len(alt[2]) > len(result[2]) * 2)
        if better:
            access_routes.set_via("navegador")
            return alt
    return result


def request_headers(url: str) -> dict:
    """Cabeceras de la descarga: las de navegador, o con User-Agent honesto si el sitio lo exige."""
    host = (urlparse(url or "").hostname or "").lower()
    if any(host == h or host.endswith("." + h) for h in HONEST_UA_HOSTS):
        return {**BROWSER_HEADERS, "User-Agent": HONEST_UA}
    return BROWSER_HEADERS


def _fetch_plain(url: str, timeout: float | None = None, retries: int | None = None) -> tuple[int, str, str, bytes]:
    """Descarga con reintentos. Nunca lanza: si falla, status 0 y cuerpo vacio.

    `retries` limita los reintentos de esta descarga (las paginas internas del
    rastreo usan menos que la URL principal de la fuente).
    """
    from . import prompt_store

    timeout = float(timeout if timeout is not None else prompt_store.fetch_timeout())
    configured = int(prompt_store.retries())
    attempts = (configured if retries is None else max(0, min(int(retries), configured))) + 1
    last_status = 0
    last_type = ""
    last_raw = b""
    for attempt in range(attempts):
        try:
            cfg = httpx.Timeout(timeout, connect=min(10.0, timeout), read=timeout, write=min(15.0, timeout))
            from .ingest.base import tls_get

            resp = tls_get(url, timeout=cfg, headers=request_headers(url))
            raw = resp.content or b""
            if len(raw) > MAX_BODY_BYTES:
                raw = raw[:MAX_BODY_BYTES]
            content_type = (resp.headers.get("content-type") or "").lower()
            last_status, last_type, last_raw = resp.status_code, content_type, raw
            if resp.status_code in RETRYABLE_STATUS and attempt < attempts - 1:
                wait = min(8.0, 0.6 * (attempt + 1))
                retry_after = resp.headers.get("Retry-After")
                try:
                    wait = max(wait, min(8.0, float(retry_after)))
                except (TypeError, ValueError):
                    pass
                time.sleep(wait)
                continue
            text = ""
            if "pdf" not in content_type and "octet-stream" not in content_type:
                text = _decode_body(raw, content_type, getattr(resp, "encoding", "") or "")
                if len(text) > MAX_HTML_CHARS:
                    text = text[:MAX_HTML_CHARS]
            return resp.status_code, content_type, text, raw
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError, httpx.HTTPError):
            if attempt < attempts - 1:
                time.sleep(min(8.0, 0.7 * (attempt + 1)))
                continue
            return last_status or 0, last_type, "", last_raw
        except Exception:  # noqa: BLE001
            return last_status or 0, last_type, "", last_raw
    return last_status or 0, last_type, "", last_raw


# --------------------------------------------------------------------------- #
#  Rastreo profundo (entra a listados y sigue hasta la ficha)
# --------------------------------------------------------------------------- #
_SKIP_EXT = (
    ".css", ".js", ".mjs", ".map", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp",
    ".ico", ".woff", ".woff2", ".ttf", ".mp4", ".mp3", ".zip", ".rar", ".xml",
)
_SKIP_PATH = re.compile(
    r"/(login|signin|signup|register|cart|checkout|privacy|cookie|terms|contacto?|"
    r"javascript:|mailto:|#|account|perfil|share|twitter|facebook|linkedin)",
    re.I,
)
_ARTICLE_HINT = re.compile(
    r"/(news|noticia|brief|alert|report|informe|articl|publicat|press|pipeline|"
    r"horizon|technolog|tecnolog|drug|trial|ensayo|watch|bulletin|boletin|"
    r"update|novedad|document|ficha|evaluac|hta|guidance)/",
    re.I,
)
_PAGINATION_LABEL = re.compile(
    r"^(next|siguiente|pr[oó]xim[ao]|mais|ver m[aá]s|older|más recientes|page\s*\d+)$",
    re.I,
)


def _same_host(a: str, b: str) -> bool:
    ha = (urlparse(a).netloc or "").lower().removeprefix("www.")
    hb = (urlparse(b).netloc or "").lower().removeprefix("www.")
    return bool(ha and ha == hb)


def _normalize_url(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return urlunparse((parsed.scheme, parsed.netloc, path, "", parsed.query, ""))


def _follow_skip(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip("[]").lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        return True
    path = (parsed.path or "").lower()
    if any(path.endswith(ext) for ext in _SKIP_EXT):
        return True
    if _SKIP_PATH.search(path):
        return True
    return False


def _fold(text: str) -> str:
    import unicodedata

    raw = unicodedata.normalize("NFKD", text or "")
    raw = "".join(ch for ch in raw if not unicodedata.combining(ch)).lower()
    return re.sub(r"[\s_\-/]+", " ", raw).strip()


def keyword_hits(href: str, text: str, keywords: list[str] | None) -> int:
    """Cuantas palabras guia (ruta de acceso de la matriz) aparecen en el enlace."""
    if not keywords:
        return 0
    hay = _fold(f"{urlparse(href).path} {text}")
    hits = 0
    for kw in keywords:
        words = [w for w in _fold(kw).split() if len(w) > 2]
        if words and all(w in hay for w in words):
            hits += 1
    return hits


def score_follow_urls(
    html: str,
    base_url: str,
    keywords: list[str] | None = None,
) -> list[tuple[int, str]]:
    """(puntaje, url) de los enlaces internos, de mayor a menor."""
    if not html or not base_url:
        return []
    soup = BeautifulSoup(html, "lxml")
    landing = _normalize_url(base_url)
    scored: list[tuple[int, str]] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, a["href"].strip())
        if not href.lower().startswith(("http://", "https://")):
            continue
        if not _same_host(href, base_url) or _follow_skip(href):
            continue
        href = _normalize_url(href)
        if href == landing or href in seen:
            continue
        seen.add(href)
        text = _clean(a.get_text())
        score = 0
        if _ARTICLE_HINT.search(urlparse(href).path) or _ARTICLE_HINT.search(text):
            score += 6
        rel_score = _relevance_score(text) if text else 0
        if rel_score > 0:
            score += min(rel_score, 8)
        if len(urlparse(href).path) > 24:
            score += 2
        if a.find_parent(["article", "li"]):
            score += 1
        hits = keyword_hits(href, text, keywords)
        if hits:
            score += 7 + 2 * min(hits, 3)
        if score >= 2:
            scored.append((score, href))
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored


def collect_follow_urls(
    html: str,
    base_url: str,
    limit: int = 16,
    keywords: list[str] | None = None,
) -> list[str]:
    """Enlaces internos de un listado que parecen fichas, noticias o informes."""
    out: list[str] = []
    for _score, href in score_follow_urls(html, base_url, keywords):
        if href not in out:
            out.append(href)
        if len(out) >= limit:
            break
    return out


def collect_pagination_urls(html: str, base_url: str, limit: int = 2) -> list[str]:
    if not html:
        return []
    soup = BeautifulSoup(html, "lxml")
    landing = _normalize_url(base_url)
    found: list[str] = []
    for a in soup.find_all("a", href=True):
        rel = " ".join(a.get("rel") or []).lower()
        label = _clean(a.get_text())
        if "next" not in rel and not _PAGINATION_LABEL.match(label):
            continue
        href = _normalize_url(urljoin(base_url, a["href"].strip()))
        if href == landing or not _same_host(href, base_url) or _follow_skip(href):
            continue
        if href not in found:
            found.append(href)
        if len(found) >= limit:
            break
    return found


# Contenedores que una pagina muestra plegados u ocultos hasta que el lector pulsa:
# acordeones, pestanas, «ver mas». El texto esta en el HTML, pero el extractor de
# articulo lo descarta por no ser parte del cuerpo visible.
_FOLDED_CLASS = re.compile(r"accordion|collaps|tab-?pane|tab-?content|tabpanel|toggle|expand|panel-body|faq|read-?more|show-?more", re.I)
_CHROME_CLASS = re.compile(r"cookie|consent|gdpr|modal|menu|navbar|nav-|breadcrumb|footer|header|search|share|social|login|banner|skip", re.I)
FOLDED_MAX_CHARS = 6000
TABLE_MAX_ROWS = 80


def _is_chrome(tag) -> bool:
    """El bloque es parte del marco del sitio (menu, pie, aviso de cookies), no del contenido."""
    for node in [tag, *tag.parents]:
        if getattr(node, "name", None) in ("nav", "header", "footer", "form", "aside"):
            return True
        classes = " ".join(node.get("class") or []) if hasattr(node, "get") else ""
        ident = (node.get("id") or "") if hasattr(node, "get") else ""
        if _CHROME_CLASS.search(f"{classes} {ident}"):
            return True
    return False


def folded_text(html: str, already: str = "") -> str:
    """Texto de acordeones, pestanas, bloques ocultos y tablas que no esta ya en `already`.

    Equivale a desplegar la pagina: se lee lo que el sitio trae en el HTML aunque
    lo muestre plegado. No ejecuta JavaScript: lo que el sitio carga despues de
    un clic con una consulta aparte no esta en el HTML y no se puede leer asi.
    """
    if not html:
        return ""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "template", "svg"]):
        tag.decompose()
    have = re.sub(r"\s+", " ", already or "").lower()
    chunks: list[str] = []
    seen: set[str] = set()

    def add(text: str, minimum: int = 25) -> None:
        text = _clean(text)
        if len(text) < minimum:
            return
        flat = re.sub(r"\s+", " ", text).lower()
        key = flat[:70]
        # Ya leido: coincide el inicio o un tramo del medio (el rotulo del acordeon puede ir delante).
        middle = flat[max(0, len(flat) // 2 - 20) : len(flat) // 2 + 20]
        if key in seen or key in have or (len(middle) >= 30 and middle in have):
            return
        seen.add(key)
        chunks.append(text[:1500])

    def folded(tag) -> bool:
        if tag.name == "details" or tag.has_attr("hidden"):
            return True
        if (tag.get("aria-hidden") or "").lower() == "true" or (tag.get("role") or "").lower() == "tabpanel":
            return True
        if re.search(r"display\s*:\s*none", tag.get("style") or "", re.I):
            return True
        return bool(_FOLDED_CLASS.search(" ".join(tag.get("class") or [])))

    blocks = [t for t in soup.find_all(True) if t.name in ("details", "div", "section", "article", "li", "dd") and folded(t)]
    for tag in blocks:
        # Solo el bloque plegado mas externo: sus hijos plegados ya van dentro.
        if any(p in blocks for p in tag.parents) or _is_chrome(tag):
            continue
        add(tag.get_text(" ", strip=True))
    rows = 0
    for table in soup.find_all("table"):
        if _is_chrome(table):
            continue
        for tr in table.find_all("tr"):
            cells = [_clean(c.get_text(" ", strip=True)) for c in tr.find_all(["th", "td"])]
            cells = [c for c in cells if c]
            if len(cells) >= 2 and rows < TABLE_MAX_ROWS:
                rows += 1
                add(" | ".join(cells), 8)
    out = "\n".join(chunks)
    return out[:FOLDED_MAX_CHARS]


def _page_payload(url: str, html: str = "", content_type: str = "", raw: bytes | None = None) -> dict:
    title = ""
    text = ""
    is_pdf = "pdf" in (content_type or "") or url.lower().endswith(".pdf")
    if is_pdf and raw:
        text = extract_pdf_text(raw)
        title = "Documento PDF"
    elif html and is_feed(html):
        # Cada item conserva su enlace: aplanado, la senal quedaba con la URL del canal.
        text = feed_corpus(url, feed_items(html, url), summary_chars=1000)
        return {"url": url, "title": "Canal RSS", "text": text, "html": html, "feed": True}
    elif html:
        soup = BeautifulSoup(html, "lxml")
        title = _clean(soup.title.get_text()) if soup.title else ""
        text = extract_main_text(html, url)
        if not text:
            for tag in soup(["script", "style", "noscript", "nav", "header", "footer"]):
                tag.decompose()
            text = _clean(soup.get_text(" ", strip=True))
        if text and _BLOCK.search(text[:400]):
            text = ""
        if text:
            extra = folded_text(html, text)
            if extra:
                text = f"{text}\n[Contenido plegado y tablas de la pagina]\n{extra}"
    return {"url": url, "title": title, "text": text, "html": html}


MAX_ENTRY_URLS = 12
# Paginas internas que se descargan a la vez dentro de una fuente. Solo la red va
# en paralelo (el analisis sigue en orden en el hilo de la fuente): una fuente con
# 8 fichas y 12 entradas pasaba minutos esperando una pagina tras otra. Lotes de 4
# acotan la memoria (Render: 512 MB) y la carga sobre cada sitio.
CRAWL_WORKERS = 4
# Reintentos de una pagina interna: una ficha caida no debe costar 4 intentos.
CHILD_RETRIES = 1


def _fetch_one(url: str, timeout: float) -> tuple[tuple[int, str, str, bytes] | None, int, str]:
    started = time.perf_counter()
    try:
        status, ctype, text, raw = fetch_url(url, timeout=timeout, retries=CHILD_RETRIES)
    except Exception as exc:  # noqa: BLE001
        return None, int((time.perf_counter() - started) * 1000), str(exc)[:200]
    if text and "pdf" not in (ctype or "") and not url.lower().endswith(".pdf"):
        raw = b""  # el HTML ya esta en `text`: el binario solo sirve para PDF
    return (status, ctype, text, raw), int((time.perf_counter() - started) * 1000), ""


def fetch_many(urls: list[str], timeout: float) -> list[tuple[str, tuple | None, int, str]]:
    """Descarga varias URLs a la vez y devuelve los resultados en el mismo orden."""
    if not urls:
        return []
    if len(urls) == 1:
        return [(urls[0], *_fetch_one(urls[0], timeout))]
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=min(CRAWL_WORKERS, len(urls)), thread_name_prefix="crawl") as pool:
        results = list(pool.map(lambda u: _fetch_one(u, timeout), urls))
    return [(u, *r) for u, r in zip(urls, results)]


def crawl_site(
    landing_url: str,
    html: str = "",
    *,
    max_pages: int | None = None,
    max_chars: int | None = None,
    entry_urls: list[str] | None = None,
    follow_keywords: list[str] | None = None,
    search_results: list[dict] | None = None,
    follow_links: bool = True,
    fetch_results: int | None = None,
) -> dict:
    """Entra a la URL y visita fichas internas hasta agotar el cupo de paginas.

    Orden del recorrido: pagina principal, URLs de entrada de la matriz EH,
    resultados de la busqueda web y, al final, los enlaces internos mejor
    puntuados (las palabras de la ruta de acceso suben su puntaje). El cupo
    `max_pages` limita los enlaces seguidos; las URLs de entrada y los
    resultados de busqueda tienen su propio tope.
    """
    from . import prompt_store, scan_progress

    max_pages = max(1, int(max_pages or prompt_store.max_pages()))
    max_chars = max(1000, int(max_chars or prompt_store.max_chars()))
    child_timeout = prompt_store.child_timeout()
    pause = prompt_store.pause_ms() / 1000.0
    pages: list[dict] = []
    visited: set[str] = set()
    steps: list[dict] = []
    landing = _normalize_url(landing_url)
    keywords = [k for k in (follow_keywords or []) if k and k.strip()]

    def note(action: str, url: str = "", status: str = "", ms: int = 0, detail: str = "") -> None:
        steps.append({"action": action, "url": url, "status": status, "ms": ms, "detail": detail})
        if action in {"entrada_matriz", "busqueda", "ficha", "paginacion", "entrada"} and url:
            scan_progress.page_visited(url, status, planned=planned[0])

    planned = [max_pages + len(entry_urls or [])]

    def add_page(
        url: str,
        page_html: str = "",
        content_type: str = "",
        raw: bytes | None = None,
        role: str = "",
    ) -> dict | None:
        key = _normalize_url(url)
        if key in visited:
            return None
        visited.add(key)
        payload = _page_payload(url, page_html, content_type, raw)
        payload["role"] = role
        pages.append(payload)
        return payload

    def record_child(url: str, role: str, result: tuple | None, ms: int, error: str = "") -> tuple[int, str, str]:
        if result is None:
            note(role, url, "error", ms, error)
            return 0, "", ""
        status, ctype, text, raw = result
        if status == 0:
            note(role, url, "sin_conexion", ms, "El sitio no respondio tras los reintentos")
            return status, ctype, text
        if status >= 400:
            note(role, url, f"http_{status}", ms, "Pagina omitida; el rastreo continua")
            return status, ctype, text
        if _normalize_url(url) in visited:
            note(role, url, "repetida", ms, "La pagina ya estaba en el corpus")
            return status, ctype, text
        added = add_page(url, text, ctype, raw, role=role)
        chars = len((added or {}).get("text") or "")
        note(role, url, "ok", ms, f"{chars} caracteres extraidos")
        return status, ctype, text

    def visit_child(url: str, *, role: str) -> tuple[int, str, str]:
        scan_progress.stage("recorriendo", f"Abriendo {role.replace('_', ' ')}: {url[:120]}")
        return record_child(url, role, *_fetch_one(url, child_timeout))

    def visit_many(urls: list[str], *, role: str) -> list[tuple[str, int, str, str]]:
        """Visita las URLs en lotes paralelos; registra cada una en orden."""
        out: list[tuple[str, int, str, str]] = []
        pending: list[str] = []
        seen: set[str] = set()
        for u in urls:
            key = _normalize_url(u)
            if key in visited or key in seen:
                continue
            seen.add(key)
            pending.append(u)
        for i in range(0, len(pending), CRAWL_WORKERS):
            batch = pending[i : i + CRAWL_WORKERS]
            label = role.replace("_", " ")
            scan_progress.stage(
                "recorriendo",
                f"Abriendo {len(batch)} {label}(s) a la vez: {batch[0][:100]}" if len(batch) > 1 else f"Abriendo {label}: {batch[0][:120]}",
            )
            if pause and i:
                time.sleep(pause)
            for url, result, ms, error in fetch_many(batch, child_timeout):
                out.append((url, *record_child(url, role, result, ms, error)))
        return out

    if html:
        add_page(landing_url, html, role="entrada")
        note("entrada", landing_url, "ok", 0, "HTML de entrada ya descargado")
    else:
        status, ctype, text = visit_child(landing_url, role="entrada")
        html = text if status and status < 400 else ""

    # Paginas de las que se siguen enlaces: la principal y cada URL de entrada.
    sources_html: list[tuple[str, str]] = [(landing_url, html)] if html else []
    entries = [u for u in (entry_urls or []) if u and _normalize_url(u) != landing][:MAX_ENTRY_URLS]
    if entries:
        note("ruta", landing_url, "ok", 0, f"{len(entries)} URL(s) de entrada de la matriz EH")
    for url, status, ctype, text in visit_many(entries, role="entrada_matriz"):
        if status and status < 400 and text:
            sources_html.append((url, text))

    results = list(search_results or [])
    cap = len(results) if fetch_results is None else max(0, int(fetch_results))
    visit_many(
        [row.get("url") or "" for row in results[:cap] if row.get("url") and not _follow_skip(row.get("url") or "")],
        role="busqueda",
    )

    budget = len(pages) + max_pages
    if follow_links and sources_html:
        scored: list[tuple[int, str]] = []
        for base, body in sources_html:
            scored.extend(score_follow_urls(body, base, keywords))
        best: dict[str, int] = {}
        for score, href in scored:
            best[href] = max(score, best.get(href, 0))
        follow = [h for h, _s in sorted(best.items(), key=lambda kv: kv[1], reverse=True)][: max(4, max_pages * 2)]
        guided = sum(1 for h in follow if keyword_hits(h, "", keywords))
        detail = f"{len(follow)} fichas internas candidatas"
        if keywords:
            detail += f"; {guided} coinciden con la ruta de acceso"
        note("enlaces", landing_url, "ok", 0, detail)
        if len(follow) < 3 and html:
            for next_url in collect_pagination_urls(html, landing_url, limit=1):
                if len(pages) >= budget:
                    break
                if pause:
                    time.sleep(pause)
                status, ctype, text = visit_child(next_url, role="paginacion")
                if status and status < 400 and text:
                    follow.extend(collect_follow_urls(text, next_url, limit=max_pages, keywords=keywords))

        seen_follow: set[str] = set()
        idx = 0
        # Lotes del tamano del cupo que falta: una ficha caida no consume cupo,
        # asi que se sigue con las siguientes candidatas hasta llenarlo.
        while idx < len(follow) and len(pages) < budget:
            batch: list[str] = []
            while idx < len(follow) and len(batch) < budget - len(pages):
                href = follow[idx]
                idx += 1
                if href in seen_follow or _normalize_url(href) in visited:
                    continue
                seen_follow.add(href)
                batch.append(href)
            if not batch:
                break
            visit_many(batch, role="ficha")
    elif not follow_links:
        note("enlaces", landing_url, "omitido", 0, "Seguir enlaces internos esta apagado para esta fuente")

    snippets = ""
    if results:
        lines = [
            f"- {r.get('title') or r.get('url')} | {r.get('url')} | {(r.get('snippet') or '')[:240]}"
            for r in results
        ]
        snippets = "## Resultados de busqueda web en el dominio\n" + "\n".join(lines)
        snippets = snippets[: min(4000, max_chars // 4)]

    chunks: list[str] = []
    used = len(snippets)
    for page in pages:
        body = (page.get("text") or "").strip()
        if not body:
            continue
        # El texto de un canal ya trae su encabezado («## Canal: URL»).
        header = "" if page.get("feed") else f"## Pagina: {page['url']}\nTitulo: {page.get('title') or ''}\n"
        piece = header + body
        remain = max_chars - used
        if remain <= 200:
            break
        if len(piece) > remain:
            piece = piece[:remain]
            if page.get("feed"):
                # Se corta entre lineas: un enlace a medias seria un enlace roto.
                piece = piece.rsplit("\n", 1)[0]
        chunks.append(piece)
        used += len(piece)

    if snippets:
        chunks.append(snippets)
    combined = "\n\n".join(chunks)
    by_url = {_normalize_url(p["url"]): p for p in pages}
    roles: dict[str, int] = {}
    for p in pages:
        roles[p.get("role") or "entrada"] = roles.get(p.get("role") or "entrada", 0) + 1
    breakdown = ", ".join(f"{v} {k}" for k, v in roles.items())
    note("corpus", landing_url, "ok", 0, f"{len(pages)} pagina(s) ({breakdown or 'ninguna'}), {len(combined)} caracteres")
    return {
        "landing_url": landing_url,
        "pages": pages,
        "pages_visited": len(pages),
        "combined": combined,
        "by_url": by_url,
        "steps": steps,
        "search_results": results,
    }


def apply_crawled_text(findings: list[dict], crawl: dict | None) -> list[dict]:
    """Rellena resumen y crudo con el texto real de la ficha visitada."""
    if not findings or not crawl:
        return findings
    by_url = crawl.get("by_url") or {}
    landing = _normalize_url(crawl.get("landing_url") or "")
    for item in findings:
        href = _normalize_url(item.get("url") or "")
        page = by_url.get(href) if href and href != landing else None
        if not page:
            continue
        body = _clean(page.get("text") or "")
        if not body:
            continue
        if not (item.get("raw_content") or "").strip():
            item["raw_content"] = body[:5000]
        summary = (item.get("summary") or "").strip()
        if len(summary) < 80:
            item["summary"] = _summarize(body, 500)
    return findings


# --------------------------------------------------------------------------- #
#  Extraccion
# --------------------------------------------------------------------------- #
# Canales oficiales de sitios que bloquean robots en su portada (403) pero
# publican RSS abierto. Se usan como respaldo despues de las rutas de la matriz.
FEED_FALLBACKS: dict[str, tuple[str, ...]] = {
    "jamanetwork.com": ("https://jamanetwork.com/rss/site_3/onlineFirst_67.xml", "https://jamanetwork.com/rss/site_3/67.xml"),
    "nytimes.com": ("https://rss.nytimes.com/services/xml/rss/nyt/Health.xml",),
    "england.nhs.uk": ("https://www.england.nhs.uk/aac/feed/", "https://www.england.nhs.uk/feed/"),
    "cochranelibrary.com": ("https://www.cochrane.org/news/rss.xml",),
    # Verificados el 09/12/2026: canales WordPress abiertos aunque la seccion da 403.
    "medicaldevice-network.com": (
        "https://www.medicaldevice-network.com/sector/medical-devices/feed/",
        "https://www.medicaldevice-network.com/feed/",
    ),
    # Sala de prensa oficial de Abbott (RSS de comunicados), verificada el 09/12/2026.
    "abbott.com": ("https://abbott.mediaroom.com/press-releases?pagetemplate=rss",),
    # Canal de la seccion de salud; la portada responde 406 al servidor.
    "newscientist.com": ("https://www.newscientist.com/subject/health/feed/",),
}

# Salas de prensa oficiales que responden aunque el sitio principal bloquee al
# robot (verificadas el 09/12/2026). Son paginas HTML: se recorren como el sitio.
NEWSROOM_FALLBACKS: dict[str, tuple[str, ...]] = {
    "abbvie.com": ("https://news.abbvie.com/",),
    "jnj.com": ("https://www.jnj.com/media-center",),
    "bd.com": ("https://news.bd.com/",),
}

# Ultimo respaldo para cualquier sitio que bloquee robots (Cloudflare, Akamai) o no
# responda: el canal RSS de Google News con lo publicado en ese dominio.
GOOGLE_NEWS_RSS = "https://news.google.com/rss/search"
GOOGLE_NEWS_WINDOW = "when:90d"


UNREACHABLE_TTL_S = 12 * 3600
_unreachable_until: dict[str, float] = {}


def _host_of(url: str) -> str:
    return (urlparse(url or "").hostname or "").lower()


def _recently_unreachable(url: str) -> bool:
    return _unreachable_until.get(_host_of(url), 0.0) > time.monotonic()


def _mark_unreachable(url: str) -> None:
    host = _host_of(url)
    if host:
        _unreachable_until[host] = time.monotonic() + UNREACHABLE_TTL_S


def is_news_feed_url(url: str) -> bool:
    return (urlparse(url or "").hostname or "").lower() == "news.google.com"


def news_feed_url(source: Source) -> str:
    """Canal de Google News restringido al dominio de la fuente (ultimos 90 dias)."""
    parts = urlparse(source.url or "")
    host = (parts.hostname or "").lower().removeprefix("www.")
    if not host or is_news_feed_url(source.url or ""):
        return ""
    if (getattr(source, "language", "") or "").lower().startswith("es"):
        locale = "hl=es-419&gl=CO&ceid=CO:es-419"
    else:
        locale = "hl=en-US&gl=US&ceid=US:en"
    return f"{GOOGLE_NEWS_RSS}?q={quote_plus(f'site:{host} {GOOGLE_NEWS_WINDOW}')}&{locale}"


# Respaldo final: lo que los buscadores tienen indexado del dominio. Desde un
# centro de datos (Render) Google News suele responder 503 o 429; los buscadores
# de `web_search` van en cascada y con pausa propia, asi que uno suele contestar.
SEARCH_INDEX_URL = "https://duckduckgo.com/"


def search_index_url(source: Source) -> str:
    """Direccion que identifica el respaldo por buscadores (consulta `site:dominio`)."""
    host = (urlparse(source.url or "").hostname or "").lower().removeprefix("www.")
    return f"{SEARCH_INDEX_URL}?q={quote_plus(f'site:{host}')}" if host else ""


def is_search_index_url(url: str) -> bool:
    return bool(url) and url.startswith(SEARCH_INDEX_URL + "?q=site%3A")


def search_results_feed(results: list[dict], title: str = "") -> str:
    """Resultados de busqueda como canal RSS: asi siguen el mismo camino que Google News."""
    items = []
    for row in results:
        url = (row.get("url") or "").strip()
        name = _clean(row.get("title") or "") or url
        if not url:
            continue
        items.append(
            "<item><title>{}</title><link>{}</link><description>{}</description></item>".format(
                html_lib.escape(name), html_lib.escape(url), html_lib.escape(_clean(row.get("snippet") or ""))
            )
        )
    if not items:
        return ""
    head = html_lib.escape(title or "Resultados de busqueda")
    return f'<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>{head}</title>{"".join(items)}</channel></rss>'


def fallback_urls(source: Source, entry_urls: list[str] | None = None) -> list[str]:
    """Rutas de respaldo, en orden: las de la matriz EH, el registro oficial
    (ClinicalTrials.gov u openFDA), el RSS oficial, la sala de prensa oficial,
    el indice de la revista en PubMed y Google News."""
    main = _normalize_url(source.url or "")
    out = [u for u in (entry_urls or []) if _normalize_url(u) != main][:3]
    host = (urlparse(source.url or "").hostname or "").lower().removeprefix("www.")
    from . import access_routes, official_routes

    out.extend(official_routes.official_urls(source.url or ""))
    for table in (FEED_FALLBACKS, NEWSROOM_FALLBACKS):
        for domain, feeds in table.items():
            if host == domain or host.endswith("." + domain):
                out.extend(feeds)

    journal = access_routes.journal_index_url(source.url or "")
    if journal:
        out.append(journal)
    news = news_feed_url(source)
    if news:
        out.append(news)
    return out


def access_route(source: Source, landing_url: str, entry_urls: list[str] | None = None) -> str:
    """Por donde se obtuvo el contenido: sitio, ruta de la matriz, registro oficial, RSS oficial, sala de prensa o Google News."""
    if _normalize_url(landing_url or "") == _normalize_url(source.url or ""):
        return "sitio"
    from . import official_routes

    if official_routes.is_official_route(landing_url):
        return "registro_oficial"
    if is_news_feed_url(landing_url) and not is_news_feed_url(source.url or ""):
        return "google_news"
    if is_search_index_url(landing_url):
        return "busqueda_web"
    from . import access_routes

    if access_routes.is_journal_index(landing_url):
        return "indice_pubmed"
    for feeds in FEED_FALLBACKS.values():
        if landing_url in feeds:
            return "rss_oficial"
    for pages in NEWSROOM_FALLBACKS.values():
        if landing_url in pages:
            return "sala_prensa"
    if landing_url in (entry_urls or []):
        return "ruta_matriz"
    return "sitio"


_XML_PROLOG = re.compile(r"^(\ufeff|\s+|<\?[^>]*\?>|<!--.*?-->|<!DOCTYPE[^>]*>)+", re.S | re.I)
_FEED_ROOT = re.compile(r"^<(rss|feed|rdf:rdf)\b", re.I)
_XML_ROOT = re.compile(r"^<([a-z_][\w:.-]*)", re.I)


def _strip_prolog(text: str) -> str:
    return _XML_PROLOG.sub("", (text or "")[:6000], count=1)


def is_feed(text: str) -> bool:
    """Canal RSS o Atom (revistas cuyo sitio bloquea robots pero publican feed).

    Mira la raiz del documento, no solo los primeros caracteres: una hoja de
    estilos o comentarios largos antes de <rss> hacian que el canal se leyera
    como HTML y el XML terminara como senal.
    """
    return bool(_FEED_ROOT.match(_strip_prolog(text)))


def is_plain_xml(text: str) -> bool:
    """XML que no es canal ni pagina (sitemap, respuesta de API): no se lee como HTML."""
    body = (text or "").lstrip().lstrip("﻿").lstrip()
    if not body.startswith("<?xml"):
        return False
    root = _XML_ROOT.match(_strip_prolog(body))
    name = (root.group(1).lower() if root else "")
    return bool(name) and name not in {"html", "rss", "feed", "rdf:rdf"}


# Noticias del dominio que no son senales de tecnologia: empleos, resultados
# financieros, inversionistas, paginas de acceso. Pesan en el respaldo de Google
# News, que trae todo lo publicado en el dominio.
_NEWS_NOISE = re.compile(
    r"\b(jobs?|careers?|hiring|vacante|empleo|internship|salary|"
    r"earnings|quarter(ly)?|q[1-4]\b|fiscal (year|20\d\d)|financial results|ebitda|revenue|dividend|"
    r"stock|shares|investor|webcast|conference call|annual report|guidance for 20|"
    r"user verification|verification portal|log ?in|sign ?in|registration$|privacy|cookie|"
    r"obituar|sponsor(ed)?|podcast|newsletter|crossword|horoscope|medication guide|prescribing information)\b",
    re.I,
)
# Titulos de ofertas de empleo: un cargo, a veces con la ciudad ("... - Erie, PA").
_JOB_TITLE = re.compile(
    r"\b(director|manager|specialist|scientist|associate|analyst|coordinator|representative|engineer|"
    r"technician|intern|liaison|head of|vice president)\b|\s-\s[A-Z][\w .]+,\s?[A-Z]{2}$",
    re.I,
)
_NEWS_EVENT = re.compile(r"\b(approv|trial|phase|fda|ema|launch|data|results|study|vaccine candidate)", re.I)


def news_item_relevant(title: str, summary: str = "") -> bool:
    """True si un item de canal de noticias parece una senal de tecnologia sanitaria."""
    blob = f"{title} {summary}"
    if not title or _NEWS_NOISE.search(title):
        return False
    if _JOB_TITLE.search(title) and not _NEWS_EVENT.search(title):
        return False
    if _BLOCK.search(title):
        return False
    return bool(
        _HS_RELEVANCE.search(blob)
        or _TYPE_MEDICAMENTO.search(blob)
        or _TYPE_DISPOSITIVO.search(blob)
        or _TYPE_DIGITAL.search(blob)
        or _DRUG_SUFFIX.search(blob)
    )


def _feed_item_link(node, base_url: str = "") -> str:
    """Enlace propio de un item: su <link> (en Atom, el `alternate`) o su <guid> si es una direccion."""
    link = ""
    for tag in node.find_all("link", recursive=False):
        # En Atom los enlaces `self`, `edit` o `enclosure` no son el articulo.
        if (tag.get("rel") or "alternate") != "alternate":
            continue
        link = (tag.get("href") or tag.get_text(strip=True) or "").strip()
        if link:
            break
    if not link:
        guid = node.find("guid", recursive=False)
        if guid is not None and (guid.get("isPermaLink") or "true").lower() != "false":
            value = guid.get_text(strip=True)
            link = value if value.lower().startswith(("http://", "https://")) else ""
    if link and base_url:
        link = urljoin(base_url, link)
    # En el corpus el enlace termina en un espacio o en "|".
    return link.replace(" ", "%20").replace("|", "%7C")


def feed_items(xml: str, base_url: str = "") -> list[dict]:
    """Items de un canal RSS 2.0 / RDF / Atom: titulo, enlace, resumen y fecha."""
    try:
        soup = BeautifulSoup(xml, "xml")
    except Exception:  # noqa: BLE001
        soup = BeautifulSoup(xml, "lxml")
    items = []
    for node in soup.find_all(["item", "entry"]):
        title = _clean(html_lib.unescape(node.title.get_text(" ", strip=True))) if node.title else ""
        publisher = node.find("source")
        publisher_name = _clean(publisher.get_text(" ", strip=True)) if publisher is not None else ""
        if publisher_name and title.endswith(f" - {publisher_name}"):
            # Google News agrega " - Medio" al titulo; el medio va aparte.
            title = title[: -len(publisher_name) - 3].strip()
        link = _feed_item_link(node, base_url)
        body = node.find(["description", "summary", "content", "encoded"])
        summary = _clean(html_lib.unescape(BeautifulSoup(body.get_text(" ", strip=True), "lxml").get_text(" ", strip=True))) if body else ""
        date_tag = node.find(["pubDate", "updated", "published", "date"])
        if title:
            items.append({
                "title": title,
                "url": link,
                "summary": summary[:1000],
                "published_date": _clean(date_tag.get_text()) if date_tag else "",
            })
    return items


def _feed_candidates(source: Source, xml: str, *, only_relevant: bool = False) -> list[dict]:
    findings = []
    items = feed_items(xml, source.url)
    if only_relevant:
        items = [i for i in items if news_item_relevant(i["title"], i["summary"])]
    for item in items[:MAX_ITEMS_PER_SOURCE]:
        blob = f"{item['title']} {item['summary']}"
        findings.append(
            {
                "title": item["title"][:590],
                "url": (item["url"] or source.url)[:1020],
                "summary": item["summary"][:1000],
                "raw_content": "",
                "technology": item["title"][:390],
                "technology_type": _classify_type(blob),
                "horizon": _classify_horizon(blob) or "transicional",
                "phase": "",
                "therapeutic_area": _guess_area(blob),
                "published_date": item["published_date"][:80],
            }
        )
    return findings


def extract_candidates(source: Source, html: str, *, only_relevant: bool = False) -> list[dict]:
    if html and len(html) > MAX_HTML_CHARS:
        html = html[:MAX_HTML_CHARS]
    if is_feed(html):
        # Un canal se lee solo como canal. Si viene vacio no hay senales: leerlo
        # como HTML convertia el titulo del canal (o su XML) en una senal.
        return _feed_candidates(source, html, only_relevant=only_relevant)
    if is_plain_xml(html):
        return []
    soup = BeautifulSoup(html, "lxml")

    for tag in soup(["script", "style", "noscript", "nav", "header", "footer"]):
        tag.decompose()

    page_title = _clean(soup.title.get_text()) if soup.title else source.title
    meta_desc = ""
    md = soup.find("meta", attrs={"name": "description"}) or soup.find(
        "meta", attrs={"property": "og:description"}
    )
    if md and md.get("content"):
        meta_desc = _clean(md["content"])

    # Contenido principal (article) extraido con trafilatura -> mejores resumenes.
    main_text = extract_main_text(html, source.url)
    if not meta_desc and main_text:
        meta_desc = _summarize(main_text, 500)

    seen: set[str] = set()
    scored: list[tuple[int, dict]] = []

    def consider(text: str, el):
        text = _clean(text)
        key = text.lower()
        if not text or key in seen or not re.search(r"[a-zA-Z]", text):
            return
        score = _relevance_score(text)
        if score < 2:
            return
        seen.add(key)
        # Enlace asociado
        link = ""
        a = None
        if el.name == "a" and el.get("href"):
            a = el
        else:
            a = el.find("a", href=True) or el.find_parent("a", href=True)
        if a and a.get("href"):
            link = urljoin(source.url, a["href"])
        # Contexto (fecha + resumen) del contenedor cercano.
        container = el.find_parent(["article", "li", "div", "section"]) or el
        ctx = _clean(container.get_text(" ", strip=True))
        date = ""
        dm = _DATE_RE.search(ctx)
        if dm:
            date = dm.group(0)
        summary = ""
        # tomar la porcion de contexto que no sea el titulo
        rest = ctx.replace(text, "").strip(" -|·,")
        if len(rest) > 40:
            summary = rest[:400]
        scored.append(
            (
                score,
                {
                    "title": text,
                    "url": link,
                    "summary": summary,
                    "published_date": date,
                },
            )
        )

    for el in soup.find_all(["h1", "h2", "h3", "h4", "a", "li"]):
        consider(el.get_text(), el)

    scored.sort(key=lambda x: x[0], reverse=True)

    findings: list[dict] = []
    for _score, c in scored[:MAX_ITEMS_PER_SOURCE]:
        title = c["title"]
        blob = f"{title} {c['summary']}"
        horizon = _classify_horizon(blob)
        ttype = _classify_type(blob)
        # Los briefings/registros de HS suelen ser tecnologias en desarrollo:
        if not horizon and ttype != "otro":
            horizon = "transicional"
        findings.append(
            {
                "title": title[:590],
                "url": (c["url"] or source.url)[:1020],
                "summary": (c["summary"] or meta_desc)[:1000],
                "raw_content": "",
                "technology": title[:390],
                "technology_type": ttype,
                "horizon": horizon,
                "phase": "",
                "therapeutic_area": _guess_area(blob),
                "published_date": c["published_date"],
            }
        )

    # Si no se hallaron candidatos, crear un hallazgo-resumen de la fuente.
    if not findings:
        blob = f"{page_title} {meta_desc} {source.description}"
        findings.append(
            {
                "title": (page_title or source.title)[:590],
                "url": source.url,
                "summary": (meta_desc or _first_paragraph(soup) or source.description)[:1000],
                "raw_content": "",
                "technology": (page_title or source.title)[:390],
                "technology_type": _classify_type(blob),
                "horizon": _classify_horizon(blob),
                "phase": "",
                "therapeutic_area": _guess_area(blob),
                "published_date": "",
            }
        )
    return findings


def table_candidates(source, html: str, profile: dict | None, page_url: str = "") -> list[dict]:
    """Filas de las tablas de la pagina como candidatos (D-04).

    Cada fila con nombre de producto o molecula es un candidato con el texto de la
    fila como evidencia, la fecha y el fabricante si la tabla los trae. Van del
    mas reciente al mas antiguo, sin las filas mas antiguas que `since_days` y con
    su propio tope (`table.max_rows`), aparte de `MAX_ITEMS_PER_SOURCE`.
    """
    from . import scan_progress, table_reader

    if not html or is_feed(html):
        return []
    cfg = (profile or {}).get("table") or table_reader.normalize_config(None)
    # Se lee hasta el tope de lectura; `max_rows` limita las senales NUEVAS por corrida
    # (al guardar): las filas ya capturadas no gastan el cupo y la corrida siguiente
    # toma las siguientes mas recientes (paginacion por fecha).
    items, stats = table_reader.html_table_items(
        html, page_url or getattr(source, "url", "") or "", {**cfg, "max_rows": table_reader.MAX_ROWS_CAP}
    )
    for item in items:
        blob = f"{item['title']} {item.get('_indication') or ''} {item.get('therapeutic_area') or ''}"
        item.setdefault("technology_type", _classify_type(blob))
        item["horizon"] = _classify_horizon(blob) or "transicional"
        if not item.get("therapeutic_area"):
            item["therapeutic_area"] = _guess_area(blob)
    if stats["tables"]:
        scan_progress.note("tables", **stats)
    return items


def crawled_table_candidates(source, crawl: dict, profile: dict | None, landing_url: str) -> list[dict]:
    """Filas de las tablas de las paginas internas visitadas (sin la pagina principal)."""
    landing = _normalize_url(landing_url)
    out: list[dict] = []
    for page in (crawl or {}).get("pages") or []:
        url, html = page.get("url") or "", page.get("html") or ""
        if not html or not url or _normalize_url(url) == landing:
            continue
        out.extend(table_candidates(source, html, profile, url))
    return out


def merge_table_rows(first: list[dict], second: list[dict], profile: dict | None) -> list[dict]:
    """Junta filas de varias paginas: una por nombre (la mas reciente), ordenadas y con el tope."""
    from . import table_reader
    from .signal_dedup import name_key

    best: dict[str, dict] = {}
    for item in [*first, *second]:
        key = name_key(item["title"])
        if key and (key not in best or (item.get("_date") or "") > (best[key].get("_date") or "")):
            best[key] = item
    rows = sorted(best.values(), key=lambda it: it.get("_date") or "", reverse=True)
    return rows[: table_reader.MAX_ROWS_CAP]


def _is_table_row(item: dict) -> bool:
    return bool(item.get("_table_row"))


def _structured_keeper(pipeline_table: bool, tables: bool):
    """Candidatos que la IA no reemplaza: filas de pipeline y filas de tablas."""
    if pipeline_table and tables:
        return lambda item: _is_table_row(item) or _is_pipeline_row(item)
    if tables:
        return _is_table_row
    return _is_pipeline_row if pipeline_table else None


_AREAS = {
    "oncologia": r"cancer|c[aá]ncer|oncolog|tumor|carcinom|lymphom|linfom|leukem|leucem|myelom|mielom|melanom",
    "neurologia": r"migrain|migran|alzheim|parkinson|epilep|neurolog|sclerosis|esclerosis|stroke|ictus",
    "cardiologia": r"cardio|cardiac|heart|coraz[oó]n|atherosc|ateroscl|myocard|miocard|cholesterol|colesterol",
    "enf. raras": r"rare disease|enfermedad(es)? rara|orphan|hu[eé]rfan",
    "endocrinologia": r"diabet|obesity|obesidad|overweight|sobrepeso|thyroid|tiroid|glp-1",
    "inmunologia": r"immun|inmun|autoimmun|arthritis|artritis|psoria|lupus",
    "infectologia": r"infect|antibiot|vaccin|vacuna|hiv|vih|hepatit|tuberculos|sepsis",
}


def _guess_area(text: str) -> str:
    for area, pat in _AREAS.items():
        if re.search(pat, text, re.I):
            return area
    return ""


def _first_paragraph(soup: BeautifulSoup) -> str:
    for p in soup.find_all("p"):
        text = _clean(p.get_text())
        if len(text) > 60:
            return text
    return ""


# --------------------------------------------------------------------------- #
#  Extraccion robusta de contenido (trafilatura / pypdf)
# --------------------------------------------------------------------------- #
def feed_corpus(url: str, items: list[dict], *, summary_chars: int = 400) -> str:
    """Texto de un canal para la IA: una linea por item con su enlace.

    `evidence_locator` lee ese enlace: la senal queda con la URL de su noticia, no
    con la del canal. "" si el canal no tiene items.
    """
    lines = []
    for i in items:
        date = f" ({i['published_date']})" if i["published_date"] else ""
        lines.append(f"- {i['title']}{date} | {i['url']}\n  {i['summary'][:summary_chars]}")
    return f"## Canal: {url}\n" + "\n".join(lines) if lines else ""


def feed_crawl(landing_url: str, xml: str, *, only_relevant: bool = False) -> dict:
    """Corpus de texto limpio de un canal, con la forma de `crawl_site`.

    Asi la IA lee titulos y resumenes, no el XML, y no se recorren enlaces del
    canal (en Google News son redirecciones por JavaScript).
    """
    items = feed_items(xml, landing_url)
    if only_relevant:
        items = [i for i in items if news_item_relevant(i["title"], i["summary"])]
    combined = feed_corpus(landing_url, items[:MAX_ITEMS_PER_SOURCE])
    return {
        "landing_url": landing_url,
        "pages": [{"url": landing_url, "title": "Canal RSS", "text": combined, "html": "", "role": "entrada"}] if combined else [],
        "pages_visited": 1,
        "combined": combined,
        "by_url": {},
        "steps": [
            {
                "action": "canal",
                "url": landing_url,
                "status": "ok" if items else "vacio",
                "ms": 0,
                "detail": f"{len(items)} item(s) pertinentes del canal" if only_relevant else f"{len(items)} item(s) del canal",
            }
        ],
        "search_results": [],
    }


def extract_main_text(html: str, url: str = "") -> str:
    """Extrae el contenido principal (articulo) de una pagina con trafilatura."""
    if html and is_feed(html):
        # Un canal no es un articulo: su texto util son los titulos y resumenes.
        return _clean(" ".join(f"{i['title']}. {i['summary']}" for i in feed_items(html)))
    if not html or not _TRAFILATURA:
        return ""
    try:
        txt = trafilatura.extract(
            html,
            url=url or None,
            include_comments=False,
            include_tables=False,
            favor_precision=True,
        )
        return _clean(txt or "")
    except Exception:  # noqa: BLE001
        return ""


def extract_pdf_text(raw: bytes, max_chars: int = 8000) -> str:
    """Extrae texto de un PDF en memoria con pypdf."""
    if not raw or not _PYPDF:
        return ""
    try:
        reader = PdfReader(io.BytesIO(raw))
        parts: list[str] = []
        for page in reader.pages[:15]:  # limitar a las primeras paginas
            try:
                parts.append(page.extract_text() or "")
            except Exception:  # noqa: BLE001
                continue
            if sum(len(p) for p in parts) > max_chars:
                break
        return _clean(" ".join(parts))[:max_chars]
    except Exception:  # noqa: BLE001
        return ""


def _summarize(text: str, limit: int = 600) -> str:
    """Devuelve un resumen legible (primeras frases) del texto dado."""
    text = _clean(text)
    if len(text) <= limit:
        return text
    cut = text[:limit]
    last_dot = cut.rfind(". ")
    if last_dot > 200:
        return cut[: last_dot + 1]
    return cut + "..."


# --------------------------------------------------------------------------- #
#  Filtro por reglas cuando la IA no decide
# --------------------------------------------------------------------------- #
# Sin IA (apagada, sin cupo, sin respuesta o con error) los candidatos salen de
# puntuar textos de la pagina: entran menus ("2024 Device Approvals"), noticias
# de ciencia general y notas corporativas. Este filtro deja solo los que traen
# evidencia de una tecnologia sanitaria en su propio texto.
_GENERIC_WORDS = set(
    """
    device devices medical approval approvals approved clearance clearances cleared recently recent
    humanitarian exemption exemptions listing list lists database databases search product products drug drugs
    medicine medicines guidance information overview program programs resources news update updates innovation
    innovations research development pipeline our science technology technologies solutions health healthcare care
    services about center centre excellence digital premarket biologics vaccines blood therapy therapies cellular gene
    home page portfolio professionals professional specialties specialty clinical trials trial studies study reports
    report publications publication documents document data download human use under evaluation new latest annual year
    market marketing authorisations authorizations authorisation authorization granted collection collections
    supporting submission submissions review reviews regulatory regulation regulations frequently asked questions faq
    insights insight spotlight stories story media press releases release center hub areas area therapeutic
    pharmaceuticals pharmaceutical diagnostics diagnostic products portfolio medicamentos dispositivos medicos
    informacion general listado nuevos nuevas aprobaciones aprobados registro registros investigacion desarrollo
    innovacion noticias actualizaciones salud tecnologias tecnologia
    treatment treatments treat aesthetics procedures procedure regulated radiation emitting classification orders
    listings which novo granted diagnose diseases conditions affect fewer individuals people patients archived
    disease condition affects per united states than or
    s more learn read view all see find patient monitoring image guided imaging resource last file imported
    help paying access diversity safety expertise
    equipment system systems advanced ambulatory hospital hospitals pharmacies pharmacy physician offices office
    alternate sites site including support service management chronic surgical respiratory infusion nutrition iv
    monitorizacion pacientes paciente soluciones equipos sistemas big problems steps evaluate enterprise scale
    innovative designation providers artificial intelligence enabled incorporate sensor based that
    complementary herbal authorised authorized substances substance active veterinary additional indications
    """.split()
)
_STOP_WORDS = set(
    "a an and the of for to in on with by from that have has been be is are at as or its this these those "
    "de del la las el los y en para por con que se un una al".split()
)
_CORPORATE = re.compile(
    r"\b(partner(ship)?s?|sponsor\w*|named|appoint\w*|award\w*|ranked|recogni[sz]ed|best places|workplace|"
    r"formula 1|f1 team|community|charit\w*|foundation|sustainab\w*|esg|ceo|board of directors|acquisition|"
    r"acquires?|merger|completes|celebrat\w*|anniversary|volunteer\w*|scholarship|careers?|"
    r"settlements?|lawsuits?|antitrust|breakup|landslide|midterms?|democrats?|republicans?|elections?|"
    r"marks \d+ years|breaks ground|has died|dies at)\b",
    re.I,
)
# Sufijos de DCI inequivocos para el filtro sin IA: los de _DRUG_SUFFIX como
# "-ase" o "-sen" tambien aparecen en palabras comunes ("release", "chosen").
_STRICT_DRUG_SUFFIX = re.compile(
    r"\b\w{3,}(mab|tinib|nib|ciclib|gepant|parib|gliflozin|glutide|glipron|sertib|lisib|degib|denib|afenib|limus|"
    r"kinra|leucel|temcel|sartan|prazole|navir|previr|buvir|tegravir|lukast|dronate|parin|mycin|cillin|floxacin|"
    r"cycline|platin|taxel|rubicin|tecan|cept)\b",
    re.I,
)
# Formas farmaceuticas y presentaciones: un producto concreto aunque su DCI no tenga sufijo conocido.
_DOSAGE_FORM = re.compile(
    r"\b(tablets?|capsules?|injection|injectable|infusion|solution for|film[- ]coated|vials?|syringes?|"
    r"inhaler|cream|ointment|suspension|\d+(\.\d+)?\s?(mg|mcg|µg|ml|iu)\b|comprimidos?|c[aá]psulas?|inyectable|"
    r"soluci[oó]n (inyectable|oral))\b",
    re.I,
)
# Ancla de salud en el titulo: sin ella, "robot", "AI" o "launch" son ciencia o
# tecnologia general (Science Daily, noticias), no tecnologia sanitaria.
_HEALTH_ANCHOR = re.compile(
    r"\b(patients?|pacientes?|disease|enfermedad|clinic\w*|cl[ií]nic\w*|health\w*|salud|medic\w*|m[eé]dic\w*|"
    r"drugs?|f[aá]rmac\w*|pharma\w*|therap\w*|terap\w*|treat\w*|tratam\w*|cancer|c[aá]ncer|tumou?rs?|oncolog\w*|"
    r"diagnos\w*|surg\w*|cirug\w*|hospital\w*|vaccin\w*|vacun\w*|fda|ema|invima|approv\w*|aprob\w*|"
    r"devices?|dispositiv\w*|implant\w*|blood|sangre|heart|cardi\w*|brain|neuro\w*|alzheim\w*|parkinson\w*|"
    r"diabet\w*|obesity|infect\w*|antibiot\w*|sleep|pain|dolor|leuk\w*|lymphom\w*|myelom\w*|sclerosis|"
    r"migraine|arthritis|psoria\w*|asthma|copd|hiv|hepatitis|kidney|renal|liver|lung|stroke|dementia|"
    r"trials?|ensayos?|phase|fase|biosimilar\w*|generic\w*|molecul\w*|antibod\w*|insulin\w*|dose|dosis|"
    r"ct|mri|pet|ultrasound|ecograf\w*|x-ray|radiolog\w*|interventional|intervencion\w*|catheter\w*|stent\w*|"
    r"monitor\w*|implant\w*|prosthe\w*|robotic surgery|anesthe\w*|anestes\w*|ventilat\w*|dialysis|"
    r"vital signs?|glucose|cgm)\b",
    re.I,
)
_PRODUCT_TOKEN = re.compile(r"(\b[A-Za-z]+[- ]?\d{2,}[A-Za-z0-9]*\b|[®™])")
# Paginas administrativas de una agencia (guias, formularios, tramites): no son una tecnologia.
_ADMIN_PAGE = re.compile(
    r"^(report(ing)?|submit|apply|about|fulfilling|how to|add or update|contact|guidance (for|on))\b|"
    r"\b(regulatory guidelines|guidelines for|draft guidance|information for (pharmacists|prescribers|health professionals|consumers)|"
    r"reporting form|checklist|framework|scheme|goods orders|disclosure log|news and events|standards for|"
    r"to consult on|consultation|listings? of|data file imported|last updated on|"
    r"clinical trials? regist(er|ry)|registry platform|trial registration|statement of the|notification of|"
    r"transparency and sharing|forms? for|guidance document|certificate verification|approval process|"
    r"savings (&|and) support|patient support|co-?pay|testing and inspection agencies)\b|"
    r"^(ministry|national institute|regional office|department|office) of\b|^related organi[sz]ation",
    re.I,
)
# Texto de una tarjeta de navegacion: el titulo y su descripcion quedan pegados
# sin espacio ("Clinical trialsInnovation...", "Genentech PipelineOur R&D...").
_CARD_BLURB = re.compile(r"[a-z]{3,}[A-Z][a-z]{2,}")
_REG_EVENT = re.compile(
    r"\b(approv\w*|clearance|cleared|authori[sz]\w*|designation|breakthrough|510\(k\)|pma|de novo|nct\d{6,}|"
    r"phase\s*(i{1,3}|[123])\b|fase\s*(i{1,3}|[123])\b|clinical trial|ensayo|launch\w*|lanzamiento|recall|"
    r"aprobaci[oó]n|aprobad\w*|registro sanitario)\b",
    re.I,
)


# Texto de pagina que nunca es una senal, venga de donde venga (tambien de una tabla
# de pipeline). Cada alternativa sale de ruido real de la vigilancia del 24-11-2026:
# menus desplegables de Swissmedic ("Human medicinescurrent page Close"), leyendas de
# Merck ("Phase (1, 2, 3, Under review)", "Therapeutic protein or conjugate"), notas de
# AstraZeneca ("Additional information:..."), rotulos ("Date clinical trial was
# approved:") y llamados a la accion ("Find a clinical trial in Canada").
_NEVER_SIGNAL = re.compile(
    # "medicinescurrent page": el rotulo del menu viene pegado, sin espacio.
    r"current page\b|\bclose$|\((pdf|docx?|xlsx?), [\d.,]+ ?(kb|mb)|"
    r"^(additional information|notes?|footnotes?|source|disclaimer|abbreviations?|legend|key)\s*:|"
    r"^phase\s*\(|"
    r":$|"
    r"^(find|search|browse|view|see|learn|read|download|subscribe|sign up|contact|explore)\b|"
    r"\b(learn more|read more|download|preview)$|[;,]\s*(and|or|y|o)$|"
    r"^\d{1,2} [A-Za-z]+ \d{4}\d{1,2} [A-Za-z]+ \d{4}|"
    r"^\d{1,2} (steps|ways|tips|reasons|things|keys)\b|"
    # Frases explicativas y controles de una tabla (Merck: "How much medicine is needed...", "Molecule Name (A-Z)").
    r"^(how|if|whether|why)\b|^(confirm|compare|identify|continue|ensure|avoid)\b|^for an? \w+,|\((a-z|z-a)\)$|"
    r"^(small molecules?|therapeutic proteins?|monoclonal antibod(y|ies)|antibody[- ]drug conjugates?|vaccines?|"
    r"biologics?|cell therap(y|ies)|gene therap(y|ies)|peptides?|oligonucleotides?|rna therapeutics?)"
    r"(\s+(or|and|/)\s+[\w-]+)*(\s+fixed[- ]dose combination)?$",
    re.I,
)
# Paginas indice, no tecnologias: "2026 Biological Approvals", "Biological Approvals by
# Year", "60 2025 Drug Approval Report ...", "sDHT Medical Devices List", una ley.
_INDEX_PAGE = re.compile(
    r"^(19|20)\d\d\b.{0,60}\b(approvals?|reports?)\b(\s*\(archived\))?$|"
    r"^\d{1,3}\s+(19|20)\d\d\b.*\breport\b|"
    r"\bby year$|\blist$|\b(act|ley)\b\s*(\([^)]*\))?$|"
    r"^(the )?list (of|is|includes)\b|\bglossary$|\binformation$|"
    # Textos legales (Swissmedic): "Federal Act on...", "Ordinance on...", "Regulation (EU) 2017/746 on...".
    r"^(federal act|ordinance|directive|decree|decreto|reglamento|resoluci[oó]n)\b|^regulation \((eu|ec)\)",
    re.I,
)
# Eventos y apoyos al paciente: no son una tecnologia.
_EVENT_PAGE = re.compile(
    r"\b(forum|summit|webinar|symposium|workshop|expert talks|group input)\b",
    re.I,
)
# Vinetas de riesgos y efectos adversos de la informacion de seguridad de un dispositivo.
_ADVERSE_BULLET = re.compile(
    r"\b(paralysis|numbness|clumsiness|allergic or rejection|rejection response|skin erosion|implant migration|"
    r"unpleasant sensations|delayed wound healing)\b",
    re.I,
)
# Codigo o marca registrada: mas estricto que _PRODUCT_TOKEN ("least 20 cm" no es un producto).
_STRICT_PRODUCT = re.compile(r"\b[A-Za-z]{2,}-?\d{2,}[A-Za-z0-9]*\b|[®™]")
# Ofertas de empleo que el respaldo de Google News trae del dominio del fabricante.
_JOB_AD = re.compile(
    r"\b(sales (consultant|representative|manager|specialist)|nurse educator|account (manager|executive)|"
    r"medical science liaison|territory manager|carri[eè]re|"
    r"(senior|junior|principal|lead) (scientific |medical |clinical |research )?(expert|scientist|director|manager|advisor))\b|"
    r"\bUSA-[A-Z]{2}\b",
    re.I,
)
# Paginas educativas para pacientes: hablan de una enfermedad, no de una tecnologia.
_EDUCATIONAL = re.compile(
    r"\b(what (is|are)|why \w+( \w+){0,3} matters|simplified|uncovered|explained|everyday impact|"
    r"signs and symptoms|living with|understanding)\b",
    re.I,
)


def is_prose(title: str) -> bool:
    """Parrafo o instruccion, no un titular: frase larga con punto y sin producto.

    Caso real: las advertencias de seguridad de Abbott ("Implant healing. While
    charging the generator, patients may perceive...") entraban como senales.
    """
    words = len((title or "").split())
    if words < 6:
        return False
    if _STRICT_PRODUCT.search(title) or _STRICT_DRUG_SUFFIX.search(title):
        return False
    # Una frase corta que termina en punto ("The medical device is not yet CE-marked.").
    if words < 10:
        return bool(re.search(r"[a-z]{3}[.;]$", title.strip()))
    # Una abreviatura ("vs. Placebo", "Dr. Haskal", "St. Jude") no es un fin de frase.
    plain = re.sub(r"\b(vs|dr|st|mr|mrs|ms|prof|inc|ltd|co|no|fig|approx|al)\.", r"\1", title, flags=re.I)
    return bool(
        re.search(r"[.;]$", title.strip())
        or re.search(r"[a-z)]\.\s+[A-Z]", plain)
        # Descripcion de un segmento ("Hospitals and Health Systems, including operating rooms...").
        or re.search(r"\b(including|such as)\b", title, re.I)
    )


def is_menu_dump(title: str) -> bool:
    """Varias opciones de menu pegadas en un solo texto (MFDS: "News&Notice News&Notice Card News Photo News...")."""
    words = [w for w in _words(title) if len(w) >= 4]
    if len(words) < 8:
        return False
    counts: dict[str, int] = {}
    for w in words:
        counts[w] = counts.get(w, 0) + 1
    return max(counts.values()) >= 3


def never_a_signal(title: str) -> bool:
    """Descartes que aplican a todo candidato, incluidas las filas de pipeline."""
    title = (title or "").strip()
    return bool(not title or _NEVER_SIGNAL.search(title) or is_prose(title) or is_menu_dump(title))


def _words(text: str) -> list[str]:
    folded = _fold(re.sub(r"\([^)]*\)", " ", text or ""))
    return re.findall(r"[a-z0-9]+", folded)


def is_navigation_title(title: str) -> bool:
    """Titulo de menu o seccion: casi solo palabras genericas y ningun nombre de producto."""
    if _PRODUCT_TOKEN.search(title or ""):
        return False
    words = [w for w in _words(title) if w not in _STOP_WORDS and not re.fullmatch(r"\d+", w)]
    if not words:
        return False
    generic = sum(1 for w in words if w in _GENERIC_WORDS)
    return generic == len(words) or (len(words) >= 6 and generic / len(words) >= 0.75)


def has_tech_evidence(text: str) -> bool:
    return bool(
        _TYPE_MEDICAMENTO.search(text)
        or _TYPE_DISPOSITIVO.search(text)
        or _TYPE_DIGITAL.search(text)
        or _STRICT_DRUG_SUFFIX.search(text)
        or _DOSAGE_FORM.search(text)
        or _TECH_PATTERN.search(text)
        or _REG_EVENT.search(text)
    )


def is_health_title(title: str) -> bool:
    return bool(_HEALTH_ANCHOR.search(title) or _STRICT_DRUG_SUFFIX.search(title) or _DOSAGE_FORM.search(title))


_TITLE_SITE_SUFFIX = re.compile(r"\s+[|·–—-]\s+[^|·–—-]{2,60}$")


def crawl_candidates(crawl: dict | None) -> list[dict]:
    """Paginas internas que visito el rastreo, como candidatas (sin IA).

    Con IA, la IA lee estas paginas; sin ella solo quedaban los titulares de la
    portada. Cada pagina visitada (ficha, noticia, informe) es un candidato con su
    URL exacta; luego pasa por `rules_gate` como cualquier otro.
    """
    if not isinstance(crawl, dict):
        return []
    landing = _normalize_url(crawl.get("landing_url") or "")
    out: list[dict] = []
    for page in crawl.get("pages") or []:
        url = page.get("url") or ""
        if not url or _normalize_url(url) == landing or page.get("feed"):
            continue  # un canal es un listado, no una ficha
        title = _clean(page.get("title") or "")
        while _TITLE_SITE_SUFFIX.search(title):
            title = _TITLE_SITE_SUFFIX.sub("", title).strip()
        text = _clean(page.get("text") or "")
        if not title or len(text) < 200:
            continue
        blob = f"{title} {text[:1500]}"
        out.append(
            {
                "title": title[:590],
                "url": url[:1020],
                "summary": _summarize(text, 600)[:1000],
                "raw_content": text[:5000],
                "technology": title[:390],
                "technology_type": _classify_type(blob),
                "horizon": _classify_horizon(blob),
                "phase": "",
                "therapeutic_area": _guess_area(blob),
                "published_date": "",
                "_crawled": True,
            }
        )
    return out


def has_product_evidence(text: str) -> bool:
    """Un producto o hecho concreto: codigo o marca, DCI, presentacion o evento regulatorio/clinico."""
    return bool(
        _PRODUCT_TOKEN.search(text)
        or _STRICT_DRUG_SUFFIX.search(text)
        or _DOSAGE_FORM.search(text)
        or _REG_EVENT.search(text)
        or _TECH_PATTERN.search(text)
    )


def _with_crawled(findings: list[dict], crawl: dict | None) -> list[dict]:
    """Suma las paginas visitadas a los candidatos de la portada, sin repetir URL ni titulo."""
    seen = {_normalize_url(f.get("url") or "") for f in findings} | {(f.get("title") or "").strip().lower() for f in findings}
    extra = [
        c for c in crawl_candidates(crawl)
        if _normalize_url(c["url"]) not in seen and c["title"].strip().lower() not in seen
    ]
    return findings + extra


NOISE_LABELS = {
    "texto_de_pagina": "Texto de la página (menú, leyenda, rótulo o párrafo), no una tecnología",
    "noticia_no_tecnologica": "Noticia corporativa, financiera, jurídica o política",
    "pagina_bloqueada": "Página de error o de verificación del sitio",
    "pagina_administrativa": "Página administrativa o de trámites",
    "pagina_indice": "Página índice o listado general, no un ítem",
    "oferta_de_empleo": "Oferta de empleo",
    "evento_o_riesgo": "Evento, webinar o viñeta de riesgos, sin producto",
    "titulo_del_sitio": "Título del propio sitio, página educativa o pregunta, sin producto",
    "navegacion": "Opción de menú o categoría, sin producto",
    "frase_generica": "Contenido general sin tecnología específica: frase o categoría, sin nombre de producto ni molécula",
    "contenido_general": "Contenido general sin tecnología específica: marco, colección, base de datos o panorama",
    "no_es_salud": "No corresponde a tecnología en salud (alimentos, cosméticos u otros)",
}

# D-03: senales que no nombran un producto ni una molecula. Salen del piloto de
# 45 senales (615, 1070, 1166, 1260) y de la revision de la matriz (Abbott, GE).
_GENERAL_CONTENT = re.compile(
    r"\b(framework|marco (de|para|regulatorio)|colecci[oó]n|collections?|datasets?|base de datos|databases?|"
    r"patentscope|patents?|patentes?|readiness level|white ?paper|roadmap|hoja de ruta|landscape|panorama|"
    r"trends|tendencias)\b",
    re.I,
)
_NON_HEALTH = re.compile(
    r"\b(foods?|alimentos?|beverages?|bebidas?|cosmetics?|cosm[eé]ticos?|tobacco|tabaco|agricultur\w*|"
    r"agr[ií]col\w*|veterinar\w*|livestock|ganader\w*)\b",
    re.I,
)
# Siglas que no identifican un producto: agencias, paises y abreviaturas de categoria.
_GENERIC_ACRONYMS = {
    "FDA", "EMA", "INVIMA", "WHO", "OMS", "OPS", "PAHO", "NIH", "NHS", "CDC", "EU", "UE", "US", "USA", "UK",
    "AI", "IA", "ML", "IT", "TI", "CE", "IVD", "CT", "TC", "MRI", "RM", "PET", "ECG", "EKG", "DNA", "ADN", "RNA",
    "ARN", "R&D", "I+D", "COVID", "HTA", "ETS", "NEW", "LLC", "INC",
}
_INNER_CAPITAL = re.compile(r"\b[a-z]+[A-Z]\w*|\b[A-Z][a-z]+[A-Z]\w*")
_NAME_WORDS = re.compile(r"[^\W\d_][\w'’&+-]*")


def _names_something(name: str) -> bool:
    """Marca concreta de producto: codigo, marca registrada, DCI, presentacion o nombre propio."""
    if _STRICT_PRODUCT.search(name) or _STRICT_DRUG_SUFFIX.search(name) or _DOSAGE_FORM.search(name):
        return True
    if re.search(r"\d", name) or _INNER_CAPITAL.search(name):
        return True
    for word in _NAME_WORDS.findall(name):
        bare = word.strip("'’-")
        if len(bare) >= 2 and bare.isupper() and bare.upper() not in _GENERIC_ACRONYMS:
            return True
    return False


def name_noise_reason(name: str, *, from_table: bool = False) -> str:
    """Por que el nombre de una senal no es un producto ni una molecula ("" si lo es).

    Se aplica al nombre que queda en la bandeja (la tecnologia o, si no hay, el
    titulo), tambien cuando lo propuso la IA. Lo que deja pasar:

    - Un nombre con marca concreta (codigo, ®, DCI, sigla propia, mayuscula interna).
    - Un nombre corto (una o dos palabras), como "Sevoflurano" o "Hugo RAS".
    - Un nombre en tipo titulo ("Organ Care System Heart", "Head Auto Views").

    Lo que retiene:

    - Marcos, colecciones, bases de datos o panoramas ("Imperial Regulatory
      Readiness Level (RRL) framework", "Coleccion SEP de PATENTSCOPE").
    - Lo que no es salud ("Quality Authentication System on Children's Favorite Food").
    - Una frase en minusculas que describe una categoria y no nombra nada
      ("Equipos medicos con habilitacion de inteligencia artificial por la FDA",
      "Emerging medical technologies").
    """
    name = (name or "").strip()
    if not name:
        return ""
    code = capture_noise_reason(name)
    if code:
        return code
    if _GENERAL_CONTENT.search(name):
        return "contenido_general"
    if _NON_HEALTH.search(name) and not _HEALTH_ANCHOR.search(name):
        return "no_es_salud"
    if _names_something(name):
        return ""
    words = _NAME_WORDS.findall(re.sub(r"\([^)]*\)", " ", name))
    if len(words) < 3:
        return ""
    # Despues de la primera palabra, todo en minuscula (o siglas genericas): es una frase.
    rest = [w for w in words[1:] if w.upper() not in _GENERIC_ACRONYMS]
    if all(not w[0].isupper() for w in rest):
        # D-04: la celda de una columna de nombre de producto o molecula se escribe en
        # minuscula ("Insulin efsitora alfa", "Cilastatin sodium, imipenem, relebactam").
        # Ahi solo es frase una de 5 palabras o mas sin lista de ingredientes.
        if from_table and (len(words) <= 4 or "," in name):
            return ""
        return "frase_generica"
    return ""


def capture_noise_reason(title: str) -> str:
    """Por que un titulo NO es una senal ("" si no es ruido). Clave de `NOISE_LABELS`.

    Un solo criterio para la captura (`rules_gate`) y para depurar lo ya capturado
    (`reprocess_service.reprocess_noise`): asi lo que hoy no entraria es lo mismo
    que se retira de la bandeja.
    """
    title = (title or "").strip()
    if never_a_signal(title):
        return "texto_de_pagina"
    if _NEWS_NOISE.search(title) or _CORPORATE.search(title):
        return "noticia_no_tecnologica"
    if _BLOCK.search(title):
        return "pagina_bloqueada"
    if _ADMIN_PAGE.search(title):
        return "pagina_administrativa"
    if _INDEX_PAGE.search(title):
        return "pagina_indice"
    if _JOB_AD.search(title):
        return "oferta_de_empleo"
    concrete = bool(_STRICT_PRODUCT.search(title) or _STRICT_DRUG_SUFFIX.search(title))
    if not concrete and (_EVENT_PAGE.search(title) or _ADVERSE_BULLET.search(title)):
        return "evento_o_riesgo"
    # Titulo del propio sitio ("NEJM | Research & Review Articles...") o pagina educativa
    # o pregunta retorica: solo cuentan si nombran un producto.
    if not concrete and (" | " in title or title.endswith("?") or _EDUCATIONAL.search(title)):
        return "titulo_del_sitio"
    # Tarjeta: palabras pegadas y una descripcion larga (un nombre como GlaxoSmithKline va en titulos cortos).
    if is_navigation_title(title) or (_CARD_BLURB.search(title[:80]) and len(title.split()) > 12):
        return "navegacion"
    return ""


def rules_gate(findings: list[dict], keep=None) -> list[dict]:
    """Candidatos que pasan las reglas sin IA. `keep(item)` conserva datos estructurados."""
    summaries: dict[str, int] = {}
    for f in findings:
        key = (f.get("summary") or "").strip()
        if key:
            summaries[key] = summaries.get(key, 0) + 1
    out: list[dict] = []
    for f in findings:
        title = (f.get("title") or "").strip()
        # Leyendas, rotulos y parrafos no son senales aunque esten dentro de una tabla de pipeline.
        if never_a_signal(title):
            continue
        if keep and keep(f):
            out.append(f)
            continue
        summary = (f.get("summary") or "").strip()
        # Un resumen repetido en varios candidatos es la descripcion de la pagina, no del item.
        own = summary if summary and summaries.get(summary, 0) < 3 else ""
        if capture_noise_reason(title):
            continue
        if not has_tech_evidence(f"{title} {own}"):
            continue
        # El titulo debe hablar de salud: el texto del contenedor suele traer el menu de la pagina.
        if not is_health_title(title):
            continue
        # Una pagina interna visitada suele ser institucional ("Get help paying for your
        # medicines", "Cancer Products and Solutions"): solo cuenta si nombra un producto o un hecho.
        crawled = f.pop("_crawled", False)
        if crawled and not has_product_evidence(title):
            continue
        out.append(f)
    for f in findings:
        f.pop("_crawled", None)  # marca interna: no llega a la base
    return out


def sibling_source_ids(db: Session, source: Source) -> list[int]:
    """Otras fuentes activas de la misma organizacion (mismo dominio) que `source`."""
    from .corroboration import org_host

    host = org_host(source.url or "")
    if not host:
        return []
    rows = db.query(Source.id, Source.url).filter(Source.id != source.id, Source.retired.is_(False)).all()
    return [sid for sid, url in rows if org_host(url or "") == host]


def _is_pipeline_row(item: dict) -> bool:
    from .ingest.pipeline_rows import parse_row

    return parse_row(item.get("title") or "") is not None


def _enrich_with_ai(
    findings_data: list[dict],
    *,
    source_title: str,
    source_url: str,
    html: str = "",
    pdf_bytes: bytes | None = None,
    pdf_text: str = "",
    crawl: dict | None = None,
    allow_ai: bool = True,
    allow_ocr: bool = True,
    source_context: str = "",
    ai_decides: bool = False,
    keep_heuristic=None,
) -> list[dict]:
    """Si la IA web/OCR esta activa (global y en el flujo de la fuente), complementa hallazgos.

    Con `ai_decides` (paginas HTML genericas) y una respuesta legible de la IA,
    sus senales reemplazan a los candidatos heuristicos, que en esas paginas son
    sobre todo enlaces de navegacion. `keep_heuristic(item)` conserva los que
    si son datos estructurados (filas de pipeline). Si la IA falla, quedan todos.
    """
    from . import scan_progress

    try:
        from . import ai_service, ai_web

        web_on = allow_ai and ai_service.web_assist_enabled()
        ocr_on = allow_ocr and ai_service.ocr_enabled()
        if not web_on and not ocr_on:
            if not ai_service.web_assist_enabled() and not ai_service.ocr_enabled():
                reason = "IA apagada o sin configurar en Configuración › IA: solo extracción por reglas"
            else:
                reason = "IA y OCR apagados en el flujo de esta fuente: solo extracción por reglas"
            candidates = _with_crawled(findings_data, crawl)
            gated = rules_gate(candidates, keep_heuristic)
            scan_progress.note(
                "ai", used=False, reason=reason, final=len(gated), rules_dropped=len(candidates) - len(gated),
                crawled_candidates=len(candidates) - len(findings_data),
            )
            if isinstance(crawl, dict) and not (allow_ai and allow_ocr):
                crawl.setdefault("steps", []).append(
                    {"action": "ia", "status": "omitido", "ms": 0, "detail": "IA y OCR apagados en el flujo de esta fuente"}
                )
            return gated
        t0 = time.perf_counter()
        report: dict = {}
        pages = len((crawl or {}).get("pages") or []) or 1
        scan_progress.stage(
            "extrayendo",
            f"IA leyendo {pages} página(s) para extraer señales" + (" con OCR" if ocr_on else ""),
        )
        extra = ai_web.extract_from_page(
            source_title=source_title,
            source_url=source_url,
            html=html,
            pdf_bytes=pdf_bytes,
            pdf_text=pdf_text,
            crawl=crawl,
            allow_ai=allow_ai,
            allow_ocr=allow_ocr,
            source_context=source_context,
            report=report,
        )
        replaced = ai_decides and report.get("answered") and web_on
        kept = [d for d in findings_data if keep_heuristic and keep_heuristic(d)] if replaced else findings_data
        dropped = len(findings_data) - len(kept)
        ungrounded = report.get("ungrounded") or []
        scan_progress.note(
            "ai",
            used=True,
            ocr=bool(ocr_on),
            answered=bool(report.get("answered")),
            returned=int(report.get("returned") or 0),
            kept=len(extra),
            ungrounded=len(ungrounded),
            with_evidence=int(report.get("with_evidence") or 0),
            ungrounded_titles=ungrounded[:5],
            heuristic_candidates=len(findings_data),
            heuristic_replaced=dropped,
            ms=int((time.perf_counter() - t0) * 1000),
        )
        if isinstance(crawl, dict):
            crawl.setdefault("steps", []).append(
                {
                    "action": "ia",
                    "status": "ok" if extra else "sin_senales",
                    "ms": int((time.perf_counter() - t0) * 1000),
                    "detail": (f"{len(extra)} senales estructuradas" if extra else "sin senales nuevas")
                    + (f"; {dropped} enlace(s) heuristico(s) descartados" if dropped else "")
                    + (f"; {len(ungrounded)} de la IA descartadas por no estar en el texto visitado" if ungrounded else ""),
                }
            )
        if replaced:
            return ai_web.merge_findings(kept, extra) if extra else kept
        # La IA no respondio de forma legible: los candidatos de reglas pasan el filtro.
        # Si respondio sin decidir (documentos), se conservan como antes y se suman los suyos.
        gated = findings_data if report.get("answered") else rules_gate(_with_crawled(findings_data, crawl), keep_heuristic)
        if extra:
            return ai_web.merge_findings(gated, extra)
        return gated
    except Exception as exc:  # noqa: BLE001
        gated = rules_gate(_with_crawled(findings_data, crawl), keep_heuristic)
        scan_progress.note("ai", used=True, error=f"{type(exc).__name__}: {str(exc)[:120]}", final=len(gated))
        return gated


# --------------------------------------------------------------------------- #
#  Orquestacion
# --------------------------------------------------------------------------- #
def _add_search_snippets(db: Session, source: Source, profile: dict, context: str, crawl: dict) -> dict:
    """Suma al corpus los resultados de la busqueda web del dominio (sin visitarlos)."""
    from . import web_search

    try:
        search = web_search.search_for_source(db, source, profile, context=context)
    except Exception as exc:  # noqa: BLE001
        crawl.setdefault("steps", []).append(
            {"action": "busqueda", "url": "", "status": "error", "ms": 0, "detail": type(exc).__name__}
        )
        return crawl
    crawl["steps"] = list(search.get("steps") or []) + list(crawl.get("steps") or [])
    crawl["search_results"] = search.get("results") or []
    if crawl["search_results"]:
        lines = [
            f"- {r.get('title') or r.get('url')} | {r.get('url')} | {(r.get('snippet') or '')[:300]}"
            for r in crawl["search_results"]
        ]
        block = "## Resultados de busqueda web en el dominio\n" + "\n".join(lines)
        crawl["combined"] = "\n\n".join(p for p in (crawl.get("combined") or "", block) if p)
    return crawl


def _crawl_with_profile(db: Session, source: Source, landing_url: str, html: str, profile: dict, context: str) -> dict:
    """Recorrido segun las casillas del flujo de la fuente (recorrer, seguir enlaces, busqueda web)."""
    from . import source_profile, web_search

    search = web_search.search_for_source(db, source, profile, context=context)
    cfg = source_profile.load_search(db)
    crawl_on = bool(profile.get("crawl"))
    entry = [u for u in profile.get("entry_urls") or [] if _normalize_url(u) != _normalize_url(landing_url)]
    crawl = crawl_site(
        landing_url,
        html=html,
        max_pages=(profile.get("max_pages") or None) if crawl_on else 1,
        entry_urls=entry if crawl_on else [],
        follow_keywords=profile.get("follow_keywords") or [],
        search_results=search["results"],
        follow_links=crawl_on and bool(profile.get("follow_links")),
        fetch_results=int(cfg.get("fetch_results") or 0),
    )
    if not crawl_on:
        crawl.setdefault("steps", []).insert(
            0, {"action": "recorrido", "url": landing_url, "status": "omitido", "ms": 0, "detail": "Recorrido apagado en el flujo de esta fuente: solo página principal"}
        )
    crawl["steps"] = search["steps"] + list(crawl.get("steps") or [])
    crawl["search_queries"] = search["queries"]
    crawl["search_origin"] = search["query_origin"]
    return crawl


def _note_search_pages(db: Session, source: Source, crawl: dict | None, findings_data: list[dict]) -> None:
    """Anota en la base de conocimiento si cada pagina de busqueda visitada aporto senales.

    La que no aporta deja de visitarse en las corridas siguientes; la que el sitio
    ya no sirve (404, 410) cuenta como visita sin senal. En un punto de guardado:
    un fallo aqui nunca deshace las senales recien capturadas.
    """
    if not isinstance(crawl, dict):
        return
    pages = [p for p in crawl.get("pages") or [] if p.get("role") == "busqueda" and p.get("url")]
    gone = [
        {"url": st.get("url"), "text": ""}
        for st in crawl.get("steps") or []
        if st.get("action") == "busqueda" and st.get("status") in {"http_404", "http_410"} and st.get("url")
    ]
    if not pages and not gone:
        return
    try:
        from . import search_knowledge

        search_knowledge.record_visits(db, source, pages + gone, findings_data, commit=True)
    except Exception:  # noqa: BLE001
        db.rollback()
        logging.getLogger(__name__).warning("No se pudo anotar la base de búsqueda de %s", source.title, exc_info=True)


def scrape_source(db: Session, source: Source, triggered_by: str = "sistema") -> ScrapeLog:
    """Ejecuta el escaneo de una fuente y persiste hallazgos nuevos."""
    # Reglas de horizonte vigentes (otro proceso pudo cambiarlas en Configuracion).
    refresh_horizon_rules(db)
    log = ScrapeLog(
        source_id=source.id,
        # "ejecutando" hasta que termine: si la fuente se corta por tiempo, no queda un "ok" falso.
        status="ejecutando",
        triggered_by=triggered_by,
        started_at=datetime.now(timezone.utc),
    )
    db.add(log)
    # Se confirma ya: un flush dejaba abierta la transaccion de escritura durante
    # descargas, rastreo e IA (60-90 s) y en SQLite bloqueaba el login y la UI.
    db.commit()
    started = time.perf_counter()
    crawl = None
    steps: list[dict] = []
    from . import source_profile

    from . import scan_progress

    profile = source_profile.effective_profile(source)
    options = source_profile.load_options(db)
    context = source_profile.source_context(source, options)
    from . import access_routes as _routes

    _routes.configure_from_db(db)

    def finish_trace(*, ok: bool, items_found: int = 0, items_new: int = 0) -> None:
        from . import ai_service, scan_trace

        elapsed = int((time.perf_counter() - started) * 1000)
        extra = steps + list((crawl or {}).get("steps") or [])
        scan_trace.record(
            {
                "at": datetime.now(timezone.utc).isoformat(),
                "kind": "scan",
                "source": source.title,
                "url": source.url,
                "ok": ok,
                "status": log.status,
                "elapsed_ms": elapsed,
                "pages_visited": int((crawl or {}).get("pages_visited") or (1 if ok else 0)),
                "items_found": items_found,
                "items_new": items_new,
                "ai": ai_service.web_assist_enabled() and profile["ai"],
                "ocr": ai_service.ocr_enabled() and profile["ocr"],
                "web_search": bool((crawl or {}).get("search_results")),
                "source_level": source.source_level or "",
                "message": log.message,
                "steps": extra,
            },
            # Misma sesion: los hallazgos ya tienen la escritura abierta y una sesion
            # aparte esperaba ese candado ~15 s (busy_timeout), bloqueando a todos.
            db,
        )

    browser_urls: set[str] = set()
    from . import official_routes

    def download(url: str, action: str) -> tuple[int, str, str, bytes]:
        verb = "Accediendo a" if action == "descarga" else "Probando ruta de respaldo"
        scan_progress.stage("conectando", f"{verb} {url[:140]}")
        t0 = time.perf_counter()
        from . import access_routes

        if access_routes.is_journal_index(url):
            result = access_routes.fetch_journal_index(url)
            used_browser = False
        elif official_routes.is_official_route(url):
            result = official_routes.fetch(url)
            used_browser = False
        else:
            access_routes.set_via("directo")
            result = fetch_url(url)
            used_browser = access_routes.last_via() == "navegador"
        code, ctype = result[0], result[1]
        if code == official_routes.NO_RESULTS:
            status = "sin_resultados"
        else:
            status = "ok" if 0 < code < 400 else (f"http_{code}" if code else "sin_conexion")
        if used_browser and 0 < code < 400:
            browser_urls.add(url)
        steps.append(
            {
                "action": action,
                "url": url,
                "status": status,
                "ms": int((time.perf_counter() - t0) * 1000),
                "detail": ctype or "",
            }
        )
        route = "sitio" if action == "descarga" else access_route(source, url, profile["entry_urls"])
        if url in browser_urls and route == "sitio":
            route = "navegador"
        scan_progress.attempt(url, status, ctype or "", route=route)
        return result

    def failure_message(prefix: str) -> str:
        """Cada ruta probada y su resultado: el informe dice por que no se pudo entrar."""
        tried = []
        for step in steps:
            if step["action"] not in ("descarga", "respaldo"):
                continue
            route = "sitio" if step["action"] == "descarga" else access_route(source, step["url"], profile["entry_urls"])
            label = {"sitio": "sitio", "ruta_matriz": "ruta de la matriz", "rss_oficial": "RSS oficial", "registro_oficial": "registro oficial", "sala_prensa": "sala de prensa", "indice_pubmed": "índice de PubMed", "google_news": "Google News", "busqueda_web": "buscadores web"}.get(route, route)
            status = step["status"].replace("http_", "HTTP ").replace("sin_conexion", "sin respuesta").replace("sin_resultados", "sin resultados").replace(
                "omitida_sin_respuesta_reciente", "omitido (no respondió en una corrida reciente)"
            )
            tried.append(f"{label}: {status}")
        return f"{prefix} Rutas probadas: {'; '.join(tried)}." if tried else prefix

    try:
        landing_url = source.url
        if _recently_unreachable(source.url):
            # No respondio en una corrida reciente: esperar otra vez sus reintentos
            # (hasta 3 minutos) frenaba la vigilancia. Se va directo al respaldo.
            status_code, content_type, text, raw = 0, "", "", b""
            steps.append({"action": "descarga", "url": source.url, "status": "omitida_sin_respuesta_reciente", "ms": 0, "detail": ""})
            scan_progress.attempt(source.url, "omitida", "No respondió en una corrida reciente (12 h)", route="sitio")
        else:
            status_code, content_type, text, raw = download(source.url, "descarga")
        if not (0 < status_code < 400):
            # La URL principal fallo: se prueba la ruta de la matriz EH antes de rendirse.
            for alt in fallback_urls(source, profile["entry_urls"]):
                alt_result = download(alt, "respaldo")
                if 0 < alt_result[0] < 400 and alt_result[0] != official_routes.NO_RESULTS:
                    if status_code == 0:
                        _mark_unreachable(source.url)
                    landing_url = alt
                    status_code, content_type, text, raw = alt_result
                    break
            search_backup: list[dict] = []
            if not (0 < status_code < 400):
                # Ni el sitio ni sus canales respondieron: lo que los buscadores tienen del dominio.
                alt = search_index_url(source)
                if alt:
                    scan_progress.stage("conectando", "Probando ruta de respaldo: resultados de buscadores para el dominio")
                    t0 = time.perf_counter()
                    try:
                        from . import web_search

                        found = web_search.search_for_source(db, source, {**profile, "web_search": True}, context=context)
                        search_backup = list(found.get("results") or [])
                    except Exception as exc:  # noqa: BLE001 - el respaldo nunca tumba la corrida
                        logging.getLogger(__name__).warning("Respaldo por buscadores de %s: %s", source.title, exc)
                    feed = search_results_feed(search_backup, source.title)
                    steps.append(
                        {
                            "action": "respaldo",
                            "url": alt,
                            "status": "ok" if feed else "sin_resultados",
                            "ms": int((time.perf_counter() - t0) * 1000),
                            "detail": f"{len(search_backup)} resultado(s) del dominio",
                        }
                    )
                    scan_progress.attempt(alt, "ok" if feed else "sin_resultados", f"{len(search_backup)} resultado(s) del dominio", route="busqueda_web")
                    if feed:
                        if status_code == 0:
                            _mark_unreachable(source.url)
                        landing_url = alt
                        status_code, content_type, text, raw = 200, "application/rss+xml", feed, feed.encode("utf-8")
        if status_code == 0:
            log.status = "error"
            log.message = failure_message("No se pudo entrar a la fuente.")[:500]
            log.finished_at = datetime.now(timezone.utc)
            source.last_scraped_at = datetime.now(timezone.utc)
            finish_trace(ok=False)
            db.commit()
            db.refresh(log)
            return log
        if status_code >= 400:
            log.status = "error"
            log.message = failure_message(f"No se pudo entrar a la fuente (HTTP {status_code}).")[:500]
            log.finished_at = datetime.now(timezone.utc)
            source.last_scraped_at = datetime.now(timezone.utc)
            finish_trace(ok=False)
            db.commit()
            db.refresh(log)
            return log

        is_pdf = "pdf" in content_type or landing_url.lower().endswith(".pdf")
        via = access_route(source, landing_url, profile["entry_urls"])
        if via == "sitio" and landing_url in browser_urls:
            via = "navegador"
        if is_pdf:
            via_detail = f"Documento PDF descargado (HTTP {status_code})"
        else:
            via_detail = f"{ACCESS_VIA_LABELS.get(via, via)} · HTTP {status_code}"
        scan_progress.accessed("pdf" if is_pdf else via, status_code, via_detail)
        crawl = None
        if is_pdf or "octet-stream" in content_type or not text:
            # Documento (PDF / binario): extraer texto real con pypdf cuando sea posible.
            pdf_text = extract_pdf_text(raw) if raw else ""
            blob = f"{source.title} {source.description} {pdf_text}"
            summary = _summarize(pdf_text, 900) if pdf_text else source.description[:1000]
            findings_data = [
                {
                    "title": source.title[:590],
                    "url": landing_url,
                    "summary": summary[:1000],
                    "raw_content": (pdf_text or f"Documento {content_type or 'binario'} ({len(raw)} bytes).")[:5000],
                    "technology": source.title[:390],
                    "technology_type": _classify_type(blob),
                    "horizon": _classify_horizon(blob),
                    "phase": "",
                    "therapeutic_area": _guess_area(blob),
                    "published_date": "",
                }
            ]
            findings_data = _enrich_with_ai(
                findings_data,
                source_title=source.title,
                source_url=landing_url,
                html="",
                pdf_bytes=raw if raw else None,
                pdf_text=pdf_text,
                allow_ai=profile["ai"],
                allow_ocr=profile["ocr"],
                source_context=context,
            )
        else:
            from .ingest.pipeline_rows import is_pipeline_source

            target = source
            if landing_url != source.url:
                target = _PreviewSource(landing_url)
                target.title, target.description = source.title, source.description
            scan_progress.stage("extrayendo", "Identificando candidatos en la página principal")
            # El respaldo de Google News trae todo lo publicado en el dominio
            # (empleos, resultados financieros): solo quedan los items pertinentes.
            # El indice de la revista en PubMed se lee igual: un canal con titulos y resumenes.
            # El registro oficial ya viene filtrado (ensayos fase II-IV, decisiones de FDA):
            # se lee como canal, pero sin descartar items por palabras.
            registry = via == "registro_oficial"
            news_fallback = via in ("google_news", "indice_pubmed", "busqueda_web", "registro_oficial")
            findings_data = extract_candidates(target, text, only_relevant=news_fallback and not registry)
            # D-04: las filas de las tablas de la pagina son candidatos por si mismas.
            table_rows = [] if news_fallback else table_candidates(target, text, profile, landing_url)
            if table_rows:
                from .signal_dedup import name_key, signal_name

                in_table = {name_key(r["title"]) for r in table_rows}
                # Con la tabla leida, los titulos de la pagina sin enlace propio ("Breakthrough
                # Devices Program") son su rotulo, no un producto: quedan las filas.
                findings_data = table_rows + [
                    f
                    for f in findings_data
                    if name_key(signal_name(f)) not in in_table
                    and not _is_general_url(f.get("url") or "", landing_url, source.url)
                ]
            # Tabla de pipeline solo si la pagina trae filas reconocibles. Con la matriz
            # por enlace un fabricante tiene paginas de innovacion, portafolio o
            # noticias: sin filas se recorren como cualquier otra pagina.
            pipeline_table = is_pipeline_source(source) and any(_is_pipeline_row(c) for c in findings_data)
            crawl = None
            if news_fallback:
                # Los enlaces de Google News son redirecciones por JavaScript: no se
                # rastrean. La IA lee titulos y resumenes del canal, no su XML.
                crawl = feed_crawl(landing_url, text, only_relevant=not registry)
                # El sitio bloquea al robot, pero los buscadores lo tienen indexado:
                # los fragmentos de resultados del dominio tambien entran al corpus.
                if via == "busqueda_web":
                    # La busqueda ya se hizo para entrar: no se repite.
                    crawl["search_results"] = search_backup
                elif registry:
                    pass  # datos estructurados del registro: la busqueda web no les agrega nada
                else:
                    crawl = _add_search_snippets(db, source, profile, context, crawl)
            elif not pipeline_table and not is_news_feed_url(landing_url):
                crawl = _crawl_with_profile(db, source, landing_url, text, profile, context)
                findings_data = apply_crawled_text(findings_data, crawl)
            elif pipeline_table:
                scan_progress.note(
                    "search",
                    enabled=False,
                    reason="Fuente de pipeline: se lee la tabla del fabricante en la página principal, sin recorrido ni búsqueda web",
                )
            # D-04: tablas de las paginas visitadas (p. ej. el resumen SUR de Health Canada
            # enlaza las cuatro tablas de sometimientos). Mismo tope y misma antiguedad.
            if crawl and not news_fallback:
                crawled_rows = crawled_table_candidates(target, crawl, profile, landing_url)
                if crawled_rows:
                    table_rows = merge_table_rows(table_rows, crawled_rows, profile)
                    from .signal_dedup import name_key, signal_name

                    in_table = {name_key(r["title"]) for r in table_rows}
                    findings_data = table_rows + [
                        f for f in findings_data if not _is_table_row(f) and name_key(signal_name(f)) not in in_table
                    ]
            # Un canal de Google News sin items pertinentes no tiene nada que leer.
            if news_fallback and not (crawl or {}).get("combined"):
                findings_data = rules_gate(findings_data)
                scan_progress.note("ai", used=False, reason="El canal de respaldo no trajo ítems pertinentes: nada que leer", final=len(findings_data))
            if not news_fallback or (crawl or {}).get("combined"):
                findings_data = _enrich_with_ai(
                    findings_data,
                    source_title=source.title,
                    source_url=landing_url,
                    html=text,
                    crawl=crawl,
                    allow_ai=profile["ai"],
                    allow_ocr=profile["ocr"],
                    source_context=context,
                    ai_decides=True,
                    keep_heuristic=_structured_keeper(pipeline_table, bool(table_rows)),
                )

        scan_progress.stage(
            "guardando",
            f"Deduplicando y guardando {len(findings_data)} candidato(s)",
            items_found=len(findings_data),
        )
        new_count = 0
        relinked = 0
        new_findings: list[Finding] = []
        pipeline_parts: dict[int, tuple[str, dict]] = {}
        from .ingest.pipeline_rows import (
            ROW_PREFIX,
            compact_title,
            is_pipeline_source,
            parse_row,
            structured_summary,
        )

        # Si la vigilancia ya cerro esta fuente por tiempo, no se guarda nada mas.
        scan_progress.check_abort()
        weights = screening_weights(db)
        pipeline = is_pipeline_source(source)
        siblings = sibling_source_ids(db, source)
        # Vigencia por anos (Configuracion › Inteligencia): lo publicado fuera del rango no entra.
        from . import signal_window

        findings_data, out_of_window = signal_window.filter_items(db, source, findings_data)
        if out_of_window:
            scan_progress.note("window", dropped=out_of_window)
        # D-02: la misma senal (mismo nombre normalizado) en la misma fuente o en
        # otro enlace de la misma organizacion entra una sola vez. Lo que ya habia
        # entrado repetido se junta aqui, antes de guardar lo nuevo.
        from . import signal_dedup

        scope = [source.id, *siblings]
        dedup_state = signal_dedup.consolidate(db, scope)
        by_name: dict[str, Finding] = dedup_state["index"]
        # La URL de la senal es la de su noticia, no la del canal, y nunca un servidor
        # de pruebas. Lo ya guardado se corrige igual, salvo lo que trabajo el equipo.
        from . import link_hosts, link_resolver

        feeds = link_resolver.feeds_in(landing_url, "" if is_pdf else text, crawl)
        public_links = link_hosts.PublicLinks()
        findings_data = link_resolver.exact_urls(findings_data, feeds, public_links, landing_url)
        repaired = link_resolver.repair_stored(db, source, feeds, public_links)
        relinked += len(repaired)
        seen_now = datetime.now(timezone.utc)
        keys_this_run: set[str] = set()
        repeated = 0
        not_a_name = 0
        # D-04: tope de senales nuevas por corrida que salen de tablas (las mas recientes primero).
        table_budget = int(((profile or {}).get("table") or {}).get("max_rows") or 0) or None
        table_new = 0
        deferred = 0
        # Huellas del lote en una sola consulta (una tabla trae cientos de filas).
        known_hashes: dict[str, Finding] = {}
        batch_hashes = sorted({_hash(d["title"], d["url"]) for d in findings_data})
        for found in (
            db.query(Finding).filter(Finding.source_id.in_(scope), Finding.content_hash.in_(batch_hashes)).all()
            if batch_hashes
            else []
        ):
            current = known_hashes.get(found.content_hash)
            # Si la huella esta en la fuente y en otro enlace, se prefiere la de esta fuente.
            if current is None or (current.source_id != source.id and found.source_id == source.id):
                known_hashes[found.content_hash] = found
        from .table_reader import strip_private

        for data in findings_data:
            from_table = _is_table_row(data)
            data = strip_private(data)
            row = data["title"]
            # La huella se calcula sobre la fila original: estable entre corridas
            # aunque el titulo visible ahora sea el nombre del producto.
            content_hash = _hash(row, data["url"])
            # Mismo titulo y misma URL, en esta fuente o en otro enlace de la misma
            # organizacion: no se repite, solo se anota que se volvio a ver.
            exists = known_hashes.get(content_hash)
            if exists:
                key = signal_dedup.key_of(exists)
                if key not in keys_this_run:
                    keys_this_run.add(key)
                    signal_dedup.register_repeat(by_name.get(key, exists), seen_at=seen_now)
                repeated += 1
                continue
            old = None if pipeline or from_table else _general_url_match(db, source, landing_url, data)
            if old is not None:
                if _upgrade_general_url(db, source, landing_url, data):
                    relinked += 1
                else:
                    # La trabajo el equipo: conserva su enlace y no se duplica.
                    signal_dedup.register_repeat(old, seen_at=seen_now)
                    repeated += 1
                continue
            parsed = parse_row(row) if pipeline else None
            if parsed:
                # Fila de tabla de pipeline: cada celda a su campo; la fila queda en el crudo.
                data = {
                    **data,
                    "title": compact_title(parsed),
                    "technology": parsed["name"][:390],
                    "phase": parsed.get("phase", "")[:110],
                    "therapeutic_area": (parsed.get("indication") or data.get("therapeutic_area") or "")[:290],
                    "summary": structured_summary(parsed, source.title)[:1000],
                    "raw_content": (ROW_PREFIX + row + chr(10) + (data.get("raw_content") or ""))[:5000],
                }
            # D-03: solo entra lo que nombra un producto o una molecula, tambien si
            # lo propuso la IA. Las filas de pipeline ya traen el nombre de su celda.
            if not parsed and name_noise_reason(signal_dedup.signal_name(data), from_table=from_table):
                not_a_name += 1
                continue
            key = signal_dedup.name_key(signal_dedup.signal_name(data))
            keep = by_name.get(key) if key else None
            if keep is not None:
                # La misma senal con otra URL, otra tilde o el simbolo de marca: se
                # conserva la primera captura. Una repeticion dentro de la misma
                # corrida (otra fila del listado) solo aporta su indicacion.
                if key in keys_this_run:
                    signal_dedup.register_repeat(keep, seen_at=seen_now, area=data.get("therapeutic_area") or "", times=0)
                else:
                    keys_this_run.add(key)
                    signal_dedup.register_repeat(keep, seen_at=seen_now, area=data.get("therapeutic_area") or "")
                repeated += 1
                continue
            if from_table and table_budget is not None and table_new >= table_budget:
                deferred += 1  # entra en la proxima corrida
                continue
            if from_table:
                table_new += 1
            finding = Finding(
                source_id=source.id,
                content_hash=content_hash,
                status="nuevo",
                name_key=key,
                last_seen_at=seen_now,
                capture_count=1,
                **data,
            )
            if key:
                by_name[key] = finding
                keys_this_run.add(key)
            known_hashes[content_hash] = finding
            from . import signal_links

            # URL consultada aparte de la URL de la senal; evidencia si no hay enlace exacto.
            signal_links.annotate(finding, source, query_url=landing_url)
            finding.screening_score = compute_screening_score(
                horizon=finding.horizon,
                technology_type=finding.technology_type,
                phase=finding.phase,
                therapeutic_area=finding.therapeutic_area,
                summary=finding.summary,
                technology=finding.technology,
                title=finding.title,
                weights=weights,
            )
            db.add(finding)
            new_findings.append(finding)
            if parsed:
                pipeline_parts[id(finding)] = (row, parsed)
            new_count += 1

        # Cada senal capturada se proyecta al staging metodologico (RF03/RF04).
        if new_findings:
            db.flush()
            from .ingest.pipeline_rows import apply_pipeline_fields

            for finding in new_findings:
                tech = sync_technology_from_finding(db, finding, captured_by=triggered_by or "scraper")
                if id(finding) in pipeline_parts:
                    row, parsed = pipeline_parts[id(finding)]
                    apply_pipeline_fields(finding, tech, row, parsed, source.title)
        if new_findings or repaired:
            # RF-001: las senales sin enlace propio se buscan en la pagina ya descargada:
            # enlace exacto si la pagina lo tiene, o enlace que abre y resalta la senal.
            try:
                pages_html = {landing_url: text} if text else {}
                for page in (crawl or {}).get("pages") or []:
                    if page.get("html") and page.get("url"):
                        pages_html.setdefault(page["url"], page["html"])
                link_resolver.resolve_with_pages(db, source, [*new_findings, *repaired], pages_html)
            except Exception:  # noqa: BLE001 - ubicar la senal nunca tumba la captura
                logging.getLogger(__name__).warning("No se pudo ubicar la señal exacta en %s", source.title, exc_info=True)

        log.items_found = len(findings_data)
        log.items_new = new_count
        # Si el sitio no se pudo leer y las senales vienen de un respaldo, la
        # corrida queda parcial: la fuente en si no se consulto.
        fallback_note = ""
        if via in ("google_news", "rss_oficial", "registro_oficial", "sala_prensa", "indice_pubmed", "navegador", "busqueda_web"):
            fallback_note = f" Vía {ACCESS_VIA_LABELS[via]}."
        log.status = "ok" if findings_data and via not in ("google_news", "indice_pubmed", "busqueda_web", "registro_oficial") else "parcial"
        visited = f" {crawl.get('pages_visited', 1)} página(s) visitadas." if crawl else ""
        elapsed = int((time.perf_counter() - started) * 1000)
        relinked_note = f" {relinked} con enlace corregido a la página exacta." if relinked else ""
        dedup_note = f" {repeated} ya estaban capturados (se anotó la nueva fecha)." if repeated else ""
        if not_a_name:
            dedup_note += f" {not_a_name} sin nombre de producto o molécula no entraron."
        if dedup_state["removed"]:
            dedup_note += f" {dedup_state['removed']} repetidos de capturas anteriores se juntaron."
        if deferred:
            dedup_note += f" {deferred} filas de tabla más antiguas quedan para la próxima corrida (tope {table_budget} nuevas)."
        log.message = f"{len(findings_data)} items detectados, {new_count} nuevos.{dedup_note}{relinked_note}{visited}{fallback_note} {elapsed} ms."
        source.last_scraped_at = datetime.now(timezone.utc)
        # Primero se guardan las senales. La bitacora de paginas de busqueda y la traza
        # van despues, cada una en su propia escritura: si la base esta ocupada en ese
        # momento, se pierde una anotacion, no las senales de la fuente.
        log.finished_at = datetime.now(timezone.utc)
        db.commit()
        _note_search_pages(db, source, crawl, findings_data)
        finish_trace(ok=bool(findings_data), items_found=len(findings_data), items_new=new_count)
    except scan_progress.JobAborted:
        # Cortada por el tiempo maximo por fuente: se cierra el registro y se suelta el hilo.
        db.rollback()
        log.status = "error"
        log.message = "Tiempo máximo por fuente agotado: la vigilancia siguió con la siguiente."
        log.finished_at = datetime.now(timezone.utc)
        try:
            db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
        raise
    except httpx.HTTPError as exc:
        db.rollback()
        log.status = "error"
        log.message = f"Error de red: {exc}"[:500]
        source.last_scraped_at = datetime.now(timezone.utc)
        finish_trace(ok=False)
    except Exception as exc:  # noqa: BLE001 - se registra cualquier fallo de parseo
        # Se deshace lo que quedo a medias: con la sesion rota, anotar el error tambien fallaria.
        db.rollback()
        log.status = "error"
        log.message = f"Error inesperado: {exc}"[:500]
        source.last_scraped_at = datetime.now(timezone.utc)
        finish_trace(ok=False)

    log.finished_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(log)
    return log


class _PreviewSource:
    """Objeto ligero compatible con extract_candidates para previsualizaciones."""

    def __init__(self, url: str):
        self.url = url
        self.title = ""
        self.description = ""


def is_internal_url(url: str) -> bool:
    """True si el host resuelve a una red interna (loopback, privada o enlace local).

    La vista previa hace que el servidor visite la URL que escribe el usuario: sin
    este control serviria para sondear la red interna del instituto (SSRF).
    """
    import ipaddress
    import socket
    from urllib.parse import urlsplit

    host = (urlsplit(url).hostname or "").strip("[]")
    if not host:
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return True
    return False


def preview_url(url: str) -> dict:
    """Previsualiza que informacion se extraeria de un enlace, sin persistir nada."""
    result: dict = {
        "ok": False,
        "url": url,
        "content_type": "",
        "title": "",
        "description": "",
        "main_text": "",
        "candidates": [],
        "candidates_count": 0,
        "pages_visited": 0,
        "message": "",
    }
    started = time.perf_counter()
    if not url or not url.lower().startswith(("http://", "https://")):
        result["message"] = "URL inválida. Debe iniciar con http:// o https://"
        return result
    from .config import settings

    if getattr(settings, "is_production", False) and is_internal_url(url):
        result["message"] = "Por seguridad no se previsualizan direcciones de la red interna."
        return result
    try:
        status_code, content_type, text, raw = fetch_url(url)
        result["content_type"] = content_type
        if status_code == 0:
            result["message"] = "No se pudo conectar con el enlace tras los reintentos."
            return result
        if status_code >= 400:
            result["message"] = f"El servidor respondió HTTP {status_code}."
            return result

        is_pdf = "pdf" in content_type or url.lower().endswith(".pdf")
        if is_pdf or "octet-stream" in content_type or not text:
            pdf_text = extract_pdf_text(raw) if raw else ""
            if pdf_text:
                result.update(
                    ok=True,
                    title="Documento PDF",
                    description=_summarize(pdf_text, 400),
                    main_text=pdf_text[:2500],
                    candidates_count=1,
                    pages_visited=1,
                    message=f"PDF procesado ({len(raw)} bytes). Se creará 1 hallazgo con el resumen del documento.",
                )
            else:
                result["message"] = "Documento binario/PDF sin texto extraíble."
            return result

        soup = BeautifulSoup(text, "lxml")
        title = _clean(soup.title.get_text()) if soup.title else ""
        main_text = extract_main_text(text, url)
        src = _PreviewSource(url)
        cands = extract_candidates(src, text)
        table_rows = table_candidates(src, text, None, url)
        if table_rows:
            cands = table_rows + cands
        crawl = crawl_site(url, html=text)
        cands = apply_crawled_text(cands, crawl)
        from .ingest.pipeline_rows import is_pipeline_source

        cands = _enrich_with_ai(
            cands,
            source_title=title or url,
            source_url=url,
            html=text,
            crawl=crawl,
            ai_decides=True,
            keep_heuristic=_structured_keeper(is_pipeline_source(src), bool(table_rows)),
        )
        sample = [
            {
                "title": c["title"],
                "technology_type": c["technology_type"],
                "horizon": c["horizon"],
            }
            for c in cands[:12]
        ]
        visited = crawl.get("pages_visited") or 1
        result.update(
            ok=True,
            title=title,
            description=_summarize(main_text, 400) if main_text else "",
            main_text=(crawl.get("combined") or main_text or "")[:2500],
            candidates=sample,
            candidates_count=len(cands),
            pages_visited=visited,
            message=(
                f"Se visitaron {visited} página(s) y se detectaron {len(cands)} hallazgos potenciales."
            ),
        )
        try:
            from . import ai_service, scan_trace

            scan_trace.record(
                {
                    "kind": "preview",
                    "source": title or url,
                    "url": url,
                    "ok": True,
                    "status": "ok",
                    "elapsed_ms": int((time.perf_counter() - started) * 1000),
                    "pages_visited": visited,
                    "items_found": len(cands),
                    "ai": ai_service.web_assist_enabled(),
                    "ocr": ai_service.ocr_enabled(),
                    "message": result["message"],
                    "steps": crawl.get("steps") or [],
                }
            )
        except Exception:  # noqa: BLE001
            pass
        return result
    except httpx.HTTPError as exc:
        result["message"] = f"Error de red: {exc}"[:300]
        return result
    except Exception as exc:  # noqa: BLE001
        result["message"] = f"Error al procesar: {exc}"[:300]
        return result
