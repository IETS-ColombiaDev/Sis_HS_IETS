"""Punto de entrada de la API del Sistema de Escaneo de Horizonte del IETS."""
from __future__ import annotations

import logging
import mimetypes
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

# En Windows el registro suele mapear .js -> text/plain, lo que impide que el
# navegador ejecute los modulos ES (pantalla en blanco). Forzamos los MIME correctos.
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/javascript", ".mjs")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, ai_service, audit, methodology, prompt_store, scan_trace, settings_store, usage_meter
from .config import settings
from .database import (
    IS_SQLITE,
    Base,
    SessionLocal,
    engine,
    ensure_pg_extensions,
    harden_audit_log,
    run_schema_migrations,
)
from .routers import (
    assist,
    audit as audit_router,
    auth,
    backup,
    catalogs,
    chat,
    config as config_router,
    cycles,
    dashboard,
    findings,
    evaluation,
    ingest,
    invima,
    notes,
    priority,
    public_catalog,
    recommendations,
    review_portal,
    scan,
    search_knowledge as search_knowledge_router,
    intelligence as intelligence_router,
    screening,
    sources,
    strategy,
    submissions,
    system,
    technologies,
    users,
)
from .catalog_service import sync_catalog
from .technology_service import backfill_technologies

# FRONTEND_DIST permite servir otra compilacion (contenedor, QA aislado).
FRONTEND_DIST = Path(
    os.environ.get("FRONTEND_DIST")
    or Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
)

log = logging.getLogger(__name__)


def seed_sources_if_empty() -> None:
    """Carga o actualiza el catalogo verificado D-06. Es idempotente."""
    db = SessionLocal()
    try:
        sync_catalog(db, triggered_by="arranque")
    except Exception as exc:  # noqa: BLE001
        # Un fallo al sincronizar el inventario no puede impedir el arranque: la
        # base queda como estaba (rollback) y se reintenta en el proximo arranque
        # o con (Recargar catalogo).
        db.rollback()
        log.exception("No se pudo sincronizar el inventario de fuentes: %s", exc)
    finally:
        db.close()


def load_runtime_config() -> None:
    """Carga MiniMax / Gemini / OCR persistidos (BD pisa al .env)."""
    db = SessionLocal()
    try:
        cfg = settings_store.load_ai_config(db)
        ai_service.configure_runtime(
            provider=str(cfg["provider"]),
            ocr_enabled=bool(cfg["ocr_enabled"]),
            web_enabled=bool(cfg["web_enabled"]),
            minimax_api_key=str(cfg["minimax_api_key"]) or None,
            minimax_model=str(cfg["minimax_model"]) or None,
            gemini_api_key=str(cfg["gemini_api_key"]) or None,
            gemini_model=str(cfg["gemini_model"]) or None,
        )
        prompt_store.load_from_db(db)
        usage_meter.load_from_db(db)
        scan_trace.load_from_db(db)
    finally:
        db.close()


def backfill_screening_scores() -> None:
    """Recalcula el puntaje de cribado con los pesos vigentes (idempotente)."""
    from .priority import rescore_all

    db = SessionLocal()
    try:
        if rescore_all(db):
            db.commit()
    finally:
        db.close()


def seed_methodology() -> None:
    """Carga catalogos y parametros metodologicos parametrizables (fases 1 y 2)."""
    db = SessionLocal()
    try:
        methodology.seed_catalogs(db)
    finally:
        db.close()


def migrate_to_technologies() -> None:
    """Proyecta las senales al modelo `Technology` y arma el ciclo historico."""
    db = SessionLocal()
    try:
        backfill_technologies(db)
    finally:
        db.close()


