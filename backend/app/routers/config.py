"""Panel de configuracion del sistema (solo administradores).

Gestiona MiniMax (IA principal), Gemini (respaldo), OCR de sitios y
llaves de fuentes de nivel A.
"""
from __future__ import annotations

import re

from datetime import datetime

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import __version__, ai_service, branding, gemini_service, minimax_service, prompt_store, scan_trace, scheduler_service, settings_store, usage_meter
from ..config import settings
from ..database import get_db
from ..deps import get_current_user, require_permission
from ..models import Finding, Source, User
from ..rbac import P_CONFIG_MANAGE, effective_role, has_permission, role_label
from ..schemas import ConfigOut, ConfigUpdate, GeminiTestIn, GeminiTestOut, ScanPromptOut, ScanPromptUpdate, ScanTraceOut

# Valores del .env al importar el modulo (antes de que el arranque los pise con
# los de la BD). Permiten que "eliminar la llave guardada" vuelva al .env en vez
# de dejar viva en memoria la llave borrada hasta el proximo reinicio.
_ENV_INGEST_KEYS = {
    "openfda_api_key": settings.openfda_api_key,
    "ncbi_api_key": settings.ncbi_api_key,
    "ncbi_email": settings.ncbi_email,
}


def _apply_ingest_keys(db: Session) -> None:
    keys = settings_store.load_ingest_keys(db)
    for name, env_value in _ENV_INGEST_KEYS.items():
        setattr(settings, name, keys[name] or env_value)

router = APIRouter(prefix="/api/config", tags=["config"])


