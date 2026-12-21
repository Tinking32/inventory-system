"""Warehouse balances, immutable stock history, and scoped membership.

Revision ID: b2a001
Revises: 2ba1cf2db9cd
"""

from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "b2a001"
down_revision = "2ba1cf2db9cd"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    old = list(
        connection.execute(
            sa.text("SELECT id, quantity, low_stock_threshold FROM products ORDER BY id")
        ).mappings()
    )
    if any(
        not isinstance(row["quantity"], int)
        or not isinstance(row["low_stock_threshold"], int)
        or not 0 <= row["quantity"] <= 2147483647
        or not 0 <= row["low_stock_threshold"] <= 2147483647
        for row in old
    ):
        raise RuntimeError("Legacy stock is invalid; correct it explicitly before migration")
    now = datetime.now(timezone.utc)
    with op.batch_alter_table("products") as batch:
        batch.add_column(sa.Column("sku", sa.String(100), nullable=True))
        batch.add_column(
            sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False)
        )
    product = sa.table("products", sa.column("id", sa.Integer), sa.column("sku", sa.String))
    connection.execute(
        product.update().values(sku=sa.literal("LEGACY-") + sa.cast(product.c.id, sa.String))
    )
    # Rebuild the SQLite parent before adding any child tables referencing it.
    with op.batch_alter_table("products") as batch:
        batch.alter_column("sku", existing_type=sa.String(100), nullable=False)
        batch.create_unique_constraint("uq_products_sku", ["sku"])
        batch.drop_column("quantity")
        batch.drop_column("low_stock_threshold")
    op.create_table(
        "warehouses",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("code", sa.String(50), nullable=False, unique=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("is_default", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )
    op.create_index(
        "uq_warehouses_default",
        "warehouses",
        ["is_default"],
        unique=True,
        sqlite_where=sa.text("is_default = 1"),
        postgresql_where=sa.text("is_default"),
    )
    op.create_table(
        "inventory_balances",
        sa.Column(
            "warehouse_id",
            sa.Integer,
            sa.ForeignKey("warehouses.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column(
            "product_id",
            sa.Integer,
            sa.ForeignKey("products.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column("quantity", sa.Integer, nullable=False, server_default="0"),
        sa.Column("low_stock_threshold", sa.Integer, nullable=False, server_default="20"),
        sa.Column("version", sa.Integer, nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.CheckConstraint("quantity >= 0 AND quantity <= 2147483647", name="ck_balance_quantity"),
        sa.CheckConstraint(
            "low_stock_threshold >= 0 AND low_stock_threshold <= 2147483647",
            name="ck_balance_threshold",
        ),
        sa.CheckConstraint("version >= 0", name="ck_balance_version"),
    )
    op.create_table(
        "user_warehouses",
        sa.Column(
            "user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column(
            "warehouse_id",
            sa.Integer,
            sa.ForeignKey("warehouses.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column("role", sa.String(20), nullable=False),
        sa.CheckConstraint("role IN ('viewer', 'operator', 'manager')", name="ck_warehouse_role"),
    )
    op.create_table(
        "stock_movements",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("warehouse_id", sa.Integer, nullable=False),
        sa.Column("product_id", sa.Integer, nullable=False),
        sa.Column("quantity_change", sa.Integer, nullable=False),
        sa.Column("movement_type", sa.String(20), nullable=False),
        sa.Column("balance_after", sa.Integer, nullable=False),
        sa.Column("occurred_at", sa.DateTime, nullable=False),
        sa.Column(
            "actor_id", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("actor_username", sa.String(100), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("request_key", sa.String(100), nullable=False),
        sa.ForeignKeyConstraint(
            ["warehouse_id", "product_id"],
            ["inventory_balances.warehouse_id", "inventory_balances.product_id"],
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("warehouse_id", "request_key", name="uq_movement_request"),
        sa.CheckConstraint(
            "quantity_change != 0 AND quantity_change >= -2147483647 AND quantity_change <= 2147483647",
            name="ck_movement_change",
        ),
        sa.CheckConstraint(
            "balance_after >= 0 AND balance_after <= 2147483647", name="ck_movement_balance"
        ),
        sa.CheckConstraint(
            "(movement_type IN ('opening', 'inbound') AND quantity_change > 0) OR (movement_type = 'outbound' AND quantity_change < 0) OR movement_type = 'adjustment'",
            name="ck_movement_type",
        ),
    )
    op.create_index(
        "ix_movements_warehouse_time", "stock_movements", ["warehouse_id", "occurred_at"]
    )
    warehouse = sa.table(
        "warehouses",
        sa.column("id", sa.Integer),
        sa.column("code"),
        sa.column("name"),
        sa.column("active", sa.Boolean),
        sa.column("is_default", sa.Boolean),
        sa.column("created_at", sa.DateTime),
    )
    warehouse_id = connection.execute(
        warehouse.insert()
        .values(
            code="DEFAULT", name="Default warehouse", active=True, is_default=True, created_at=now
        )
        .returning(warehouse.c.id)
    ).scalar_one()
    balance = sa.table(
        "inventory_balances",
        *[
            sa.column(name, kind)
            for name, kind in [
                ("warehouse_id", sa.Integer),
                ("product_id", sa.Integer),
                ("quantity", sa.Integer),
                ("low_stock_threshold", sa.Integer),
                ("version", sa.Integer),
                ("updated_at", sa.DateTime),
            ]
        ],
    )
    movement = sa.table(
        "stock_movements",
        *[
            sa.column(name, kind)
            for name, kind in [
                ("warehouse_id", sa.Integer),
                ("product_id", sa.Integer),
                ("quantity_change", sa.Integer),
                ("movement_type", sa.String),
                ("balance_after", sa.Integer),
                ("occurred_at", sa.DateTime),
                ("actor_username", sa.String),
                ("reason", sa.String),
                ("request_key", sa.String),
            ]
        ],
    )
    if old:
        connection.execute(
            balance.insert(),
            [
                dict(
                    warehouse_id=warehouse_id,
                    product_id=row["id"],
                    quantity=row["quantity"],
                    low_stock_threshold=row["low_stock_threshold"],
                    version=1 if row["quantity"] else 0,
                    updated_at=now,
                )
                for row in old
            ],
        )
        opening = [
            dict(
                warehouse_id=warehouse_id,
                product_id=row["id"],
                quantity_change=row["quantity"],
                movement_type="opening",
                balance_after=row["quantity"],
                occurred_at=now,
                actor_username="migration",
                reason="Migrated existing inventory",
                request_key=f"opening:{row['id']}",
            )
            for row in old
            if row["quantity"]
        ]
        if opening:
            connection.execute(movement.insert(), opening)
    users = list(connection.execute(sa.text("SELECT id FROM users ORDER BY id")).scalars())
    membership = sa.table(
        "user_warehouses",
        sa.column("user_id", sa.Integer),
        sa.column("warehouse_id", sa.Integer),
        sa.column("role", sa.String),
    )
    if users:
        connection.execute(
            membership.insert(),
            [
                dict(
                    user_id=user_id,
                    warehouse_id=warehouse_id,
                    role="manager" if index == 0 else "operator",
                )
                for index, user_id in enumerate(users)
            ],
        )


def downgrade():
    connection = op.get_bind()
    unsafe = (
        connection.execute(
            sa.text("SELECT COUNT(*) FROM warehouses WHERE is_default = false")
        ).scalar()
        or connection.execute(
            sa.text("SELECT COUNT(*) FROM stock_movements WHERE movement_type != 'opening'")
        ).scalar()
        or connection.execute(
            sa.text("SELECT COUNT(*) FROM products WHERE active = false")
        ).scalar()
    )
    if unsafe:
        raise RuntimeError(
            "Downgrade would discard warehouse/history data; restore a verified backup instead"
        )
    balances = list(
        connection.execute(
            sa.text("SELECT product_id, quantity, low_stock_threshold FROM inventory_balances")
        ).mappings()
    )
    op.drop_index("ix_movements_warehouse_time", table_name="stock_movements")
    op.drop_table("stock_movements")
    op.drop_table("user_warehouses")
    op.drop_table("inventory_balances")
    op.drop_index("uq_warehouses_default", table_name="warehouses")
    op.drop_table("warehouses")
    with op.batch_alter_table("products") as batch:
        batch.add_column(sa.Column("quantity", sa.Integer, nullable=False, server_default="0"))
        batch.add_column(
            sa.Column("low_stock_threshold", sa.Integer, nullable=False, server_default="20")
        )
        batch.drop_constraint("uq_products_sku", type_="unique")
        batch.drop_column("sku")
        batch.drop_column("active")
    for row in balances:
        connection.execute(
            sa.text(
                "UPDATE products SET quantity=:quantity, low_stock_threshold=:low_stock_threshold WHERE id=:product_id"
            ),
            dict(row),
        )
    with op.batch_alter_table("products") as batch:
        batch.alter_column("quantity", existing_type=sa.Integer, server_default=None)
        batch.alter_column("low_stock_threshold", existing_type=sa.Integer, server_default=None)
