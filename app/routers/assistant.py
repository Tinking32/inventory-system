"""One assistant for stock facts and questions about this inventory system."""

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User
from app.routers.frontend import render
from app.schemas.assistant import AssistantRequest, AssistantResponse
from app.services.assistant_model import AssistantModel, get_assistant_model
from app.services.inventory import visible_warehouses
from app.services.inventory_assistant import answer
from app.services.web_auth import inventory_reader, require_form_user, require_web_user

router = APIRouter(tags=["inventory assistant"])


@router.post("/api/assistant", response_model=AssistantResponse)
async def assistant_api(
    payload: AssistantRequest,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(inventory_reader),
    model: AssistantModel = Depends(get_assistant_model),
):
    response.headers["Cache-Control"] = "no-store"
    return await answer(db, user, payload, model)


def _render(request, db, user, *, question="", selected_id="", result=None, error=None, status=200):
    response = render(
        request,
        "assistant.html",
        warehouses=visible_warehouses(db, user),
        question=question,
        selected_id=selected_id,
        result=result,
        error=error,
        status=status,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/assistant")
def assistant_page(
    request: Request,
    warehouse_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
    user: User = Depends(require_web_user),
):
    return _render(request, db, user, selected_id=str(warehouse_id or ""))


@router.post("/assistant")
async def assistant_form(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_form_user),
    model: AssistantModel = Depends(get_assistant_model),
):
    form = await request.form()
    if set(form) - {"question", "warehouse_id", "csrf_token"} or any(
        len(form.getlist(key)) > 1 for key in form
    ):
        raise HTTPException(422, "Unknown or repeated assistant field.")
    question, selected = str(form.get("question", "")), str(form.get("warehouse_id", ""))
    try:
        payload = AssistantRequest(
            question=question, warehouse_id=int(selected) if selected else None
        )
        result = await answer(db, user, payload, model)
        return _render(request, db, user, question=question, selected_id=selected, result=result)
    except (ValueError, ValidationError):
        return _render(
            request,
            db,
            user,
            question=question,
            selected_id=selected,
            error="Enter a question of 1–2000 characters and a valid warehouse selection.",
            status=422,
        )
    except HTTPException as exc:
        if exc.status_code in {401, 403}:
            raise
        message = (
            exc.detail.get("message", "Unable to answer this question.")
            if isinstance(exc.detail, dict)
            else str(exc.detail)
        )
        response = _render(
            request,
            db,
            user,
            question=question,
            selected_id=selected,
            error=message,
            status=exc.status_code,
        )
        if exc.status_code == 429:
            response.headers["Retry-After"] = (exc.headers or {}).get("Retry-After", "1")
        return response
