"""client pack artifacts

Ten documents written from each finished interview. One row per document, so a
single one can be regenerated or read without touching the other nine.

Revision ID: e4b7c9d10a52
Revises: d9a1c72b5e08
Create Date: 2026-09-05 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'e4b7c9d10a52'
down_revision: Union[str, None] = 'd9a1c72b5e08'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'artifacts',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('interview_id', sa.Uuid(), nullable=False),
        sa.Column('number', sa.Integer(), nullable=False),
        sa.Column('slug', sa.String(length=80), nullable=False),
        sa.Column('title', sa.String(length=200), nullable=False),
        sa.Column('summary', sa.Text(), nullable=True),
        sa.Column('body', sa.Text(), nullable=True),
        sa.Column('unknowns', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('model', sa.String(length=120), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('generated_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['interview_id'], ['interviews.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_artifacts_interview_id'), 'artifacts', ['interview_id'])
    # One row per document per interview: a regeneration replaces, never
    # accumulates alternatives.
    op.create_index('ix_artifacts_interview_slug', 'artifacts',
                    ['interview_id', 'slug'], unique=True)


def downgrade() -> None:
    op.drop_index('ix_artifacts_interview_slug', table_name='artifacts')
    op.drop_index(op.f('ix_artifacts_interview_id'), table_name='artifacts')
    op.drop_table('artifacts')
