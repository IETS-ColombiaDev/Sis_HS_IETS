"""Revision de la configuracion: que esta listo, que falta y que es un riesgo.

`checklist(db)` recorre los paneles de Configuracion y devuelve un punto por
cada uno, con un estado (`ok`, `info`, `aviso`, `critico`), una explicacion y
la pestaña donde se arregla. Cada punto se calcula por separado: si uno falla,
los demas se muestran igual.

`history(db)` lista los ultimos cambios de configuracion tomados de la
bitacora (quien, cuando y que), sin exponer nunca el valor de una llave.
"""
from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from . import ai_service, gemini_service, minimax_service, settings_store
from .config import settings
from .models import AuditLog, Source, User

log = logging.getLogger(__name__)

# Orden de gravedad para ordenar y para el resumen.
LEVELS = ("critico", "aviso", "info", "ok")
HISTORY_LIMIT = 60
# Acciones de la bitacora que cuentan como cambio de configuracion.
CONFIG_ACTIONS = (
    "config:ai", "config:source_keys", "config:scan_limits", "config:prompts", "config:prompts_reset",
    "config:source_options", "config:source_options_reset", "config:web_search", "config:horizon_rules",
    "config:usage_reset", "config:scan_traces_clear", "schedule:config", "branding_logo_update", "branding_logo_remove",
    "config:public_site", "config:public_site_reset", "config:public_logo",
    "intelligence:config", "intelligence:config_reset", "intelligence:calibrate", "intelligence:baseline",
    "intelligence:reindex",
)
AUDITED_CATALOGS = ("methodology_params", "priority_criteria", "clusters", "tech_types")


def _item(key: str, label: str, status: str, detail: str, tab: str = "", to: str = "") -> dict:
    return {"key": key, "label": label, "status": status, "detail": detail, "tab": tab, "to": to}


def _ai() -> dict:
    described = ai_service.describe()
    if ai_service.provider() == "off":
        return _item("ia", "Modelo de IA", "info", "Apagado a propósito: el sistema usa las respuestas de respaldo.", "ia")
    if not described["provider"]:
        return _item("ia", "Modelo de IA", "aviso",
                     "Sin llave de ningún proveedor: no hay extracción con IA, asistente redactado ni lectura analítica.", "ia")
    return _item("ia", "Modelo de IA", "ok", f"Activo con {described['label']}.", "ia")


def _ai_backup() -> dict:
    both = minimax_service.has_key() and gemini_service.has_key()
    if both:
        return _item("ia_respaldo", "Proveedor de respaldo", "ok", "Hay llave de dos proveedores: si uno falla, responde el otro.", "ia")
    if ai_service.is_enabled():
        return _item("ia_respaldo", "Proveedor de respaldo", "info",
                     "Solo hay llave de un proveedor: si falla, el sistema pasa a las respuestas de respaldo.", "ia")
    return _item("ia_respaldo", "Proveedor de respaldo", "info", "No aplica mientras no haya un modelo de IA activo.", "ia")


def _access() -> dict:
    if settings.dev_login_enabled and settings.is_production:
        return _item("acceso", "Acceso al sistema", "critico",
                     "El acceso de desarrollo sin contraseña está habilitado en producción. Apáguelo en las variables del servidor.")
    if settings.dev_login_enabled:
        return _item("acceso", "Acceso al sistema", "info",
                     "El acceso de desarrollo sin contraseña está habilitado; en producción se apaga solo.")
    extra = f" Ingreso con Google para @{settings.allowed_email_domain}." if settings.google_client_id else ""
    return _item("acceso", "Acceso al sistema", "ok", "Ingreso con correo y contraseña." + extra)


def _mail() -> dict:
    from . import mailer

    if mailer.is_configured():
        return _item("correo", "Correo saliente", "ok", "Las invitaciones a revisores y los boletines salen por correo.")
    return _item("correo", "Correo saliente", "aviso",
                 "Sin servidor de correo: las invitaciones y los boletines no se envían; el sistema muestra el enlace para copiarlo. "
                 "Se configura en las variables del servidor (SMTP).")