def backfill_product_details() -> None:
    """Una sola vez: datos de producto (RF-003) de lo capturado antes de existir."""
    from . import settings_store
    from .reprocess_service import reprocess_product_details

    key = "product_details.backfill_v1"
    db = SessionLocal()
    try:
        if settings_store.get_value(db, key, ""):
            return
        result = reprocess_product_details(db, apply=True, actor="arranque")
        settings_store.set_value(db, key, str(result["changed"]))
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        log.warning("No se pudieron completar los datos de producto: %s", exc)
    finally:
        db.close()


def backfill_discard_suggestions() -> None:
    """Una sola vez: fecha de aprobacion y descarte sugerido (D-07) de la bandeja."""
    from . import settings_store
    from .reprocess_service import reprocess_discard_suggestions

    key = "discard_suggestions.backfill_v1"
    db = SessionLocal()
    try:
        if settings_store.get_value(db, key, ""):
            return
        result = reprocess_discard_suggestions(db, apply=True, actor="arranque")
        settings_store.set_value(db, key, str(result["changed"]))
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        log.warning("No se pudieron calcular los descartes sugeridos: %s", exc)
    finally:
        db.close()


def seed_official_cycles() -> None:
    """Sincroniza los ciclos oficiales 2026 sin impedir nunca el arranque.

    Sobre una base nueva (primer despliegue) todavia no hay tecnologias
    suficientes para sembrarlos: el sistema debe arrancar igual y dejar que la
    coordinacion cree sus ciclos. SEED_OFFICIAL_CYCLES=false apaga la siembra.
    """
    # En produccion los ciclos los gobierna la coordinacion: la siembra solo corre
    # si se pide expresamente (SEED_OFFICIAL_CYCLES=true). En desarrollo, por defecto.
    # El servicio desplegado (Render) trabaja sobre los datos reales aunque corra
    # con ENVIRONMENT=development: la siembra reconstruye ciclos y no debe correr
    # ahi salvo que se pida.
    deployed = settings.is_production or os.environ.get("RENDER", "").strip().lower() == "true"
    default = "false" if deployed else "true"
    if os.environ.get("SEED_OFFICIAL_CYCLES", default).strip().lower() in {"0", "false", "no"}:
        log.info("Siembra de ciclos oficiales desactivada (SEED_OFFICIAL_CYCLES=false).")
        return
    from .cycle_seed import sync_official_cycles

    db = SessionLocal()
    try:
        sync_official_cycles(db)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        log.warning("Se omite la siembra de ciclos oficiales: %s", exc)
    finally:
        db.close()


def seed_api_sources() -> None:
    """Compatibilidad: el catalogo D-06 ya incluye las fuentes con contrato."""
    return

def assert_safe_configuration() -> None:
    """En produccion no se arranca con secretos por defecto (P0-3)."""
    problems = settings.production_problems()
    if problems:
        raise RuntimeError(
            "Configuración insegura para ENVIRONMENT=production:\n- " + "\n- ".join(problems)
        )
    if settings.allow_dev_login and settings.is_production:
        log.warning("ALLOW_DEV_LOGIN=true se ignora en produccion: el acceso de desarrollo queda apagado.")