def _mask(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 8:
        return "****"
    return f"{key[:4]}{'*' * 8}{key[-4:]}"


def _apply_ai_runtime(db: Session) -> None:
    cfg = settings_store.load_ai_config(db)
    ai_service.configure_runtime(
        provider=str(cfg["provider"]),
        ocr_enabled=bool(cfg["ocr_enabled"]),
        web_enabled=bool(cfg["web_enabled"]),
        minimax_api_key=str(cfg["minimax_api_key"]),
        minimax_model=str(cfg["minimax_model"]),
        gemini_api_key=str(cfg["gemini_api_key"]),
        gemini_model=str(cfg["gemini_model"]),
    )
    prompt_store.load_from_db(db)
    usage_meter.load_from_db(db)
    scan_trace.load_from_db(db)


AI_PROVIDERS = ("auto", "minimax", "gemini", "off")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_KEY_CHARS = 400
MAX_MODEL_CHARS = 120
# Campos del panel y a que evento de la bitacora pertenece cada uno.
_AI_FIELDS = ("ai_provider", "minimax_model", "gemini_model", "ai_ocr_enabled", "ai_web_enabled")
_AI_KEYS = ("minimax_api_key", "gemini_api_key")
_SOURCE_KEYS = ("openfda_api_key", "ncbi_api_key")
_SCAN_FIELDS = ("scan_max_tokens", "scan_max_pages", "scan_fetch_timeout", "scan_child_timeout", "scan_ai_timeout",
                "scan_retries", "scan_pause_ms")


def _audit(db: Session, action: str, entity_id: str, changes: dict, user: User) -> None:
    """Deja en la bitácora un cambio de configuración. Nunca recibe el valor de una llave."""
    from ..audit import record_action

    if changes:
        record_action(db, entity_type="config", entity_id=entity_id, action=action, new_value={**changes, "actor": user.email})
        db.commit()


def _key_change(new: str | None, had: bool) -> str | None:
    """Qué pasó con una llave, sin su valor: configurada, reemplazada o eliminada."""
    if new is None:
        return None
    if not new.strip():
        return "eliminada" if had else None
    return "reemplazada" if had else "configurada"


def _validate_config(payload: ConfigUpdate) -> None:
    if payload.ai_provider is not None and (payload.ai_provider or "auto").strip().lower() not in AI_PROVIDERS:
        raise HTTPException(status_code=422, detail="Proveedor de IA no reconocido. Use automático, MiniMax, Gemini o apagada.")
    for field in (*_AI_KEYS, *_SOURCE_KEYS):
        value = getattr(payload, field)
        if value is not None and len(value) > MAX_KEY_CHARS:
            raise HTTPException(status_code=422, detail=f"La llave supera el máximo de {MAX_KEY_CHARS} caracteres.")
        if value is not None and value.strip() and any(ch.isspace() for ch in value.strip()):
            raise HTTPException(status_code=422, detail="La llave no puede tener espacios: revise que la copió completa y sin saltos de línea.")
    for field in ("minimax_model", "gemini_model"):
        value = getattr(payload, field)
        if value is not None and len(value) > MAX_MODEL_CHARS:
            raise HTTPException(status_code=422, detail=f"El nombre del modelo supera el máximo de {MAX_MODEL_CHARS} caracteres.")
    if payload.ncbi_email is not None and payload.ncbi_email.strip() and not _EMAIL_RE.match(payload.ncbi_email.strip()):
        raise HTTPException(status_code=422, detail="El correo de contacto para NCBI no tiene un formato válido.")


def _build_config_out(db: Session) -> ConfigOut:
    cfg = settings_store.load_ai_config(db)
    ingest = settings_store.load_ingest_keys(db)
    openfda = ingest["openfda_api_key"] or settings.openfda_api_key
    ncbi = ingest["ncbi_api_key"] or settings.ncbi_api_key
    email = ingest["ncbi_email"] or settings.ncbi_email
    enabled = ai_service.is_enabled()
    gemini_on = gemini_service.is_enabled()
    minimax_on = minimax_service.is_enabled()
    prompts = prompt_store.current()
    usage = usage_meter.snapshot()
    plan = minimax_service.coding_plan_cached()
    return ConfigOut(
        gemini_enabled=enabled,
        gemini_has_key=gemini_service.has_key(),
        gemini_key_masked=_mask(gemini_service.get_api_key()),
        gemini_model=str(cfg["gemini_model"]),
        gemini_active_model=gemini_service.current_model() if gemini_on else "",
        available_models=gemini_service.list_available_models() if gemini_on else [],
        google_login_enabled=bool(settings.google_client_id),
        dev_login_enabled=settings.dev_login_enabled,
        allowed_domain=settings.allowed_email_domain,
        total_sources=db.query(Source).count(),
        total_findings=db.query(Finding).count(),
        version=__version__,
        openfda_has_key=bool(openfda),
        ncbi_has_key=bool(ncbi),
        ncbi_email=email,
        ai_enabled=enabled,
        ai_provider=str(cfg["provider"] or "auto"),
        ai_active_provider=ai_service.active_provider(),
        ai_model=ai_service.current_model() if enabled else "",
        ai_ocr_enabled=bool(cfg["ocr_enabled"]),
        ai_web_enabled=bool(cfg["web_enabled"]),
        minimax_has_key=minimax_service.has_key(),
        minimax_key_masked=_mask(minimax_service.get_api_key()),
        minimax_model=str(cfg["minimax_model"]),
        minimax_active_model=minimax_service.current_model() if minimax_on else "",
        minimax_available_models=minimax_service.list_available_models() if minimax_on else minimax_service.list_catalog_models(),
        minimax_vision_model=minimax_service.vision_model() if minimax_on else "MiniMax-M3",
        scan_max_tokens=int(prompts["max_tokens"]),
        scan_max_pages=int(prompts["max_pages"]),
        scan_fetch_timeout=int(prompts.get("fetch_timeout") or 25),
        scan_child_timeout=int(prompts.get("child_timeout") or 15),
        scan_ai_timeout=int(prompts.get("ai_timeout") or 120),
        scan_retries=int(prompts.get("retries") or 3),
        scan_pause_ms=int(prompts.get("pause_ms") or 350),
        ai_usage_prompt_tokens=int(usage.get("prompt_tokens") or 0),
        ai_usage_completion_tokens=int(usage.get("completion_tokens") or 0),
        ai_usage_total_tokens=int(usage.get("total_tokens") or 0),
        ai_usage_calls=int(usage.get("calls") or 0),
        ai_usage_last_at=str(usage.get("last_at") or ""),
        ai_usage_last_model=str(usage.get("last_model") or ""),
        minimax_plan_summary=str(plan.get("summary") or ""),
    )


@router.get("", response_model=ConfigOut)
def get_config(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    return _build_config_out(db)


@router.put("", response_model=ConfigOut)
def update_config(
    payload: ConfigUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_CONFIG_MANAGE)),
):
    _validate_config(payload)
    before = settings_store.load_ai_config(db)
    before_keys = settings_store.load_ingest_keys(db)
    prompts_before = prompt_store.current()
    ai_changes: dict = {}
    for field, old_key in (("ai_provider", "provider"), ("minimax_model", "minimax_model"), ("gemini_model", "gemini_model"),
                           ("ai_ocr_enabled", "ocr_enabled"), ("ai_web_enabled", "web_enabled")):
        new = getattr(payload, field)
        if new is None:
            continue
        new = new.strip().lower() if field == "ai_provider" else new.strip() if isinstance(new, str) else bool(new)
        old = before[old_key] if not isinstance(new, bool) else bool(before[old_key])
        if (new or ("auto" if field == "ai_provider" else new)) != (old or ("auto" if field == "ai_provider" else old)):
            ai_changes[field] = f"{old or '-'} → {new or '-'}" if not isinstance(new, bool) else new
    for field, had in (("minimax_api_key", bool(before["minimax_api_key"])), ("gemini_api_key", bool(before["gemini_api_key"]))):
        change = _key_change(getattr(payload, field), had)
        if change:
            ai_changes[field.replace("_api_key", "_llave")] = change
    source_changes: dict = {}
    for field in _SOURCE_KEYS:
        change = _key_change(getattr(payload, field), bool(before_keys[field]))
        if change:
            source_changes[field.replace("_api_key", "_llave")] = change
    if payload.ncbi_email is not None and payload.ncbi_email.strip() != (before_keys["ncbi_email"] or ""):
        source_changes["ncbi_email"] = payload.ncbi_email.strip() or "(vacío)"
    scan_changes = {
        field: f"{prompts_before.get(field.removeprefix('scan_'))} → {getattr(payload, field)}"
        for field in _SCAN_FIELDS
        if getattr(payload, field) is not None and prompts_before.get(field.removeprefix("scan_")) != getattr(payload, field)
    }
    if payload.gemini_api_key is not None:
        settings_store.set_value(db, settings_store.GEMINI_API_KEY, payload.gemini_api_key.strip())
    if payload.gemini_model is not None:
        settings_store.set_value(db, settings_store.GEMINI_MODEL, payload.gemini_model.strip())
    if payload.minimax_api_key is not None:
        settings_store.set_value(db, settings_store.MINIMAX_API_KEY, payload.minimax_api_key.strip())
    if payload.minimax_model is not None:
        settings_store.set_value(db, settings_store.MINIMAX_MODEL, payload.minimax_model.strip())
    if payload.ai_provider is not None:
        settings_store.set_value(db, settings_store.AI_PROVIDER, (payload.ai_provider or "auto").strip().lower())
    if payload.ai_ocr_enabled is not None:
        settings_store.set_value(db, settings_store.AI_OCR_ENABLED, "true" if payload.ai_ocr_enabled else "false")
    if payload.ai_web_enabled is not None:
        settings_store.set_value(db, settings_store.AI_WEB_ENABLED, "true" if payload.ai_web_enabled else "false")
    if payload.openfda_api_key is not None:
        settings_store.set_value(db, settings_store.OPENFDA_API_KEY, payload.openfda_api_key.strip())
    if payload.ncbi_api_key is not None:
        settings_store.set_value(db, settings_store.NCBI_API_KEY, payload.ncbi_api_key.strip())
    if payload.ncbi_email is not None:
        settings_store.set_value(db, settings_store.NCBI_EMAIL, payload.ncbi_email.strip())
    if payload.scan_max_tokens is not None or payload.scan_max_pages is not None or payload.scan_fetch_timeout is not None or payload.scan_child_timeout is not None or payload.scan_ai_timeout is not None or payload.scan_retries is not None or payload.scan_pause_ms is not None:
        prompt_store.save_to_db(
            db,
            max_tokens=payload.scan_max_tokens,
            max_pages=payload.scan_max_pages,
            fetch_timeout=payload.scan_fetch_timeout,
            child_timeout=payload.scan_child_timeout,
            ai_timeout=payload.scan_ai_timeout,
            retries=payload.scan_retries,
            pause_ms=payload.scan_pause_ms,
        )

    _audit(db, "config:ai", "ia", ai_changes, user)
    _audit(db, "config:source_keys", "llaves_fuentes", source_changes, user)
    _audit(db, "config:scan_limits", "vigilancia", scan_changes, user)
    _apply_ai_runtime(db)
    _apply_ingest_keys(db)
    return _build_config_out(db)


