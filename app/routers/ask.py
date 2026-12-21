from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User
from app.schemas.ask import AskRequest, AskResponse
from app.services.ask_service import process_question
from app.services.inventory import require_warehouse
from app.services.web_auth import inventory_reader

router = APIRouter(prefix="/api/ask", tags=["ask"])


@router.post("/", response_model=AskResponse)
def ask_question(
    payload: AskRequest, db: Session = Depends(get_db), user: User = Depends(inventory_reader)
):
    """
    Ask a natural language question about the inventory.

    Currently in **mock mode** — keyword matching maps questions to SQL queries.
    Kept as the rule baseline. Real-model consumption queries use /api/inventory/ask
    and fixed validated parameters; no model-generated SQL is executed.

    Example questions:
    - "which products are low on stock?"
    - "what is the most expensive product?"
    - "what is the total value of inventory?"
    - "list all products in Electronics"
    - "search for mouse"
    """
    warehouse = require_warehouse(db, user, payload.warehouse_id)
    result = process_question(payload.question, db, warehouse.id)
    return result
