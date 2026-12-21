from app.models import Product
from app.services.inventory import ProductStock, default_warehouse, opening_stock


def seed_product(db, **values):
    quantity = values.pop("quantity", 10)
    threshold = values.pop("low_stock_threshold", 20)
    warehouse_id = values.pop("warehouse_id", None) or default_warehouse(db).id
    values.setdefault("name", "Widget")
    values.setdefault("price", 2.5)
    product = Product(**values)
    db.add(product)
    db.flush()
    opening_stock(db, product, warehouse_id, quantity, threshold)
    db.commit()
    from app.services.inventory import stock_view

    return stock_view(db, product.id, warehouse_id)


def refresh_stock(db, item: ProductStock):
    db.refresh(item.product)
    db.refresh(item.balance)
