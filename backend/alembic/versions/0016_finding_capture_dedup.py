"""Desduplicacion de senales dentro de la misma fuente (D-02).

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-16 10:00:00

- `findings.name_key`: nombre normalizado de la senal (minusculas, sin tildes ni
  simbolos de marca, espacios simples). Con indice, porque cada captura lo busca.
- `findings.last_seen_at`: fecha de la ultima vez que la fuente volvio a traer
  la senal. La fila conserva la primera captura (`created_at`).
- `findings.capture_count`: cuantas veces se capturo.

Las filas existentes quedan con `name_key` vacio: se completa en la siguiente
captura de su fuente (ver `signal_dedup.consolidate`).

Reversible e idempotente.
"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa

revision: str = '0016'
down_revision: Union[str, Sequence[str], None] = '0015'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'findings'
INDEX = 'ix_findings_name_key'
_COLUMNS = [
    sa.Column('name_key', sa.String(length=400), nullable=False, server_default=''),
    sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('capture_count', sa.Integer(), nullable=False, server_default='1'),
]


def _existing() -> set[str]:
    if context.is_offline_mode():
        return set()
    return {c['name'] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}


def _indexes() -> set[str]:
    if context.is_offline_mode():
        return set()
    return {i['name'] for i in sa.inspect(op.get_bind()).get_indexes(TABLE)}


def upgrade() -> None:
    present = _existing()
    missing = [c for c in _COLUMNS if c.name not in present]
    if missing:
        with op.batch_alter_table(TABLE, schema=None) as batch_op:
            for column in missing:
                batch_op.add_column(column.copy())
    if INDEX not in _indexes():
        with op.batch_alter_table(TABLE, schema=None) as batch_op:
            batch_op.create_index(INDEX, ['name_key'], unique=False)


def downgrade() -> None:
    if context.is_offline_mode() or INDEX in _indexes():
        with op.batch_alter_table(TABLE, schema=None) as batch_op:
            batch_op.drop_index(INDEX)
    present = _existing()
    drop = [c.name for c in _COLUMNS if context.is_offline_mode() or c.name in present]
    if drop:
        with op.batch_alter_table(TABLE, schema=None) as batch_op:
            for name in drop:
                batch_op.drop_column(name)
