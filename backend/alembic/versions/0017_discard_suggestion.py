"""Descarte sugerido por reglas en estado Propuesta (D-07).

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-16 15:00:00

- `technologies.approval_info`: fechas de aprobacion halladas en la fuente o en
  los conectores, con la cita de donde salieron.
- `technologies.discard_suggestion`: descarte que sugiere una regla (R-08 por
  ahora) con su motivo y su nota. No descarta: lo confirma una persona.

Las filas existentes se evaluan al arrancar (`main.backfill_discard_suggestions`).

Reversible e idempotente.
"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0017'
down_revision: Union[str, Sequence[str], None] = '0016'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'technologies'
_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql')
_COLUMNS = [
    sa.Column('approval_info', _JSON, nullable=True),
    sa.Column('discard_suggestion', _JSON, nullable=True),
]


def _existing() -> set[str]:
    if context.is_offline_mode():
        return set()
    return {c['name'] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    present = _existing()
    missing = [c for c in _COLUMNS if c.name not in present]
    if missing:
        with op.batch_alter_table(TABLE, schema=None) as batch_op:
            for column in missing:
                batch_op.add_column(column.copy())


def downgrade() -> None:
    present = _existing()
    drop = [c.name for c in _COLUMNS if context.is_offline_mode() or c.name in present]
    if drop:
        with op.batch_alter_table(TABLE, schema=None) as batch_op:
            for name in drop:
                batch_op.drop_column(name)
