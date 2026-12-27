"""Enlaces a servidores de prueba: no se guardan como URL de una senal.

Algunas fuentes enlazan por error su propio servidor de pruebas (caso real:
Elevate Plus, de Philips, quedo con `tst.usa.philips.com`), que no es publico: el
evaluador no lo puede abrir. Se intenta la misma ruta en el host publico y, si no
responde, la senal queda con la pagina que el sistema consulto.
"""
from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

TEST_LABELS = frozenset({"tst", "test", "staging", "dev", "qa"})
# "empresa.com.co", "empresa.co.uk": el dominio registrado tiene tres partes.
_SECOND_LEVEL = frozenset({"ac", "co", "com", "edu", "go", "gob", "gov", "net", "nhs", "or", "org"})
# Comprobaciones en red por corrida: un host de prueba es un caso raro.
MAX_CHECKS = 10


def _split_host(host: str) -> tuple[list[str], list[str]]:
    """(subdominios, dominio registrado). `dev.to` y `test.com` son dominios, no hosts de prueba."""
    labels = [part for part in (host or "").lower().split(".") if part]
    size = 3 if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL else 2
    return labels[:-size], labels[-size:]


def _host(url: str) -> str:
    try:
        return urlsplit((url or "").strip()).hostname or ""
    except ValueError:
        return ""


def is_test_url(url: str) -> bool:
    """True si algun subdominio de la URL es de un servidor de pruebas (tst., staging., ...)."""
    return any(label in TEST_LABELS for label in _split_host(_host(url))[0])


def public_candidates(url: str) -> list[str]:
    """La misma ruta en los posibles hosts publicos: `tst.usa.x.com` -> `www.usa.x.com`, `usa.x.com`."""
    if not is_test_url(url):
        return []
    subdomains, domain = _split_host(_host(url))
    host = ".".join([label for label in subdomains if label not in TEST_LABELS] + domain)
    hosts = [host] if host.startswith("www.") else [f"www.{host}", host]
    parts = urlsplit(url.strip())
    # Sin el puerto: es el del servidor de pruebas.
    return [urlunsplit(("https", h, parts.path, parts.query, parts.fragment)) for h in hosts]


class PublicLinks:
    """Cambia enlaces de prueba por su version publica. Una por corrida: recuerda lo que ya comprobo."""

    def __init__(self) -> None:
        self._answers: dict[str, bool] = {}
        self._silent: set[str] = set()

    def _opens(self, url: str) -> bool:
        from . import signal_links

        if url not in self._answers:
            host = _host(url)
            if host in self._silent or len(self._answers) >= MAX_CHECKS:
                return False
            status, _code, _final = signal_links.check_url(url, retry=False)
            self._answers[url] = status == "ok"
            if status == "sin_respuesta":
                self._silent.add(host)
        return self._answers[url]

    def resolve(self, url: str, fallback: str = "") -> str:
        """La URL si es publica; si no, la del host publico que responda o la pagina consultada."""
        if not is_test_url(url):
            return url
        for candidate in public_candidates(url):
            if self._opens(candidate):
                return candidate
        return without_test_host(url, fallback)


def without_test_host(url: str, fallback: str = "") -> str:
    """Sin red: la URL si es publica; si no, `fallback` (o vacio si tambien es de prueba)."""
    if not is_test_url(url):
        return url
    return "" if is_test_url(fallback) else (fallback or "")
