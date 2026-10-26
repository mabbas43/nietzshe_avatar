"""shared worker state: call claims and rate limit windows

Both of these were process memory, and the Dockerfile ships two uvicorn
workers, so both were wrong as deployed: one ticket opened one call per worker
and every one of them billed, and the effective rate limit was whatever was
configured times the worker count.

Neither table holds anything worth keeping across a restart -- a claim is only
meaningful while its holder is alive, and a counter only until its window
closes -- so there is nothing to backfill and a downgrade loses nothing.

Revision ID: b8e2d95f10c3
Revises: a1f6c83b2d47
Create Date: 2026-09-21 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b8e2d95f10c3"
down_revision: Union[str, None] = "a1f6c83b2d47"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "call_claims",
        sa.Column("interview_id", sa.Uuid(), nullable=False),
        sa.Column("holder", sa.String(length=120), nullable=False),
        sa.Column(
            "claimed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "heartbeat_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        # Deleting an interview should not leave a claim behind pointing at it.
        sa.ForeignKeyConstraint(["interview_id"], ["interviews.id"], ondelete="CASCADE"),
        # The primary key is what makes `acquire` safe: two workers inserting
        # for the same interview means one of them gets an integrity error
        # rather than both believing they hold the call.
        sa.PrimaryKeyConstraint("interview_id"),
    )

    op.create_table(
        "rate_limit_windows",
        sa.Column("bucket", sa.String(length=40), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("hits", sa.Integer(), nullable=False),
        # Also the conflict target for the atomic increment.
        sa.PrimaryKeyConstraint("bucket", "key", "window_start"),
    )
    op.create_index(
        "ix_rate_limit_windows_window_start",
        "rate_limit_windows",
        ["window_start"],
    )


def downgrade() -> None:
    op.drop_index("ix_rate_limit_windows_window_start", table_name="rate_limit_windows")
    op.drop_table("rate_limit_windows")
    op.drop_table("call_claims")
