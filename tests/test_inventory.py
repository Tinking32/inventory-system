import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, func, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.database import Base, configure_sqlite
from app.models import InventoryBalance, Product, StockMovement, User, UserWarehouse, Warehouse
from app.schemas.product import ProductCreate, ProductUpdate
from app.schemas.warehouse import MovementCreate
from app.services import inventory, products
from tests.conftest import TEST_PASSWORD, csrf_from


@pytest.fixture(params=["sqlite", "postgresql"])
def backend(request, tmp_path):
    """A new SQLite file or a uniquely named schema on an explicitly supplied test PG."""
    admin = None
    schema = None
    if request.param == "postgresql":
        url = os.environ.get("INVENTORY_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("Set INVENTORY_TEST_POSTGRES_URL to an isolated PostgreSQL test server")
        schema = "batch2_" + uuid4().hex
        admin = create_engine(url)
        with admin.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    else:
        engine = create_engine(
            "sqlite:///" + (tmp_path / "stock.db").as_posix(),
            connect_args={"check_same_thread": False},
        )
        configure_sqlite(engine)
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()
        if admin:
            with admin.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()


def initialize(engine, password_hash, quantity=10):
    with sessionmaker(bind=engine)() as db:
        user = User(username="stock-owner", hashed_password=password_hash)
        db.add(user)
        db.flush()
        inventory.provision_first_user(db, user)
        item = products.add_product(
            db, ProductCreate(name="Stock item", quantity=quantity, price=1), user
        )
        ids = user.id, item.warehouse_id, item.id
        db.commit()
        return ids


def movement(product_id, delta=-3, key="request-1", kind="outbound"):
    return MovementCreate(
        product_id=product_id,
        quantity_change=delta,
        movement_type=kind,
        reason="Test movement",
        request_key=key,
    )


def assert_reconciled(db, warehouse_id, product_id, quantity):
    db.expire_all()
    balance = db.get(InventoryBalance, (warehouse_id, product_id))
    ledger = (
        db.query(func.coalesce(func.sum(StockMovement.quantity_change), 0))
        .filter_by(warehouse_id=warehouse_id, product_id=product_id)
        .scalar()
    )
    assert balance.quantity == ledger == quantity


def test_balance_and_movement_commit_together(backend, password_hash):
    user_id, warehouse_id, product_id = initialize(backend, password_hash)
    with sessionmaker(bind=backend)() as db:
        with products.committing(db):
            inventory.move_stock(db, db.get(User, user_id), warehouse_id, movement(product_id))
        assert_reconciled(db, warehouse_id, product_id, 7)


def test_ledger_failure_rolls_back_balance(backend, password_hash):
    user_id, warehouse_id, product_id = initialize(backend, password_hash)

    def fail(mapper, connection, target):
        raise RuntimeError("Injected ledger failure")

    event.listen(StockMovement, "before_insert", fail)
    try:
        with sessionmaker(bind=backend)() as db:
            with (
                pytest.raises(RuntimeError, match="Injected ledger failure"),
                products.committing(db),
            ):
                inventory.move_stock(db, db.get(User, user_id), warehouse_id, movement(product_id))
            assert_reconciled(db, warehouse_id, product_id, 10)
            assert db.query(StockMovement).count() == 1
    finally:
        event.remove(StockMovement, "before_insert", fail)


def test_outer_failure_after_savepoint_does_not_commit_stock(backend, password_hash):
    user_id, warehouse_id, product_id = initialize(backend, password_hash)
    with sessionmaker(bind=backend)() as db:
        with pytest.raises(RuntimeError, match="Later failure"), products.committing(db):
            inventory.move_stock(db, db.get(User, user_id), warehouse_id, movement(product_id))
            raise RuntimeError("Later failure")
        assert_reconciled(db, warehouse_id, product_id, 10)


def test_repeat_request_is_idempotent_and_conflicting_reuse_rejected(backend, password_hash):
    user_id, warehouse_id, product_id = initialize(backend, password_hash)
    with sessionmaker(bind=backend)() as db:
        user = db.get(User, user_id)
        with products.committing(db):
            first, created = inventory.move_stock(db, user, warehouse_id, movement(product_id))
            first_id = first.id
        assert created
        with products.committing(db):
            retry, created = inventory.move_stock(db, user, warehouse_id, movement(product_id))
        assert not created and retry.id == first_id
        with pytest.raises(HTTPException) as error, products.committing(db):
            inventory.move_stock(db, user, warehouse_id, movement(product_id, delta=-2))
        assert error.value.status_code == 409
        assert_reconciled(db, warehouse_id, product_id, 7)


@pytest.mark.parametrize("initial,delta", [(10, -11), (2_147_483_647, 1)])
def test_underflow_and_overflow_leave_no_partial_movement(backend, password_hash, initial, delta):
    user_id, warehouse_id, product_id = initialize(backend, password_hash, initial)
    with sessionmaker(bind=backend)() as db:
        with pytest.raises(HTTPException) as error, products.committing(db):
            inventory.move_stock(
                db,
                db.get(User, user_id),
                warehouse_id,
                movement(product_id, delta=delta, kind="adjustment"),
            )
        assert error.value.status_code == 409
        assert_reconciled(db, warehouse_id, product_id, initial)
        assert db.query(StockMovement).count() == 1


def test_concurrent_outbounds_never_overdraw(backend, password_hash):
    user_id, warehouse_id, product_id = initialize(backend, password_hash)
    ready = Barrier(2)

    def submit(number):
        with sessionmaker(bind=backend)() as db:
            user = db.get(User, user_id)
            ready.wait(timeout=10)
            try:
                with products.committing(db):
                    inventory.move_stock(
                        db, user, warehouse_id, movement(product_id, -8, f"race-{number}")
                    )
                return 201
            except HTTPException as exc:
                return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(submit, [1, 2]))
    assert sorted(statuses) == [201, 409]
    with sessionmaker(bind=backend)() as db:
        assert_reconciled(db, warehouse_id, product_id, 2)
        assert db.query(StockMovement).filter_by(movement_type="outbound").count() == 1


