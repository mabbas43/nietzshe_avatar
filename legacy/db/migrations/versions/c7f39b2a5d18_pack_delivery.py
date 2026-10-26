"""pack delivery

The finished pack is mailed to the operator. Two columns record whether that
actually happened, so a redeploy between writing the pack and sending it does
not lose the delivery silently -- the recovery sweep looks for exactly the rows
where ``pack_emailed_at`` is still null.

Revision ID: c7f39b2a5d18
Revises: b8e2d95f10c3
Create Date: 2026-09-21 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c7f39b2a5d18"
down_revision: Union[str, None] = "b8e2d95f10c3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "interviews",
        sa.Column("pack_emailed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "interviews",
        sa.Column("pack_email_error", sa.Text(), nullable=True),
    )
    # The recovery sweep's query: packs written but not yet delivered. Partial,
    # because the rows it wants are the minority and shrink to nothing as
    # delivery catches up.
    op.create_index(
        "ix_interviews_pack_undelivered",
        "interviews",
        ["created_at"],
        unique=False,
        postgresql_where=sa.text("pack_emailed_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_interviews_pack_undelivered", table_name="interviews")
    op.drop_column("interviews", "pack_email_error")
    op.drop_column("interviews", "pack_emailed_at")
