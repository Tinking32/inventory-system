from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response

from app.database import get_db
from app.routers.frontend import render
from app.services.analytics import analyze
from app.services.inventory import visible_warehouses
from app.services.planning_export import sections, workbook
from app.services.web_auth import inventory_reader

router = APIRouter(tags=["Planning"])


def report(
    warehouse_id: int | None = Query(None, ge=1),
    days: int = Query(30, ge=1, le=730),
    lead_days: int = Query(7, ge=0, le=365),
    safety_stock: int = Query(0, ge=0, le=2147483647),
    target_days: int = Query(30, ge=1, le=730),
    abc_days: int = Query(365, ge=1, le=1825),
    db=Depends(get_db),
    user=Depends(inventory_reader),
):
    return analyze(db, user, warehouse_id, days, lead_days, safety_stock, target_days, abc_days)


@router.get("/api/inventory/planning")
def planning(data=Depends(report)):
    return data


@router.get("/api/inventory/planning.xlsx")
def export_planning(data=Depends(report)):
    return Response(
        workbook(data),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="planning-{data["warehouse_id"]}.xlsx"',
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/inventory/planning", include_in_schema=False)
def page(
    request: Request, data=Depends(report), db=Depends(get_db), user=Depends(inventory_reader)
):
    return render(
        request,
        "planning.html",
        report=data,
        sections=sections(data),
        warehouse_id=data["warehouse_id"],
        warehouses=visible_warehouses(db, user),
    )
