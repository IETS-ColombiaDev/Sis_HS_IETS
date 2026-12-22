"""Contrato comun de los conectores de ingesta (RF01).

Un conector traduce lo que publica una fuente externa al esquema canonico del
sistema. No sabe nada de la base de datos ni de la cola: recibe parametros,
devuelve registros y deja el crudo intacto. Eso permite reprocesar un cambio de
mapeo sin volver a consultar la fuente, que es lo que exige el RF03.
"""
from __future__ import annotations

import hashlib
import logging
import random
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime

import httpx

log = logging.getLogger(__name__)

# Contacto declarado en las peticiones, como piden los terminos de uso de
# openFDA y de las E-Utilities del NCBI.
CONTACT = "escaneo.horizonte@iets.org.co"
USER_AGENT = f"IETS-HorizonScanning/4.0 (+https://www.iets.org.co; {CONTACT})"
# User-Agent honesto del escaner (PR #92). Con el de navegador, el cortafuegos de
# canada.ca deja la peticion colgada; las descargas de tablas y archivos usan este.
HONEST_UA = "iets-horizon-scanning/1.0"


# --------------------------------------------------------------------------- #
#  TLS: servidores que no envian el certificado intermedio
# --------------------------------------------------------------------------- #
# Algunos portales publicos (p. ej. PCORI) sirven solo el certificado hoja. Los
# navegadores completan la cadena con la URL "CA Issuers" del propio certificado
# (AIA); httpx no. Aqui se hace lo mismo: se descarga ese intermedio y se valida
# la cadena completa contra las raices de certifi. La verificacion nunca se apaga.
_intermediates: dict[str, object] = {}
_aia_tried: set[str] = set()


def _host(url: str) -> str:
    from urllib.parse import urlsplit

    return (urlsplit(url).hostname or "").lower()


_ssl_context = None
_transports: dict[int, httpx.HTTPTransport] = {}
_transport_lock = threading.Lock()


def shared_ssl_context():
    """Contexto TLS unico del proceso (raices de certifi), creado una sola vez.

    httpx crea uno nuevo por cliente y cargar las raices cuesta ~0,2 s de CPU: con
    un cliente por descarga era la mitad de la CPU de la vigilancia (en Render, con
    0,1 CPU, unos 2 s por pagina). Un SSLContext se puede compartir entre hilos.
    """
    global _ssl_context
    if _ssl_context is None:
        with _transport_lock:
            if _ssl_context is None:
                import ssl

                import certifi

                _ssl_context = ssl.create_default_context(cafile=certifi.where())
    return _ssl_context


def _shared_transport(verify) -> httpx.HTTPTransport:
    """Pool de conexiones compartido: reutiliza TCP + TLS entre paginas del mismo sitio."""
    key = id(verify)
    transport = _transports.get(key)
    if transport is None:
        with _transport_lock:
            transport = _transports.get(key)
            if transport is None:
                transport = httpx.HTTPTransport(
                    verify=verify,
                    limits=httpx.Limits(max_connections=32, max_keepalive_connections=16, keepalive_expiry=20.0),
                )
                _transports[key] = transport
    return transport


class _PooledClient(httpx.Client):
    """Cliente liviano sobre el pool compartido: al cerrarlo no cierra el pool.

    Cada descarga tiene su propio cliente (cookies, cabeceras y tiempos propios),
    pero las conexiones y el contexto TLS se reutilizan.
    """

    def close(self) -> None:  # noqa: D401 - el transporte compartido sigue abierto
        return None

    def __exit__(self, *args) -> None:
        return None


def _http_client(url: str, timeout: float, headers: dict) -> httpx.Client:
    verify = _intermediates.get(_host(url)) or shared_ssl_context()
    return _PooledClient(
        timeout=timeout, follow_redirects=True, headers=headers, transport=_shared_transport(verify)
    )


def tls_get(url: str, *, timeout, headers: dict, params: dict | None = None) -> httpx.Response:
    """GET de una sola vez que completa la cadena TLS por AIA si hace falta.

    Lo usan la sonda de fuentes y el escaner HTML, que no pasan por los
    reintentos de `request_*` pero sufren los mismos servidores mal configurados.
    """
    extra = {"params": params} if params else {}
    try:
        with _http_client(url, timeout, headers) as client:
            return _bounded_get(client, url, timeout, extra)
    except httpx.TransportError as exc:
        if not _learn_missing_intermediate(url, exc):
            raise
        with _http_client(url, timeout, headers) as client:
            return _bounded_get(client, url, timeout, extra)


