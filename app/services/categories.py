from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import Category, Product
from app.schemas.category import CategoryCreate


def get_category(db: Session, category_id: int) -> Category:
    category = db.get(Category, category_id)
    if category is None:
        raise HTTPException(404, "Category not found")
    return category


def save_category(db: Session, payload: CategoryCreate, category_id: int | None = None):
    query = db.query(Category).filter(func.lower(Category.name) == payload.name.lower())
    if category_id is not None:
        query = query.filter(Category.id != category_id)
    if query.first():
        raise HTTPException(409, "Category already exists")
    category = get_category(db, category_id) if category_id is not None else Category()
    category.name = payload.name
    if category_id is None:
        category.description = payload.description
    db.add(category)
    return category


def delete_category(db: Session, category_id: int):
    category = get_category(db, category_id)
    if db.query(Product).filter(Product.category_id == category_id).first():
        raise HTTPException(409, "Category is still assigned to products; reassign them first")
    db.delete(category)
