"""interview channel

An interview now arrives one of two ways -- the Tavus video room or the voice
call on the OpenAI Realtime model -- and the operator queue is a lot easier to
read when the row says which.

Revision ID: d9a1c72b5e08
Revises: c3d82a5e41f7
Create Date: 2026-09-05 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd9a1c72b5e08'
down_revision: Union[str, None] = 'c3d82a5e41f7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # server_default so it can be added to a populated table; every interview
    # that predates the voice channel came in over video.
    op.add_column('interviews', sa.Column('channel', sa.String(length=20),
                                          nullable=False, server_default='video'))
    op.create_index(op.f('ix_interviews_channel'), 'interviews', ['channel'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_interviews_channel'), table_name='interviews')
    op.drop_column('interviews', 'channel')