def test_movements_cannot_be_edited_or_deleted(backend, password_hash):
    _, warehouse_id, product_id = initialize(backend, password_hash)
    with sessionmaker(bind=backend)() as db:
        item = db.query(StockMovement).one()
        item.reason = "Rewrite audit"
        with pytest.raises(ValueError, match="immutable"):
            db.commit()
        db.rollback()
        db.delete(db.query(StockMovement).one())
        with pytest.raises(ValueError, match="immutable"):
            db.commit()
        db.rollback()
        assert_reconciled(db, warehouse_id, product_id, 10)


def test_stock_constraints_are_enforced_in_database(backend, password_hash):
    _, warehouse_id, product_id = initialize(backend, password_hash)
    with sessionmaker(bind=backend)() as db:
        db.get(InventoryBalance, (warehouse_id, product_id)).quantity = -1
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
        db.add(InventoryBalance(warehouse_id=warehouse_id, product_id=product_id))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
        assert_reconciled(db, warehouse_id, product_id, 10)


def test_stale_absolute_edit_is_rejected(backend, password_hash):
    user_id, warehouse_id, product_id = initialize(backend, password_hash)
    with sessionmaker(bind=backend)() as db:
        user = db.get(User, user_id)
        version = db.get(InventoryBalance, (warehouse_id, product_id)).version
        with products.committing(db):
            inventory.move_stock(db, user, warehouse_id, movement(product_id))
        with pytest.raises(HTTPException) as error, products.committing(db):
            products.update_product(
                db,
                product_id,
                ProductUpdate(quantity=20, balance_version=version),
                user,
                warehouse_id,
            )
        assert error.value.status_code == 409
        assert_reconciled(db, warehouse_id, product_id, 7)


def token_for(client, username):
    created = client.post(
        "/api/auth/register", json={"username": username, "password": TEST_PASSWORD}
    )
    assert created.status_code == 201
    login = client.post("/api/auth/login", json={"username": username, "password": TEST_PASSWORD})
    return created.json()["id"], {"Authorization": "Bearer " + login.json()["access_token"]}


def test_empty_install_bootstraps_only_first_account(client, db):
    first, first_headers = token_for(client, "first-owner")
    second, second_headers = token_for(client, "second-account")
    assert db.query(UserWarehouse).filter_by(user_id=first, role="manager").count() == 1
    assert client.get("/api/warehouses/", headers=second_headers).json() == []
    assert client.get("/api/products/", headers=second_headers).status_code == 403
    result = client.post(
        "/api/warehouses/", headers=second_headers, json={"code": "OWN", "name": "Own warehouse"}
    )
    assert result.status_code == 201
    assert db.get(UserWarehouse, (second, result.json()["id"])).role == "manager"
    assert client.get("/api/warehouses/", headers=first_headers).json()[0]["is_default"]


def test_same_product_has_independent_warehouse_balances(auth_client, db):
    item = auth_client.post(
        "/api/products/", json={"name": "Shared", "quantity": 10, "price": 1}
    ).json()
    second = auth_client.post("/api/warehouses/", json={"code": "SH", "name": "Shanghai"}).json()[
        "id"
    ]
    payload = movement(item["id"], 25, "warehouse-inbound", "inbound").model_dump()
    first = auth_client.post(f"/api/warehouses/{second}/movements", json=payload)
    assert first.status_code == 201
    retry = auth_client.post(f"/api/warehouses/{second}/movements", json=payload)
    assert retry.status_code == 200 and retry.json()["id"] == first.json()["id"]
    assert auth_client.get(f"/api/products/{item['id']}").json()["quantity"] == 10
    scoped = auth_client.get(f"/api/products/{item['id']}?warehouse_id={second}").json()
    assert scoped["quantity"] == 25 and scoped["sku"] == item["sku"]
    assert (
        auth_client.post(
            "/api/ask/", json={"question": "total value", "warehouse_id": second}
        ).json()["results"][0]["total_value"]
        == 25
    )


