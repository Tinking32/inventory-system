"""Deterministic, read-only consumption reporting. No model or arbitrary SQL execution."""

import operator
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import exists, func, select, true

from app.inventory_time import UTC, utcnow
from app.models import InventoryBalance, Product, StockMovement, UserWarehouse, Warehouse
from app.schemas.inventory_query import (
    InventoryQueryItem,
    InventoryQueryRequest,
    InventoryQueryResponse,
    InventoryQuerySummary,
    QueryConditions,
    QueryPeriod,
)
from app.services.inventory import require_warehouse

COMPARISONS = {
    "gt": operator.gt,
    "gte": operator.ge,
    "lt": operator.lt,
    "lte": operator.le,
    "eq": operator.eq,
}


def resolve_period(payload: InventoryQueryRequest, now) -> QueryPeriod:
    now = now.astimezone(UTC)
    if payload.start_at is not None:
        start, end = payload.start_at.astimezone(UTC), payload.end_at.astimezone(UTC)
        if end > now:
            raise HTTPException(422, "Time range cannot end in the future")
        days = None
    else:
        days = payload.window_days if payload.window_days is not None else 30
        start, end = now - timedelta(days=days), now
    return QueryPeriod(start_at=start, end_at=end, window_days=days)


def _order(columns, payload):
    column = columns[payload.sort_by]
    primary = column.desc() if payload.order == "desc" else column.asc()
    return primary.nulls_last(), columns.product_id.asc()


def query_inventory(db, user, payload: InventoryQueryRequest, *, now=None):
    warehouse = require_warehouse(db, user, payload.warehouse_id)
    period = resolve_period(payload, now or utcnow())
    # Preaggregate ledger rows before joining balances, to avoid multiplying stock.
    usage = (
        select(
            StockMovement.warehouse_id,
            StockMovement.product_id,
            func.sum(-StockMovement.quantity_change).label("outbound_quantity"),
            func.count(StockMovement.id).label("outbound_operations"),
            func.max(StockMovement.occurred_at).label("last_outbound_at"),
        )
        .where(
            StockMovement.warehouse_id == warehouse.id,
            StockMovement.movement_type == "outbound",
            StockMovement.quantity_change < 0,
            StockMovement.occurred_at >= period.start_at,
            StockMovement.occurred_at < period.end_at,
        )
        .group_by(StockMovement.warehouse_id, StockMovement.product_id)
        .cte("period_outbound")
    )
    outbound = func.coalesce(usage.c.outbound_quantity, 0)
    stock = InventoryBalance.quantity
    criteria = [
        InventoryBalance.warehouse_id == warehouse.id,
        exists(
            select(UserWarehouse.user_id).where(
                UserWarehouse.user_id == user.id,
                UserWarehouse.warehouse_id == InventoryBalance.warehouse_id,
            )
        ),
        exists(
            select(Warehouse.id).where(
                Warehouse.id == InventoryBalance.warehouse_id, Warehouse.active.is_(True)
            )
        ),
    ]
    if not payload.include_archived:
        criteria.append(Product.active.is_(True))
    for comparison, column in [(payload.outbound_filter, outbound), (payload.stock_filter, stock)]:
        if comparison is not None:
            criteria.append(COMPARISONS[comparison.operator](column, comparison.value))
    filtered = (
        select(
            Product.id.label("product_id"),
            Product.sku,
            Product.name,
            Product.active,
            InventoryBalance.warehouse_id,
            stock.label("current_stock"),
            InventoryBalance.low_stock_threshold,
            InventoryBalance.version.label("balance_version"),
            InventoryBalance.updated_at.label("stock_updated_at"),
            outbound.label("outbound_quantity"),
            func.coalesce(usage.c.outbound_operations, 0).label("outbound_operations"),
            usage.c.last_outbound_at,
        )
        .select_from(InventoryBalance)
        .join(Product, Product.id == InventoryBalance.product_id)
        .outerjoin(
            usage,
            (usage.c.warehouse_id == InventoryBalance.warehouse_id)
            & (usage.c.product_id == InventoryBalance.product_id),
        )
        .where(*criteria)
        .cte("filtered_inventory")
    )
    summary = select(
        func.count(filtered.c.product_id).label("total"),
        func.coalesce(func.sum(filtered.c.outbound_quantity), 0).label("matched_outbound_quantity"),
        func.coalesce(func.sum(filtered.c.current_stock), 0).label("matched_current_stock"),
        func.coalesce(func.sum(filtered.c.outbound_operations), 0).label(
            "matched_outbound_operations"
        ),
    ).cte("query_summary")
    page = (
        select(filtered)
        .order_by(*_order(filtered.c, payload))
        .offset((payload.page - 1) * payload.page_size)
        .limit(payload.page_size)
        .cte("query_page")
    )
    # One SQL statement supplies rows AND totals, including empty/out-of-range pages.
    statement = (
        select(*summary.c, *page.c)
        .select_from(summary.outerjoin(page, true()))
        .order_by(*_order(page.c, payload))
    )
    rows = db.execute(statement).mappings().all()
    totals = rows[0]
    total = int(totals["total"])
    items = [
        InventoryQueryItem.model_validate(
            {name: row[name] for name in InventoryQueryItem.model_fields}
        )
        for row in rows
        if row["product_id"] is not None
    ]
    return InventoryQueryResponse(
        warehouse_id=warehouse.id,
        warehouse_code=warehouse.code,
        warehouse_name=warehouse.name,
        period=period,
        conditions=QueryConditions(
            outbound_filter=payload.outbound_filter,
            stock_filter=payload.stock_filter,
            include_archived=payload.include_archived,
        ),
        items=items,
        summary=InventoryQuerySummary(
            matched_products=total,
            outbound_quantity=int(totals["matched_outbound_quantity"]),
            current_stock=int(totals["matched_current_stock"]),
            outbound_operations=int(totals["matched_outbound_operations"]),
        ),
        total=total,
        page=payload.page,
        page_size=payload.page_size,
        page_count=(total + payload.page_size - 1) // payload.page_size,
        generated_at=utcnow(),
    )