@router.get("/checklist")
def config_checklist(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    """Revisión de la configuración: qué está listo, qué falta y qué es un riesgo, con la pestaña donde se arregla."""
    from .. import config_health

    return config_health.checklist(db)


@router.get("/history")
def config_history(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    """Últimos cambios de configuración: quién, cuándo y qué. Nunca incluye el valor de una llave."""
    from .. import config_health

    return config_health.history(db)


@router.post("/test", response_model=GeminiTestOut)
def test_ai(
    payload: GeminiTestIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_CONFIG_MANAGE)),
):
    who = (payload.provider or ai_service.active_provider() or "minimax").lower()
    key = payload.minimax_api_key if who == "minimax" else payload.gemini_api_key
    if who != "minimax" and payload.gemini_api_key:
        key = payload.gemini_api_key
    if who == "minimax" and not key and payload.minimax_api_key:
        key = payload.minimax_api_key
    result = ai_service.test_connection(provider_name=who, api_key=key)
    return GeminiTestOut(
        ok=result.get("ok", False),
        message=result.get("message", ""),
        model=result.get("model", ""),
        available_models=result.get("available_models", []),
        provider=result.get("provider", who),
    )


@router.post("/detect-models", response_model=GeminiTestOut)
def detect_models(
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_CONFIG_MANAGE)),
):
    who = ai_service.provider()
    if who in ("auto", "off"):
        who = ai_service.active_provider() or ("gemini" if gemini_service.has_key() and not minimax_service.has_key() else "minimax")
    name = ai_service.PROVIDER_NAMES.get(who, who)
    if who == "gemini":
        models = gemini_service.list_available_models() if gemini_service.is_enabled() else []
        chosen = gemini_service.detect_model(force=True) or "" if gemini_service.is_enabled() else ""
        result = {"model": chosen, "available_models": models}
    else:
        result = ai_service.detect_best_models()
    return GeminiTestOut(
        ok=bool(result.get("model")),
        message=(
            f"Mejor modelo disponible: {result.get('model')}"
            if result.get("model")
            else f"No se pudo detectar un modelo de {name}. Revise que la llave esté guardada."
        ),
        model=result.get("model", ""),
        available_models=result.get("available_models", []),
        provider=who,
    )


