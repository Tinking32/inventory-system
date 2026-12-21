import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import event

from app.config import Settings
from app.models import Category, Product

PROJECT = Path(__file__).resolve().parents[1]


def test_production_rejects_default_signing_secret():
    with pytest.raises(ValidationError, match="Production SECRET_KEY"):
        Settings(_env_file=None, app_env="production", secret_key="change-me-in-production")


def test_seed_uses_actual_category_ids_and_is_repeatable(db, monkeypatch):
    from app import main

    next_id = iter([101, 205, 309, 450])

    def assign_id(mapper, connection, target):
        target.id = next(next_id)

    event.listen(Category, "before_insert", assign_id)
    monkeypatch.setattr(main, "SessionLocal", lambda: db)
    try:
        main._seed_if_empty()
        main._seed_if_empty()
    finally:
        event.remove(Category, "before_insert", assign_id)
    assert db.query(Product).count() == 14
    for product in db.query(Product).all():
        assert product.category_id in {101, 205, 309, 450}
        assert product.category is not None


def test_migrate_start_restart_and_explicit_demo_seed(tmp_path):
    url = "sqlite:///" + (tmp_path / "fresh.db").as_posix()
    env = dict(
        os.environ, DATABASE_URL=url, APP_ENV="testing", DEMO_SEED="false", PYTHONIOENCODING="utf-8"
    )

    def run(*arguments):
        result = subprocess.run(
            [sys.executable, *arguments],
            cwd=PROJECT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    run("-m", "alembic", "upgrade", "head")
    script = "from fastapi.testclient import TestClient\nfrom app.main import app\nfrom app.database import SessionLocal\nfrom app.models import Product\nwith TestClient(app) as c:\n assert c.get('/api/products/').status_code == 401\n with SessionLocal() as db:\n  print(db.query(Product).count())"
    assert run("-c", script).strip() == "0"
    run("-m", "alembic", "upgrade", "head")
    run("-m", "alembic", "check")
    env["DEMO_SEED"] = "true"
    assert run("-c", script).strip() == "14"
    assert run("-c", script).strip() == "14"
