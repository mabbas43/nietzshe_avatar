"""lead score and the client note

Two things land together because they are the same feature seen from both ends
of the call.

The operator gets two more axes to triage on -- budget and urgency, alongside
the fit score that already gated the run. All three are nullable, and null is
load-bearing: it means the interview never established it, which is a different
fact from a low score. ``lead_score`` keeps the rationale and the quoted
evidence; the two floats are denormalised out of it so the queue can sort
without unpacking JSON per row.

The lead gets a short note saying what was understood, so a misunderstanding is
caught while it is still free to fix. ``client_note`` stores it as drafted;
``client_emailed_at`` / ``client_email_error`` mirror the pack's delivery
columns, and for the same reason -- a redeploy between drafting and sending
must not lose it silently.

Revision ID: d4a81c60e937
Revises: c7f39b2a5d18
Create Date: 2026-09-25 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "d4a81c60e937"
down_revision: Union[str, None] = "c7f39b2a5d18"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("proposals", sa.Column("budget_score", sa.Float(), nullable=True))
    op.add_column("proposals", sa.Column("urgency_score", sa.Float(), nullable=True))
    op.add_column(
        "proposals",
        sa.Column("lead_score", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "proposals",
        sa.Column("client_note", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )

    op.add_column(
        "interviews",
        sa.Column("client_emailed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("interviews", sa.Column("client_email_error", sa.Text(), nullable=True))

    # The recovery sweep's query: a note drafted but never sent. Partial for the
    # same reason as the pack's index -- the rows it wants are the minority and
    # shrink towards nothing as delivery catches up.
    op.create_index(
        "ix_interviews_client_note_unsent",
        "interviews",
        ["created_at"],
        unique=False,
        postgresql_where=sa.text("client_emailed_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_interviews_client_note_unsent", table_name="interviews")
    op.drop_column("interviews", "client_email_error")
    op.drop_column("interviews", "client_emailed_at")
    op.drop_column("proposals", "client_note")
    op.drop_column("proposals", "lead_score")
    op.drop_column("proposals", "urgency_score")
    op.drop_column("proposals", "budget_score")