@pytest.mark.parametrize("role,expected", [("viewer", 403), ("operator", 201), ("manager", 201)])
def test_warehouse_role_enforcement(auth_client, db, role, expected):
    item = auth_client.post(
        "/api/products/", json={"name": "Role item", "quantity": 10, "price": 1}
    ).json()
    target, headers = token_for(auth_client, "role-user")
    warehouse_id = item["warehouse_id"]
    assert (
        auth_client.put(
            f"/api/warehouses/{warehouse_id}/members/{target}", json={"role": role}
        ).status_code
        == 200
    )
    assert (
        auth_client.get(f"/api/products/?warehouse_id={warehouse_id}", headers=headers).status_code
        == 200
    )
    result = auth_client.post(
        f"/api/warehouses/{warehouse_id}/movements",
        headers=headers,
        json=movement(item["id"]).model_dump(),
    )
    assert result.status_code == expected
    grant = auth_client.put(
        f"/api/warehouses/{warehouse_id}/members/{target}",
        headers=headers,
        json={"role": "manager"},
    )
    assert grant.status_code == (200 if role == "manager" else 403)


def test_unauthorized_reads_and_writes_do_not_leak_stock(auth_client, db):
    item = auth_client.post(
        "/api/products/", json={"name": "Private", "quantity": 123, "price": 1}
    ).json()
    _, headers = token_for(auth_client, "outsider")
    wid = item["warehouse_id"]
    for path in [
        f"/api/products/?warehouse_id={wid}",
        f"/api/products/{item['id']}?warehouse_id={wid}",
        f"/api/warehouses/{wid}/movements",
    ]:
        assert auth_client.get(path, headers=headers).status_code == 403
    assert (
        auth_client.post(
            "/api/ask/",
            headers=headers,
            json={"question": "show all products", "warehouse_id": wid},
        ).status_code
        == 403
    )
    assert (
        auth_client.post(
            f"/api/warehouses/{wid}/movements",
            headers=headers,
            json=movement(item["id"]).model_dump(),
        ).status_code
        == 403
    )
    assert auth_client.get("/api/products/", headers={"Authorization": ""}).status_code == 401


def test_last_manager_cannot_remove_own_access(auth_client, user):
    wid = auth_client.get("/api/warehouses/").json()[0]["id"]
    assert (
        auth_client.put(
            f"/api/warehouses/{wid}/members/{user.id}", json={"role": "viewer"}
        ).status_code
        == 409
    )
    assert auth_client.delete(f"/api/warehouses/{wid}/members/{user.id}").status_code == 409


def test_shared_metadata_requires_management_of_all_affected_warehouses(auth_client, db):
    item = auth_client.post(
        "/api/products/", json={"name": "Shared metadata", "quantity": 10, "price": 1}
    ).json()
    _, other = token_for(auth_client, "other-owner")
    second = auth_client.post(
        "/api/warehouses/", headers=other, json={"code": "OTHER", "name": "Other"}
    ).json()["id"]
    assert (
        auth_client.post(
            f"/api/warehouses/{second}/movements",
            headers=other,
            json=movement(item["id"], 2, "attach", "inbound").model_dump(),
        ).status_code
        == 201
    )
    assert auth_client.put(f"/api/products/{item['id']}", json={"price": 2}).status_code == 403
    assert auth_client.get(f"/api/products/{item['id']}").json()["price"] == 1
    assert auth_client.put(f"/api/products/{item['id']}", json={"quantity": 12}).status_code == 200


def test_archive_preserves_stock_history(auth_client, db):
    item = auth_client.post(
        "/api/products/", json={"name": "Retained", "quantity": 10, "price": 1}
    ).json()
    assert auth_client.delete(f"/api/products/{item['id']}").status_code == 409
    assert (
        auth_client.post(
            f"/api/warehouses/{item['warehouse_id']}/movements",
            json=movement(item["id"], -10, "clear-stock").model_dump(),
        ).status_code
        == 201
    )
    assert auth_client.delete(f"/api/products/{item['id']}").status_code == 204
    assert auth_client.get(f"/api/products/{item['id']}").status_code == 404
    assert db.get(Product, item["id"]).active is False
    assert_reconciled(db, item["warehouse_id"], item["id"], 0)
    assert len(auth_client.get(f"/api/warehouses/{item['warehouse_id']}/movements").json()) == 2