def _prompt_out() -> ScanPromptOut:
    data = prompt_store.current()
    return ScanPromptOut(
        system=str(data["system"]),
        user=str(data["user"]),
        max_tokens=int(data["max_tokens"]),
        max_pages=int(data["max_pages"]),
        max_chars=int(data["max_chars"]),
        placeholders=["source_title", "source_url", "pages_visited", "source_context", "content", "ocr_note", "max_items"],
        defaults=prompt_store.defaults(),
    )


@router.put("/branding")
async def put_branding(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_CONFIG_MANAGE)),
):
    """Carga o reemplaza el logo institucional (PNG, JPG o WebP)."""
    from ..audit import record_action

    # Un byte de más basta para saber que se pasó: no se lee un archivo enorme entero.
    content = await file.read(branding.MAX_LOGO_BYTES + 1)
    try:
        out = branding.save_logo(db, content)
    except branding.LogoError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    record_action(
        db,
        entity_type="config",
        entity_id="branding",
        action="branding_logo_update",
        new_value={"bytes": len(content), "type": branding.detect_type(content), "file": (file.filename or "")[:120]},
    )
    db.commit()
    return out


@router.delete("/branding")
def delete_branding(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    """Quita el logo cargado y vuelve al distintivo del sistema."""
    from ..audit import record_action

    out = branding.remove_logo(db)
    record_action(db, entity_type="config", entity_id="branding", action="branding_logo_remove")
    db.commit()
    return out


@router.get("/prompts", response_model=ScanPromptOut)
def get_prompts(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    prompt_store.load_from_db(db)
    return _prompt_out()


@router.put("/prompts", response_model=ScanPromptOut)
def update_prompts(
    payload: ScanPromptUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_CONFIG_MANAGE)),
):
    prompt_store.save_to_db(
        db,
        system=payload.system,
        user=payload.user,
        max_tokens=payload.max_tokens,
        max_pages=payload.max_pages,
        max_chars=payload.max_chars,
    )
    _audit(db, "config:prompts", "prompts", {
        "sistema": payload.system is not None, "usuario": payload.user is not None,
        **{k: v for k, v in (("max_tokens", payload.max_tokens), ("max_pages", payload.max_pages), ("max_chars", payload.max_chars)) if v is not None},
    }, user)
    return _prompt_out()


