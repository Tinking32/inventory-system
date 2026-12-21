from fastapi import APIRouter, Depends, Form, HTTPException, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from app.database import get_db
from app.models import Warehouse
from app.schemas.warehouse import MovementResponse
from app.services import inventory, products
from app.services.auth import get_current_user
from app.services.web_auth import require_form_user

router = APIRouter(tags=["warehouses"])


class Transfer(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    product_id: int = Field(ge=1, le=inventory.MAX_QUANTITY, strict=True)
    destination_id: int = Field(ge=1, le=inventory.MAX_QUANTITY, strict=True)
    quantity: int = Field(ge=1, le=inventory.MAX_QUANTITY, strict=True)
    request_key: str = Field(min_length=1, max_length=80)
    reason: str = Field(min_length=1, max_length=400)


def transfer(db, user, source, payload):
    destination = payload.destination_id
    if source == destination:
        raise HTTPException(422, "Choose two different warehouses")
    with products.committing(db):
        # Lock in a fixed order, shared with membership changes.
        ids = sorted([source, destination])
        db.execute(
            select(Warehouse.id)
            .where(Warehouse.id.in_(ids))
            .order_by(Warehouse.id)
            .with_for_update()
        ).all()
        db.expire_all()
        for wid in ids:
            inventory.require_warehouse(db, user, wid, "operator")
        product = inventory.lock_active_product(db, payload.product_id)
        key = f"transfer:{source}:{payload.request_key}"
        debit, created = inventory.record_change(
            db,
            source,
            product.id,
            -payload.quantity,
            "transfer_out",
            user,
            f"To warehouse {destination} - {payload.reason}",
            key,
        )
        credit, inserted = inventory.record_change(
            db,
            destination,
            product.id,
            payload.quantity,
            "transfer_in",
            user,
            f"From warehouse {source} - {payload.reason}",
            key,
        )
        if created != inserted:
            raise HTTPException(409, "Transfer ledger mismatch")
        result = [MovementResponse.model_validate(m) for m in (debit, credit)]
    return result, created


@router.post(
    "/api/warehouses/{warehouse_id}/transfers",
    response_model=list[MovementResponse],
    status_code=201,
)
def api(
    warehouse_id: int,
    payload: Transfer,
    response: Response,
    db=Depends(get_db),
    user=Depends(get_current_user),
):
    pair, created = transfer(db, user, warehouse_id, payload)
    if not created:
        response.status_code = 200
    return pair


@router.post("/warehouses/{warehouse_id}/transfers", include_in_schema=False)
def form(
    warehouse_id: int,
    product_id: int = Form(...),
    destination_id: int = Form(...),
    quantity: int = Form(...),
    request_key: str = Form(...),
    reason: str = Form(...),
    db=Depends(get_db),
    user=Depends(require_form_user),
):
    try:
        payload = Transfer(
            product_id=product_id,
            destination_id=destination_id,
            quantity=quantity,
            request_key=request_key,
            reason=reason,
        )
    except ValidationError as exc:
        raise HTTPException(422, "Invalid transfer details") from exc
    transfer(db, user, warehouse_id, payload)
    return RedirectResponse(f"/warehouses?warehouse_id={warehouse_id}", status_code=303)
