"""Busqueda web impulsada por IA dentro del dominio de cada fuente.

Cuando el listado de una fuente no expone un documento (o el sitio exige
JavaScript), un buscador web suele tenerlo indexado. Para cada fuente:

1. la IA redacta consultas `site:<dominio> <termino>` con el contexto de la
   matriz EH (que consultar, tipos de tecnologia, terminos de la hoja
   "Criterios de busqueda"); sin IA se arman por reglas;
2. los motores se prueban en cascada (Yahoo, DuckDuckGo, DuckDuckGo Lite,
   Bing y, si se configuran, Brave API o un SearXNG propio). Un motor que
   responde con bloqueo o limite de cuota queda en enfriamiento N minutos;
3. solo se conservan resultados del dominio de la fuente (parametrizable) y
   el rastreador los visita como paginas "busqueda".

Nunca lanza: un buscador caido deja la traza y el escaneo continua.
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from datetime import date
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
from bs4 import BeautifulSoup

from . import source_profile

_cooldown: dict[str, float] = {}
_lock = threading.Lock()
MAX_QUERY_CHARS = 220


class EngineBlocked(Exception):
    """El motor respondio con bloqueo, desafio o limite de cuota."""


def _headers() -> dict:
    from .scraper import BROWSER_HEADERS

    return dict(BROWSER_HEADERS)


def host_of(url: str) -> str:
    return (urlsplit(url or "").hostname or "").lower().removeprefix("www.")


def in_domain(url: str, domain: str) -> bool:
    host = host_of(url)
    domain = (domain or "").lower().removeprefix("www.")
    return bool(host and domain and (host == domain or host.endswith("." + domain)))


def cooldown_status() -> dict[str, int]:
    """Segundos de enfriamiento restantes por motor."""
    now = time.time()
    with _lock:
        return {k: int(v - now) for k, v in _cooldown.items() if v > now}


_strikes: dict[str, int] = {}


# Bloqueos seguidos (sin un solo acierto) tras los que el motor se da por
# inalcanzable desde este servidor y la pausa pasa a ser larga. Desde la nube los
# motores gratuitos bloquean siempre: reintentarlos cada pocos minutos solo le
# quitaba tiempo a cada fuente.
LONG_COOLDOWN_STRIKES = 4
LONG_COOLDOWN_MINUTES = 180
# Fallos de red seguidos (tiempo agotado, conexion rechazada) que pausan el motor:
# antes no contaban y cada consulta volvia a esperar el tiempo maximo completo.
ERROR_STRIKES = 2
_errors: dict[str, int] = {}


def _cool(engine: str, minutes: int) -> None:
    """Pausa el motor. Escalonada: 2, 4, 8... minutos hasta el tope configurado.

    Tras `LONG_COOLDOWN_STRIKES` bloqueos seguidos la pausa es larga.
    """
    with _lock:
        strikes = _strikes.get(engine, 0) + 1
        _strikes[engine] = strikes
        wait = min(max(1, minutes), 2 ** strikes)
        if strikes > LONG_COOLDOWN_STRIKES:
            wait = max(wait, LONG_COOLDOWN_MINUTES)
        _cooldown[engine] = time.time() + wait * 60


def _network_error(engine: str, minutes: int) -> None:
    """Cuenta un fallo de red; al segundo seguido el motor entra en pausa."""
    with _lock:
        count = _errors.get(engine, 0) + 1
        _errors[engine] = count
    if count >= ERROR_STRIKES:
        with _lock:
            _errors.pop(engine, None)
        _cool(engine, minutes)


def _clear_strikes(engine: str) -> None:
    with _lock:
        _strikes.pop(engine, None)
        _errors.pop(engine, None)


def available_engines(cfg: dict, brave_key: str = "") -> list[str]:
    """Motores que se pueden consultar ahora: configurados y fuera de pausa."""
    out: list[str] = []
    for engine in cfg.get("engines") or source_profile.DEFAULT_SEARCH["engines"]:
        if engine == "brave_api" and not brave_key:
            continue
        if engine == "searxng" and not (cfg.get("searxng_url") or "").strip():
            continue
        if _is_cooling(engine):
            continue
        out.append(engine)
    return out


def _is_cooling(engine: str) -> bool:
    with _lock:
        return _cooldown.get(engine, 0) > time.time()


def reset_cooldowns() -> None:
    with _lock:
        _cooldown.clear()
        _strikes.clear()
        _errors.clear()


# --------------------------------------------------------------------------- #
#  Motores
# --------------------------------------------------------------------------- #
def _ssl():
    from .ingest.base import shared_ssl_context

    return shared_ssl_context()


def _fetch(url: str, *, params: dict, timeout: float, method: str = "GET", headers: dict | None = None) -> httpx.Response:
    cfg = httpx.Timeout(timeout, connect=min(10.0, timeout))
    with httpx.Client(follow_redirects=True, timeout=cfg, headers=headers or _headers(), verify=_ssl()) as client:
        if method == "POST":
            resp = client.post(url, data=params)
        else:
            resp = client.get(url, params=params)
    if resp.status_code in {202, 403, 429, 500, 502, 503} or resp.status_code >= 400:
        raise EngineBlocked(f"HTTP {resp.status_code}")
    return resp


def _text(el) -> str:
    return re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip() if el is not None else ""


def _unwrap_yahoo(href: str) -> str:
    match = re.search(r"/RU=([^/]+)/R[KS]=", href or "")
    return unquote(match.group(1)) if match else href


def _unwrap_ddg(href: str) -> str:
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parts = urlsplit(href)
    if "duckduckgo.com" in (parts.netloc or "") and parts.path.startswith("/l/"):
        target = parse_qs(parts.query).get("uddg", [""])[0]
        return unquote(target) if target else ""
    return href


def _unwrap_bing(href: str) -> str:
    parts = urlsplit(href or "")
    if "bing.com" not in (parts.netloc or "") or not parts.path.startswith("/ck/"):
        return href
    token = parse_qs(parts.query).get("u", [""])[0]
    if token.startswith("a1"):
        token = token[2:]
        try:
            return base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode("utf-8", "replace")
        except (ValueError, UnicodeDecodeError):
            return ""
    return ""


def _yahoo_title(anchor) -> str:
    """El h3 de Yahoo mezcla la miga (dominio > ruta) con el titulo: se quita la miga."""
    if anchor is None:
        return ""
    if anchor.get("aria-label"):
        return anchor["aria-label"].strip()
    clone = BeautifulSoup(str(anchor), "html.parser")
    for el in clone.find_all(["span", "div"]):
        txt = el.get_text(" ", strip=True)
        if "›" in txt or txt.startswith(("http://", "https://")) or re.fullmatch(r"[\w.-]+\.[a-z]{2,}", txt or ""):
            el.decompose()
    return _text(clone) or _text(anchor)


def parse_yahoo(html: str) -> list[dict]:
    soup = BeautifulSoup(html or "", "html.parser")
    out: list[dict] = []
    for block in soup.select("div.algo"):
        anchor = block.select_one("h3 a") or block.select_one("a[href]")
        if anchor is None:
            continue
        url = _unwrap_yahoo(anchor.get("href", ""))
        snippet = _text(block.select_one(".compText") or block.select_one("p"))
        out.append({"url": url, "title": _yahoo_title(anchor), "snippet": snippet})
    return out


def parse_ddg(html: str) -> list[dict]:
    soup = BeautifulSoup(html or "", "html.parser")
    if soup.select_one(".anomaly-modal__modal") or "anomaly-modal" in (html or "")[:20000]:
        raise EngineBlocked("desafio anti-bot")
    out: list[dict] = []
    for block in soup.select("div.result"):
        anchor = block.select_one("a.result__a")
        if anchor is None:
            continue
        out.append(
            {
                "url": _unwrap_ddg(anchor.get("href", "")),
                "title": _text(anchor),
                "snippet": _text(block.select_one(".result__snippet")),
            }
        )
    return out


def parse_ddg_lite(html: str) -> list[dict]:
    soup = BeautifulSoup(html or "", "html.parser")
    if "anomaly-modal" in (html or "")[:20000]:
        raise EngineBlocked("desafio anti-bot")
    links = soup.select("a.result-link")
    snippets = soup.select("td.result-snippet")
    out: list[dict] = []
    for idx, anchor in enumerate(links):
        out.append(
            {
                "url": _unwrap_ddg(anchor.get("href", "")),
                "title": _text(anchor),
                "snippet": _text(snippets[idx]) if idx < len(snippets) else "",
            }
        )
    return out


def parse_bing(html: str) -> list[dict]:
    soup = BeautifulSoup(html or "", "html.parser")
    out: list[dict] = []
    for block in soup.select("li.b_algo"):
        anchor = block.select_one("h2 a")
        if anchor is None:
            continue
        out.append(
            {
                "url": _unwrap_bing(anchor.get("href", "")),
                "title": _text(anchor),
                "snippet": _text(block.select_one(".b_caption p") or block.select_one("p")),
            }
        )
    return out


# Ritmo minimo entre consultas al mismo motor, compartido por todos los carriles
# del worker: tres fuentes en paralelo disparaban Yahoo hasta bloquearlo y la
# busqueda quedaba en pausa el resto de la corrida.
ENGINE_MIN_INTERVAL_S = 3.0
_last_call: dict[str, float] = {}
_pace_lock = threading.Lock()


def _pace(engine: str, interval: float) -> None:
    if interval <= 0:
        return
    with _pace_lock:
        now = time.monotonic()
        wait = _last_call.get(engine, 0.0) + interval - now
        _last_call[engine] = max(now, _last_call.get(engine, 0.0) + interval)
    if wait > 0:
        time.sleep(wait)


def _engine_call(engine: str, query: str, *, cfg: dict, brave_key: str) -> list[dict]:
    timeout = float(cfg.get("timeout") or 15)
    count = int(cfg.get("max_results") or 6)
    if engine == "yahoo":
        return parse_yahoo(_fetch("https://search.yahoo.com/search", params={"p": query}, timeout=timeout).text)
    if engine == "duckduckgo":
        return parse_ddg(_fetch("https://html.duckduckgo.com/html/", params={"q": query}, timeout=timeout).text)
    if engine == "duckduckgo_lite":
        return parse_ddg_lite(
            _fetch("https://lite.duckduckgo.com/lite/", params={"q": query}, timeout=timeout, method="POST").text
        )
    if engine == "bing":
        # Con Accept-Language es-CO, Bing ignora "site:" y devuelve portadas ajenas;
        # pedido en en-US respeta el operador.
        params = {"q": query, "setlang": "en-US", "cc": "US", "form": "QBLH"}
        return parse_bing(_fetch("https://www.bing.com/search", params=params, timeout=timeout).text)
    if engine == "brave_api":
        if not brave_key:
            raise EngineBlocked("sin llave configurada")
        resp = _fetch(
            "https://api.search.brave.com/res/v1/web/search",
            params={"q": query, "count": min(20, count)},
            timeout=timeout,
            headers={"Accept": "application/json", "X-Subscription-Token": brave_key},
        )
        rows = ((resp.json() or {}).get("web") or {}).get("results") or []
        return [{"url": r.get("url", ""), "title": r.get("title", ""), "snippet": r.get("description", "")} for r in rows]
    if engine == "searxng":
        base = (cfg.get("searxng_url") or "").rstrip("/")
        if not base:
            raise EngineBlocked("sin URL configurada")
        resp = _fetch(f"{base}/search", params={"q": query, "format": "json"}, timeout=timeout)
        rows = (resp.json() or {}).get("results") or []
        return [{"url": r.get("url", ""), "title": r.get("title", ""), "snippet": r.get("content", "")} for r in rows]
    raise EngineBlocked("motor desconocido")


def search(query: str, *, cfg: dict, brave_key: str = "", domain: str = "") -> dict:
    """Ejecuta una consulta probando los motores en cascada. Nunca lanza.

    Con `domain`, un motor solo cuenta como exito si trae resultados de ese
    dominio: Bing suele ignorar `site:` y devolver portadas ajenas, y antes eso
    cortaba la cascada con cero resultados utiles.
    """
    attempts: list[dict] = []
    fallback: dict | None = None
    for engine in cfg.get("engines") or source_profile.DEFAULT_SEARCH["engines"]:
        if _is_cooling(engine):
            attempts.append({"engine": engine, "status": "enfriamiento", "ms": 0, "detail": "motor en pausa tras un bloqueo"})
            continue
        _pace(engine, float(cfg.get("engine_min_interval_s", ENGINE_MIN_INTERVAL_S) or 0))
        started = time.perf_counter()
        try:
            rows = _engine_call(engine, query, cfg=cfg, brave_key=brave_key)
        except EngineBlocked as exc:
            if engine not in {"brave_api", "searxng"} or "HTTP" in str(exc):
                _cool(engine, int(cfg.get("cooldown_minutes") or 20))
            attempts.append({"engine": engine, "status": "bloqueado", "ms": _ms(started), "detail": str(exc)[:120]})
            continue
        except (httpx.HTTPError, ValueError) as exc:
            if isinstance(exc, httpx.HTTPError):
                _network_error(engine, int(cfg.get("cooldown_minutes") or 20))
            attempts.append({"engine": engine, "status": "error", "ms": _ms(started), "detail": type(exc).__name__})
            continue
        except Exception as exc:  # noqa: BLE001
            attempts.append({"engine": engine, "status": "error", "ms": _ms(started), "detail": str(exc)[:120]})
            continue
        clean = [r for r in rows if (r.get("url") or "").lower().startswith(("http://", "https://"))]
        useful = [r for r in clean if in_domain(r["url"], domain)] if domain else clean
        if clean and not useful:
            attempts.append(
                {"engine": engine, "status": "fuera_de_dominio", "ms": _ms(started),
                 "detail": f"{len(clean)} resultado(s), ninguno de {domain}"}
            )
            fallback = fallback or {"engine": engine, "results": clean}
            continue
        _clear_strikes(engine)
        if not clean:
            # Respondio sin filas: no es un exito, se prueba el siguiente motor.
            attempts.append({"engine": engine, "status": "sin_resultados", "ms": _ms(started), "detail": "0 resultado(s)"})
            continue
        attempts.append({"engine": engine, "status": "ok", "ms": _ms(started), "detail": f"{len(useful)} resultado(s)"})
        if useful:
            return {"engine": engine, "results": clean, "attempts": attempts}
    if fallback:
        return {**fallback, "attempts": attempts}
    return {"engine": "", "results": [], "attempts": attempts}


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


# --------------------------------------------------------------------------- #
#  Consultas
# --------------------------------------------------------------------------- #
def search_domain(source, profile: dict) -> str:
    return (profile.get("search_domain") or host_of(getattr(source, "url", "") or "")).strip()


def term_pool(source, profile: dict, cfg: dict) -> list[str]:
    """Terminos candidatos: propios de la fuente, por tipo de tecnologia y genericos."""
    techs = {t.upper() for t in (getattr(source, "tech_types", None) or [])}
    if "MT" in techs or not techs:
        techs |= {"MED", "DM", "BIOM", "IA", "SD", "MT"}
    pool: list[str] = list(profile.get("search_terms") or [])
    from .source_profile import active_terms_by_category

    # RF-006: solo las categorias activas en Configuracion entran a la busqueda.
    for cat in active_terms_by_category(cfg):
        if (cat.get("tech_type") or "MT").upper() in techs:
            pool.extend(cat.get("terms") or [])
    pool.extend(cfg.get("generic_terms") or [])
    seen: set[str] = set()
    out: list[str] = []
    for term in pool:
        key = term.strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append(term.strip())
    return out


def rule_queries(source, profile: dict, cfg: dict, *, today: date | None = None) -> list[str]:
    """Consultas sin IA. Los terminos rotan por dia para cubrir el abanico entre corridas."""
    domain = search_domain(source, profile)
    if not domain:
        return []
    n = int(cfg.get("max_queries") or 3)
    own = list(profile.get("search_terms") or [])
    pool = term_pool(source, profile, cfg)
    rest = [t for t in pool if t not in own]
    if rest:
        offset = (today or date.today()).toordinal() % len(rest)
        rest = rest[offset:] + rest[:offset]
    terms = (own + rest)[:n] or ["horizon scanning"]
    queries = [f"site:{domain} {t}" for t in terms]
    if cfg.get("prefer_documents") and queries:
        queries[-1] = f"site:{domain} {terms[0]} filetype:pdf"
    return list(dict.fromkeys(queries))


MAX_QUERY_WORDS = 7


def _first_alternative(match: re.Match) -> str:
    return re.split(r"\s+OR\s+", match.group(1), maxsplit=1)[0]


def simplify_query(text: str) -> str:
    """Consulta que un buscador HTML si responde.

    La IA redactaba consultas booleanas largas ("(a OR b OR c) (d OR e)") y
    Yahoo/Bing devolvian cero filas. Se deja la primera alternativa de cada grupo,
    sin parentesis ni OR, y a lo sumo `MAX_QUERY_WORDS` palabras.
    """
    q = re.sub(r"\s+", " ", str(text or "")).strip()
    for _ in range(3):
        q = re.sub(r"\(([^()]*)\)", _first_alternative, q)
    q = re.split(r"\s+OR\s+", q, maxsplit=1)[0]
    q = q.replace("(", " ").replace(")", " ")
    filetype = " filetype:pdf" if re.search(r"\bfiletype:pdf\b", q, re.I) else ""
    q = re.sub(r"\b(filetype|inurl|intitle):\S+", "", q, flags=re.I)
    words = [w for w in q.split() if w.strip('"')]
    return (" ".join(words[:MAX_QUERY_WORDS]).strip() + filetype).strip()


def _sanitize_query(text: str, domain: str) -> str:
    q = re.sub(r"\s+", " ", str(text or "")).strip().strip('"')
    q = re.sub(r"\bsite:\S+", "", q).strip()
    q = simplify_query(q)
    if not q:
        return ""
    return f"site:{domain} {q}"[:MAX_QUERY_CHARS]


def ai_queries(source, profile: dict, cfg: dict, context: str = "") -> list[str]:
    """La IA propone consultas dentro del dominio. Lista vacia si no hay IA o falla."""
    from . import ai_service

    if not cfg.get("ai_queries") or not ai_service.web_assist_enabled():
        return []
    domain = search_domain(source, profile)
    if not domain:
        return []
    n = int(cfg.get("max_queries") or 3)
    terms = term_pool(source, profile, cfg)[:24]
    prompt = (
        f"Fuente de escaneo de horizonte: {getattr(source, 'title', '')}\n"
        f"Dominio: {domain}\n"
        f"{context}\n"
        f"Terminos sugeridos por el IETS: {', '.join(terms)}\n\n"
        f"Redacta hasta {n} consultas para un buscador web que encuentren, DENTRO de {domain}, "
        "paginas o documentos (PDF, informes, fichas, listados de aprobacion, ensayos) sobre "
        "tecnologias sanitarias nuevas o emergentes. Usa el idioma del sitio. "
        f"Cada consulta empieza con site:{domain} seguida de 2 a 5 palabras clave. "
        "No uses OR, parentesis ni frases largas entre comillas: los buscadores devuelven cero resultados. "
        "Puedes usar filetype:pdf en una sola consulta. Responde SOLO un JSON array de strings."
    )
    try:
        text, _model = ai_service.generate(
            prompt,
            system="Eres un documentalista experto en busqueda web avanzada para vigilancia tecnologica en salud.",
            temperature=0.3,
            max_tokens=400,
            timeout=40,
            purpose="scan",
        )
    except Exception:  # noqa: BLE001
        return []
    match = re.search(r"\[[\s\S]*?\]", text or "")
    if not match:
        return []
    try:
        items = json.loads(match.group(0))
    except ValueError:
        return []
    out: list[str] = []
    for item in items if isinstance(items, list) else []:
        q = _sanitize_query(item, domain)
        if q and q not in out:
            out.append(q)
        if len(out) >= n:
            break
    return out


def search_for_source(db, source, profile: dict | None = None, *, context: str = "") -> dict:
    """Busqueda web completa de una fuente: consultas, resultados filtrados y traza.

    Primero mira la base de conocimiento (`search_knowledge`): si ya tiene paginas
    recientes del dominio, no se consulta ningun buscador. La busqueda en vivo
    solo corre si hay un motor fuera de pausa, y lo que encuentra queda guardado
    en la base para las corridas siguientes y para todos los ciclos.
    """
    from . import scan_progress, search_knowledge

    cfg = source_profile.load_search(db)
    profile = profile or source_profile.effective_profile(source)
    out = {
        "enabled": False, "domain": "", "queries": [], "query_origin": "", "results": [], "steps": [],
        "from_knowledge": 0, "live": False,
    }

    if not cfg.get("enabled"):
        out["steps"].append({"action": "busqueda", "url": "", "status": "omitido", "ms": 0, "detail": "Búsqueda web apagada en Parámetros de fuentes"})
        scan_progress.note("search", enabled=False, reason="Búsqueda web apagada en Parámetros de fuentes")
        return out
    if not profile.get("web_search"):
        out["steps"].append({"action": "busqueda", "url": "", "status": "omitido", "ms": 0, "detail": "Búsqueda web apagada en el flujo de esta fuente"})
        scan_progress.note("search", enabled=False, reason="Búsqueda web apagada en el flujo de esta fuente")
        return out
    domain = search_domain(source, profile)
    out.update({"enabled": True, "domain": domain})
    if not domain:
        out["steps"].append({"action": "busqueda", "url": "", "status": "omitido", "ms": 0, "detail": "La fuente no tiene dominio"})
        return out

    started = time.perf_counter()
    limit = int(cfg.get("max_results") or 6)
    known = {(getattr(source, "url", "") or "").rstrip("/")} | {u.rstrip("/") for u in profile.get("entry_urls") or []}
    brave_key = source_profile.brave_api_key(db)

    # 1. Lo que ya se sabe de este dominio.
    use_kb = search_knowledge.enabled(cfg)
    kb: list[dict] = []
    recent = False
    if use_kb:
        try:
            kb = search_knowledge.pages_for(db, source, domain, limit=limit, exclude=known)
            recent = search_knowledge.searched_recently(db, domain, int(cfg.get("knowledge_fresh_days") or 30))
        except Exception:  # noqa: BLE001 - la base de conocimiento nunca tumba el escaneo
            kb = []

    # 2. Busqueda en vivo: solo si hace falta y hay a quien preguntar.
    engines = available_engines(cfg, brave_key)
    live_results: list[dict] = []
    # Alguien contesto (un buscador o el mapa del sitio): la busqueda de este dominio
    # queda hecha y no se repite hasta que venza el plazo. Si todos bloquearon, no.
    answered = False
    tried: list[str] = []
    origin = ""
    queries: list[str] = []
    if recent:
        skip_reason = "este dominio ya se buscó hace poco y lo encontrado está en la base de conocimiento"
    elif not engines:
        skip_reason = "los buscadores están en pausa por bloqueo y no hay un motor con llave"
    else:
        skip_reason = ""
    if not skip_reason:
        out["live"] = True
        scan_progress.stage("buscando", f"Redactando consultas de búsqueda para {domain}")
        queries = ai_queries(source, profile, cfg, context=context)
        origin = "ia" if queries else "reglas"
        if not queries:
            queries = rule_queries(source, profile, cfg)
        out["steps"].append(
            {"action": "busqueda", "url": domain, "status": "ok", "ms": _ms(started), "detail": f"{len(queries)} consulta(s) redactadas por {'la IA' if origin == 'ia' else 'reglas'}"}
        )
        budget = float(cfg.get("time_budget_s") or 45)
        seen: set[str] = set()
        pause = int(cfg.get("pause_ms") or 0) / 1000.0
        search_started = time.perf_counter()
        for idx, query in enumerate(queries):
            if len(live_results) >= limit:
                break
            # Un motor bloqueado no se arregla en la consulta siguiente: sin motores
            # disponibles o agotado el tiempo de busqueda, se sigue con lo que hay.
            if idx and (not available_engines(cfg, brave_key) or time.perf_counter() - search_started > budget):
                out["steps"].append(
                    {"action": "busqueda", "url": query, "status": "omitido", "ms": 0,
                     "detail": "Sin motores disponibles o tiempo de búsqueda agotado: se omiten las consultas restantes"}
                )
                break
            if idx and pause:
                time.sleep(pause)
            t0 = time.perf_counter()
            scan_progress.stage("buscando", f"Consulta {idx + 1}/{len(queries)}: {query[:120]}")
            res = search(query, cfg=cfg, brave_key=brave_key, domain=domain if cfg.get("same_domain_only") else "")
            kept = 0
            for row in res["results"]:
                url = (row.get("url") or "").split("#")[0]
                key = url.rstrip("/")
                if not url or key in seen or key in known:
                    continue
                if cfg.get("same_domain_only") and not in_domain(url, domain):
                    continue
                seen.add(key)
                live_results.append(
                    {
                        "url": url,
                        "title": (row.get("title") or "")[:300],
                        "snippet": (row.get("snippet") or "")[:500],
                        "query": query,
                        "engine": res["engine"],
                    }
                )
                kept += 1
                if len(live_results) >= limit:
                    break
            if any(a["status"] in {"ok", "sin_resultados", "fuera_de_dominio"} for a in res["attempts"]):
                answered = True
            attempts = ", ".join(f"{a['engine']}:{a['status']}" for a in res["attempts"]) or "sin motores"
            tried.append(attempts)
            out["steps"].append(
                {
                    "action": "busqueda",
                    "url": query,
                    "status": "ok" if kept else ("sin_resultados" if res["engine"] else "sin_motor"),
                    "ms": _ms(t0),
                    "detail": f"{kept} resultado(s) del dominio · {attempts}",
                }
            )
    else:
        out["steps"].append(
            {"action": "busqueda", "url": domain, "status": "omitido", "ms": 0,
             "detail": f"No se consultó ningún buscador: {skip_reason}"}
        )

    # 2b. Respaldo sin buscadores: el mapa del sitio de la propia fuente. Corre
    # cuando los buscadores no alcanzaron (bloqueados, en pausa o sin resultados).
    if cfg.get("sitemap_fallback", True) and not recent and len(live_results) < limit:
        from . import sitemap_search

        scan_progress.stage("buscando", f"Leyendo el mapa del sitio de {domain}")
        words = sitemap_search.query_words(
            queries or rule_queries(source, profile, cfg),
            list(profile.get("search_terms") or []) + list(profile.get("follow_keywords") or []),
        )
        try:
            found = sitemap_search.discover(
                domain, words, limit=limit - len(live_results),
                timeout=float(cfg.get("timeout") or 15), base_url=getattr(source, "url", "") or "",
            )
        except Exception as exc:  # noqa: BLE001
            found = {"results": [], "detail": type(exc).__name__, "ms": 0}
        have = {r["url"].rstrip("/") for r in live_results} | known
        added = 0
        for row in found["results"]:
            url = (row.get("url") or "").split("#")[0]
            if not url or url.rstrip("/") in have or not in_domain(url, domain):
                continue
            have.add(url.rstrip("/"))
            live_results.append({**row, "url": url, "query": f"mapa del sitio de {domain}", "engine": "sitemap"})
            added += 1
        out["live"] = answered = True
        tried.append(f"sitemap:{'ok' if added else 'sin_resultados'}")
        out["steps"].append(
            {"action": "busqueda", "url": f"mapa del sitio de {domain}", "status": "ok" if added else "sin_resultados",
             "ms": int(found.get("ms") or 0), "detail": f"{added} página(s) del mapa del sitio · {found.get('detail') or ''}"}
        )

    if use_kb and answered:
        try:
            if live_results:
                search_knowledge.remember(db, source, domain, live_results, commit=False)
            # Se busco (con o sin resultados): no se repite hasta que venza el plazo.
            search_knowledge.mark_searched(db, domain, commit=False)
            db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
    out["queries"], out["query_origin"] = queries, origin

    # 3. Se juntan: primero las paginas que ya dieron senales, luego lo nuevo, luego el resto.
    merged: list[dict] = []
    keys: set[str] = set()
    for row in [r for r in kb if r.get("signals")] + live_results + [r for r in kb if not r.get("signals")]:
        key = search_knowledge.url_hash(row["url"])
        if key in keys:
            continue
        keys.add(key)
        merged.append({k: v for k, v in row.items() if k != "signals"})
        if len(merged) >= limit:
            break
    out["results"] = merged
    out["from_knowledge"] = sum(1 for r in merged if r.get("engine") == search_knowledge.ENGINE_LABEL)
    if kb:
        out["steps"].append(
            {"action": "busqueda", "url": domain, "status": "ok", "ms": 0,
             "detail": f"{out['from_knowledge']} página(s) tomadas de la base de conocimiento de búsqueda"}
        )
    elif skip_reason:
        out["steps"].append(
            {"action": "busqueda", "url": domain, "status": "sin_resultados", "ms": 0,
             "detail": "La base de conocimiento no tiene páginas de este dominio"}
        )

    if cfg.get("prefer_documents"):
        out["results"].sort(key=lambda r: 0 if is_document_url(r["url"]) else 1)
    engines_used = sorted({r["engine"] for r in out["results"] if r.get("engine")})
    scan_progress.note(
        "search",
        enabled=True,
        domain=domain,
        query_origin=origin,
        queries=queries[:8],
        results=len(out["results"]),
        from_knowledge=out["from_knowledge"],
        live=out["live"],
        skipped=skip_reason,
        engines=engines_used,
        engine_attempts=tried[:8],
        urls=[r["url"] for r in out["results"][:8]],
    )
    return out


_DOC_RE = re.compile(r"\.(pdf|docx?|xlsx?|pptx?)(\?|$)|/(pdf|download|publication|report|document)s?/", re.I)


def is_document_url(url: str) -> bool:
    return bool(_DOC_RE.search(url or ""))
