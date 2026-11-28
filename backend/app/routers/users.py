"""Administracion de usuarios y perfiles RBAC (solo superadministradores).

CRUD completo con salvaguardas de gobierno:
- nunca queda el sistema sin un superadministrador activo;
- nadie se quita a si mismo el perfil ni se desactiva;
- una cuenta con actividad registrada no se elimina (se desactiva), para no
  romper la trazabilidad de la bitacora;
- las contrasenas temporales se entregan una sola vez y obligan a cambiarlas.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import audit, rbac
from ..database import get_db
from ..deps import get_current_user, require_permission
from ..models import AlertEvent, AlertSubscription, AuditLog, User
from ..rbac import P_USER_MANAGE
from ..schemas import (
    PermissionOption,
    RoleOption,
    UserActiveUpdate,
    UserCreate,
    UserCredentialOut,
    UserOut,
    UserRoleUpdate,
    UserUpdate,
)
from ..security import generate_temporary_password, hash_password, password_problems
from .auth import user_out

router = APIRouter(prefix="/api/users", tags=["users"])

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _get(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Usuario no encontrado")
    return user


def _other_active_superadmins(db: Session, exclude_id: int) -> int:
    return (
        db.query(User)
        .filter(User.id != exclude_id, User.role == rbac.SUPERADMIN, User.is_active == True)  # noqa: E712
        .count()
    )


def _guard_last_superadmin(db: Session, user: User, *, new_role: str | None, new_active: bool | None) -> None:
    """Impide dejar el sistema sin ningun superadministrador activo."""
    if rbac.canonical_role(user.role) != rbac.SUPERADMIN or not user.is_active:
        return
    loses_role = new_role is not None and new_role != rbac.SUPERADMIN
    loses_active = new_active is False
    if (loses_role or loses_active) and _other_active_superadmins(db, user.id) == 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Es el único superadministrador activo. Asigne ese perfil a otra persona antes de cambiarlo.",
        )


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _actions_30d(db: Session) -> dict[int, int]:
    """Acciones registradas por cada persona en los últimos 30 días (sin contar accesos)."""
    since = datetime.now(timezone.utc) - timedelta(days=30)
    rows = (
        db.query(AuditLog.user_id, func.count(AuditLog.id))
        .filter(AuditLog.user_id.isnot(None), AuditLog.occurred_at >= since, AuditLog.entity_type != "auth")
        .group_by(AuditLog.user_id)
        .all()
    )
    return {int(uid): int(n) for uid, n in rows}


def _apply_changes(db: Session, admin: User, user: User, *, role: str | None, is_active: bool | None, reason: str = "") -> None:
    if user.id == admin.id and role is not None and role != rbac.SUPERADMIN:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No puede quitarse a sí mismo el perfil de superadministrador.",
        )
    if user.id == admin.id and is_active is False:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No puede desactivarse a sí mismo.")
    _guard_last_superadmin(db, user, new_role=role, new_active=is_active)
    reason = (reason or "").strip()[:500]
    extra = {"reason": reason} if reason else {}
    if role is not None and role != user.role:
        audit.record_action(
            db,
            entity_type="users",
            entity_id=str(user.id),
            action="users:role_change",
            old_value={"role": user.role},
            new_value={"role": role, "email": user.email, "by": admin.email, **extra},
        )
        user.role = role
    if is_active is not None and is_active != user.is_active:
        user.is_active = is_active
        audit.record_action(
            db,
            entity_type="users",
            entity_id=str(user.id),
            action="users:activate" if is_active else "users:deactivate",
            new_value={"email": user.email, "by": admin.email, **extra},
        )
        if not is_active:
            # La sesion abierta muere en la siguiente peticion.
            user.token_version = int(user.token_version or 0) + 1


@router.get("", response_model=list[UserOut])
def list_users(db: Session = Depends(get_db), admin: User = Depends(require_permission(P_USER_MANAGE))):
    users = db.query(User).order_by(User.created_at.desc()).all()
    counts = _actions_30d(db)
    out = []
    for u in users:
        item = user_out(u)
        item.actions_30d = counts.get(u.id, 0)
        out.append(item)
    return out


@router.get("/roles", response_model=list[RoleOption])
def list_roles(user: User = Depends(get_current_user)):
    """Catalogo de perfiles con su matriz de permisos, para la interfaz de admin."""
    return [
        RoleOption(
            code=code,
            label=rbac.ROLE_LABELS[code],
            permissions=sorted(rbac.ROLE_PERMISSIONS[code]),
            description=rbac.ROLE_DESCRIPTIONS.get(code, ""),
        )
        for code in rbac.ROLES
    ]


@router.get("/permissions", response_model=list[PermissionOption])
def list_permissions(user: User = Depends(get_current_user)):
    """Nombre legible y alcance de cada permiso, en el orden de la matriz."""
    return [
        PermissionOption(code=code, label=label, description=desc)
        for code, (label, desc) in rbac.PERMISSION_LABELS.items()
    ]


@router.post("", response_model=UserCredentialOut, status_code=201)
def create_user(
    payload: UserCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(P_USER_MANAGE)),
):
    """Alta de cuenta con contrasena temporal que se cambia en el primer ingreso."""
    email = payload.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=422, detail="El correo no tiene un formato válido.")
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=409, detail=f"Ya existe una cuenta con el correo {email}.")

    password = payload.password.strip() if payload.password else ""
    generated = not password
    if generated:
        password = generate_temporary_password()
    else:
        problems = password_problems(password, email=email)
        if problems:
            raise HTTPException(status_code=422, detail=" ".join(problems))

    user = User(
        email=email,
        name=payload.name.strip() or email.split("@")[0].replace(".", " "),
        role=payload.role,
        is_active=True,
        password_hash=hash_password(password),
        must_change_password=True,
    )
    db.add(user)
    db.flush()
    audit.record_action(
        db,
        entity_type="users",
        entity_id=str(user.id),
        action="users:create",
        new_value={"email": user.email, "role": user.role, "by": admin.email},
    )
    db.commit()
    db.refresh(user)
    return UserCredentialOut(
        user=user_out(user),
        temporary_password=password if generated else "",
        message=(
            "Cuenta creada. Entregue la contraseña temporal por un canal seguro: "
            "se mostrará una sola vez y deberá cambiarse en el primer ingreso."
            if generated
            else "Cuenta creada con la contraseña indicada; deberá cambiarse en el primer ingreso."
        ),
    )


@router.get("/export")
def export_users(db: Session = Depends(get_db), admin: User = Depends(require_permission(P_USER_MANAGE))):
    """Listado de cuentas en CSV. Queda en la bitácora. No incluye contraseñas."""
    import csv
    import io

    users = db.query(User).order_by(User.name.asc(), User.email.asc()).all()
    counts = _actions_30d(db)
    now = datetime.now(timezone.utc)

    def safe(value) -> str:
        text = "" if value is None else str(value)
        return "'" + text if text[:1] in ("=", "+", "-", "@") else text

    def when(value) -> str:
        return value.isoformat() if value else ""

    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\n")
    writer.writerow([
        "Nombre", "Correo", "Perfil", "Estado", "Bloqueada", "Contraseña temporal pendiente", "Tiene contraseña",
        "Último acceso", "Acciones en 30 días", "Creada",
    ])
    for u in users:
        locked = u.locked_until is not None and _aware(u.locked_until) > now
        writer.writerow([
            safe(u.name), safe(u.email), rbac.role_label(rbac.real_role(u)), "Activa" if u.is_active else "Inactiva",
            "Sí" if locked else "No", "Sí" if u.must_change_password else "No", "Sí" if u.password_hash else "No",
            when(u.last_login), counts.get(u.id, 0), when(u.created_at),
        ])
    audit.record_action(db, entity_type="users", entity_id="listado", action="users:export", new_value={"rows": len(users)})
    db.commit()
    return Response(
        content="\ufeff" + buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="usuarios_y_perfiles.csv"'},
    )


@router.get("/{user_id}", response_model=UserOut)
def get_user(user_id: int, db: Session = Depends(get_db), admin: User = Depends(require_permission(P_USER_MANAGE))):
    return user_out(_get(db, user_id))


@router.put("/{user_id}", response_model=UserOut)
def update_user(
    user_id: int,
    payload: UserUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(P_USER_MANAGE)),
):
    user = _get(db, user_id)
    _apply_changes(db, admin, user, role=payload.role, is_active=payload.is_active, reason=payload.reason)
    if payload.name is not None:
        name = payload.name.strip()
        if not name:
            raise HTTPException(status_code=422, detail="El nombre no puede quedar vacío.")
        if name != (user.name or ""):
            audit.record_action(
                db,
                entity_type="users",
                entity_id=str(user.id),
                action="users:rename",
                old_value={"name": user.name},
                new_value={"name": name, "by": admin.email},
            )
        user.name = name
    db.commit()
    db.refresh(user)
    return user_out(user)


@router.put("/{user_id}/role", response_model=UserOut)
def update_role(
    user_id: int,
    payload: UserRoleUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(P_USER_MANAGE)),
):
    user = _get(db, user_id)
    _apply_changes(db, admin, user, role=payload.role, is_active=None)
    db.commit()
    db.refresh(user)
    return user_out(user)


@router.put("/{user_id}/active", response_model=UserOut)
def update_active(
    user_id: int,
    payload: UserActiveUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(P_USER_MANAGE)),
):
    user = _get(db, user_id)
    _apply_changes(db, admin, user, role=None, is_active=payload.is_active, reason=payload.reason)
    db.commit()
    db.refresh(user)
    return user_out(user)


@router.post("/{user_id}/reset-password", response_model=UserCredentialOut)
def reset_password(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(P_USER_MANAGE)),
):
    """Genera una contrasena temporal, desbloquea y cierra las sesiones abiertas."""
    user = _get(db, user_id)
    password = generate_temporary_password()
    user.password_hash = hash_password(password)
    user.must_change_password = True
    user.failed_logins = 0
    user.locked_until = None
    user.token_version = int(user.token_version or 0) + 1
    audit.record_action(
        db,
        entity_type="users",
        entity_id=str(user.id),
        action="auth:password_reset",
        new_value={"email": user.email, "by": admin.email},
    )
    db.commit()
    db.refresh(user)
    return UserCredentialOut(
        user=user_out(user),
        temporary_password=password,
        message="Contraseña restablecida. Se mostrará una sola vez; las sesiones abiertas se cerraron.",
    )


@router.post("/{user_id}/unlock", response_model=UserOut)
def unlock_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(P_USER_MANAGE)),
):
    user = _get(db, user_id)
    user.failed_logins = 0
    user.locked_until = None
    audit.record_action(
        db,
        entity_type="users",
        entity_id=str(user.id),
        action="auth:unlocked",
        new_value={"email": user.email, "by": admin.email},
    )
    db.commit()
    db.refresh(user)
    return user_out(user)


@router.delete("/{user_id}", status_code=204)
def delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(P_USER_MANAGE)),
):
    """Elimina una cuenta sin actividad. Con actividad, se exige desactivarla."""
    user = _get(db, user_id)
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="No puede eliminar su propia cuenta.")
    _guard_last_superadmin(db, user, new_role=None, new_active=False)
    activity = db.query(AuditLog).filter(AuditLog.user_id == user.id).count()
    if activity or user.last_login is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                "La cuenta tiene actividad registrada en la bitácora y no puede eliminarse sin "
                "perder trazabilidad. Desactívela: dejará de tener acceso y su historia se conserva."
            ),
        )
    db.query(AlertSubscription).filter(AlertSubscription.user_id == user.id).delete()
    db.query(AlertEvent).filter(AlertEvent.user_id == user.id).delete()
    audit.record_action(
        db,
        entity_type="users",
        entity_id=str(user.id),
        action="users:delete",
        old_value={"email": user.email, "role": user.role, "at": datetime.now(timezone.utc)},
    )
    db.delete(user)
    db.commit()
    return Response(status_code=204)


# --------------------------------------------------------------------------- #
#  Historia de la cuenta, actividad, cierre de sesiones y exporte
# --------------------------------------------------------------------------- #
HISTORY_LABELS = {
    "users:create": "Cuenta creada",
    "users:role_change": "Cambio de perfil",
    "users:deactivate": "Cuenta desactivada",
    "users:activate": "Cuenta activada",
    "users:rename": "Cambio de nombre",
    "users:logout": "Sesiones cerradas por un administrador",
    "auth:password_reset": "Contraseña restablecida por un administrador",
    "auth:password_changed": "La persona cambió su contraseña",
    "auth:unlocked": "Cuenta desbloqueada",
    "auth:locked": "Cuenta bloqueada por intentos fallidos",
}


def _history(db: Session, user: User) -> list[dict]:
    """Lo que le pasó a la cuenta, del evento más reciente al más antiguo."""
    rows = (
        db.query(AuditLog)
        .filter(
            AuditLog.entity_type == "users",
            AuditLog.entity_id == str(user.id),
            AuditLog.action.in_(tuple(HISTORY_LABELS)),
        )
        .order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
        .limit(60)
        .all()
    )
    out = []
    for ev in rows:
        new = ev.new_value if isinstance(ev.new_value, dict) else {}
        old = ev.old_value if isinstance(ev.old_value, dict) else {}
        detail = ""
        if ev.action == "users:role_change":
            detail = f"{rbac.role_label(old.get('role') or '')} → {rbac.role_label(new.get('role') or '')}"
        elif ev.action == "users:create":
            detail = f"Perfil inicial: {rbac.role_label(new.get('role') or '')}"
        elif ev.action == "users:rename":
            detail = f"{old.get('name') or '-'} → {new.get('name') or '-'}"
        if new.get("reason"):
            detail = f"{detail} · Motivo: {new['reason']}" if detail else f"Motivo: {new['reason']}"
        out.append(
            {
                "kind": ev.action.split(":", 1)[1],
                "label": HISTORY_LABELS[ev.action],
                "detail": detail,
                "at": ev.occurred_at.isoformat() if ev.occurred_at else "",
                "by": new.get("by") or ev.user_email or "",
            }
        )
    return out


@router.get("/{user_id}/overview")
def user_overview(user_id: int, db: Session = Depends(get_db), admin: User = Depends(require_permission(P_USER_MANAGE))):
    """Historia de la cuenta y lo último que hizo la persona, para decidir con contexto."""
    from .. import activity_service

    user = _get(db, user_id)
    since = datetime.now(timezone.utc) - timedelta(days=30)
    failed = (
        db.query(func.count(AuditLog.id))
        .filter(AuditLog.entity_type == "auth", AuditLog.action == "auth:login_failed", AuditLog.occurred_at >= since)
        .filter(func.lower(AuditLog.user_email) == (user.email or "").lower())
        .scalar()
        or 0
    )
    return {
        "user": user_out(user),
        "history": _history(db, user),
        "recent": activity_service.recent(db, user, limit=10),
        "actions_30d": _actions_30d(db).get(user.id, 0),
        "failed_logins_30d": int(failed),
    }


@router.post("/{user_id}/logout", response_model=UserOut)
def close_sessions(user_id: int, db: Session = Depends(get_db), admin: User = Depends(require_permission(P_USER_MANAGE))):
    """Cierra las sesiones abiertas de la persona sin tocar su contraseña."""
    user = _get(db, user_id)
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="Para cerrar su propia sesión use «Cerrar sesión» en el menú.")
    user.token_version = int(user.token_version or 0) + 1
    audit.record_action(db, entity_type="users", entity_id=str(user.id), action="users:logout", new_value={"email": user.email, "by": admin.email})
    db.commit()
    db.refresh(user)
    return user_out(user)
