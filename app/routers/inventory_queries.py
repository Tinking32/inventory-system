from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User
from app.schemas.inventory_query import InventoryQueryRequest, InventoryQueryResponse
from app.services.auth import get_current_user
from app.services.inventory_queries import query_inventory

router = APIRouter(prefix="/api/inventory", tags=["inventory queries"])


@router.post("/query", response_model=InventoryQueryResponse)
def inventory_query(
    payload: InventoryQueryRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Gross posted consumption in [start, end), with current stock and warehouse access.

    Only negative outbound ledger rows count. Opening, inbound, and adjustments do
    not. Filters combine with AND; totals describe ALL matches, not only this page.
    Defaults to the last rolling 30 days. Explicit ranges require timezone offsets.
    """
    return query_inventory(db, user, payload)
