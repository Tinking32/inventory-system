import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from app.config import settings
from app.database import SessionLocal
from app.models import Category, Product
from app.routers import (
    analytics,
    ask,
    assistant,
    auth,
    categories,
    frontend,
    inventory_queries,
    inventory_reports,
    natural_outbound,
    natural_queries,
    natural_reports,
    outbound_forms,
    products,
    transfers,
    warehouses,
)
from app.telemetry import TraceMiddleware, configure_tracing
from app.ui_language import english_detail


def _seed_if_empty():
    """Auto-seed demo data when the database has no categories/products."""
    db = SessionLocal()
    try:
        if db.query(Category).count() > 0 or db.query(Product).count() > 0:
            return  # already seeded
        # Categories
        cats = {
            "Electronics": Category(
                name="Electronics", description="Computer peripherals, displays, and accessories"
            ),
            "Beverages": Category(
                name="Beverages", description="Drinks, refreshments, and bottled beverages"
            ),
            "Office Supplies": Category(
                name="Office Supplies", description="Stationery, paper, and office consumables"
            ),
            "Food & Snacks": Category(
                name="Food & Snacks", description="Packaged food, snacks, and pantry items"
            ),
        }
        for c in cats.values():
            db.add(c)
        db.flush()
        category_ids = {number: category.id for number, category in enumerate(cats.values(), 1)}

        # Products per category
        products = [
            # Electronics (cat 1)
            ('Dell Monitor 24"', "24-inch 1080p IPS monitor, HDMI+DP", 5, 299.00, 10, 1),
            ("Logitech MX Mouse", "Wireless ergonomic mouse, USB-C", 20, 89.90, 10, 1),
            ("AA Batteries (Box)", "Pack of 24 AA alkaline batteries", 250, 15.50, 50, 1),
            ("USB-C Hub 7-in-1", "HDMI, USB-A x3, SD card, PD 100W", 35, 45.00, 15, 1),
            # Beverages (cat 2)
            ("Coca Cola (Carton)", "24 x 330ml cans", 150, 12.90, 30, 2),
            ("Milo Tin 1.5kg", "Malted chocolate drink powder", 3, 9.50, 10, 2),
            ("Nescafe Gold (Jar)", "200g instant coffee", 42, 14.80, 12, 2),
            ("Evian Water (Pack)", "12 x 500ml bottles", 88, 8.90, 24, 2),
            # Office Supplies (cat 3)
            ("A4 Paper (Carton)", "5 reams, 500 sheets each, 80gsm", 60, 28.00, 10, 3),
            ("Ballpoint Pen (Box)", "Box of 50 blue ballpoint pens", 120, 8.50, 30, 3),
            ("Sticky Notes (Pack)", "12 pads, 100 sheets each, assorted", 75, 6.20, 20, 3),
            # Food & Snacks (cat 4)
            ("Instant Noodles (Carton)", "24 packs, chicken flavor", 40, 10.80, 15, 4),
            ("Digestive Biscuits (Box)", "12 x 250g packs", 55, 4.50, 20, 4),
            ("Mixed Nuts (Bag)", "1kg roasted mixed nuts", 18, 16.90, 10, 4),
        ]
        from app.services.inventory import default_warehouse, opening_stock

        warehouse = default_warehouse(db)
        for name, desc, qty, price, threshold, cat_id in products:
            product = Product(
                name=name,
                description=desc,
                price=price,
                category_id=category_ids[cat_id],
            )
            db.add(product)
            db.flush()
            opening_stock(db, product, warehouse.id, qty, threshold)
        db.commit()
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Alembic owns schema creation. Sample data is an explicit opt-in.
    if settings.demo_seed:
        _seed_if_empty()
    provider = configure_tracing()
    try:
        yield
    finally:
        if provider:
            await asyncio.to_thread(provider.shutdown)


app = FastAPI(
    title="Inventory Management System",
    description="REST API for product inventory tracking with natural language query support.",
    version="2.0.0",
    lifespan=lifespan,
    max_body_size=settings.max_import_bytes * 3 + 65_536,
)

app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    session_cookie=settings.session_cookie_name,
    max_age=settings.access_token_expire_minutes * 60,
    same_site="lax",
    https_only=settings.app_env == "production",
)

app.add_middleware(TraceMiddleware)

# A source checkout without a frontend build keeps the server-rendered forms.
assets = Path(os.getenv("ASSISTANT_ASSETS", Path(__file__).parent / "static" / "assistant"))
bundles = [assets / "assistant.js", assets / "assistant.css"]
if all(bundle.is_file() for bundle in bundles):
    app.mount("/assets/assistant", StaticFiles(directory=assets), name="assistant_assets")
    frontend.templates.env.globals["assistant_assets"] = max(b.stat().st_mtime_ns for b in bundles)

# Routers
# Frontend routes first (/, /add, /edit, /delete)
app.include_router(frontend.router)
app.include_router(assistant.router)
app.include_router(analytics.router)
# API routes
app.include_router(auth.router)
app.include_router(ask.router)
app.include_router(products.router)
app.include_router(categories.router)
app.include_router(warehouses.router)
app.include_router(transfers.router)
app.include_router(inventory_queries.router)
app.include_router(inventory_reports.router)
app.include_router(natural_queries.router)
app.include_router(natural_reports.router)
app.include_router(natural_outbound.router)
app.include_router(outbound_forms.router)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request, exc):
    # Do not echo passwords or non-finite numeric inputs into JSON error bodies.
    details = [{key: error[key] for key in ("type", "loc", "msg")} for error in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": details})


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request, exc):
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": english_detail(exc.detail)},
        headers=exc.headers,
    )


@app.get("/check_health")
def check_health():
    return {"status": "healthy"}