def _source_keys(db: Session) -> dict:
    keys = settings_store.load_ingest_keys(db)
    openfda = bool(keys["openfda_api_key"] or settings.openfda_api_key)
    ncbi = bool(keys["ncbi_api_key"] or settings.ncbi_api_key)
    if openfda and ncbi:
        return _item("llaves_fuentes", "Llaves de fuentes", "ok", "openFDA y NCBI tienen llave: consultan sin el límite público.", "fuentes")
    missing = " y ".join(name for name, has in (("openFDA", openfda), ("NCBI", ncbi)) if not has)
    return _item("llaves_fuentes", "Llaves de fuentes", "info",
                 f"Sin llave de {missing}: funcionan con el límite público, más lento.", "fuentes")


def _sources(db: Session) -> dict:
    total = db.query(Source).count()
    active = db.query(Source).filter(Source.scrape_enabled == True).count()  # noqa: E712
    if not total:
        return _item("fuentes", "Catálogo de fuentes", "aviso", "No hay fuentes cargadas: la vigilancia no tiene qué revisar.", to="/fuentes")
    if not active:
        return _item("fuentes", "Catálogo de fuentes", "aviso", f"Hay {total} fuentes pero ninguna activa para la vigilancia.", to="/fuentes")
    return _item("fuentes", "Catálogo de fuentes", "ok", f"{active} de {total} fuentes activas para la vigilancia.", to="/fuentes")


def _schedule(db: Session) -> dict:
    from . import scheduler_service
    from .worker import is_running

    tasks = scheduler_service.schedule_overview(db)["tasks"]
    off = [task["label"] for task in tasks if not task["enabled"]]
    if not settings.ingest_worker_enabled or not is_running():
        return _item("programacion", "Tareas programadas", "aviso",
                     "El proceso que ejecuta las tareas no está corriendo: nada se ejecuta solo.", "programacion")
    if off:
        return _item("programacion", "Tareas programadas", "info", "Apagadas: " + ", ".join(off) + ".", "programacion")
    return _item("programacion", "Tareas programadas", "ok", "Todas las tareas automáticas están encendidas.", "programacion")


def _backup() -> dict:
    from . import firebase_db

    status = firebase_db.status()
    if status.get("enabled"):
        if status.get("synced"):
            return _item("respaldo", "Persistencia y respaldo", "ok", "La base se copia a Firebase y la última sincronización fue correcta.", "copia_local")
        return _item("respaldo", "Persistencia y respaldo", "aviso",
                     "La copia a Firebase está encendida pero aún no confirma una sincronización correcta.", "copia_local")
    if settings.is_production:
        return _item("respaldo", "Persistencia y respaldo", "aviso",
                     "La copia a Firebase está apagada en producción: un reinicio del servidor puede perder datos.", "copia_local")
    return _item("respaldo", "Persistencia y respaldo", "info", "La copia a Firebase está apagada en este entorno.", "copia_local")


def _invima(db: Session) -> dict:
    from . import invima

    status = invima.index_status(db)
    if status["stale"]:
        return _item("invima", "Índice INVIMA", "aviso", status.get("warning") or "El índice INVIMA nunca se ha sincronizado.", to="/filtrado")
    return _item("invima", "Índice INVIMA", "ok", f"{status['total_records']} registros; sincronizado hace {status['age_days']} día(s).", to="/filtrado")


def _model(db: Session) -> dict:
    from . import intelligence

    health = intelligence.calibration_health(db)
    status = {"urgente": "aviso", "recomendada": "aviso", "sin_datos": "info", "apagado": "info"}.get(health["level"], "ok")
    return _item("modelo", "Modelo analítico", status, intelligence.health_summary(health), "inteligencia")


def _branding(db: Session) -> dict:
    from . import branding

    if branding.get_logo(db)["logo"]:
        return _item("identidad", "Identidad institucional", "ok", "Hay un logo cargado.", "identidad")
    return _item("identidad", "Identidad institucional", "info", "Sin logo propio: se usa el emblema de fábrica.", "identidad")