def _truthy_env(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _recover_orphan_jobs() -> None:
    """Al arrancar un proceso unico con SQLite, ningun job puede estar corriendo.

    Los que quedaron `ejecutando` son de un proceso que murio (despliegue, falta
    de memoria): vuelven a la cola ya, no tras 30 minutos. Sin esto la pantalla
    mostraba «Vigilancia en curso» con 0 procesadas hasta que vencia ese plazo.
    """
    from .database import IS_SQLITE

    try:
        single = int(os.environ.get("WEB_CONCURRENCY", "1") or 1) <= 1
    except ValueError:
        single = False
    if not (IS_SQLITE and single):
        return
    from .ingest_service import recover_stale

    db = SessionLocal()
    try:
        n = recover_stale(db, minutes=0)
        if n:
            log.warning("%s job(s) huerfano(s) de un proceso anterior volvieron a la cola.", n)
    except Exception as exc:  # noqa: BLE001
        log.warning("No se pudieron recuperar los jobs huerfanos: %s", exc)
    finally:
        db.close()


def backfill_signal_links() -> None:
    """RF-001: las senales capturadas antes del ajuste reciben tipo de enlace y evidencia."""
    from . import signal_links

    db = SessionLocal()
    try:
        out = signal_links.backfill(db, actor="sistema", only_missing=True)
        if out.get("procesadas"):
            log.info("Enlaces de senales clasificados: %s", out.get("por_tipo"))
        from . import link_resolver

        repaired = link_resolver.repair_registry_links(db)
        if repaired["fixed"] or repaired["reclassified"]:
            log.info("Enlaces de registros oficiales corregidos: %s", repaired)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        log.warning("No se pudieron clasificar los enlaces de las senales: %s", exc)
    finally:
        db.close()


def ensure_intelligence_baseline() -> None:
    """Marca desde cuando una senal cuenta como «posterior» en la base de conocimiento."""
    from . import intelligence

    db = SessionLocal()
    try:
        intelligence.ensure_baseline(db)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        log.warning("No se pudo fijar la linea base de la base de conocimiento: %s", exc)
    finally:
        db.close()


def seed_search_knowledge() -> None:
    """Carga el paquete de la base de conocimiento de busqueda que viaja con el codigo."""
    from . import search_knowledge

    db = SessionLocal()
    try:
        search_knowledge.seed_from_package(db)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        log.warning("No se pudo cargar el paquete de la base de busqueda: %s", exc)
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    assert_safe_configuration()
    ensure_pg_extensions()
    # Tras `python -m app.migrations --bootstrap` el entrypoint marca
    # APP_BOOTSTRAPPED=1: los workers solo cargan runtime (evita N siembras
    # paralelas sobre SQLite → "database is locked" en el login).
    light = _truthy_env("APP_BOOTSTRAPPED")
    if light:
        log.info("Arranque ligero (APP_BOOTSTRAPPED=1): sin reseembra ni migraciones.")
        Base.metadata.create_all(bind=engine)
        harden_audit_log()
        audit.install_listeners()
    else:
        # Esquema versionado (P0-1): crea una base vacia con Alembic o marca en el
        # baseline una base anterior. create_all y las migraciones ligeras siguen
        # despues como red de seguridad idempotente.
        from .migrations import upgrade_database

        upgrade_database()
        Base.metadata.create_all(bind=engine)
        run_schema_migrations()
        harden_audit_log()
        # La bitacora se instala antes de cualquier siembra o migracion, de modo que
        # ninguna escritura quede fuera de la trazabilidad (principio 3 del plan).
        audit.install_listeners()

    from .browser_backup import ensure_epoch
    from . import firebase_auth, firebase_db

    ensure_epoch()
    if IS_SQLITE and getattr(settings, "firebase_db_enabled", True) and not firebase_auth.configured():
        log.warning(
            "FIREBASE_SERVICE_ACCOUNT_KEY ausente: la base SQLite no se persistira en Firestore."
        )
    try:
        # Con FIREBASE_DB_ENABLED=false (servidores locales y de prueba) no se toca
        # Firestore en absoluto, ni siquiera para verificar o crear la base.
        if getattr(settings, "firebase_db_enabled", True):
            provisioned = firebase_db.ensure_database(probe_write=False)
        else:
            provisioned = {"ok": False, "reason": "deshabilitado"}
        if provisioned.get("ok"):
            log.info(
                "Base Firestore lista: %s/%s (creada=%s).",
                provisioned.get("project_id"),
                provisioned.get("database"),
                provisioned.get("created"),
            )
        elif provisioned.get("reason") not in {"pytest", "sin_credenciales", "deshabilitado"}:
            log.warning("No se pudo preparar Firestore hs-iets: %s", provisioned)
    except Exception as exc:  # noqa: BLE001
        log.warning("No se pudo crear/verificar la base Firestore hs-iets: %s", exc)
    firebase_db.pull_if_needed()

    if not light:
        seed_sources_if_empty()
        seed_methodology()
        backfill_screening_scores()
        migrate_to_technologies()
        backfill_product_details()
        backfill_discard_suggestions()
        seed_official_cycles()
        seed_api_sources()
        backfill_signal_links()
        seed_search_knowledge()
        ensure_intelligence_baseline()
    load_runtime_config()

    from .settings_store import load_ingest_keys

    db = SessionLocal()
    try:
        keys = load_ingest_keys(db)
        if keys["openfda_api_key"]:
            settings.openfda_api_key = keys["openfda_api_key"]
        if keys["ncbi_api_key"]:
            settings.ncbi_api_key = keys["ncbi_api_key"]
        if keys["ncbi_email"]:
            settings.ncbi_email = keys["ncbi_email"]
    finally:
        db.close()
    from .worker import start_guardian, start_worker, stop_worker

    firebase_db.enable_autosync()

    def _boot_push() -> None:
        try:
            firebase_db.push_now()
        except Exception as exc:  # noqa: BLE001
            log.warning("No se pudo publicar la base en Firestore al arrancar: %s", exc)

    threading.Thread(target=_boot_push, name="firebase-boot-push", daemon=True).start()
    _recover_orphan_jobs()
    start_worker()
    # Con o sin worker regular: si quedo cola de una corrida anterior, se reanuda sola.
    start_guardian()
    yield
    # Primero se detiene la vigilancia: asi la copia final no compite con sus
    # escrituras y se lleva el ultimo estado.
    stop_worker()
    firebase_db.flush_on_shutdown()


app = FastAPI(
    title="Sistema de Escaneo de Horizonte del IETS",
    description=(
        "API del sistema de escaneo de horizonte (horizon scanning) del Instituto de "
        "Evaluación Tecnológica en Salud (IETS) de Colombia."
    ),
    version=__version__,
    lifespan=lifespan,
    # En producción no se publica el mapa de la API (/docs, /redoc, /openapi.json).
    docs_url=None if settings.is_production else "/docs",
    redoc_url=None if settings.is_production else "/redoc",
    openapi_url=None if settings.is_production else "/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# Listados como /api/sources pesan ~230 KB en JSON; comprimidos bajan a ~10 %.
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)


@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception):
    """Un 500 deja traza completa en el log con una referencia que el usuario puede citar.

    Fuera de produccion la respuesta incluye la causa, para diagnosticar despliegues
    de prueba sin acceso a la consola del servidor.
    """
    ref = os.urandom(4).hex()
    log.exception("Error no controlado [ref %s] en %s %s", ref, request.method, request.url.path)
    detail = f"Error interno del servidor (ref {ref})."
    if not settings.is_production:
        detail += f" {type(exc).__name__}: {str(exc)[:300]}"
    return JSONResponse(status_code=500, content={"detail": detail})


