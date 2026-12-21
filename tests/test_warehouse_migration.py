import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from app.database import configure_sqlite

PROJECT = Path(__file__).resolve().parents[1]
PREVIOUS = "2ba1cf2db9cd"
CURRENT = "b2a002"


@pytest.fixture(params=["sqlite", "postgresql"])
def migration_db(request, tmp_path):
    admin = None
    schema = None
    if request.param == "postgresql":
        original = os.environ.get("INVENTORY_TEST_POSTGRES_URL")
        if not original:
            pytest.skip("Set INVENTORY_TEST_POSTGRES_URL for PostgreSQL migration checks")
        schema = "migration_" + uuid4().hex
        admin = create_engine(original)
        with admin.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        url = (
            make_url(original)
            .update_query_dict({"options": f"-csearch_path={schema}"})
            .render_as_string(hide_password=False)
        )
    else:
        url = "sqlite:///" + (tmp_path / "migration.db").as_posix()
    engine = create_engine(url)
    configure_sqlite(engine)

    def run(*arguments, success=True):
        env = dict(
            os.environ,
            DATABASE_URL=url,
            APP_ENV="testing",
            DEMO_SEED="false",
            PYTHONIOENCODING="utf-8",
            PYTHONDONTWRITEBYTECODE="1",
        )
        result = subprocess.run(
            [sys.executable, "-m", "alembic", *arguments],
            cwd=PROJECT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=40,
        )
        if success:
            assert result.returncode == 0, result.stdout + result.stderr
        else:
            assert result.returncode != 0
        return result.stdout + result.stderr

    try:
        yield engine, run
    finally:
        engine.dispose()
        if admin:
            with admin.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()


def insert_existing(engine):
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO categories (id,name,description) VALUES (10,'Existing category','Retain category')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO users (id,username,hashed_password) VALUES (5,'existing-manager','retain-hash-5'),(12,'existing-operator','retain-hash-12')"
            )
        )
        for product_id, quantity in [(7, 0), (9, 10), (18, 2147483647)]:
            connection.execute(
                text(
                    "INSERT INTO products (id,name,description,quantity,price,low_stock_threshold,category_id,created_at,updated_at) VALUES (:id,'Same name','Retain description',:quantity,2.5,6,10,'2025-01-02 03:04:05','2025-02-03 04:05:06')"
                ),
                dict(id=product_id, quantity=quantity),
            )


def legacy_rows(engine):
    with engine.connect() as connection:
        return connection.execute(
            text(
                "SELECT id,name,description,quantity,price,low_stock_threshold,category_id,created_at,updated_at FROM products ORDER BY id"
            )
        ).all()


def test_migration_preserves_rows_balances_openings_and_membership(migration_db):
    engine, run = migration_db
    run("upgrade", PREVIOUS)
    insert_existing(engine)
    before = legacy_rows(engine)
    run("upgrade", "head")
    with engine.connect() as connection:
        after = connection.execute(
            text(
                "SELECT p.id,p.name,p.description,b.quantity,p.price,b.low_stock_threshold,p.category_id,p.created_at,p.updated_at FROM products p JOIN inventory_balances b ON b.product_id=p.id ORDER BY p.id"
            )
        ).all()
        assert after == before
        assert connection.execute(text("SELECT COUNT(*) FROM categories")).scalar() == 1
        assert connection.execute(
            text("SELECT username,hashed_password FROM users ORDER BY id")
        ).all() == [("existing-manager", "retain-hash-5"), ("existing-operator", "retain-hash-12")]
        assert connection.execute(text("SELECT sku FROM products ORDER BY id")).scalars().all() == [
            "LEGACY-7",
            "LEGACY-9",
            "LEGACY-18",
        ]
        assert connection.execute(
            text("SELECT role FROM user_warehouses ORDER BY user_id")
        ).scalars().all() == ["manager", "operator"]
        assert connection.execute(text("SELECT COUNT(*) FROM stock_movements")).scalar() == 2
        rows = connection.execute(
            text(
                "SELECT b.product_id,b.quantity,COALESCE(SUM(m.quantity_change),0) FROM inventory_balances b LEFT JOIN stock_movements m ON m.warehouse_id=b.warehouse_id AND m.product_id=b.product_id GROUP BY b.product_id,b.quantity ORDER BY b.product_id"
            )
        ).all()
        assert all(quantity == ledger for _, quantity, ledger in rows)
    run("upgrade", "head")
    run("check")
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM stock_movements")).scalar() == 2
    run("downgrade", PREVIOUS)
    assert legacy_rows(engine) == before
    run("upgrade", "head")
    run("check")


def test_empty_database_is_ready_without_demo_inventory(migration_db):
    engine, run = migration_db
    run("upgrade", "head")
    run("check")
    with engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT COUNT(*) FROM warehouses WHERE is_default = true")
            ).scalar()
            == 1
        )
        assert connection.execute(text("SELECT COUNT(*) FROM products")).scalar() == 0
        assert connection.execute(text("SELECT COUNT(*) FROM stock_movements")).scalar() == 0
        assert connection.execute(text("SELECT COUNT(*) FROM user_warehouses")).scalar() == 0


def test_invalid_legacy_quantity_stops_before_schema_changes(migration_db):
    engine, run = migration_db
    run("upgrade", PREVIOUS)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO products (name,quantity,price,low_stock_threshold) VALUES ('Invalid',-1,2,20)"
            )
        )
    output = run("upgrade", "head", success=False)
    assert "Legacy stock is invalid" in output
    assert "warehouses" not in inspect(engine).get_table_names()
    assert "quantity" in {column["name"] for column in inspect(engine).get_columns("products")}
    with engine.connect() as connection:
        assert (
            connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == PREVIOUS
        )
        assert connection.execute(text("SELECT quantity FROM products")).scalar() == -1


def test_downgrade_refuses_to_discard_new_warehouse_data(migration_db):
    engine, run = migration_db
    run("upgrade", "head")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO warehouses (code,name,created_at) VALUES ('SECOND','Retain warehouse',CURRENT_TIMESTAMP)"
            )
        )
    output = run("downgrade", PREVIOUS, success=False)
    assert "Downgrade would discard" in output
    with engine.connect() as connection:
        assert (
            connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == CURRENT
        )
        assert connection.execute(text("SELECT COUNT(*) FROM warehouses")).scalar() == 2
