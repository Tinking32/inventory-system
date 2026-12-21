from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User
from app.schemas.product import ProductCreate, ProductListResponse, ProductResponse, ProductUpdate
from app.services import inventory, products
from app.services.auth import get_current_user

router = APIRouter(prefix="/api/products", tags=["products"])


@router.get("/", response_model=ProductListResponse)
def list_products(
    q: str | None = None,
    sort_by: products.SortField = "id",
    order: products.SortOrder = "asc",
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    category_id: int | None = None,
    low_stock_only: bool = False,
    warehouse_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    warehouse = inventory.require_warehouse(db, user, warehouse_id)
    query = products.product_query(
        db, q, sort_by, order, category_id, low_stock_only, warehouse_id=warehouse.id
    )
    return ProductListResponse(
        items=products.stock_items(query.offset((page - 1) * page_size).limit(page_size)),
        total=query.count(),
        page=page,
        page_size=page_size,
    )


@router.get("/{product_id}", response_model=ProductResponse)
def get_product(
    product_id: int,
    warehouse_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    warehouse = inventory.require_warehouse(db, user, warehouse_id)
    return products.get_product(db, product_id, warehouse.id)


@router.post("/", response_model=ProductResponse, status_code=201)
def create_product(
    payload: ProductCreate,
    warehouse_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    with products.committing(db):
        product = products.add_product(db, payload, user, warehouse_id)
    return product


@router.put("/{product_id}", response_model=ProductResponse)
def update_product(
    product_id: int,
    payload: ProductUpdate,
    warehouse_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    with products.committing(db):
        product = products.update_product(db, product_id, payload, user, warehouse_id)
    return product


@router.delete("/{product_id}", status_code=204)
def delete_product(
    product_id: int,
    warehouse_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    with products.committing(db):
        products.delete_product(db, product_id, user, warehouse_id)
    return Response(status_code=204)
