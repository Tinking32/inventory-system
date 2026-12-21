"""Shared product metadata and warehouse stock rules for every entry point."""

from contextlib import contextmanager
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.models import Category, InventoryBalance, Product
from app.models.models import utcnow
from app.schemas.product import ProductCreate, ProductUpdate
from app.services import inventory

SortField = Literal["id", "name", "quantity", "price", "created_at"]
SortOrder = Literal["asc", "desc"]


def commit_changes(db: Session):
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "The change conflicts with existing or referenced data") from exc


@contextmanager
def committing(db):
    try:
        yield
        commit_changes(db)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "The change conflicts with existing or referenced data") from exc
    except OperationalError as exc:
        db.rollback()
        sqlite_code = getattr(exc.orig, "sqlite_errorcode", 0)
        if sqlite_code & 255 in {5, 6}:
            raise HTTPException(409, "Inventory is busy; retry the request") from exc
        raise
    except Exception:
        db.rollback()
        raise


def require_category(db, category_id):
    if category_id is not None and db.get(Category, category_id) is None:
        raise HTTPException(404, "Category not found")


def get_product(db, product_id, warehouse_id):
    return inventory.stock_view(db, product_id, warehouse_id)


def product_query(
    db, q=None, sort_by="id", order="asc", category_id=None, low_stock_only=False, *, warehouse_id
):
    if sort_by not in {"id", "name", "quantity", "price", "created_at"} or order not in {
        "asc",
        "desc",
    }:
        raise HTTPException(422, "Invalid sort field or order")
    query = inventory.stock_query(db, warehouse_id)
    if q:
        query = query.filter(Product.name.ilike(f"%{q}%"))
    if category_id is not None:
        query = query.filter(Product.category_id == category_id)
    if low_stock_only:
        query = query.filter(InventoryBalance.quantity < InventoryBalance.low_stock_threshold)
    column = InventoryBalance.quantity if sort_by == "quantity" else getattr(Product, sort_by)
    return query.order_by(column.desc() if order == "desc" else column.asc(), Product.id.asc())


def stock_items(query):
    return [inventory.ProductStock(*row) for row in query.all()]


def add_product(db, payload: ProductCreate, user, warehouse_id=None):
    warehouse = inventory.require_warehouse(db, user, warehouse_id, "operator")
    require_category(db, payload.category_id)
    values = payload.model_dump(exclude={"quantity", "low_stock_threshold"}, exclude_none=True)
    product = Product(**values)
    db.add(product)
    db.flush()
    inventory.opening_stock(
        db, product, warehouse.id, payload.quantity, payload.low_stock_threshold, user
    )
    return inventory.stock_view(db, product.id, warehouse.id)


def update_product(db, product_id, payload: ProductUpdate, user, warehouse_id=None):
    warehouse = inventory.require_warehouse(db, user, warehouse_id, "operator")
    inventory.lock_active_product(db, product_id)
    view = get_product(db, product_id, warehouse.id)
    balance, product = view.balance, view.product
    values = payload.model_dump(exclude_unset=True)
    expected = values.pop("balance_version", None)
    if expected is None:
        expected = balance.version
    if expected != balance.version:
        raise HTTPException(409, "Stock changed; reload before saving")
    metadata = {
        key: value
        for key, value in values.items()
        if key not in {"quantity", "low_stock_threshold"} and getattr(product, key) != value
    }
    if metadata:
        inventory.require_catalog_manager(db, user, product_id)
        if "category_id" in metadata:
            require_category(db, metadata["category_id"])
    quantity = values.get("quantity", balance.quantity)
    delta = quantity - balance.quantity
    if delta:
        inventory.record_change(
            db,
            warehouse.id,
            product_id,
            delta,
            "adjustment",
            user,
            "Stock adjusted through product editor",
            "edit:" + uuid4().hex,
            expected_version=expected,
        )
        expected += 1
    if (
        "low_stock_threshold" in values
        and values["low_stock_threshold"] != balance.low_stock_threshold
    ):
        changed = db.execute(
            update(InventoryBalance)
            .where(
                InventoryBalance.warehouse_id == warehouse.id,
                InventoryBalance.product_id == product_id,
                InventoryBalance.version == expected,
            )
            .values(
                low_stock_threshold=values["low_stock_threshold"],
                version=InventoryBalance.version + 1,
                updated_at=utcnow(),
            ),
            execution_options={"synchronize_session": False},
        )
        if changed.rowcount != 1:
            raise HTTPException(409, "Stock changed; reload before saving")
        db.expire(balance)
    for field, value in metadata.items():
        setattr(product, field, value)
    db.flush()
    return inventory.stock_view(db, product_id, warehouse.id)


def delete_product(db, product_id, user, warehouse_id=None):
    warehouse = inventory.require_warehouse(db, user, warehouse_id, "manager")
    inventory.lock_active_product(db, product_id)
    view = get_product(db, product_id, warehouse.id)
    inventory.require_catalog_manager(db, user, product_id)
    if (
        db.query(InventoryBalance)
        .filter(InventoryBalance.product_id == product_id, InventoryBalance.quantity != 0)
        .first()
    ):
        raise HTTPException(409, "Clear stock in every warehouse before archiving the product")
    # Retain stock and audit records. Normal product reads exclude archived metadata.
    view.product.active = False
    db.flush()
