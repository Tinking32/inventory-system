"""Stock planning for one authorized warehouse. All calculations are read-only."""

from collections import defaultdict
from datetime import timedelta, timezone
from decimal import Decimal
from statistics import mean, stdev

from fastapi import HTTPException
from sqlalchemy import case, func, select, text

from app.inventory_time import utcnow
from app.models import InventoryBalance as Balance
from app.models import Product
from app.models import StockMovement as Move
from app.services.inventory import require_warehouse


def replenishment(stock, used, days, lead_days, safety_stock, target_days):
    # Compare exact integer quantities before rounding for display.
    trigger = used * lead_days + safety_stock * days
    deficit = used * target_days + (safety_stock - stock) * days
    order = 0
    if used and stock * days <= trigger:
        order = max(0, (deficit + days - 1) // days)
    return dict(
        daily_usage=round(used / days, 4),
        days_remaining=round(stock * days / used, 1) if used else None,
        reorder_point=round(trigger / days, 2),
        suggested_order=order,
    )


def classify(rows):
    def value(row):
        return Decimal(str(row["price"])) * row["abc_units"]

    total = sum(map(value, rows))
    cumulative = 0
    for row in sorted(rows, key=lambda r: (-value(r), r["product_id"])):
        amount = value(row)
        group = "C"
        if amount and cumulative * 100 < 80 * total:
            group = "A"
        elif amount and cumulative * 100 < 95 * total:
            group = "B"
        cumulative += amount
        row.update(
            abc=group,
            usage_value=float(amount),
            cumulative_pct=float(round(cumulative * 100 / total, 2)) if total else 0,
        )


def inactivity(quantity, first_receipt, last_issue, now):
    anchor = last_issue or first_receipt
    idle = (now - anchor).days if anchor else None
    if not quantity:
        status = "Out of stock"
    elif idle is None:
        status = "Unknown"
    elif idle >= 180:
        status = "Dead"
    elif idle >= 60:
        status = "Slow"
    else:
        status = "Normal" if last_issue else "New"
    return dict(idle_days=idle, activity=status, never_issued=last_issue is None)


LOCAL = timezone(timedelta(hours=8))


def anomaly(series):
    # Yesterday and up to thirty earlier complete local days, including zeroes.
    observed = series[-1] if series else 0
    baseline = series[:-1]
    score = None
    state = "Insufficient history"
    average = mean(baseline) if baseline else None
    if len(baseline) >= 7:
        deviation = stdev(baseline)
        if deviation:
            score = (observed - average) / deviation
            state = "High" if score > 3 else "Low" if score < -3 else "Normal"
        else:
            state = "Changed from constant" if observed != average else "Normal"
    return dict(
        yesterday=observed,
        baseline_days=len(baseline),
        baseline_avg=round(average, 2) if baseline else None,
        z_score=round(score, 2) if score is not None else None,
        anomaly=state,
    )


def daily_usage(db, warehouse_id, today):
    if db.get_bind().dialect.name == "sqlite":
        bucket = func.date(Move.occurred_at, "+8 hours")
    else:
        bucket = func.date(Move.occurred_at + text("interval '8 hours'"))
    statement = (
        select(Move.product_id, bucket.label("day"), func.sum(-Move.quantity_change))
        .where(
            Move.warehouse_id == warehouse_id,
            Move.movement_type == "outbound",
            Move.occurred_at >= today - timedelta(days=31),
            Move.occurred_at < today,
        )
        .group_by(Move.product_id, bucket)
    )
    daily = defaultdict(dict)
    for product, day, units in db.execute(statement):
        daily[product][str(day)] = units
    return daily


def analyze(
    db,
    user,
    warehouse_id=None,
    days=30,
    lead_days=7,
    safety_stock=0,
    target_days=30,
    abc_days=365,
    *,
    now=None,
):
    warehouse = require_warehouse(db, user, warehouse_id)
    if target_days < lead_days:
        raise HTTPException(422, "Target days must cover the lead time")
    now = now or utcnow()
    issued = Move.movement_type == "outbound"

    def usage(start):
        return func.sum(
            case((issued & (Move.occurred_at >= start), -Move.quantity_change), else_=0)
        )

    today = now.astimezone(LOCAL).replace(hour=0, minute=0, second=0, microsecond=0)
    totals = (
        select(
            Move.product_id,
            usage(today.replace(day=1)).label("month_units"),
            func.min(case((Move.quantity_change > 0, Move.occurred_at))).label("first_receipt"),
            func.max(case((issued, Move.occurred_at))).label("last_issue"),
            usage(now - timedelta(days=days)).label("used"),
            usage(now - timedelta(days=abc_days)).label("abc_units"),
        )
        .where(Move.warehouse_id == warehouse.id, Move.occurred_at <= now)
        .group_by(Move.product_id)
        .subquery()
    )
    statement = (
        select(
            Product.id.label("product_id"),
            Product.sku,
            Product.name,
            Product.price,
            Balance.quantity,
            func.coalesce(totals.c.month_units, 0).label("month_units"),
            totals.c.first_receipt,
            totals.c.last_issue,
            Balance.low_stock_threshold,
            func.coalesce(totals.c.abc_units, 0).label("abc_units"),
            func.coalesce(totals.c.used, 0).label("used"),
        )
        .join(Balance, Balance.product_id == Product.id)
        .outerjoin(totals, totals.c.product_id == Product.id)
        .where(Balance.warehouse_id == warehouse.id, Product.active.is_(True))
        .order_by(Product.id)
    )
    daily = daily_usage(db, warehouse.id, today)
    rows = []
    for result in db.execute(statement).mappings():
        row = dict(result)
        row.update(
            replenishment(row["quantity"], row["used"], days, lead_days, safety_stock, target_days)
        )
        row.update(inactivity(row["quantity"], row["first_receipt"], row["last_issue"], now))
        receipt = row["first_receipt"]
        complete = min(31, (today - receipt).days) if receipt else 0
        series = [
            daily[row["product_id"]].get(str(today.date() - timedelta(days=n)), 0)
            for n in range(complete, 0, -1)
        ]
        row.update(anomaly(series))
        rows.append(row)
    classify(rows)
    rows.sort(key=lambda row: -row["suggested_order"])
    return dict(
        warehouse_id=warehouse.id,
        warehouse=warehouse.name,
        as_of=now,
        anomaly_date=today.date() - timedelta(days=1),
        items=rows,
        days=days,
        abc_days=abc_days,
        lead_days=lead_days,
        safety_stock=safety_stock,
        target_days=target_days,
    )
