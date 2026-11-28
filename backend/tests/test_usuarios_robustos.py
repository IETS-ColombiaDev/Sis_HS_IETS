"""Usuarios: historia de la cuenta, motivo, actividad, cierre de sesiones y exporte."""
from __future__ import annotations

import datetime as dt

import pytest

from frente_a_helpers import Harness

from app.models import AuditLog, User
from app.routers import users


@pytest.fixture()
def h():
    harness = Harness(users)
    harness.db.query(AuditLog).delete()
    harness.db.commit()
    yield harness
    harness.close()


def _create(h, email="nueva@iets.org.co", role="evaluador_clinico"):
    res = h.as_role("superadmin").client.post("/api/users", json={"email": email, "name": "Persona Nueva", "role": role})
    assert res.status_code == 201, res.text
    return res.json()["user"]


def test_account_history_tells_role_changes_and_deactivation_with_reason(h):
    user = _create(h)
    uid = user["id"]
    h.client.put(f"/api/users/{uid}", json={"role": "evaluador_tecnico", "reason": "Cambio de equipo"})
    h.client.put(f"/api/users/{uid}", json={"name": "Persona Renombrada"})
    h.client.put(f"/api/users/{uid}/active", json={"is_active": False, "reason": "Se retiró del IETS"})
    h.client.put(f"/api/users/{uid}/active", json={"is_active": True})
    h.client.post(f"/api/users/{uid}/reset-password")

    data = h.client.get(f"/api/users/{uid}/overview").json()
    kinds = [e["kind"] for e in data["history"]]
    assert kinds == ["password_reset", "activate", "deactivate", "rename", "role_change", "create"]
    by_kind = {e["kind"]: e for e in data["history"]}
    assert by_kind["role_change"]["detail"] == "Evaluador clínico → Evaluador técnico · Motivo: Cambio de equipo"
    assert by_kind["deactivate"]["detail"] == "Motivo: Se retiró del IETS"
    assert by_kind["create"]["detail"] == "Perfil inicial: Evaluador clínico"
    assert by_kind["rename"]["detail"] == "Persona Nueva → Persona Renombrada"
    assert all(e["by"] == "superadmin@iets.org.co" for e in data["history"])
    # Sin cambio real no se registra nada.
    own = h.db.query(AuditLog).filter(AuditLog.action.like("users:%"))
    before = own.count()
    h.client.put(f"/api/users/{uid}", json={"role": "evaluador_tecnico", "name": "Persona Renombrada"})
    h.db.expire_all()
    assert own.count() == before == 5


def test_overview_shows_recent_activity_and_failed_logins(h):
    user = h.users["evaluador_tecnico"]
    now = dt.datetime.now(dt.timezone.utc)
    for minutes, entity, action in ((30, "cycles", "cycle:transition"), (20, "notes", "note:create")):
        h.db.add(AuditLog(user_id=user.id, user_email=user.email, entity_type=entity, entity_id="1", action=action, occurred_at=now - dt.timedelta(minutes=minutes), request_id=f"r{minutes}"))
    for i in range(3):
        h.db.add(AuditLog(user_email=user.email.upper(), entity_type="auth", entity_id="0", action="auth:login_failed", occurred_at=now - dt.timedelta(minutes=5 + i)))
    h.db.commit()

    data = h.as_role("superadmin").client.get(f"/api/users/{user.id}/overview").json()
    assert [r["label"] for r in data["recent"]] == ["Escribió una nota", "Cambió la etapa de un ciclo"]
    assert data["actions_30d"] == 2 and data["failed_logins_30d"] == 3

    listed = {u["id"]: u for u in h.client.get("/api/users").json()}
    assert listed[user.id]["actions_30d"] == 2 and listed[h.users["revisor_pares"].id]["actions_30d"] == 0
    assert h.client.get("/api/users/99999/overview").status_code == 404


def test_close_sessions_invalidates_tokens_without_touching_the_password(h):
    user = h.users["evaluador_clinico"]
    before = (user.token_version or 0, user.password_hash)
    res = h.as_role("superadmin").client.post(f"/api/users/{user.id}/logout")
    assert res.status_code == 200
    h.db.expire_all()
    fresh = h.db.get(User, user.id)
    assert fresh.token_version == before[0] + 1 and fresh.password_hash == before[1]
    assert h.db.query(AuditLog).filter(AuditLog.action == "users:logout").count() == 1
    own = h.client.post(f"/api/users/{h.users['superadmin'].id}/logout")
    assert own.status_code == 400


def test_export_lists_accounts_without_secrets_and_is_audited(h):
    _create(h, "=formula@iets.org.co")
    res = h.client.get("/api/users/export")
    assert res.status_code == 200 and res.headers["content-type"].startswith("text/csv")
    text = res.content.decode("utf-8-sig")
    lines = text.splitlines()
    assert lines[0] == "Nombre;Correo;Perfil;Estado;Bloqueada;Contraseña temporal pendiente;Tiene contraseña;Último acceso;Acciones en 30 días;Creada"
    assert len(lines) == 1 + h.db.query(User).count()
    assert "'=formula@iets.org.co" in text and "pbkdf2" not in text and "$2b$" not in text
    row = next(line for line in lines if "formula" in line).split(";")
    assert row[2] == "Evaluador clínico" and row[3] == "Activa" and row[5] == "Sí"
    h.db.expire_all()
    assert h.db.query(AuditLog).filter(AuditLog.action == "users:export").one().new_value == {"rows": len(lines) - 1}


def test_everything_needs_user_manage(h):
    user = h.users["evaluador_clinico"]
    client = h.as_role("evaluador_tecnico").client
    assert client.get("/api/users/export").status_code == 403
    assert client.get(f"/api/users/{user.id}/overview").status_code == 403
    assert client.post(f"/api/users/{user.id}/logout").status_code == 403
