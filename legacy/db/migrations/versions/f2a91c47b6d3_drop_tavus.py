"""Drop Tavus: rename the conversation id and default the channel to voice.

The video room is gone, so the column that carried its id is no longer named
after anything. ``tavus_conversation_id`` -> ``conversation_id``, keeping the
unique constraint that stops one call being processed twice.

Existing rows are left where they are -- an interview held over video really did
happen, and its transcript is still the source of truth for its pack. Only the
default for new rows moves to ``voice``.

Revision ID: f2a91c47b6d3
Revises: e4b7c9d10a52
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f2a91c47b6d3"
down_revision: Union[str, None] = "e4b7c9d10a52"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        "interviews", "tavus_conversation_id", new_column_name="conversation_id"
    )
    op.alter_column(
        "interviews",
        "channel",
        existing_type=sa.String(length=20),
        server_default="voice",
    )


def downgrade() -> None:
    op.alter_column(
        "interviews",
        "channel",
        existing_type=sa.String(length=20),
        server_default="video",
    )
    op.alter_column(
        "interviews", "conversation_id", new_column_name="tavus_conversation_id"
    )
