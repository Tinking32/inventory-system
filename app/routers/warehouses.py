from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User, UserWarehouse
from app.schemas.warehouse import (
    MembershipResponse,
    MembershipUpdate,
    MovementCreate,
    MovementResponse,
    WarehouseCreate,
    WarehouseResponse,
)
from app.services import inventory, products, warehouses
from app.services.auth import get_current_user

router = APIRouter(prefix="/api/warehouses", tags=["warehouses"])


@router.get("/", response_model=list[WarehouseResponse])
def list_warehouses(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return inventory.visible_warehouses(db, user)


@router.post("/", response_model=WarehouseResponse, status_code=201)
def create_warehouse(
    payload: WarehouseCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    with products.committing(db):
        warehouse = warehouses.create_warehouse(db, user, payload)
    return warehouse


@router.get("/{warehouse_id}/members", response_model=list[MembershipResponse])
def members(
    warehouse_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    inventory.require_warehouse(db, user, warehouse_id, "manager")
    return (
        db.query(UserWarehouse)
        .filter_by(warehouse_id=warehouse_id)
        .order_by(UserWarehouse.user_id)
        .all()
    )


@router.put("/{warehouse_id}/members/{user_id}", response_model=MembershipResponse)
def membership(
    warehouse_id: int,
    user_id: int,
    payload: MembershipUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    with products.committing(db):
        result = warehouses.set_membership(db, user, warehouse_id, user_id, payload.role)
    return result


@router.delete("/{warehouse_id}/members/{user_id}", status_code=204)
def revoke_membership(
    warehouse_id: int,
    user_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    with products.committing(db):
        member = warehouses.set_membership(db, user, warehouse_id, user_id, "viewer")
        db.delete(member)
    return Response(status_code=204)


@router.get("/{warehouse_id}/movements", response_model=list[MovementResponse])
def movements(
    warehouse_id: int,
    product_id: int | None = Query(None, ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return (
        warehouses.movement_query(db, user, warehouse_id, product_id)
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )


@router.post("/{warehouse_id}/movements", response_model=MovementResponse, status_code=201)
def create_movement(
    warehouse_id: int,
    payload: MovementCreate,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    with products.committing(db):
        movement, created = inventory.move_stock(db, user, warehouse_id, payload)
    if not created:
        response.status_code = 200
    return movement