@app.middleware("http")
async def audit_context_middleware(request: Request, call_next):
    """Abre el contexto de la bitacora: IP, ruta e identificador de peticion.

    Reserva tambien el contenedor del usuario, que `get_current_user` completa
    una vez validado el token (ver la nota de propagacion en `audit`).
    """
    client_ip = request.headers.get("x-forwarded-for", "") or (
        request.client.host if request.client else ""
    )
    request_id = audit.begin_request(
        ip=client_ip.split(",")[0].strip(),
        path=f"{request.method} {request.url.path}",
    )
    try:
        response = await call_next(request)
    finally:
        audit.clear_context()
    response.headers["X-Request-ID"] = request_id
    _apply_security_headers(request, response)
    return response


# Politica de contenido de la SPA: solo recursos propios mas los servicios de
# Google que la interfaz usa (Identity Services, reCAPTCHA y tipografia Inter).
# Los estilos en linea son necesarios porque React los emite como atributos.
_CSP = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self' https://accounts.google.com https://www.google.com https://www.gstatic.com",
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://accounts.google.com",
        "font-src 'self' data: https://fonts.gstatic.com",
        "img-src 'self' data: blob: https:",
        "connect-src 'self' https://accounts.google.com",
        "frame-src https://accounts.google.com https://www.google.com",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "object-src 'none'",
    ]
)
# La documentacion interactiva de FastAPI carga Swagger UI desde un CDN.
_CSP_EXEMPT = ("/docs", "/redoc", "/openapi.json")


