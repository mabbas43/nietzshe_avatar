"""lead email verification

Paying identifies a card, not an inbox. Until now the only thing linking a
person to their lead was a typed-in address, so anyone who knew a customer's
email could claim that customer's entitlement.

Nullable with no server default, and deliberately not backfilled: an existing
row has never proved anything about its address, and saying otherwise here
would grant exactly the thing this column exists to withhold. A paid lead from
before this migration verifies once, by mail, on their next visit.

Revision ID: a1f6c83b2d47
Revises: f2a91c47b6d3
Create Date: 2026-09-21 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a1f6c83b2d47"
down_revision: Union[str, None] = "f2a91c47b6d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "leads",
        sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("leads", "email_verified_at")