@router.post("/prompts/reset", response_model=ScanPromptOut)
def reset_prompts(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    prompt_store.reset_to_defaults(db)
    _audit(db, "config:prompts_reset", "prompts", {"restaurado": True}, user)
    return _prompt_out()


def _search_out(cfg: dict, db: Session) -> dict:
    from .. import source_profile, web_search

    out = dict(cfg)
    out["brave_api_key_masked"] = _mask(source_profile.brave_api_key(db))
    out["cooldown"] = web_search.cooldown_status()
    out["engine_labels"] = source_profile.ENGINE_LABELS
    out["limits"] = {k: list(v) for k, v in source_profile.SEARCH_LIMITS.items()}
    return out


@router.get("/source-options")
def get_source_options(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    from .. import source_profile

    return source_profile.load_options(db)


@router.put("/source-options")
def update_source_options(
    payload: dict,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_CONFIG_MANAGE)),
):
    from .. import source_profile

    try:
        out = source_profile.save_options(db, payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _audit(db, "config:source_options", "parametros_fuentes", {"listas": sorted(str(k) for k in (payload or {}))[:20]}, user)
    return out


@router.post("/source-options/reset")
def reset_source_options(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    from .. import source_profile

    out = source_profile.reset_options(db)
    _audit(db, "config:source_options_reset", "parametros_fuentes", {"restaurado": True}, user)
    return out


@router.get("/web-search")
def get_web_search(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    from .. import source_profile

    return _search_out(source_profile.load_search(db), db)


@router.put("/web-search")
def update_web_search(
    payload: dict,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_CONFIG_MANAGE)),
):
    from .. import source_profile
    from ..audit import record_action

    before = source_profile.load_search(db)
    try:
        cfg = source_profile.save_search(db, payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # Bitacora con antes y despues (sin la llave de Brave). RF-006: activar o
    # desactivar una categoria de busqueda queda registrado.
    hidden = {"brave_api_key", "brave_api_key_set", "brave_api_key_masked", "limits"}
    changed = [k for k in cfg if k not in hidden and before.get(k) != cfg.get(k)]
    if changed:
        record_action(
            db,
            entity_type="config",
            entity_id="web_search",
            action="config:web_search",
            old_value={k: before.get(k) for k in changed},
            new_value={k: cfg.get(k) for k in changed},
        )
        db.commit()
    # Motores, llave o servidor de busqueda nuevos: se prueban en la proxima
    # vigilancia, sin esperar a que venza el plazo de "dominio ya buscado".
    if {"engines", "searxng_url", "sitemap_fallback"} & set(changed) or "brave_api_key" in payload:
        from .. import search_knowledge

        search_knowledge.clear_searched(db)
    return _search_out(cfg, db)


@router.post("/web-search/reset")
def reset_web_search(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    from .. import source_profile, web_search

    web_search.reset_cooldowns()
    return _search_out(source_profile.reset_search(db), db)


@router.post("/web-search/cooldowns/clear")
def clear_search_cooldowns(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    from .. import source_profile, web_search

    web_search.reset_cooldowns()
    return _search_out(source_profile.load_search(db), db)


@router.post("/web-search/test")
def test_web_search(
    payload: dict,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_CONFIG_MANAGE)),
):
    """Ejecuta una consulta libre con la cascada de motores (diagnostico)."""
    from .. import source_profile, web_search

    query = str(payload.get("query") or "").strip()[:300]
    if not query:
        raise HTTPException(status_code=422, detail="Escriba una consulta.")
    cfg = source_profile.load_search(db)
    # Con "site:dominio" la prueba usa la misma regla que el escaneo: un motor
    # solo cuenta si trae resultados de ese dominio.
    site = re.search(r"\bsite:([^\s/]+)", query, re.I)
    domain = site.group(1).lower().removeprefix("www.") if site else ""
    return web_search.search(query, cfg=cfg, brave_key=source_profile.brave_api_key(db), domain=domain)


@router.post("/usage/reset", response_model=ConfigOut)
def reset_usage(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    usage_meter.reset(db)
    _audit(db, "config:usage_reset", "ia", {"contador": "reiniciado"}, user)
    return _build_config_out(db)


@router.get("/scan-traces", response_model=list[ScanTraceOut])
def list_scan_traces(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    scan_trace.load_from_db(db)
    return [ScanTraceOut(**row) for row in scan_trace.list_traces()]


@router.post("/scan-traces/clear")
def clear_scan_traces(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    scan_trace.clear(db)
    _audit(db, "config:scan_traces_clear", "vigilancia", {"trazas": "borradas"}, user)
    return {"ok": True, "cleared": True}


@router.get("/usage", response_model=ConfigOut)
def refresh_usage(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    """Relee el saldo MiniMax (red) y el contador local de tokens."""
    if minimax_service.has_key():
        minimax_service.coding_plan_remains(cache_seconds=0)
    return _build_config_out(db)


# --------------------------------------------------------------------------- #
#  Tareas programadas del worker (P0-4 vigilancia y P1-4 duplicados)
# --------------------------------------------------------------------------- #
class ScheduleRunOut(BaseModel):
    id: int
    task: str
    label: str = ""
    status: str
    origin: str = ""
    triggered_by: str = ""
    started_at: datetime
    finished_at: datetime | None = None
    items_found: int = 0
    items_new: int = 0
    message: str = ""
    jobs_total: int = 0
    jobs_pending: int = 0
    cycle_code: str = ""


class ScheduleTaskOut(BaseModel):
    task: str
    label: str
    enabled: bool
    interval_hours: int
    next_run_at: datetime | None = None
    last_run: ScheduleRunOut | None = None


class ScheduleOut(BaseModel):
    scan_enabled: bool
    scan_interval_hours: int
    dedup_enabled: bool
    dedup_interval_hours: int
    worker_enabled: bool
    worker_running: bool
    worker_interval_seconds: int
    tasks: list[ScheduleTaskOut]


class ScheduleUpdate(BaseModel):
    scan_enabled: bool | None = None
    scan_interval_hours: int | None = None
    dedup_enabled: bool | None = None
    dedup_interval_hours: int | None = None


def _schedule_out(db: Session) -> ScheduleOut:
    from ..worker import is_running

    data = scheduler_service.schedule_overview(db)
    return ScheduleOut(
        **data,
        worker_enabled=bool(settings.ingest_worker_enabled),
        worker_running=is_running(),
        worker_interval_seconds=max(5, int(settings.ingest_worker_interval_seconds or 20)),
    )


@router.get("/schedule", response_model=ScheduleOut)
def get_schedule(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Estado de las tareas programadas. Lectura para todo perfil autenticado."""
    return _schedule_out(db)


@router.put("/schedule", response_model=ScheduleOut)
def update_schedule(
    payload: ScheduleUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_CONFIG_MANAGE)),
):
    before = settings_store.load_schedule(db)
    try:
        after = settings_store.save_schedule(db, **payload.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    from ..audit import record_action

    record_action(
        db,
        entity_type="scheduled_runs",
        entity_id="config",
        action="schedule:config",
        old_value=before,
        new_value=after,
    )
    db.commit()
    return _schedule_out(db)


@router.get("/schedule/runs", response_model=list[ScheduleRunOut])
def list_schedule_runs(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    task: str | None = Query(None),
    limit: int = Query(30, ge=1, le=200),
):
    """Registro de ejecucion de las tareas programadas, la mas reciente primero."""
    return scheduler_service.list_runs(db, task=task, limit=limit)


@router.post("/schedule/{task}/run", response_model=ScheduleRunOut)
def run_schedule_task(
    task: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Ejecuta ya la tarea, fuera de su horario. Queda registrada como manual."""
    meta = scheduler_service.TASKS.get(task)
    if meta is None:
        raise HTTPException(status_code=404, detail="Tarea programada desconocida.")
    if not has_permission(user, meta["permission"]):
        raise HTTPException(
            status_code=403,
            detail=(
                f"El perfil '{role_label(effective_role(user))}' no tiene el permiso requerido "
                f"({meta['permission']}) para ejecutar {meta['label'].lower()}."
            ),
        )
    run = scheduler_service.run_task(db, task, origin="manual", triggered_by=user.email)
    if task == scheduler_service.TASK_SCAN and run.status == "en_curso":
        from ..worker import kick

        kick()
    return scheduler_service.run_out(db, run)


# --------------------------------------------------------------------------- #
#  Reglas de horizonte (paginas web) — solo superadministrador
# --------------------------------------------------------------------------- #
HORIZON_RULES_NOTICE = (
    "Los cambios aplican a las señales que se capturen desde ahora; "
    "las ya capturadas no se reclasifican"
)


class HorizonRulesIn(BaseModel):
    inminente: list[str]
    transicional: list[str]
    emergente: list[str]
    default: str = ""


class HorizonRulesOut(HorizonRulesIn):
    defaults: dict
    notice: str = HORIZON_RULES_NOTICE


def _horizon_out(rules: dict) -> HorizonRulesOut:
    return HorizonRulesOut(**rules, defaults=settings_store.default_horizon_rules())


@router.get("/horizon-rules", response_model=HorizonRulesOut)
def get_horizon_rules(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    return _horizon_out(settings_store.load_horizon_rules(db))


@router.put("/horizon-rules", response_model=HorizonRulesOut)
def update_horizon_rules(
    payload: HorizonRulesIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_CONFIG_MANAGE)),
):
    from .. import scraper
    from ..audit import record_action

    before = settings_store.load_horizon_rules(db)
    try:
        after = settings_store.save_horizon_rules(db, payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # Este proceso recompila ya; los demas (worker) al ver el nuevo token de version.
    scraper.refresh_horizon_rules(db)
    changed = [k for k in after if before.get(k) != after.get(k)]
    if changed:
        record_action(
            db,
            entity_type="config",
            entity_id="horizon_rules",
            action="config:horizon_rules",
            old_value={k: before.get(k) for k in changed},
            new_value={k: after.get(k) for k in changed},
        )
        db.commit()
    return _horizon_out(after)


# --------------------------------------------------------------------------- #
#  Ajustes finos de la IA: dónde se usa, temperatura y límites
# --------------------------------------------------------------------------- #
@router.get("/ai-tuning")
def get_ai_tuning(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    from .. import ai_tuning

    return ai_tuning.describe(db)


@router.put("/ai-tuning")
def update_ai_tuning(payload: dict, db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    """Guarda los usos encendidos, las temperaturas y los límites. Lo que no llega se conserva."""
    from .. import ai_tuning

    before = ai_tuning.load(db)
    merged = {**before, **{k: v for k, v in (payload or {}).items() if k != "features"}}
    merged["features"] = {name: {**before["features"].get(name, {}), **(value if isinstance(value, dict) else {})}
                          for name, value in {**before["features"], **((payload or {}).get("features") or {})}.items()}
    try:
        after = ai_tuning.save(db, merged)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    changes: dict = {}
    for name, value in after["features"].items():
        old = before["features"].get(name, {})
        if old.get("enabled") != value["enabled"]:
            changes[f"{name}.encendido"] = value["enabled"]
        if old.get("temperature") != value["temperature"]:
            changes[f"{name}.temperatura"] = f"{old.get('temperature')} → {value['temperature']}"
    for key in ("max_output_tokens", "timeout_s", "top_p", "translation_mode"):
        if before.get(key) != after.get(key):
            changes[key] = f"{before.get(key)} → {after.get(key)}"
    _audit(db, "config:ai_tuning", "ia_ajustes", changes, user)
    return ai_tuning.describe(db)


@router.post("/ai-tuning/reset")
def reset_ai_tuning(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    from .. import ai_tuning

    ai_tuning.reset(db)
    _audit(db, "config:ai_tuning", "ia_ajustes", {"restaurado": True}, user)
    return ai_tuning.describe(db)


# --------------------------------------------------------------------------- #
#  Páginas públicas: encendido, textos, campos, logo y enlaces
# --------------------------------------------------------------------------- #
def _base_url(request: Request) -> str:
    return (settings.public_base_url or str(request.base_url)).rstrip("/")


@router.get("/public-site")
def get_public_site(request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    from .. import public_site

    return public_site.admin_view(db, _base_url(request))


@router.put("/public-site")
def update_public_site(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_CONFIG_MANAGE)),
):
    """Guarda los cambios de las páginas públicas. Solo llega lo que cambia; lo demás se conserva."""
    from .. import public_site

    try:
        _cfg, changed = public_site.save(db, payload)
    except public_site.PublicSiteError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _audit(db, "config:public_site", "paginas_publicas", changed, user)
    return public_site.admin_view(db, _base_url(request))


@router.post("/public-site/reset")
def reset_public_site(request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    from .. import public_site

    public_site.reset(db)
    _audit(db, "config:public_site_reset", "paginas_publicas", {"restaurado": True}, user)
    return public_site.admin_view(db, _base_url(request))


@router.put("/public-site/logo")
async def upload_public_logo(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(P_CONFIG_MANAGE)),
):
    """Logo propio de las páginas públicas. Sin él se usa el institucional."""
    from .. import public_site

    content = await file.read(branding.MAX_LOGO_BYTES + 1)
    try:
        out = public_site.save_logo(db, content)
    except branding.LogoError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _audit(db, "config:public_logo", "paginas_publicas", {"logo": "cargado", "bytes": len(content)}, user)
    return out


@router.delete("/public-site/logo")
def delete_public_logo(db: Session = Depends(get_db), user: User = Depends(require_permission(P_CONFIG_MANAGE))):
    from .. import public_site

    out = public_site.remove_logo(db)
    _audit(db, "config:public_logo", "paginas_publicas", {"logo": "quitado"}, user)
    return out