def total_deadline(timeout) -> float:
    """Tiempo TOTAL maximo de una descarga: 4 veces el de lectura, minimo 60 s."""
    read = timeout.read if isinstance(timeout, httpx.Timeout) else timeout
    try:
        read = float(read or 0)
    except (TypeError, ValueError):
        read = 0.0
    return max(60.0, 4.0 * read)


def _bounded_get(client: httpx.Client, url: str, timeout, extra: dict) -> httpx.Response:
    """GET con tope de tiempo TOTAL, no solo entre bloques.

    El timeout de httpx cuenta la espera entre bloques: un servidor que envia un
    byte por segundo sin cerrar nunca la conexion retenia la descarga (y con ella
    la fuente y la vigilancia completa) indefinidamente. Aqui se corta al pasar
    `total_deadline` con ReadTimeout, que los llamadores ya tratan como fallo de red.
    """
    deadline = time.monotonic() + total_deadline(timeout)
    request = client.build_request("GET", url, **extra)
    response = client.send(request, stream=True)
    try:
        chunks: list[bytes] = []
        for chunk in response.iter_bytes():
            chunks.append(chunk)
            if time.monotonic() > deadline:
                raise httpx.ReadTimeout(f"Descarga de {url[:120]} supero el tiempo total", request=request)
        response._content = b"".join(chunks)  # equivale a response.read()
    finally:
        response.close()
    return response


def _learn_missing_intermediate(url: str, exc: Exception) -> bool:
    """True si se aprendio el intermedio del host y conviene reintentar ya."""
    host = _host(url)
    if not host or host in _aia_tried or "CERTIFICATE_VERIFY_FAILED" not in str(exc):
        return False
    _aia_tried.add(host)
    try:
        import socket
        import ssl

        import certifi
        from cryptography import x509
        from cryptography.hazmat.primitives.serialization import Encoding
        from cryptography.x509.oid import AuthorityInformationAccessOID, ExtensionOID

        probe = ssl.create_default_context()
        probe.check_hostname = False
        probe.verify_mode = ssl.CERT_NONE
        with socket.create_connection((host, 443), timeout=15) as raw:
            with probe.wrap_socket(raw, server_hostname=host) as tls:
                leaf = x509.load_der_x509_certificate(tls.getpeercert(binary_form=True))
        aia = leaf.extensions.get_extension_for_oid(ExtensionOID.AUTHORITY_INFORMATION_ACCESS).value
        issuers = [
            d.access_location.value
            for d in aia
            if d.access_method == AuthorityInformationAccessOID.CA_ISSUERS
        ]
        if not issuers:
            return False
        blob = httpx.get(issuers[0], timeout=15, follow_redirects=True).content
        try:
            inter = x509.load_der_x509_certificate(blob)
        except ValueError:
            inter = x509.load_pem_x509_certificate(blob)
        ctx = ssl.create_default_context(cafile=certifi.where())
        ctx.load_verify_locations(cadata=inter.public_bytes(Encoding.PEM).decode("ascii"))
        _intermediates[host] = ctx
        log.info("Intermedio TLS de %s obtenido por AIA (%s)", host, issuers[0])
        return True
    except Exception as err:  # noqa: BLE001
        log.warning("No se pudo completar la cadena TLS de %s: %s", host, err)
        return False


class ConnectorError(RuntimeError):
    """Fallo atribuible a la fuente externa, no al codigo del conector."""


class RateLimited(ConnectorError):
    """La fuente pidio explicitamente que bajemos el ritmo."""


class SchemaChanged(ConnectorError):
    """El esquema observado no coincide con el contrato del adaptador."""


@dataclass(slots=True)
class CanonicalRecord:
    """Una senal ya traducida al vocabulario del sistema.

    `raw` conserva el objeto original completo. Es deliberado que sea el unico
    campo sin normalizar: es la red de seguridad del RF03.
    """

    external_id: str
    title: str
    url: str = ""
    summary: str = ""

    commercial_name: str = ""
    inn_name: str = ""
    manufacturer: str = ""
    mechanism: str = ""
    indication: str = ""
    therapeutic_area: str = ""

    technology_type: str = ""  # taxonomia heredada: medicamento | dispositivo | digital | otro
    development_phase: str = ""
    horizon: str = ""

    nct_ids: list[str] = field(default_factory=list)
    phase3_completion_date: date | None = None
    fda_approval_date: date | None = None
    ema_approval_date: date | None = None
    regulatory_status: str = ""
    published_date: str = ""
    # Datos de producto (RF-003): dosage_form, strength, route, brand, model,
    # manufacturer. Ver product_details.
    details: dict = field(default_factory=dict)

    raw: dict = field(default_factory=dict)

    def content_hash(self, connector: str) -> str:
        """Identidad estable entre corridas.

        Se usa el identificador de la fuente, no el titulo: un ensayo que corrige
        su titulo sigue siendo el mismo ensayo, y duplicarlo obligaria despues a
        fusionarlo a mano en el modulo de filtrado.
        """
        norm = f"{connector}|{self.external_id}".strip().lower()
        return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:32]


