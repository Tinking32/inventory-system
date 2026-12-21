from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User
from app.schemas.natural_outbound import (
    OutboundConfirmRequest,
    OutboundPreviewRequest,
    OutboundPreviewResponse,
    OutboundReceipt,
)
from app.services.auth import get_current_user
from app.services.natural_outbound import confirm_outbound, preview_outbound
from app.services.outbound_parser import OutboundParser, get_outbound_parser

router = APIRouter(prefix="/api/inventory/outbound", tags=["confirmed natural language outbound"])


@router.post("/preview", response_model=OutboundPreviewResponse)
async def preview(
    payload: OutboundPreviewRequest,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    parser: OutboundParser = Depends(get_outbound_parser),
):
    """Parse and preview only. Does not reserve stock or create a movement."""
    response.headers["Cache-Control"] = "no-store"
    return await preview_outbound(db, user, payload, parser)


@router.post("/confirm", response_model=OutboundReceipt, status_code=201)
def confirm(
    payload: OutboundConfirmRequest,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Explicitly confirm a signed preview. Replays return the original receipt."""
    response.headers["Cache-Control"] = "no-store"
    receipt = confirm_outbound(db, user, payload)
    if not receipt.created:
        response.status_code = 200
    return receipt
