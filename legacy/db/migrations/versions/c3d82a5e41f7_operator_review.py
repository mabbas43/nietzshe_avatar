"""operator review columns

The pipeline's verdict and the human's verdict are different facts, so the
operator's approve/reject lands in its own column rather than overwriting
what the model concluded.

Revision ID: c3d82a5e41f7
Revises: b7c41f9a2d30
Create Date: 2026-09-01 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c3d82a5e41f7'
down_revision: Union[str, None] = 'b7c41f9a2d30'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # server_default so the column can be added to a table that already has
    # rows; every existing proposal is awaiting review by definition.
    op.add_column('proposals', sa.Column('operator_decision', sa.String(length=20),
                                         nullable=False, server_default='pending'))
    op.add_column('proposals', sa.Column('operator_note', sa.Text(), nullable=True))
    op.add_column('proposals', sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index(op.f('ix_proposals_operator_decision'), 'proposals',
                    ['operator_decision'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_proposals_operator_decision'), table_name='proposals')
    op.drop_column('proposals', 'decided_at')
    op.drop_column('proposals', 'operator_note')
    op.drop_column('proposals', 'operator_decision')