@dataclass(slots=True)
class ConnectorResult:
    records: list[CanonicalRecord]
    message: str = ""
    partial: bool = False
    next_cursor: str | None = None
    schema_signature: str | None = None
    adapter_version: str = "1"
    endpoint: str = ""


class Connector:
    """Adaptador de una fuente. Cada implementacion declara su propio mapeo."""

    code: str = ""
    label: str = ""
    description: str = ""
    # Algunas fuentes (ClinicalTrials.gov) rechazan con 403 cualquier
    # `User-Agent` que no reconozcan, asi que se deja declarar por conector.
    send_user_agent: bool = True
    # Pausa minima entre peticiones, en segundos. Las E-Utilities del NCBI
    # permiten 3 por segundo sin clave; openFDA, 240 por minuto.
    min_interval: float = 0.0
    requires_url: bool = False
    adapter_version: str = "1"

    def fetch(self, *, config: dict, url: str = "") -> ConnectorResult:
        raise NotImplementedError

    def probe_spec(self, *, config: dict, url: str = "") -> dict:
        """Peticion minima de comprobacion declarada por el adaptador o la fuente."""
        spec = ((config or {}).get("probe") or {}) if isinstance(config, dict) else {}
        return {
            "url": spec.get("url") or url,
            "params": spec.get("params") or {},
            "expect_status": int(spec.get("expect_status") or 200),
            "expect_json_path": spec.get("expect_json_path") or "",
        }


# --------------------------------------------------------------------------- #
#  Registro de conectores
# --------------------------------------------------------------------------- #
_REGISTRY: dict[str, Connector] = {}


def register(connector: Connector) -> Connector:
    _REGISTRY[connector.code] = connector
    return connector


def get_connector(code: str) -> Connector | None:
    return _REGISTRY.get((code or "").strip().lower())


def all_connectors() -> list[Connector]:
    return sorted(_REGISTRY.values(), key=lambda c: c.label)


# --------------------------------------------------------------------------- #
#  Cliente HTTP con reintento exponencial y respeto de rate limit
# --------------------------------------------------------------------------- #
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_last_call: dict[str, float] = {}


def _respect_interval(key: str, min_interval: float) -> None:
    if min_interval <= 0:
        return
    previous = _last_call.get(key, 0.0)
    wait = min_interval - (time.monotonic() - previous)
    if wait > 0:
        time.sleep(wait)
    _last_call[key] = time.monotonic()


def request_json(
    url: str,
    *,
    params: dict | None = None,
    connector_code: str = "",
    send_user_agent: bool = True,
    min_interval: float = 0.0,
    timeout: float = 40.0,
    max_attempts: int = 4,
    json_body: dict | None = None,
) -> dict:
    """GET (o POST si hay `json_body`) con reintento exponencial y jitter.

    El jitter no es cosmetico: sin el, varios conectores que fallan a la vez
    reintentan sincronizados y golpean la fuente en el mismo instante.
    """
    headers = {"Accept": "application/json"}
    if send_user_agent:
        headers["User-Agent"] = USER_AGENT

    last_error = ""
    for attempt in range(1, max_attempts + 1):
        _respect_interval(connector_code or url, min_interval)
        try:
            with _http_client(url, timeout, headers) as client:
                if json_body is not None:
                    resp = client.post(url, params=params, json=json_body)
                else:
                    resp = client.get(url, params=params)

            if resp.status_code in RETRYABLE_STATUS:
                retry_after = _retry_after_seconds(resp)
                last_error = f"HTTP {resp.status_code}"
                if attempt == max_attempts:
                    if resp.status_code == 429:
                        raise RateLimited(f"{last_error} tras {attempt} intentos")
                    raise ConnectorError(f"{last_error} tras {attempt} intentos")
                _sleep_backoff(attempt, retry_after)
                continue

            if resp.status_code >= 400:
                raise ConnectorError(f"HTTP {resp.status_code}: {resp.text[:200]}")

            return resp.json()
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if _learn_missing_intermediate(url, exc):
                continue
            if attempt == max_attempts:
                raise ConnectorError(f"Red inaccesible tras {attempt} intentos. {last_error}")
            _sleep_backoff(attempt, None)
        except ValueError as exc:  # respuesta que no es JSON valido
            raise ConnectorError(f"Respuesta no interpretable como JSON: {exc}")

    raise ConnectorError(last_error or "Fallo desconocido")


