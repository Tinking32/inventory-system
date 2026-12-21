"""Bounded CSV import using the same product schema as API and HTML writes."""

import csv
import io
from dataclasses import dataclass, field

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Category, Product
from app.schemas.product import ProductCreate
from app.services.category_auto import suggest_category
from app.services.products import add_product, commit_changes


@dataclass
class CsvRow:
    row_num: int
    name: str = ""
    description: str = ""
    quantity: int = 0
    price: float = 0.0
    low_stock_threshold: int = 20
    category_name: str = ""
    errors: list[str] = field(default_factory=list)
    valid: bool = True


def parse_csv(content: str, db: Session) -> list[CsvRow]:
    if len(content.encode("utf-8")) > settings.max_import_bytes:
        raise ValueError("CSV exceeds the configured upload limit")
    reader = csv.DictReader(io.StringIO(content.lstrip("\ufeff")), strict=True)
    required = {"name", "quantity", "price"}
    if not reader.fieldnames or not required.issubset(reader.fieldnames):
        raise ValueError("CSV requires name, quantity, and price columns")
    if len(reader.fieldnames) != len(set(reader.fieldnames)):
        raise ValueError("CSV has duplicate column headers")
    categories = {category.name.casefold(): category for category in db.query(Category).all()}
    existing_names = {name.casefold() for (name,) in db.query(Product.name).all()}
    seen = set()
    rows = []
    try:
        for index, raw in enumerate(reader, 1):
            if index > settings.max_import_rows:
                raise ValueError(f"CSV supports at most {settings.max_import_rows} rows")
            row = CsvRow(row_num=index)
            row.name = (raw.get("name") or "").strip()
            row.description = (raw.get("description") or "").strip()
            supplied_category = (raw.get("category") or "").strip()
            row.category_name = supplied_category or suggest_category(row.name) or ""
            if None in raw:
                row.errors.append("Too many columns in this row")
            if row.name.casefold() in seen:
                row.errors.append("Duplicate name in CSV")
            if row.name.casefold() in existing_names:
                row.errors.append("Already exists in database")
            seen.add(row.name.casefold())
            if supplied_category and supplied_category.casefold() not in categories:
                row.errors.append(f"Unknown category: '{supplied_category}'")
            try:
                payload = ProductCreate.model_validate(
                    {
                        "name": row.name,
                        "description": row.description,
                        "quantity": (raw.get("quantity") or "").strip(),
                        "price": (raw.get("price") or "").strip(),
                        "low_stock_threshold": (raw.get("low_stock_threshold") or "20").strip(),
                    }
                )
                row.quantity = payload.quantity
                row.price = payload.price
                row.low_stock_threshold = payload.low_stock_threshold
            except ValidationError as exc:
                row.errors.extend(f"{error['loc'][0]}: {error['msg']}" for error in exc.errors())
            row.valid = not row.errors
            rows.append(row)
    except csv.Error as exc:
        raise ValueError(f"Malformed CSV: {exc}") from exc
    if not rows:
        raise ValueError("CSV contains no product rows")
    return rows


def execute_import(rows: list[CsvRow], db: Session, user, warehouse_id=None) -> int:
    from app.services.inventory import require_warehouse

    warehouse = require_warehouse(db, user, warehouse_id, "operator")
    categories = {category.name.casefold(): category for category in db.query(Category).all()}
    existing_names = {name.casefold() for (name,) in db.query(Product.name).all()}
    imported = 0
    try:
        for row in rows:
            if not row.valid:
                continue
            key = row.name.casefold()
            if key in existing_names:
                row.valid = False
                row.errors.append("Already exists in database")
                continue
            payload = ProductCreate(
                name=row.name,
                description=row.description,
                quantity=row.quantity,
                price=row.price,
                low_stock_threshold=row.low_stock_threshold,
            )
            category_key = row.category_name.casefold()
            category = categories.get(category_key)
            if category is None and row.category_name:
                category = Category(name=row.category_name)
                db.add(category)
                db.flush()
                categories[category_key] = category
            payload.category_id = category.id if category else None
            add_product(db, payload, user, warehouse.id)
            existing_names.add(key)
            imported += 1
        commit_changes(db)
    except Exception:
        db.rollback()
        raise
    return imported


def generate_sample_csv() -> str:
    return (
        "name,description,quantity,price,low_stock_threshold,category\n"
        "Wireless Keyboard,Ergonomic mechanical,50,89.90,10,\n"
        "Green Tea Box,20 tea bags,120,5.50,20,\n"
        "Notebook A5,200-page ruled notebook,75,3.99,15,\n"
        "Protein Bar Box,12 bars chocolate,90,24.00,10,\n"
    )
