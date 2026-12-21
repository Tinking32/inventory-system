from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User
from app.routers.frontend import render
from app.schemas.natural_outbound import OutboundConfirmRequest, OutboundPreviewRequest
from app.services.natural_outbound import _warehouses, confirm_outbound, preview_outbound
from app.services.outbound_parser import OutboundParser, get_outbound_parser
from app.services.web_auth import require_form_user, require_web_user

router = APIRouter(tags=["confirmed outbound form"])


def _render(
    request,
    db,
    user,
    *,
    question="",
    selected_id="",
    result=None,
    receipt=None,
    error=None,
    status=200,
):
    response = render(
        request,
        "natural_outbound.html",
        warehouses=_warehouses(db, user.id),
        question=question,
        selected_id=selected_id,
        result=result,
        receipt=receipt,
        error=error,
        status=status,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


async def _form(request, allowed):
    form = await request.form()
    if set(form) - allowed or any(len(form.getlist(key)) > 1 for key in form):
        raise HTTPException(422, "Unknown or repeated outbound field")
    return form


@router.get("/inventory/outbound")
def page(request: Request, db: Session = Depends(get_db), user: User = Depends(require_web_user)):
    return _render(request, db, user)


@router.post("/inventory/outbound/preview")
async def preview_form(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_form_user),
    parser: OutboundParser = Depends(get_outbound_parser),
):
    form = await _form(request, {"question", "warehouse_id", "product_id", "csrf_token"})
    question, selected = str(form.get("question", "")), str(form.get("warehouse_id", ""))
    try:
        payload = OutboundPreviewRequest(
            question=question,
            warehouse_id=int(selected) if selected else None,
            product_id=int(form["product_id"]) if form.get("product_id") else None,
        )
        result = await preview_outbound(db, user, payload, parser)
        return _render(request, db, user, question=question, selected_id=selected, result=result)
    except (ValueError, ValidationError):
        return _render(
            request,
            db,
            user,
            question=question,
            selected_id=selected,
            error="Enter a valid stock issue request and warehouse/product selection.",
            status=422,
        )
    except HTTPException as exc:
        if exc.status_code in {401, 403}:
            raise
        response = _render(
            request,
            db,
            user,
            question=question,
            selected_id=selected,
            error=exc.detail["message"] if isinstance(exc.detail, dict) else str(exc.detail),
            status=exc.status_code,
        )
        if exc.status_code == 429:
            response.headers["Retry-After"] = (exc.headers or {}).get("Retry-After", "1")
        return response


@router.post("/inventory/outbound/confirm")
async def confirm_form(
    request: Request, db: Session = Depends(get_db), user: User = Depends(require_form_user)
):
    form = await _form(request, {"preview_token", "confirmed", "csrf_token"})
    try:
        payload = OutboundConfirmRequest(
            preview_token=str(form.get("preview_token", "")),
            confirmed=form.get("confirmed") == "true",
        )
    except ValidationError:
        return _render(
            request,
            db,
            user,
            error="Create and review a preview, then check the confirmation box before submitting.",
            status=422,
        )
    try:
        # Sync SQL transactions run off the event loop, like other stock endpoints.
        from starlette.concurrency import run_in_threadpool

        receipt = await run_in_threadpool(confirm_outbound, db, user, payload)
        return _render(request, db, user, receipt=receipt, status=201 if receipt.created else 200)
    except HTTPException as exc:
        if exc.status_code in {401, 403}:
            raise
        return _render(
            request,
            db,
            user,
            error=exc.detail["message"] if isinstance(exc.detail, dict) else str(exc.detail),
            status=exc.status_code,
        )