def checklist(db: Session) -> dict:
    """Un punto por panel, del más grave al que está en orden."""
    builders = (
        ("acceso", lambda: _access()), ("ia", lambda: _ai()), ("ia_respaldo", lambda: _ai_backup()),
        ("fuentes", lambda: _sources(db)), ("llaves_fuentes", lambda: _source_keys(db)),
        ("programacion", lambda: _schedule(db)), ("invima", lambda: _invima(db)), ("modelo", lambda: _model(db)),
        ("respaldo", lambda: _backup()), ("correo", lambda: _mail()), ("identidad", lambda: _branding(db)),
    )
    items = []
    for key, build in builders:
        try:
            items.append(build())
        except Exception:  # noqa: BLE001
            log.exception("Revisión de la configuración: no se pudo calcular '%s'", key)
            db.rollback()
            items.append(_item(key, key, "info", "No se pudo revisar este punto."))
    items.sort(key=lambda item: LEVELS.index(item["status"]))
    counts = {level: sum(1 for item in items if item["status"] == level) for level in LEVELS}
    return {"items": items, "counts": counts, "attention": counts["critico"] + counts["aviso"]}


# --------------------------------------------------------------------------- #
#  Historial de cambios
# --------------------------------------------------------------------------- #
_SECRET_HINTS = ("api_key", "token", "password", "secret")


def _safe(value) -> str:
    """Resumen legible de lo que cambió, sin valores de llaves."""
    if not isinstance(value, dict):
        return ""
    parts = []
    for key, val in value.items():
        if key in ("ejecutado_por", "actor"):
            continue
        if any(hint in key.lower() for hint in _SECRET_HINTS) and not isinstance(val, bool):
            val = "(oculto)"
        if isinstance(val, (dict, list)):
            val = f"{len(val)} elemento(s)"
        text = str(val)
        parts.append(f"{key}: {text[:80]}{'…' if len(text) > 80 else ''}")
    return "; ".join(parts[:8])


def history(db: Session, limit: int = HISTORY_LIMIT) -> list[dict]:
    """Últimos cambios de configuración y de catálogos metodológicos."""
    from . import audit_view

    rows = (
        db.query(AuditLog)
        .filter(AuditLog.action.in_(CONFIG_ACTIONS) | AuditLog.entity_type.in_(AUDITED_CATALOGS))
        .order_by(AuditLog.id.desc()).limit(limit * 6).all()
    )
    names = {
        u.email: u.name
        for u in db.query(User).filter(User.email.in_({row.user_email for row in rows if row.user_email} or {""})).all()
    }
    out = []
    for row in rows:
        catalog = row.entity_type in AUDITED_CATALOGS
        # La siembra inicial de catálogos la hace el sistema al arrancar: no es un cambio de nadie.
        if catalog and row.action == "create" and (row.user_email or "sistema") == "sistema":
            continue
        label = audit_view.ACTION_LABELS.get(row.action, row.action)
        if catalog:
            label = f"{audit_view.ENTITY_LABELS.get(row.entity_type, row.entity_type)}: {label.lower()}"
        new = row.new_value if isinstance(row.new_value, dict) else {}
        old = row.old_value if isinstance(row.old_value, dict) else {}
        if catalog and row.action == "update":
            changed = {k: v for k, v in new.items() if old.get(k) != v and k not in ("updated_at",)}
            detail = _safe({k: f"{old.get(k)} → {v}" for k, v in changed.items()})
            subject = str(new.get("key") or new.get("code") or new.get("name") or row.entity_id)
        elif catalog:
            # Alta o baja de un catálogo: basta el valor o el nombre, no toda la fila.
            shown = new or old
            detail = _safe({k: shown[k] for k in ("value", "name", "short_label", "is_active") if k in shown})
        else:
            detail = _safe(new)
            subject = "" if not catalog else str(new.get("key") or new.get("code") or new.get("name") or old.get("name") or row.entity_id)
        out.append({
            "id": row.id, "at": row.occurred_at, "action": row.action, "label": label, "subject": subject, "detail": detail,
            "actor": names.get(row.user_email) or row.user_email or "sistema",
        })
    return out[:limit]
