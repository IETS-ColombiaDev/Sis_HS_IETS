"""Portal del revisor: primera apertura del enlace y declinacion.

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-28 10:00:00

- `review_assignments.first_opened_at`: cuando el revisor abrio el enlace por
  primera vez. La coordinacion ve si la invitacion llego.
- `review_assignments.decline_reason` y `declined_at`: el revisor aviso que no
  puede revisar y por que.

Reversible e idempotente: solo agrega columnas.
"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa

revision: str = '0014'
down_revision: Union[str, Sequence[str], None] = '0013'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'review_assignments'
COLUMNS = (
    ('first_opened_at', lambda: sa.Column('first_opened_at', sa.DateTime(timezone=True), nullable=True)),
    ('decline_reason', lambda: sa.Column('decline_reason', sa.Text(), nullable=False, server_default='')),
    ('declined_at', lambda: sa.Column('declined_at', sa.DateTime(timezone=True), nullable=True)),
)


def _cols() -> set[str]:
    if context.is_offline_mode():
        return set()
    return {c['name'] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    existing = _cols()
    missing = [make for name, make in COLUMNS if name not in existing]
    if missing:
        with op.batch_alter_table(TABLE, schema=None) as batch_op:
            for make in missing:
                batch_op.add_column(make())


def downgrade() -> None:
    offline = context.is_offline_mode()
    existing = _cols()
    present = [name for name, _ in COLUMNS if offline or name in existing]
    if present:
        with op.batch_alter_table(TABLE, schema=None) as batch_op:
            for name in reversed(present):
                batch_op.drop_column(name)
