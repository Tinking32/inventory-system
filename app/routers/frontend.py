from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.database import get_db
from app.models import Category, User, UserWarehouse
from app.schemas.auth import UserLogin, UserRegister
from app.schemas.category import CategoryCreate
from app.schemas.product import ProductCreate, ProductUpdate
from app.services import categories, inventory, products, warehouses
from app.services.auth import authenticate_user, register_user
from app.services.category_auto import suggest_category
from app.services.csv_import import execute_import, generate_sample_csv, parse_csv
from app.services.web_auth import (
    establish_session,
    require_form_user,
    require_web_user,
    template_context,
    verify_csrf,
)
from app.ui_language import english_feedback, english_message, english_reason

templates = Jinja2Templates(
    directory=str(Path(__file__).resolve().parents[1] / "templates"),
    context_processors=[template_context],
)
templates.env.filters.update(english_feedback=english_feedback, english_reason=english_reason)
router = APIRouter(tags=["frontend"])


def render(request, name, status=200, **context):
    context.setdefault("warehouse_id", getattr(request.state, "warehouse_id", None))
    if context.get("error"):
        context["error"] = english_message(context["error"])
    return templates.TemplateResponse(
        request=request, name=name, context=context, status_code=status
    )


def error_message(exc):
    if isinstance(exc, ValidationError):
        return "; ".join(
            f"{'.'.join(map(str, error['loc']))}: {error['msg']}" for error in exc.errors()
        )
    return str(exc.detail)


@router.get("/login")
def login_form(request: Request):
    return render(request, "auth.html", registering=False)


@router.get("/register")
def register_form(request: Request):
    return render(request, "auth.html", registering=True)


@router.post("/login", dependencies=[Depends(verify_csrf)])
def login(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    db: Session = Depends(get_db),
):
    try:
        payload = UserLogin(username=username, password=password)
        user = authenticate_user(db, payload.username, payload.password)
    except (ValidationError, HTTPException) as exc:
        return render(
            request,
            "auth.html",
            status=401,
            registering=False,
            error=error_message(exc),
            username=username,
        )
    establish_session(request, user)
    return RedirectResponse("/", status_code=303)


@router.post("/register", dependencies=[Depends(verify_csrf)])
def register(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    db: Session = Depends(get_db),
):
    try:
        user = register_user(db, UserRegister(username=username, password=password))
    except (ValidationError, HTTPException) as exc:
        return render(
            request,
            "auth.html",
            status=422 if isinstance(exc, ValidationError) else exc.status_code,
            registering=True,
            error=error_message(exc),
            username=username,
        )
    establish_session(request, user)
    return RedirectResponse("/", status_code=303)


@router.post("/logout", dependencies=[Depends(require_form_user)])
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


def selected_warehouse(request, db, warehouse_id=None, role="viewer"):
    user = require_web_user(request, db)
    warehouse = inventory.require_warehouse(db, user, warehouse_id, role)
    request.state.warehouse_id = warehouse.id
    return user, warehouse


