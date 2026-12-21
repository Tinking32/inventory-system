from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.database import get_db
from app.inventory_time import utcnow
from app.models import User
from app.routers.frontend import error_message, render
from app.schemas.inventory_query import InventoryQueryRequest
from app.services.inventory import require_warehouse, visible_warehouses
from app.services.inventory_queries import query_inventory
from app.services.web_auth import require_web_user

router = APIRouter(tags=["inventory reports"])
BUSINESS_TIMEZONE = timezone(timedelta(hours=8))
FORM_FIELDS = {
    "warehouse_id",
    "time_mode",
    "window_days",
    "start_at",
    "end_at",
    "outbound_op",
    "outbound_value",
    "stock_op",
    "stock_value",
    "include_archived",
    "sort_by",
    "order",
    "page",
    "page_size",
}


def _integer(value):
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Quantity, day count, and page fields must be whole numbers") from exc


def _comparison(values, prefix):
    operation = values[f"{prefix}_op"]
    return (
        {"operator": operation, "value": _integer(values[f"{prefix}_value"])} if operation else None
    )


def _local_datetime(value):
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Provide a valid start and end date/time") from exc
    return parsed.replace(tzinfo=BUSINESS_TIMEZONE) if parsed.tzinfo is None else parsed


def _payload(values):
    if values["include_archived"] not in {"", "true", "false", "1", "0", "on"}:
        raise ValueError("Invalid include_archived flag")
    arguments = dict(
        warehouse_id=_integer(values["warehouse_id"]),
        outbound_filter=_comparison(values, "outbound"),
        stock_filter=_comparison(values, "stock"),
        include_archived=values["include_archived"] in {"true", "1", "on"},
        sort_by=values["sort_by"],
        order=values["order"],
        page=_integer(values["page"]),
        page_size=_integer(values["page_size"]),
    )
    if values["time_mode"] == "range":
        arguments.update(
            start_at=_local_datetime(values["start_at"]), end_at=_local_datetime(values["end_at"])
        )
    elif values["time_mode"] == "rolling":
        arguments["window_days"] = _integer(values["window_days"])
    else:
        raise ValueError("Choose rolling days or an explicit time range")
    return InventoryQueryRequest.model_validate(arguments)


def display_time(value):
    return value.astimezone(BUSINESS_TIMEZONE).strftime("%Y-%m-%d %H:%M:%S") if value else "—"


@router.get("/inventory/query")
def inventory_report(
    request: Request, db: Session = Depends(get_db), user: User = Depends(require_web_user)
):
    choices = visible_warehouses(db, user)
    local_now = utcnow().astimezone(BUSINESS_TIMEZONE)
    values = dict(
        warehouse_id=str(choices[0].id) if choices else "",
        time_mode="rolling",
        window_days="30",
        start_at=(local_now - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%S"),
        end_at=local_now.strftime("%Y-%m-%dT%H:%M:%S"),
        outbound_op="gt",
        outbound_value="100",
        stock_op="lte",
        stock_value="30",
        include_archived="",
        sort_by="outbound_quantity",
        order="desc",
        page="1",
        page_size="20",
    )
    # No silent parameter typos or repeated fields with conflicting meanings.
    unknown = set(request.query_params) - FORM_FIELDS
    if unknown or any(len(request.query_params.getlist(key)) > 1 for key in request.query_params):
        raise HTTPException(422, "Unknown or repeated report filter")
    values.update(dict(request.query_params))
    report, error, status = None, None, 200
    selected = None
    try:
        if values["warehouse_id"]:
            selected = require_warehouse(db, user, _integer(values["warehouse_id"]))
        if choices:
            report = query_inventory(db, user, _payload(values))
        elif values["warehouse_id"]:
            raise HTTPException(403, "Warehouse access denied")
    except HTTPException as exc:
        if exc.status_code == 403:
            raise
        error, status = str(exc.detail), exc.status_code
    except (ValidationError, ValueError) as exc:
        error = error_message(exc) if isinstance(exc, ValidationError) else str(exc)
        status = 422

    def page_url(page):
        return "/inventory/query?" + urlencode({**values, "page": str(page)})

    return render(
        request,
        "inventory_query.html",
        status=status,
        warehouses=choices,
        selected_warehouse=selected,
        warehouse_id=selected.id if selected else None,
        values=values,
        report=report,
        error=error,
        display_time=display_time,
        page_url=page_url,
        previous_page=min(report.page - 1, max(1, report.page_count)) if report else 1,
    )