def request_bytes(
    url: str,
    *,
    params: dict | None = None,
    connector_code: str = "",
    send_user_agent: bool = True,
    min_interval: float = 0.0,
    timeout: float = 60.0,
    max_attempts: int = 4,
    accept: str = "*/*",
) -> tuple[bytes, str]:
    """GET binario (CSV, XLSX) con la misma politica de reintento."""
    headers = {"Accept": accept}
    if send_user_agent:
        headers["User-Agent"] = USER_AGENT

    last_error = ""
    for attempt in range(1, max_attempts + 1):
        _respect_interval(connector_code or url, min_interval)
        try:
            with _http_client(url, timeout, headers) as client:
                resp = client.get(url, params=params)

            if resp.status_code in RETRYABLE_STATUS:
                retry_after = _retry_after_seconds(resp)
                last_error = f"HTTP {resp.status_code}"
                if attempt == max_attempts:
                    if resp.status_code == 429:
                        raise RateLimited(f"{last_error} tras {attempt} intentos")
                    raise ConnectorError(f"{last_error} tras {attempt} intentos")
                _sleep_backoff(attempt, retry_after)
                continue

            if resp.status_code >= 400:
                raise ConnectorError(f"HTTP {resp.status_code}: {resp.text[:200]}")

            return resp.content, resp.headers.get("content-type", "")
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if _learn_missing_intermediate(url, exc):
                continue
            if attempt == max_attempts:
                raise ConnectorError(f"Red inaccesible tras {attempt} intentos. {last_error}")
            _sleep_backoff(attempt, None)

    raise ConnectorError(last_error or "Fallo desconocido")


def schema_signature(payload) -> str:
    """Huella estable de las claves observadas, para detectar cambios de contrato."""
    keys = _collect_keys(payload)
    digest = hashlib.sha256("|".join(sorted(keys)).encode("utf-8")).hexdigest()[:24]
    return digest


def _collect_keys(value, prefix: str = "", depth: int = 0) -> set[str]:
    if depth > 3:
        return set()
    keys: set[str] = set()
    if isinstance(value, dict):
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            keys.add(path)
            keys |= _collect_keys(child, path, depth + 1)
    elif isinstance(value, list) and value:
        keys |= _collect_keys(value[0], prefix, depth + 1)
    return keys


def json_path_exists(payload, path: str) -> bool:
    if not path:
        return True
    current = payload
    for part in path.split("."):
        if isinstance(current, list):
            if part.isdigit():
                idx = int(part)
                if idx >= len(current):
                    return False
                current = current[idx]
                continue
            return False
        if not isinstance(current, dict) or part not in current:
            return False
        current = current[part]
    return current is not None and current != [] and current != ""


# Tope de un archivo descargado (XLSX/CSV). La descarga va a un archivo temporal:
# en memoria solo quedan los primeros MB, el resto se escribe en disco.
STREAM_MAX_BYTES = 30_000_000
STREAM_SPOOL_BYTES = 2_000_000


class DownloadTooLarge(ConnectorError):
    """El archivo supera el tope de `stream_bytes`."""


