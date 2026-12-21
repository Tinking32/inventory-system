from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy.orm import relationship

from app.database import Base
from app.inventory_time import UTCDateTime


def utcnow():
    return datetime.now(timezone.utc)


class Category(Base):
    __tablename__ = "categories"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False)
    description = Column(String(255), default="")
    products = relationship("Product", back_populates="category", passive_deletes="all")


class Product(Base):
    __tablename__ = "products"
    id = Column(Integer, primary_key=True, index=True)
    sku = Column(
        String(100), nullable=False, unique=True, default=lambda: "SKU-" + uuid4().hex.upper()
    )
    name = Column(String(100), nullable=False, index=True)
    description = Column(String(500), default="")
    price = Column(Float, nullable=False, default=0.0)
    active = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    category_id = Column(Integer, ForeignKey("categories.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)
    category = relationship("Category", back_populates="products")
    balances = relationship("InventoryBalance", back_populates="product", passive_deletes="all")


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(100), unique=True, nullable=False, index=True)
    hashed_password = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=utcnow)


class Warehouse(Base):
    __tablename__ = "warehouses"
    id = Column(Integer, primary_key=True)
    code = Column(String(50), nullable=False, unique=True)
    name = Column(String(100), nullable=False)
    active = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    is_default = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at = Column(DateTime, nullable=False, default=utcnow)
    __table_args__ = (
        Index(
            "uq_warehouses_default",
            "is_default",
            unique=True,
            sqlite_where=text("is_default = 1"),
            postgresql_where=text("is_default"),
        ),
    )


class InventoryBalance(Base):
    __tablename__ = "inventory_balances"
    warehouse_id = Column(
        Integer, ForeignKey("warehouses.id", ondelete="RESTRICT"), primary_key=True
    )
    product_id = Column(Integer, ForeignKey("products.id", ondelete="RESTRICT"), primary_key=True)
    quantity = Column(Integer, nullable=False, default=0, server_default="0")
    low_stock_threshold = Column(Integer, nullable=False, default=20, server_default="20")
    version = Column(Integer, nullable=False, default=0, server_default="0")
    updated_at = Column(UTCDateTime(), nullable=False, default=utcnow, onupdate=utcnow)
    product = relationship("Product", back_populates="balances")
    __table_args__ = (
        CheckConstraint("quantity >= 0 AND quantity <= 2147483647", name="ck_balance_quantity"),
        CheckConstraint(
            "low_stock_threshold >= 0 AND low_stock_threshold <= 2147483647",
            name="ck_balance_threshold",
        ),
        CheckConstraint("version >= 0", name="ck_balance_version"),
    )


class UserWarehouse(Base):
    __tablename__ = "user_warehouses"
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    warehouse_id = Column(
        Integer, ForeignKey("warehouses.id", ondelete="RESTRICT"), primary_key=True
    )
    role = Column(String(20), nullable=False)
    __table_args__ = (
        CheckConstraint("role IN ('viewer', 'operator', 'manager')", name="ck_warehouse_role"),
    )


class StockMovement(Base):
    __tablename__ = "stock_movements"
    id = Column(Integer, primary_key=True)
    warehouse_id = Column(Integer, nullable=False)
    product_id = Column(Integer, nullable=False)
    quantity_change = Column(Integer, nullable=False)
    movement_type = Column(String(20), nullable=False)
    balance_after = Column(Integer, nullable=False)
    occurred_at = Column(UTCDateTime(), nullable=False, default=utcnow)
    actor_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    actor_username = Column(String(100), nullable=False, default="system")
    reason = Column(String(500), nullable=False)
    request_key = Column(String(100), nullable=False)
    __table_args__ = (
        ForeignKeyConstraint(
            ["warehouse_id", "product_id"],
            ["inventory_balances.warehouse_id", "inventory_balances.product_id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("warehouse_id", "request_key", name="uq_movement_request"),
        CheckConstraint(
            "quantity_change != 0 AND quantity_change >= -2147483647 "
            "AND quantity_change <= 2147483647",
            name="ck_movement_change",
        ),
        CheckConstraint(
            "balance_after >= 0 AND balance_after <= 2147483647", name="ck_movement_balance"
        ),
        CheckConstraint(
            "(movement_type IN ('opening', 'inbound') AND quantity_change > 0) "
            "OR (movement_type = 'outbound' AND quantity_change < 0) "
            "OR (movement_type = 'transfer_out' AND quantity_change < 0) "
            "OR (movement_type = 'transfer_in' AND quantity_change > 0) "
            "OR movement_type = 'adjustment'",
            name="ck_movement_type",
        ),
        Index("ix_movements_warehouse_time", "warehouse_id", "occurred_at"),
    )


@event.listens_for(StockMovement, "before_update")
@event.listens_for(StockMovement, "before_delete")
def immutable_movement(mapper, connection, target):
    raise ValueError("Posted stock movements are immutable; record a correcting movement")
