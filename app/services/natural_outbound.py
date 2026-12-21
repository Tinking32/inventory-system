"""Read-only preview; signed, actor-bound confirmation using the shared ledger."""

import hashlib
from datetime import datetime, timezone
from uuid import uuid4

import jwt
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.inventory_time import utcnow
from app.models import InventoryBalance, Product, StockMovement, User, UserWarehouse, Warehouse
from app.schemas.natural_outbound import (
    OutboundPreview,
    OutboundPreviewResponse,
    OutboundReceipt,
    PreviewClaims,
    ProductChoice,
)
from app.schemas.natural_query import WarehouseChoice
from app.schemas.warehouse import MovementResponse
from app.services.inventory import record_change, require_warehouse
from app.services.natural_queries import has_explicit_disjunction
from app.services.products import committing

PREVIEW_TTL_SECONDS = 600
PURPOSE = "inventory-outbound-preview-v1"


def problem(status, code, message):
    raise HTTPException(status, {"code": code, "message": message})


def _key():
    # Separate this capability from login JWTs and web sessions, without a new secret.
    return hashlib.sha256((settings.secret_key + "::" + PURPOSE).encode()).digest()


def decode_preview(token):
    try:
        value = jwt.decode(
            token,
            _key(),
            algorithms=["HS256"],
            issuer="inventory-system",
            audience="inventory-outbound-confirm",
            options={
                "verify_exp": False,
                "verify_iat": False,
                "require": ["exp", "iat", "jti", "purpose"],
            },
        )
        claims = PreviewClaims.model_validate(value)
        if claims.exp <= claims.iat or claims.exp - claims.iat > 600:
            raise ValueError()
        return claims
    except (jwt.PyJWTError, ValidationError, ValueError, TypeError):
        problem(422, "invalid_preview", "预览凭证无效或已被修改，请重新预览。")