def stream_bytes(
    url: str,
    *,
    max_bytes: int = STREAM_MAX_BYTES,
    timeout: float = 90.0,
    connector_code: str = "",
    min_interval: float = 0.0,
    accept: str = "*/*",
):
    """GET en streaming a un archivo temporal, con el User-Agent honesto del escaner.

    Devuelve `(archivo, content_type, url_final)`; el archivo queda al inicio y lo
    cierra quien llama. Corta con `DownloadTooLarge` al pasar `max_bytes` y con
    ReadTimeout al pasar el tiempo total, igual que `tls_get`.
    """
    import tempfile

    headers = {"User-Agent": HONEST_UA, "Accept": accept}
    _respect_interval(connector_code or url, min_interval)
    for attempt in (1, 2):
        spool = tempfile.SpooledTemporaryFile(max_size=STREAM_SPOOL_BYTES)
        try:
            with _http_client(url, timeout, headers) as client:
                deadline = time.monotonic() + total_deadline(timeout)
                request = client.build_request("GET", url)
                response = client.send(request, stream=True)
                try:
                    if response.status_code >= 400:
                        raise ConnectorError(f"HTTP {response.status_code} al descargar {url[:160]}")
                    declared = int(response.headers.get("content-length") or 0)
                    if declared > max_bytes:
                        raise DownloadTooLarge(f"El archivo pesa {declared} bytes (tope {max_bytes}).")
                    size = 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise DownloadTooLarge(f"El archivo supera el tope de {max_bytes} bytes.")
                        spool.write(chunk)
                        if time.monotonic() > deadline:
                            raise httpx.ReadTimeout(f"Descarga de {url[:120]} supero el tiempo total", request=request)
                    content_type = response.headers.get("content-type", "")
                    final_url = str(response.url)
                finally:
                    response.close()
            spool.seek(0)
            return spool, content_type, final_url
        except httpx.TransportError as exc:
            spool.close()
            if attempt == 1 and _learn_missing_intermediate(url, exc):
                continue
            raise ConnectorError(f"{type(exc).__name__}: {exc}") from exc
        except BaseException:
            spool.close()
            raise
    raise ConnectorError(f"No se pudo descargar {url[:160]}")


def request_text(
    url: str,
    *,
    params: dict | None = None,
    connector_code: str = "",
    send_user_agent: bool = True,
    min_interval: float = 0.0,
    timeout: float = 40.0,
    max_attempts: int = 4,
    accept: str = "application/xml, text/xml, application/rss+xml, text/html, */*",
) -> str:
    """GET de texto (RSS, XML, HTML) con la misma politica de reintento."""
    headers = {"Accept": accept}
    if send_user_agent:
        headers["User-Agent"] = USER_AGENT

    last_error = ""
    for attempt in range(1, max_attempts + 1):
        _respect_interval(connector_code or url, min_interval)
        try:
            with _http_client(url, timeout, headers) as client:
                resp = client.get(url, params=params)

            if resp.status_code in RETRYABLE_STATUS:
                retry_after = _retry_after_seconds(resp)
                last_error = f"HTTP {resp.status_code}"
                if attempt == max_attempts:
                    if resp.status_code == 429:
                        raise RateLimited(f"{last_error} tras {attempt} intentos")
                    raise ConnectorError(f"{last_error} tras {attempt} intentos")
                _sleep_backoff(attempt, retry_after)
                continue

            if resp.status_code >= 400:
                raise ConnectorError(f"HTTP {resp.status_code}: {resp.text[:200]}")

            return resp.text
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if _learn_missing_intermediate(url, exc):
                continue
            if attempt == max_attempts:
                raise ConnectorError(f"Red inaccesible tras {attempt} intentos. {last_error}")
            _sleep_backoff(attempt, None)

    raise ConnectorError(last_error or "Fallo desconocido")


def _retry_after_seconds(resp: httpx.Response) -> float | None:
    raw = resp.headers.get("Retry-After", "")
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _sleep_backoff(attempt: int, retry_after: float | None) -> None:
    if retry_after is not None:
        time.sleep(min(retry_after, 30.0))
        return
    delay = min(2 ** (attempt - 1), 16) + random.uniform(0, 0.5)
    time.sleep(delay)


# --------------------------------------------------------------------------- #
#  Utilidades de normalizacion compartidas
# --------------------------------------------------------------------------- #
_NCT_RE = re.compile(r"\bNCT\d{8}\b", re.IGNORECASE)


def find_nct_ids(*texts: str) -> list[str]:
    found: list[str] = []
    for text in texts:
        for match in _NCT_RE.findall(text or ""):
            code = match.upper()
            if code not in found:
                found.append(code)
    return found


def parse_compact_date(value: str | None) -> date | None:
    """Acepta los formatos que devuelven las fuentes: 20260424, 2026-04-24, 2026-04."""
    text = (value or "").strip()
    if not text:
        return None
    for fmt in ("%Y%m%d", "%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    # Fecha con precision de mes: se ancla al primer dia para poder ordenarla.
    try:
        return datetime.strptime(text[:7], "%Y-%m").date()
    except ValueError:
        return None


def clean_text(value: str | None, limit: int = 0) -> str:
    # Las APIs devuelven a veces codigos numericos (drug_code, licence_no).
    text = re.sub(r"\s+", " ", ("" if value is None else str(value)).strip())
    return text[:limit] if limit else text
