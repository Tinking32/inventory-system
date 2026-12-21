import pytest
from fastapi import HTTPException
from sqlalchemy.orm import sessionmaker

from app.models import StockMovement, User, UserWarehouse
from app.routers.transfers import Transfer, transfer
from app.schemas.product import ProductCreate
from app.schemas.warehouse import WarehouseCreate
from app.services import inventory, products, warehouses
from app.services.analytics import analyze
from tests.conftest import csrf_from
from tests.test_inventory import assert_reconciled, initialize
from tests.test_inventory import backend as backend


def destination(db, user):
    return warehouses.create_warehouse(db, user, WarehouseCreate(code="NEW", name="New store")).id


def test_cross_warehouse(backend, password_hash):
    uid, src, pid = initialize(backend, password_hash)
    with sessionmaker(bind=backend)() as db:
        user = db.get(User, uid)
        dest = destination(db, user)
        db.commit()
        data = Transfer(
            product_id=pid, destination_id=dest, quantity=6, reason="Restock", request_key="one"
        )
        pair, created = transfer(db, user, src, data)
        assert created and [m.quantity_change for m in pair] == [-6, 6]
        assert transfer(db, user, src, data) == (pair, False)
        assert analyze(db, user, src)["items"][0]["used"] == 0
        for changes, code in [
            ({"quantity": 2}, 409),
            ({"request_key": "two"}, 409),
            ({"destination_id": src}, 422),
        ]:
            with pytest.raises(HTTPException) as exc:
                transfer(db, user, src, data.model_copy(update=changes))
            assert exc.value.status_code == code
        assert_reconciled(db, src, pid, 4)
        assert_reconciled(db, dest, pid, 6)
        inventory.record_change(
            db, dest, pid, inventory.MAX_QUANTITY - 6, "inbound", user, "Full", "full"
        )
        db.commit()
        with pytest.raises(HTTPException):
            transfer(
                db, user, src, data.model_copy(update={"quantity": 1, "request_key": "overflow"})
            )
        assert_reconciled(db, src, pid, 4)
        assert_reconciled(db, dest, pid, inventory.MAX_QUANTITY)
        db.get(UserWarehouse, (uid, dest)).role = "viewer"
        db.commit()
        with pytest.raises(HTTPException) as exc:
            transfer(db, user, src, data)
        assert exc.value.status_code == 403
        assert db.query(StockMovement).count() == 4


def test_form(web_client, db, user):
    item = products.add_product(db, ProductCreate(name="Box", quantity=8, price=1), user)
    dest = destination(db, user)
    db.commit()
    page = web_client.get("/warehouses")
    assert "Transfer stock" in page.text
    url = f"/warehouses/{item.warehouse_id}/transfers"
    data = dict(
        product_id=item.id, destination_id=dest, quantity=5, request_key="id", reason="Top up"
    )
    assert web_client.post(url, data=data).status_code == 403
    assert web_client.post(url, data=dict(data, csrf_token=csrf_from(page))).status_code == 303
    assert_reconciled(db, dest, item.id, 5)


def test_concurrent_debits(backend, password_hash):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    uid, src, pid = initialize(backend, password_hash)
    sessions = sessionmaker(bind=backend)
    with sessions() as db:
        dest = destination(db, db.get(User, uid))
        db.commit()
    barrier = Barrier(2)

    def send(key):
        with sessions() as db:
            data = Transfer(
                product_id=pid, destination_id=dest, quantity=6, reason="Top up", request_key=key
            )
            barrier.wait(timeout=10)
            try:
                transfer(db, db.get(User, uid), src, data)
                return 201
            except HTTPException as exc:
                return exc.status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(send, ["a", "b"])) == [201, 409]
    with sessions() as db:
        assert_reconciled(db, src, pid, 4)
        assert_reconciled(db, dest, pid, 6)