def _warehouses(db, actor_id):
    return (
        db.execute(
            select(Warehouse)
            .join(UserWarehouse)
            .where(
                UserWarehouse.user_id == actor_id,
                UserWarehouse.role.in_(["operator", "manager"]),
                Warehouse.active.is_(True),
            )
            .order_by(Warehouse.is_default.desc(), Warehouse.id)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )


def _choice(warehouse):
    return WarehouseChoice(id=warehouse.id, code=warehouse.code, name=warehouse.name)


def _prepare(db, user, payload):
    actor_id = user.id
    if payload.warehouse_id is not None:
        require_warehouse(db, user, payload.warehouse_id, "operator")
    choices = _warehouses(db, actor_id)
    if not choices:
        raise HTTPException(403, "Warehouse access denied")
    selected = next((w for w in choices if w.id == payload.warehouse_id), None)
    selected_product = None
    if payload.product_id is not None:
        if selected is None:
            problem(422, "product_requires_warehouse", "选择商品前请先明确仓库。")
        product = db.execute(
            select(Product)
            .join(InventoryBalance)
            .where(
                InventoryBalance.warehouse_id == selected.id,
                Product.id == payload.product_id,
                Product.active.is_(True),
            )
        ).scalar_one_or_none()
        if product is None:
            raise HTTPException(404, "Product not found in this warehouse")
        selected_product = ProductChoice(
            id=product.id, sku=product.sku, name=product.name
        ).model_dump()
    context = {
        "accessible_warehouses": [_choice(w).model_dump() for w in choices[:50]],
        "selected_warehouse": _choice(selected).model_dump() if selected else None,
        "selected_product": selected_product,
    }
    db.rollback()  # Never hold a DB transaction while the model is running.
    return actor_id, context


def _clarify(message, warehouses=None, products=None):
    return OutboundPreviewResponse(
        status="clarification_required",
        message=message,
        warehouse_choices=[_choice(w) for w in (warehouses or [])[:50]],
        product_choices=[
            ProductChoice(id=p.id, sku=p.sku, name=p.name) for p in (products or [])[:20]
        ],
    )


def _finish_preview(db, actor_id, payload, plan):
    actor = db.get(User, actor_id, populate_existing=True)
    if actor is None:
        raise HTTPException(401, "Invalid access token")
    if payload.warehouse_id is not None:
        require_warehouse(db, actor, payload.warehouse_id, "operator")
    choices = _warehouses(db, actor_id)
    if not choices:
        raise HTTPException(403, "Warehouse access denied")
    reference = plan.warehouse_reference.casefold() if plan.warehouse_reference else None
    matches = (
        [w for w in choices if reference in {w.name.casefold(), w.code.casefold()}]
        if reference
        else []
    )
    if reference and not matches:
        raise HTTPException(403, "Warehouse access denied")
    if has_explicit_disjunction(payload.question):
        return OutboundPreviewResponse(
            status="unsupported", message="不支持或条件、批量或多目标领用，请拆成单商品操作。"
        )
    if plan.status != "ready":
        return OutboundPreviewResponse(
            status=plan.status,
            message=plan.message,
            warehouse_choices=[_choice(w) for w in choices[:50]]
            if plan.status == "clarification_required"
            else [],
        )
    selected = next((w for w in choices if w.id == payload.warehouse_id), None)
    if len(matches) > 1 and (not selected or selected.id not in {w.id for w in matches}):
        return _clarify("仓库重名，请选择具体仓库后重新预览。", matches)
    if selected and matches and selected.id not in {w.id for w in matches}:
        return _clarify("所选仓库与问题中的仓库不同，请统一后重新预览。", matches)
    warehouse = selected or (matches[0] if len(matches) == 1 else None)
    if warehouse is None:
        return _clarify("请指定领用出库的仓库。", choices)
    query = (
        select(Product)
        .join(InventoryBalance)
        .where(
            InventoryBalance.warehouse_id == warehouse.id,
            Product.active.is_(True),
        )
    )
    product_reference = plan.product_reference
    products = []
    if product_reference:
        # Exact SKU first, then exact name. No fuzzy match may silently choose stock.
        products = (
            db.execute(query.where(func.lower(Product.sku) == product_reference.lower()))
            .scalars()
            .all()
        )
        if not products:
            products = (
                db.execute(
                    query.where(Product.name == product_reference).order_by(Product.id).limit(21)
                )
                .scalars()
                .all()
            )
    chosen = (
        db.execute(query.where(Product.id == payload.product_id)).scalar_one_or_none()
        if payload.product_id
        else None
    )
    if payload.product_id and chosen is None:
        raise HTTPException(404, "Product not found in this warehouse")
    if chosen and product_reference and chosen.id not in {p.id for p in products}:
        return _clarify("所选商品与问题中的商品不同，请统一名称或SKU。", products=products)
    if not chosen and len(products) != 1:
        return _clarify("请明确该仓库内的唯一商品SKU或选择具体商品。", products=products)
    product = chosen or products[0]
    balance = db.get(InventoryBalance, (warehouse.id, product.id), populate_existing=True)
    if balance.quantity < plan.quantity:
        problem(409, "insufficient_stock", "当前库存不足，不能生成此领用预览。")
    now = int(utcnow().timestamp())
    claims = PreviewClaims(
        purpose=PURPOSE,
        iss="inventory-system",
        aud="inventory-outbound-confirm",
        jti=uuid4().hex,
        iat=now,
        exp=now + PREVIEW_TTL_SECONDS,
        actor_id=actor_id,
        warehouse_id=warehouse.id,
        warehouse_code=warehouse.code,
        warehouse_name=warehouse.name,
        product_id=product.id,
        sku=product.sku,
        product_name=product.name,
        quantity=plan.quantity,
        reason=plan.reason or "自然语言领用出库",
        stock_before=balance.quantity,
        balance_version=balance.version,
    )
    token = jwt.encode(claims.model_dump(), _key(), algorithm="HS256")
    return OutboundPreviewResponse(
        status="preview_ready",
        message="尚未出库；请核对仓库、商品和数量，确认后才会扣减。",
        preview=OutboundPreview(
            warehouse=_choice(warehouse),
            product=ProductChoice(id=product.id, sku=product.sku, name=product.name),
            quantity=claims.quantity,
            reason=claims.reason,
            stock_before=claims.stock_before,
            stock_after=claims.stock_before - claims.quantity,
            expires_at=datetime.fromtimestamp(claims.exp, timezone.utc).isoformat(),
            preview_token=token,
        ),
    )


async def preview_outbound(db, user, payload, parser):
    actor_id, context = await run_in_threadpool(_prepare, db, user, payload)
    try:
        plan = await parser.parse(payload.question, context)
        return await run_in_threadpool(_finish_preview, db, actor_id, payload, plan)
    finally:
        await run_in_threadpool(db.rollback)


def confirm_outbound(db, user, payload):
    claims = decode_preview(payload.preview_token)
    if claims.actor_id != user.id:
        raise HTTPException(403, "Warehouse access denied")
    with committing(db):
        actor = db.execute(
            select(User)
            .where(User.id == user.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if actor is None:
            raise HTTPException(401, "Invalid access token")
        warehouse = db.execute(
            select(Warehouse)
            .where(Warehouse.id == claims.warehouse_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        member = db.execute(
            select(UserWarehouse)
            .where(
                UserWarehouse.user_id == actor.id, UserWarehouse.warehouse_id == claims.warehouse_id
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if (
            warehouse is None
            or not warehouse.active
            or member is None
            or member.role not in {"operator", "manager"}
        ):
            raise HTTPException(403, "Warehouse access denied")
        # Product serialization also makes simultaneous confirmations of one
        # capability observe the already committed receipt on PostgreSQL.
        product = db.execute(
            select(Product)
            .where(Product.id == claims.product_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        request_key = "nlout:" + claims.jti
        existing = (
            db.query(StockMovement)
            .filter_by(warehouse_id=claims.warehouse_id, request_key=request_key)
            .first()
        )
        if existing:
            if (
                existing.product_id != claims.product_id
                or existing.actor_id != claims.actor_id
                or existing.quantity_change != -claims.quantity
                or existing.movement_type != "outbound"
                or existing.reason != claims.reason
            ):
                problem(409, "idempotency_conflict", "该请求标识已有不同操作，请联系维护人员。")
            # Successful replays return the receipt even after expiry or later
            # stock changes, but only after fresh identity and operator checks.
            return OutboundReceipt(
                created=False, movement=MovementResponse.model_validate(existing)
            )
        now = int(utcnow().timestamp())
        if claims.iat > now + 5 or claims.exp <= now:
            problem(410, "preview_expired", "预览已过期，请重新预览并确认。")
        if product is None or not product.active:
            problem(409, "product_unavailable", "商品已停用或不存在，请重新预览。")
        balance = db.get(
            InventoryBalance, (claims.warehouse_id, claims.product_id), populate_existing=True
        )
        if balance is None or balance.quantity < claims.quantity:
            problem(409, "insufficient_stock", "当前库存不足，本次未扣减。")
        if (
            balance.version != claims.balance_version
            or balance.quantity != claims.stock_before
            or product.sku != claims.sku
            or product.name != claims.product_name
            or warehouse.code != claims.warehouse_code
            or warehouse.name != claims.warehouse_name
        ):
            problem(409, "preview_stale", "库存或商品信息已变化，请重新预览后确认。")
        movement, created = record_change(
            db,
            claims.warehouse_id,
            claims.product_id,
            -claims.quantity,
            "outbound",
            actor,
            claims.reason,
            request_key,
            expected_version=claims.balance_version,
        )
        result = OutboundReceipt(
            created=created, movement=MovementResponse.model_validate(movement)
        )
    return result
