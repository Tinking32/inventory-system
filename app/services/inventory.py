"""Warehouse access and transactional stock writes. The caller owns commit/rollback."""

from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import BigInteger, cast, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.models import InventoryBalance, Product, StockMovement, User, UserWarehouse, Warehouse
from app.models.models import utcnow

MAX_QUANTITY = 2_147_483_647
ROLE_LEVEL = {"viewer": 0, "operator": 1, "manager": 2}


@dataclass
class ProductStock:
    product: Product
    balance: InventoryBalance

    def __getattr__(self, name):
        return getattr(self.product, name)

    @property
    def warehouse_id(self):
        return self.balance.warehouse_id

    @property
    def quantity(self):
        return self.balance.quantity

    @property
    def low_stock_threshold(self):
        return self.balance.low_stock_threshold

    @property
    def balance_version(self):
        return self.balance.version

    @property
    def is_low_stock(self):
        return self.quantity < self.low_stock_threshold


def visible_warehouses(db: Session, user: User):
    return (
        db.query(Warehouse)
        .join(UserWarehouse)
        .filter(UserWarehouse.user_id == user.id, Warehouse.active.is_(True))
        .order_by(Warehouse.is_default.desc(), Warehouse.id)
        .all()
    )


def require_warehouse(
    db: Session, user: User, warehouse_id: int | None = None, role: str = "viewer"
) -> Warehouse:
    if warehouse_id is None:
        choices = visible_warehouses(db, user)
        if not choices:
            raise HTTPException(403, "No warehouse access; create a warehouse or ask its manager")
        defaults = [warehouse for warehouse in choices if warehouse.is_default]
        if not defaults and len(choices) > 1:
            raise HTTPException(422, "Specify warehouse_id when multiple warehouses are available")
        warehouse_id = (defaults or choices)[0].id
    warehouse = db.get(Warehouse, warehouse_id)
    membership = db.get(UserWarehouse, (user.id, warehouse_id))
    if (
        warehouse is None
        or not warehouse.active
        or membership is None
        or ROLE_LEVEL[membership.role] < ROLE_LEVEL[role]
    ):
        raise HTTPException(403, "Warehouse access denied")
    return warehouse


def default_warehouse(db: Session) -> Warehouse:
    warehouse = db.query(Warehouse).filter(Warehouse.is_default.is_(True)).first()
    if warehouse is None:
        warehouse = Warehouse(code="DEFAULT", name="Default warehouse", is_default=True)
        db.add(warehouse)
        db.flush()
    return warehouse


def provision_first_user(db: Session, user: User):
    """An empty installation bootstraps its first owner. Later signup grants no access."""
    warehouse = default_warehouse(db)
    db.execute(select(Warehouse.id).where(Warehouse.id == warehouse.id).with_for_update())
    if db.query(User).count() == 1 and not db.query(UserWarehouse).first():
        db.add(UserWarehouse(user_id=user.id, warehouse_id=warehouse.id, role="manager"))
        db.flush()


def require_catalog_manager(db: Session, user: User, product_id: int):
    """Shared product metadata requires management access to every affected warehouse."""
    for (warehouse_id,) in db.query(InventoryBalance.warehouse_id).filter_by(product_id=product_id):
        require_warehouse(db, user, warehouse_id, "manager")


def ensure_balance(db: Session, warehouse_id: int, product_id: int, threshold: int = 20):
    values = dict(
        warehouse_id=warehouse_id,
        product_id=product_id,
        quantity=0,
        low_stock_threshold=threshold,
        version=0,
        updated_at=utcnow(),
    )
    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    db.execute(
        insert(InventoryBalance)
        .values(**values)
        .on_conflict_do_nothing(index_elements=["warehouse_id", "product_id"])
    )


def _same_request(movement, product_id, delta, kind, actor, reason):
    return (
        movement.product_id == product_id
        and movement.quantity_change == delta
        and movement.movement_type == kind
        and movement.actor_id == (actor.id if actor else None)
        and movement.reason == reason
    )


