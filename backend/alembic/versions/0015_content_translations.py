"""Traducciones guardadas de títulos de señales y fuentes.

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-30 10:00:00

- `content_translations`: caché de traducciones (huella del texto + idioma).
  Un título en japonés, chino o en otro idioma se traduce una vez con el modelo
  de IA y se reutiliza en la bandeja y demás listados.

Reversible e idempotente.
"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa

revision: str = '0015'
down_revision: Union[str, Sequence[str], None] = '0014'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'content_translations'


def _tables() -> set[str]:
    if context.is_offline_mode():
        return set()
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if TABLE in _tables():
        return
    op.create_table(
        TABLE,
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('text_hash', sa.String(length=64), nullable=False),
        sa.Column('lang', sa.String(length=8), nullable=False),
        sa.Column('original', sa.Text(), nullable=False),
        sa.Column('translated', sa.Text(), nullable=False),
        sa.Column('model', sa.String(length=120), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('text_hash', 'lang', name='uq_content_translation'),
    )
    with op.batch_alter_table(TABLE, schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_content_translations_text_hash'), ['text_hash'], unique=False)


def downgrade() -> None:
    if context.is_offline_mode() or TABLE in _tables():
        op.drop_table(TABLE)