@router.get("/")
def dashboard(
    request: Request,
    q: str | None = None,
    sort_by: products.SortField = "id",
    order: products.SortOrder = "asc",
    page: int = Query(1, ge=1),
    warehouse_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
):
    user_id = request.session.get("user_id")
    user = db.get(User, user_id) if isinstance(user_id, int) else None
    choices = inventory.visible_warehouses(db, user) if user else []
    selected, items, total, role = None, [], 0, None
    if choices:
        _, selected = selected_warehouse(request, db, warehouse_id)
        role = db.get(UserWarehouse, (user.id, selected.id)).role
        query = products.product_query(db, q, sort_by, order, warehouse_id=selected.id)
        total = query.count()
        items = products.stock_items(query.offset((page - 1) * 20).limit(20))
    elif warehouse_id is not None:
        selected_warehouse(request, db, warehouse_id)
    return render(
        request,
        "index.html",
        items=items,
        query=q or "",
        sort_by=sort_by,
        order=order,
        page=page,
        total=total,
        page_count=max(1, (total + 19) // 20),
        chart_labels=[item.name for item in items[:10]],
        chart_values=[item.quantity for item in items[:10]],
        warehouses=choices,
        selected_warehouse=selected,
        can_operate=role in {"operator", "manager"},
        can_manage=role == "manager",
    )


def product_form(request, db, item=None, error=None, status=200, values=None):
    user, warehouse = selected_warehouse(
        request, db, getattr(request.state, "warehouse_id", None), "operator"
    )
    can_edit_metadata = True
    if item is not None:
        try:
            inventory.require_catalog_manager(db, user, item.id)
        except HTTPException:
            can_edit_metadata = False
    return render(
        request,
        "edit_item.html" if item is not None else "add_item.html",
        status=status,
        categories=db.query(Category).order_by(Category.name).all(),
        item=item,
        error=error,
        values=values or {},
        selected_warehouse=warehouse,
        can_edit_metadata=can_edit_metadata,
    )


@router.get("/add", dependencies=[Depends(require_web_user)])
def add_form(
    request: Request, warehouse_id: int | None = Query(None, ge=1), db: Session = Depends(get_db)
):
    selected_warehouse(request, db, warehouse_id, "operator")
    return product_form(request, db)


@router.post("/add", dependencies=[Depends(require_form_user)])
def add_item(
    request: Request,
    name: str = Form(""),
    quantity: str = Form(""),
    price: str = Form(""),
    low_stock_threshold: str = Form("20"),
    category_id: str = Form(""),
    warehouse_id: int | None = Form(None, ge=1),
    db: Session = Depends(get_db),
):
    user, warehouse = selected_warehouse(request, db, warehouse_id, "operator")
    values = dict(
        name=name,
        quantity=quantity,
        price=price,
        low_stock_threshold=low_stock_threshold,
        category_id=category_id,
    )
    try:
        payload = ProductCreate.model_validate({**values, "category_id": category_id or None})
        if payload.category_id is None:
            suggestion = suggest_category(payload.name)
            category = (
                db.query(Category).filter(Category.name == suggestion).first()
                if suggestion
                else None
            )
            if category:
                payload.category_id = category.id
        products.add_product(db, payload, user, warehouse.id)
        products.commit_changes(db)
    except (ValidationError, HTTPException) as exc:
        db.rollback()
        return product_form(
            request,
            db,
            error=error_message(exc),
            status=422 if isinstance(exc, ValidationError) else exc.status_code,
            values=values,
        )
    return RedirectResponse(f"/?warehouse_id={warehouse.id}", status_code=303)


@router.get("/edit/{product_id}", dependencies=[Depends(require_web_user)])
def edit_form(
    product_id: int,
    request: Request,
    warehouse_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
):
    _, warehouse = selected_warehouse(request, db, warehouse_id, "operator")
    return product_form(request, db, item=products.get_product(db, product_id, warehouse.id))


@router.post("/edit/{product_id}", dependencies=[Depends(require_form_user)])
def edit_item(
    product_id: int,
    request: Request,
    name: str = Form(""),
    quantity: str = Form(""),
    price: str = Form(""),
    low_stock_threshold: str = Form("20"),
    category_id: str = Form(""),
    balance_version: int | None = Form(None, ge=0),
    warehouse_id: int | None = Form(None, ge=1),
    db: Session = Depends(get_db),
):
    user, warehouse = selected_warehouse(request, db, warehouse_id, "operator")
    item = products.get_product(db, product_id, warehouse.id)
    values = dict(
        name=name,
        quantity=quantity,
        price=price,
        low_stock_threshold=low_stock_threshold,
        category_id=category_id,
    )
    try:
        payload = ProductUpdate.model_validate(
            {**values, "category_id": category_id or None, "balance_version": balance_version}
        )
        products.update_product(db, product_id, payload, user, warehouse.id)
        products.commit_changes(db)
    except (ValidationError, HTTPException) as exc:
        db.rollback()
        return product_form(
            request,
            db,
            item=item,
            error=error_message(exc),
            status=422 if isinstance(exc, ValidationError) else exc.status_code,
            values=values,
        )
    return RedirectResponse(f"/?warehouse_id={warehouse.id}", status_code=303)


@router.post("/delete/{product_id}", dependencies=[Depends(require_form_user)])
def delete_item(
    product_id: int,
    request: Request,
    warehouse_id: int | None = Form(None, ge=1),
    db: Session = Depends(get_db),
):
    user, warehouse = selected_warehouse(request, db, warehouse_id, "manager")
    with products.committing(db):
        products.delete_product(db, product_id, user, warehouse.id)
    return RedirectResponse(f"/?warehouse_id={warehouse.id}", status_code=303)


def category_page(request, db, error=None, status=200):
    return render(
        request,
        "categories.html",
        status=status,
        categories=db.query(Category).order_by(Category.name).all(),
        error=error,
    )


@router.get("/categories")
def categories_page(request: Request, db: Session = Depends(get_db)):
    return category_page(request, db)


def change_category(request, db, name, category_id=None):
    try:
        categories.save_category(db, CategoryCreate(name=name), category_id)
        products.commit_changes(db)
    except (ValidationError, HTTPException) as exc:
        db.rollback()
        return category_page(
            request,
            db,
            error_message(exc),
            422 if isinstance(exc, ValidationError) else exc.status_code,
        )
    return RedirectResponse("/categories", status_code=303)


@router.post("/categories", dependencies=[Depends(require_form_user)])
def add_category(request: Request, name: str = Form(""), db: Session = Depends(get_db)):
    return change_category(request, db, name)


@router.post("/categories/{category_id}/edit", dependencies=[Depends(require_form_user)])
def edit_category(
    category_id: int, request: Request, name: str = Form(""), db: Session = Depends(get_db)
):
    return change_category(request, db, name, category_id)


@router.post("/categories/{category_id}/delete", dependencies=[Depends(require_form_user)])
def delete_category(category_id: int, request: Request, db: Session = Depends(get_db)):
    try:
        categories.delete_category(db, category_id)
        products.commit_changes(db)
    except HTTPException as exc:
        db.rollback()
        return category_page(request, db, error_message(exc), exc.status_code)
    return RedirectResponse("/categories", status_code=303)


def import_page(request, status=200, **context):
    return render(request, "import.html", status=status, sample=generate_sample_csv(), **context)


@router.get("/import", dependencies=[Depends(require_web_user)])
def import_form(
    request: Request, warehouse_id: int | None = Query(None, ge=1), db: Session = Depends(get_db)
):
    selected_warehouse(request, db, warehouse_id, "operator")
    return import_page(request)


@router.post("/import", dependencies=[Depends(require_form_user)])
async def import_preview(
    request: Request, warehouse_id: int | None = Form(None, ge=1), db: Session = Depends(get_db)
):
    selected_warehouse(request, db, warehouse_id, "operator")
    form = await request.form()
    file = form.get("file")
    if file is None or not hasattr(file, "read"):
        return import_page(request, 400, error="Please select a UTF-8 CSV file")
    try:
        raw = await file.read(settings.max_import_bytes + 1)
        if len(raw) > settings.max_import_bytes:
            return import_page(request, 413, error="CSV exceeds the configured upload limit")
        content = raw.decode("utf-8-sig")
        rows = await run_in_threadpool(parse_csv, content, db)
    except (UnicodeDecodeError, ValueError) as exc:
        return import_page(request, 400, error=str(exc))
    finally:
        await file.close()
    return import_page(
        request,
        rows=rows,
        valid_count=sum(row.valid for row in rows),
        error_count=sum(not row.valid for row in rows),
        csv_content=content,
        show_preview=True,
    )


@router.post("/import/execute", dependencies=[Depends(require_form_user)])
async def import_execute(
    request: Request, warehouse_id: int | None = Form(None, ge=1), db: Session = Depends(get_db)
):
    user, warehouse = selected_warehouse(request, db, warehouse_id, "operator")
    form = await request.form()
    content = form.get("csv_content", "")
    if not isinstance(content, str) or len(content.encode("utf-8")) > settings.max_import_bytes:
        return import_page(request, 413, error="CSV exceeds the configured upload limit")
    try:
        rows = await run_in_threadpool(parse_csv, content, db)
        imported = await run_in_threadpool(execute_import, rows, db, user, warehouse.id)
    except (ValueError, HTTPException) as exc:
        db.rollback()
        return import_page(
            request,
            400 if isinstance(exc, ValueError) else exc.status_code,
            error=str(exc) if isinstance(exc, ValueError) else error_message(exc),
        )
    return import_page(
        request,
        imported=imported,
        skipped=len(rows) - imported,
        total=len(rows),
        import_done=True,
        import_rows=rows,
    )


@router.get("/warehouses", dependencies=[Depends(require_web_user)])
def warehouses_page(
    request: Request, warehouse_id: int | None = Query(None, ge=1), db: Session = Depends(get_db)
):
    from uuid import uuid4

    from app.models import Product

    user = require_web_user(request, db)
    choices = inventory.visible_warehouses(db, user)
    selected = None
    role = None
    history = []
    writable = {
        wid
        for (wid,) in db.query(UserWarehouse.warehouse_id).filter(
            UserWarehouse.user_id == user.id, UserWarehouse.role.in_(["operator", "manager"])
        )
    }
    if choices:
        _, selected = selected_warehouse(request, db, warehouse_id)
        role = db.get(UserWarehouse, (user.id, selected.id)).role
        history = warehouses.movement_query(db, user, selected.id).limit(50).all()
    elif warehouse_id is not None:
        selected_warehouse(request, db, warehouse_id)
    return render(
        request,
        "warehouses.html",
        warehouses=choices,
        selected_warehouse=selected,
        role=role,
        movements=history,
        destinations=[w for w in choices if w.id != selected.id and w.id in writable]
        if selected
        else [],
        available=[
            (p, b.quantity) for p, b in inventory.stock_query(db, selected.id) if b.quantity > 0
        ]
        if role in {"manager", "operator"}
        else [],
        request_key=uuid4().hex,
        catalog=db.query(Product).filter(Product.active.is_(True)).order_by(Product.name).all()
        if role in {"manager", "operator"}
        else [],
    )


@router.post("/warehouses", dependencies=[Depends(require_form_user)])
def create_warehouse_form(
    request: Request, code: str = Form(...), name: str = Form(...), db: Session = Depends(get_db)
):
    from app.schemas.warehouse import WarehouseCreate

    try:
        payload = WarehouseCreate(code=code, name=name)
    except ValidationError as exc:
        raise HTTPException(422, error_message(exc)) from exc
    user = require_web_user(request, db)
    with products.committing(db):
        warehouse = warehouses.create_warehouse(db, user, payload)
    return RedirectResponse(f"/warehouses?warehouse_id={warehouse.id}", status_code=303)


@router.post("/warehouses/{warehouse_id}/members", dependencies=[Depends(require_form_user)])
def member_form(
    warehouse_id: int,
    request: Request,
    user_id: int = Form(..., ge=1),
    role: str = Form(...),
    db: Session = Depends(get_db),
):
    from app.schemas.warehouse import MembershipUpdate

    try:
        payload = MembershipUpdate(role=role)
    except ValidationError as exc:
        raise HTTPException(422, error_message(exc)) from exc
    user = require_web_user(request, db)
    with products.committing(db):
        warehouses.set_membership(db, user, warehouse_id, user_id, payload.role)
    return RedirectResponse(f"/warehouses?warehouse_id={warehouse_id}", status_code=303)


@router.post("/warehouses/{warehouse_id}/movements", dependencies=[Depends(require_form_user)])
def movement_form(
    warehouse_id: int,
    request: Request,
    product_id: int = Form(..., ge=1),
    quantity_change: int = Form(...),
    movement_type: str = Form(...),
    reason: str = Form(...),
    request_key: str = Form(...),
    db: Session = Depends(get_db),
):
    from app.schemas.warehouse import MovementCreate

    try:
        payload = MovementCreate(
            product_id=product_id,
            quantity_change=quantity_change,
            movement_type=movement_type,
            reason=reason,
            request_key=request_key,
        )
    except ValidationError as exc:
        raise HTTPException(422, error_message(exc)) from exc
    user = require_web_user(request, db)
    with products.committing(db):
        inventory.move_stock(db, user, warehouse_id, payload)
    return RedirectResponse(f"/warehouses?warehouse_id={warehouse_id}", status_code=303)
