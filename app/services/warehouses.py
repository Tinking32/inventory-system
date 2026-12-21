from fastapi import HTTPException
from sqlalchemy import select

from app.models import StockMovement, User, UserWarehouse, Warehouse
from app.services.inventory import require_warehouse


def create_warehouse(db, user, payload):
    if db.query(Warehouse).filter(Warehouse.code == payload.code.upper()).first():
        raise HTTPException(409, "Warehouse code already exists")
    warehouse = Warehouse(code=payload.code.upper(), name=payload.name)
    db.add(warehouse)
    db.flush()
    db.add(UserWarehouse(user_id=user.id, warehouse_id=warehouse.id, role="manager"))
    db.flush()
    return warehouse


def set_membership(db, actor, warehouse_id, user_id, role):
    require_warehouse(db, actor, warehouse_id, "manager")
    db.execute(select(Warehouse.id).where(Warehouse.id == warehouse_id).with_for_update())
    # Re-read after the lock in case a concurrent manager changed these permissions.
    db.expire_all()
    require_warehouse(db, actor, warehouse_id, "manager")
    if db.get(User, user_id) is None:
        raise HTTPException(404, "User not found")
    membership = db.get(UserWarehouse, (user_id, warehouse_id))
    if membership and membership.role == "manager" and role != "manager":
        managers = (
            db.query(UserWarehouse).filter_by(warehouse_id=warehouse_id, role="manager").count()
        )
        if managers <= 1:
            raise HTTPException(409, "A warehouse must retain at least one manager")
    if membership is None:
        membership = UserWarehouse(user_id=user_id, warehouse_id=warehouse_id, role=role)
        db.add(membership)
    else:
        membership.role = role
    db.flush()
    return membership


def movement_query(db, user, warehouse_id, product_id=None):
    require_warehouse(db, user, warehouse_id)
    query = db.query(StockMovement).filter_by(warehouse_id=warehouse_id)
    if product_id is not None:
        query = query.filter_by(product_id=product_id)
    return query.order_by(StockMovement.id.desc())