def record_change(
    db: Session,
    warehouse_id: int,
    product_id: int,
    delta: int,
    kind: str,
    actor: User | None,
    reason: str,
    request_key: str,
    expected_version: int | None = None,
) -> tuple[StockMovement, bool]:
    if (
        isinstance(delta, bool)
        or not isinstance(delta, int)
        or delta == 0
        or abs(delta) > MAX_QUANTITY
    ):
        raise HTTPException(422, "Stock change must be a nonzero bounded integer")
    if (
        kind not in {"opening", "inbound", "outbound", "adjustment", "transfer_out", "transfer_in"}
        or (kind in {"opening", "inbound", "transfer_in"} and delta < 0)
        or (kind in {"outbound", "transfer_out"} and delta > 0)
    ):
        raise HTTPException(422, "Movement type does not match quantity change")
    existing_query = db.query(StockMovement).filter_by(
        warehouse_id=warehouse_id, request_key=request_key
    )
    existing = existing_query.first()
    if existing:
        if not _same_request(existing, product_id, delta, kind, actor, reason):
            raise HTTPException(409, "Request key was already used for another operation")
        return existing, False
    try:
        with db.begin_nested():
            ensure_balance(db, warehouse_id, product_id)
            new_quantity = cast(InventoryBalance.quantity, BigInteger) + delta
            conditions = [
                InventoryBalance.warehouse_id == warehouse_id,
                InventoryBalance.product_id == product_id,
                new_quantity >= 0,
                new_quantity <= MAX_QUANTITY,
            ]
            if expected_version is not None:
                conditions.append(InventoryBalance.version == expected_version)
            quantity = db.execute(
                update(InventoryBalance)
                .where(*conditions)
                .values(
                    quantity=new_quantity,
                    version=InventoryBalance.version + 1,
                    updated_at=utcnow(),
                )
                .returning(InventoryBalance.quantity),
                execution_options={"synchronize_session": False},
            ).scalar_one_or_none()
            if quantity is None:
                raise HTTPException(409, "Insufficient stock, quantity overflow, or stale balance")
            movement = StockMovement(
                warehouse_id=warehouse_id,
                product_id=product_id,
                quantity_change=delta,
                movement_type=kind,
                balance_after=quantity,
                actor_id=actor.id if actor else None,
                actor_username=actor.username if actor else "system",
                reason=reason,
                request_key=request_key,
            )
            db.add(movement)
            db.flush()
    except IntegrityError as exc:
        existing = existing_query.first()
        if existing and _same_request(existing, product_id, delta, kind, actor, reason):
            return existing, False
        raise HTTPException(409, "Stock operation conflicts with existing data") from exc
    balance = db.get(InventoryBalance, (warehouse_id, product_id))
    if balance is not None:
        db.expire(balance)
    return movement, True


def opening_stock(
    db: Session,
    product: Product,
    warehouse_id: int,
    quantity: int,
    threshold: int,
    actor: User | None = None,
):
    ensure_balance(db, warehouse_id, product.id, threshold)
    if quantity:
        record_change(
            db,
            warehouse_id,
            product.id,
            quantity,
            "opening",
            actor,
            "Initial stock",
            f"opening:{product.id}",
        )


def move_stock(db: Session, user: User, warehouse_id: int, payload):
    require_warehouse(db, user, warehouse_id, "operator")
    product = lock_active_product(db, payload.product_id)
    return record_change(
        db,
        warehouse_id,
        product.id,
        payload.quantity_change,
        payload.movement_type,
        user,
        payload.reason,
        payload.request_key,
    )


def lock_active_product(db, product_id):
    product = db.execute(
        select(Product)
        .where(Product.id == product_id, Product.active.is_(True))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if product is None:
        raise HTTPException(404, "Product not found")
    return product


def stock_query(db: Session, warehouse_id: int):
    return (
        db.query(Product, InventoryBalance)
        .join(InventoryBalance)
        .options(joinedload(Product.category))
        .populate_existing()
        .filter(InventoryBalance.warehouse_id == warehouse_id, Product.active.is_(True))
    )


def stock_view(db: Session, product_id: int, warehouse_id: int) -> ProductStock:
    row = stock_query(db, warehouse_id).filter(Product.id == product_id).first()
    if row is None:
        raise HTTPException(404, "Product not found in this warehouse")
    return ProductStock(*row)