def _apply_security_headers(request: Request, response) -> None:
    headers = response.headers
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
    path = request.url.path
    if not path.startswith(_CSP_EXEMPT):
        headers.setdefault("X-Frame-Options", "DENY")
        if headers.get("content-type", "").startswith("text/html"):
            headers.setdefault("Content-Security-Policy", _CSP)
    if settings.is_production:
        headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    # Buscadores: nada se indexa salvo las páginas públicas que el administrador permita.
    from . import public_site

    if not public_site.may_index(path):
        headers.setdefault("X-Robots-Tag", "noindex, nofollow")
    if path.startswith("/api/"):
        # Respuestas con datos del expediente: que ningun intermediario las guarde.
        headers.setdefault("Cache-Control", "no-store")
    elif path.startswith("/assets/"):
        # Vite pone un hash en el nombre: el archivo nunca cambia bajo la misma URL.
        headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
    elif headers.get("content-type", "").startswith("text/html"):
        headers.setdefault("Cache-Control", "no-cache")


ROUTERS = (
    auth,
    assist,
    backup,
    system,
    config_router,
    sources,
    findings,
    scan,
    recommendations,
    chat,
    dashboard,
    users,
    notes,
    # Fases 0, 1 y 2 del plan de actualizacion
    audit_router,
    catalogs,
    cycles,
    technologies,
    priority,
    # Fase 3
    screening,
    invima,
    # Fase 4
    ingest,
    submissions,
    evaluation,
    review_portal,
    strategy,
    public_catalog,
    search_knowledge_router,
    intelligence_router,
)

for r in ROUTERS:
    app.include_router(r.router)


@app.get("/robots.txt", include_in_schema=False)
def robots_txt():
    """Qué pueden indexar los buscadores (Configuración › Páginas públicas)."""
    from fastapi.responses import PlainTextResponse

    from . import public_site

    return PlainTextResponse(public_site.robots_txt(), headers={"Cache-Control": "public, max-age=300"})


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "service": "iets-horizon-scanning",
        "version": __version__,
        "backup": _backup_health(),
    }


def _backup_health() -> dict:
    """Estado de la copia en Firestore, sin datos sensibles (para monitoreo)."""
    from . import firebase_db

    try:
        if not firebase_db.enabled():
            return {"enabled": False}
        st = firebase_db.status()
        return {
            "enabled": True,
            "synced": bool(st.get("synced")),
            "last_copy_at": st.get("taken_at") or "",
            "blocked": bool(st.get("blocked_shrink")),
            "error": bool(st.get("error")),
        }
    except Exception:  # noqa: BLE001
        return {"enabled": False}


# --------------------------------------------------------------------------- #
#  Servir el frontend compilado (SPA) si existe.
# --------------------------------------------------------------------------- #
if FRONTEND_DIST.exists():
    app.mount(
        "/assets",
        StaticFiles(directory=str(FRONTEND_DIST / "assets")),
        name="assets",
    )

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_fallback(full_path: str):
        if full_path.startswith("api/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        # Solo archivos dentro de dist: `%2e%2e/` llega decodificado y sin esta
        # comprobación serviría cualquier archivo del servidor (la base, el entorno).
        root = FRONTEND_DIST.resolve()
        candidate = (root / full_path).resolve()
        if full_path and candidate.is_relative_to(root) and candidate.is_file():
            return FileResponse(str(candidate))
        return FileResponse(str(FRONTEND_DIST / "index.html"))
