from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User
from app.routers.frontend import render
from app.routers.inventory_reports import display_time
from app.schemas.natural_query import NaturalQueryRequest
from app.services.inventory import visible_warehouses
from app.services.model_parser import ModelParser, get_model_parser
from app.services.natural_queries import answer_question
from app.services.web_auth import require_form_user, require_web_user

router = APIRouter(tags=["natural language reports"])


def _render(request, db, user, **values):
    return render(
        request,
        "natural_query.html",
        warehouses=visible_warehouses(db, user),
        display_time=display_time,
        **values,
    )


@router.get("/inventory/ask")
def natural_form(
    request: Request, db: Session = Depends(get_db), user: User = Depends(require_web_user)
):
    # Existing bookmarks open the unified assistant. The old POST/API contract
    # remains available for the frozen consumption baseline and regression tests.
    return render(
        request,
        "assistant.html",
        warehouses=visible_warehouses(db, user),
        question="",
        selected_id="",
        result=None,
        error=None,
    )


@router.post("/inventory/ask")
async def natural_report(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_form_user),
    parser: ModelParser = Depends(get_model_parser),
):
    form = await request.form()
    if set(form) - {"question", "warehouse_id", "csrf_token"} or any(
        len(form.getlist(key)) > 1 for key in form
    ):
        raise HTTPException(422, "Unknown or repeated natural-language field")
    question = str(form.get("question", ""))
    selected = str(form.get("warehouse_id", ""))
    error, result, status = None, None, 200
    retry_after = None
    try:
        payload = NaturalQueryRequest(
            question=question, warehouse_id=int(selected) if selected else None
        )
        result = await answer_question(db, user, payload, parser)
    except (ValueError, ValidationError):
        error, status = "Enter a question of 1–1000 characters and select a valid warehouse.", 422
    except HTTPException as exc:
        if exc.status_code in {401, 403}:
            raise
        error = exc.detail["message"] if isinstance(exc.detail, dict) else str(exc.detail)
        status = exc.status_code
        retry_after = (exc.headers or {}).get("Retry-After")
    response = _render(
        request,
        db,
        user,
        status=status,
        question=question,
        selected_id=selected,
        result=result,
        error=error,
    )
    if status == 429:
        response.headers["Retry-After"] = retry_after or "1"
    return response
