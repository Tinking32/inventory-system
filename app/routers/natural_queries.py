from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User
from app.schemas.natural_query import NaturalQueryRequest, NaturalQueryResponse
from app.services.auth import get_current_user
from app.services.model_parser import ModelParser, get_model_parser
from app.services.natural_queries import answer_question

router = APIRouter(prefix="/api/inventory", tags=["natural language queries"])


@router.post("/ask", response_model=NaturalQueryResponse)
async def ask_inventory(
    payload: NaturalQueryRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    parser: ModelParser = Depends(get_model_parser),
):
    """Read-only model parsing into the batch-3 query. No tools or inventory writes.

    A clarification response never executes inventory SQL. Resubmit the complete
    question and selected warehouse_id after clarification; no hidden chat state.
    """
    return await answer_question(db, user, payload, parser)
