"""Harness: authenticate, parse, validate, resolve ambiguity, recheck access, execute."""

import re
from datetime import timedelta, timezone

from fastapi import HTTPException
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from app.inventory_time import utcnow
from app.models import User
from app.schemas.inventory_query import InventoryQueryRequest
from app.schemas.natural_query import NaturalQueryResponse, WarehouseChoice
from app.services.inventory import require_warehouse, visible_warehouses
from app.services.inventory_queries import query_inventory, resolve_period


def time_context(now):
    business_now = now.astimezone(timezone(timedelta(hours=8)))
    return {
        "now_utc": now.astimezone(timezone.utc).isoformat(),
        "business_timezone": "+08:00",
        "now_business": business_now.isoformat(),
        "today_start_business": business_now.replace(
            hour=0, minute=0, second=0, microsecond=0
        ).isoformat(),
    }


def has_explicit_disjunction(question):
    # The fixed executor supports AND only. This intentionally conservative
    # scope check is independent of the model and does not rewrite OR into AND.
    # It is not a general semantic parser or a claim to catch every paraphrase.
    return bool(re.search(r"或|(?<![a-z])or(?![a-z])|\|\|", question, flags=re.IGNORECASE))


def _choices(db, user):
    return [
        WarehouseChoice(id=w.id, code=w.code, name=w.name) for w in visible_warehouses(db, user)
    ]


def _prepare(db, user, payload, now):
    actor_id = user.id
    if payload.warehouse_id is not None:
        require_warehouse(db, user, payload.warehouse_id)
    choices = _choices(db, user)
    if not choices:
        raise HTTPException(403, "Warehouse access denied")
    selected = next((c for c in choices if c.id == payload.warehouse_id), None)
    context = {
        **time_context(now),
        "selected_warehouse": selected.model_dump() if selected else None,
        "accessible_warehouses": [
            c.model_dump()
            for c in (choices if len(choices) <= 50 else ([selected] if selected else []))
        ],
    }
    # Authentication and preparation perform reads only. Release the transaction /
    # connection while waiting for the upstream; do not exhaust the DB pool on bursts.
    db.rollback()
    return actor_id, context


def _finish(db, actor_id, payload, plan, now):
    user = db.get(User, actor_id)
    if user is None:
        raise HTTPException(401, "Invalid access token")
    # Re-read membership AFTER the model call: access may have been revoked meanwhile.
    if payload.warehouse_id is not None:
        require_warehouse(db, user, payload.warehouse_id)
    choices = _choices(db, user)
    if not choices:
        raise HTTPException(403, "Warehouse access denied")
    reference = plan.warehouse_reference.strip().casefold() if plan.warehouse_reference else None
    matches = (
        [c for c in choices if reference in {c.name.strip().casefold(), c.code.strip().casefold()}]
        if reference
        else []
    )
    if reference and not matches:
        # Identical response for unknown and inaccessible warehouses; no existence leak.
        raise HTTPException(403, "Warehouse access denied")
    if has_explicit_disjunction(payload.question):
        return NaturalQueryResponse(
            status="unsupported",
            message="暂不支持含“或／或者／OR”的条件，请分别查询或改为同时满足的条件。",
        )
    # Authorization is a server decision for EVERY plan status. A model's
    # unsupported/clarification text must never replace the standard 403 contract.
    if plan.status != "ready":
        return NaturalQueryResponse(
            status=plan.status,
            message=plan.message,
            warehouse_choices=choices[:50] if plan.status == "clarification_required" else [],
        )
    if len(matches) > 1 and payload.warehouse_id not in {c.id for c in matches}:
        return NaturalQueryResponse(
            status="clarification_required",
            message="仓库名称对应多个仓库，请选择具体仓库后重新提交。",
            warehouse_choices=matches[:50],
        )
    selected = next((c for c in choices if c.id == payload.warehouse_id), None)
    if selected and matches and selected.id not in {c.id for c in matches}:
        return NaturalQueryResponse(
            status="clarification_required",
            message="问题中的仓库与所选仓库不同，请统一仓库后重新提交。",
            warehouse_choices=matches[:50],
        )
    warehouse = selected or (matches[0] if len(matches) == 1 else None)
    if warehouse is None:
        return NaturalQueryResponse(
            status="clarification_required",
            message="请指定要查询的仓库；选择仓库后可直接重新提交原问题。",
            warehouse_choices=choices[:50],
        )
    try:
        query = InventoryQueryRequest(warehouse_id=warehouse.id, **plan.query.model_dump())
        resolve_period(query, now)
    except (ValidationError, HTTPException):
        return NaturalQueryResponse(
            status="clarification_required",
            message="请明确有效的时间范围：带时区的起止时间或 1–365 天；结束时间不能在未来，不能同时使用两种时间条件。",
        )
    # Execution uses the third-batch fixed ORM executor; no SQL/tools from the model.
    report = query_inventory(db, user, query, now=now)
    return NaturalQueryResponse(
        status="completed",
        message="已按确认的条件查询领用出库毛量和当前库存。",
        query=query,
        report=report,
    )


async def answer_question(db, user, payload, parser):
    now = utcnow()
    actor_id, context = await run_in_threadpool(_prepare, db, user, payload, now)
    plan = await parser.parse(payload.question, context)
    try:
        return await run_in_threadpool(_finish, db, actor_id, payload, plan, now)
    finally:
        await run_in_threadpool(db.rollback)