def test_warehouse_forms_use_session_csrf_and_audit(web_client, db):
    token = csrf_from(web_client.get("/warehouses"))
    assert web_client.post("/warehouses", data={"code": "WEB", "name": "Web"}).status_code == 403
    created = web_client.post(
        "/warehouses", data={"csrf_token": token, "code": "WEB", "name": "Web"}
    )
    assert created.status_code == 303
    warehouse = db.query(Warehouse).filter_by(code="WEB").one()
    item = web_client.post(
        "/add",
        data={
            "csrf_token": token,
            "warehouse_id": warehouse.id,
            "name": "Web stock",
            "quantity": 5,
            "price": 1,
        },
    )
    assert item.status_code == 303
    product = db.query(Product).one()
    result = web_client.post(
        f"/warehouses/{warehouse.id}/movements",
        data={
            "csrf_token": token,
            "product_id": product.id,
            "quantity_change": -2,
            "movement_type": "outbound",
            "reason": "Web issue",
            "request_key": "web-1",
        },
    )
    assert result.status_code == 303
    assert_reconciled(db, warehouse.id, product.id, 3)
    assert "Web issue" in web_client.get(f"/warehouses?warehouse_id={warehouse.id}").text


def test_anonymous_dashboard_and_questions_have_no_inventory(client, db):
    from tests.helpers import seed_product

    seed_product(db, name="Private stock", quantity=12)
    assert "Private stock" not in client.get("/").text
    assert client.get("/api/products/").status_code == 401
    assert client.post("/api/ask/", json={"question": "show all products"}).status_code == 401


def test_duplicate_sku_rolls_back_new_product_and_opening(auth_client, db):
    payload = {"name": "SKU item", "sku": "STOCK-001", "quantity": 4, "price": 1}
    assert auth_client.post("/api/products/", json=payload).status_code == 201
    assert auth_client.post("/api/products/", json=payload).status_code == 409
    assert db.query(Product).count() == 1
    assert db.query(InventoryBalance).count() == 1
    assert db.query(StockMovement).count() == 1
    payload["warehouse_id"] = 123
    assert auth_client.post("/api/products/", json=payload).status_code == 422


def test_thresholds_are_per_warehouse(auth_client, db):
    item = auth_client.post(
        "/api/products/",
        json={"name": "Threshold", "quantity": 10, "price": 1, "low_stock_threshold": 4},
    ).json()
    second = auth_client.post(
        "/api/warehouses/", json={"code": "THRESHOLD", "name": "Threshold warehouse"}
    ).json()["id"]
    assert (
        auth_client.post(
            f"/api/warehouses/{second}/movements",
            json=movement(item["id"], 3, "new-stock", "inbound").model_dump(),
        ).status_code
        == 201
    )
    changed = auth_client.put(
        f"/api/products/{item['id']}?warehouse_id={second}", json={"low_stock_threshold": 5}
    )
    assert changed.status_code == 200 and changed.json()["is_low_stock"]
    original = auth_client.get(f"/api/products/{item['id']}").json()
    assert (
        original["low_stock_threshold"] == 4
        and original["quantity"] == 10
        and not original["is_low_stock"]
    )


def test_csv_opens_stock_in_selected_warehouse(web_client, db):
    token = csrf_from(web_client.get("/warehouses"))
    web_client.post(
        "/warehouses", data={"csrf_token": token, "code": "CSV", "name": "CSV warehouse"}
    )
    warehouse = db.query(Warehouse).filter_by(code="CSV").one()
    result = web_client.post(
        "/import/execute",
        data={
            "csrf_token": token,
            "warehouse_id": warehouse.id,
            "csv_content": "name,quantity,price\nWarehouse CSV,6,2\n",
        },
    )
    assert result.status_code == 200 and result.context["imported"] == 1
    product = db.query(Product).one()
    assert_reconciled(db, warehouse.id, product.id, 6)
    assert len(web_client.get(f"/?warehouse_id={warehouse.id}").context["items"]) == 1
    default = db.query(Warehouse).filter_by(is_default=True).one()
    assert web_client.get(f"/?warehouse_id={default.id}").context["items"] == []


def test_demo_seed_preserves_existing_uncategorized_inventory(db, monkeypatch):
    from app import main
    from app.models import Category
    from tests.helpers import seed_product

    product = seed_product(db, name="Keep actual inventory", quantity=9)
    monkeypatch.setattr(main, "SessionLocal", lambda: db)
    main._seed_if_empty()
    assert db.query(Product).count() == 1 and db.query(Category).count() == 0
    assert_reconciled(db, product.warehouse_id, product.id, 9)
