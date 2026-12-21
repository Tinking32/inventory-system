"""Allow paired transfers while preserving movement direction checks."""

import sqlalchemy as sa
from alembic import op

revision = "b2a002"
down_revision = "b2a001"

original = """(movement_type IN ('opening','inbound') AND quantity_change>0)
 OR (movement_type='outbound' AND quantity_change<0) OR movement_type='adjustment'"""
extra = """ OR (movement_type='transfer_out' AND quantity_change<0)
 OR (movement_type='transfer_in' AND quantity_change>0)"""


def change(rule):
    with op.batch_alter_table("stock_movements") as batch:
        batch.drop_constraint("ck_movement_type", type_="check")
        batch.create_check_constraint("ck_movement_type", rule)


def upgrade():
    change(original + extra)


def downgrade():
    if (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT 1 FROM stock_movements WHERE movement_type IN ('transfer_in','transfer_out') LIMIT 1"
            )
        )
        .first()
    ):
        raise RuntimeError("Downgrade would discard warehouse transfer history")
    change(original)
