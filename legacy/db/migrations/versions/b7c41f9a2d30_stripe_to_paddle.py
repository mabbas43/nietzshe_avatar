"""stripe to paddle

Renames the Stripe reference columns on ``leads`` to their Paddle equivalents.
Renames rather than drop/add so existing paid leads keep their payment history.

``stripe_payment_intent_id`` is dropped outright: Paddle has no separate
payment-intent object, the transaction id is the reference for everything.

Revision ID: b7c41f9a2d30
Revises: cfad68d1b9ba
Create Date: 2026-09-01 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b7c41f9a2d30'
down_revision: Union[str, None] = 'cfad68d1b9ba'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # The index is on the old column name; drop it before the rename so the
    # recreated one is named for the column it actually covers.
    op.drop_index(op.f('ix_leads_stripe_checkout_session_id'), table_name='leads')

    op.alter_column('leads', 'stripe_customer_id', new_column_name='paddle_customer_id')
    op.alter_column('leads', 'stripe_checkout_session_id', new_column_name='paddle_transaction_id')
    op.drop_column('leads', 'stripe_payment_intent_id')

    op.create_index(
        op.f('ix_leads_paddle_transaction_id'), 'leads', ['paddle_transaction_id'], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f('ix_leads_paddle_transaction_id'), table_name='leads')

    op.add_column('leads', sa.Column('stripe_payment_intent_id', sa.String(length=200), nullable=True))
    op.alter_column('leads', 'paddle_transaction_id', new_column_name='stripe_checkout_session_id')
    op.alter_column('leads', 'paddle_customer_id', new_column_name='stripe_customer_id')

    op.create_index(
        op.f('ix_leads_stripe_checkout_session_id'), 'leads',
        ['stripe_checkout_session_id'], unique=False,
    )
