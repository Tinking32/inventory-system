from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Category
from app.schemas.category import CategoryCreate, CategoryResponse
from app.services import categories
from app.services.auth import get_current_user
from app.services.products import commit_changes

router = APIRouter(prefix="/api/categories", tags=["categories"])


@router.get("/", response_model=list[CategoryResponse])
def list_categories(q: str | None = None, db: Session = Depends(get_db)):
    query = db.query(Category)
    if q:
        query = query.filter(Category.name.ilike(f"%{q}%"))
    return query.order_by(Category.name).all()


@router.post(
    "/", response_model=CategoryResponse, status_code=201, dependencies=[Depends(get_current_user)]
)
def create_category(payload: CategoryCreate, db: Session = Depends(get_db)):
    category = categories.save_category(db, payload)
    commit_changes(db)
    db.refresh(category)
    return category


@router.delete("/{category_id}", status_code=204, dependencies=[Depends(get_current_user)])
def delete_category(category_id: int, db: Session = Depends(get_db)):
    categories.delete_category(db, category_id)
    commit_changes(db)
    return Response(status_code=204)
