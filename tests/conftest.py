import os
import re

# Never load a developer/production database during test collection or startup.
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["APP_ENV"] = "testing"
os.environ["SECRET_KEY"] = "isolated-test-secret-with-at-least-32-characters"
os.environ["DEMO_SEED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["LLM_API_KEY"] = ""
os.environ["LLM_MODEL"] = ""
os.environ["LLM_THINKING_MODE"] = "auto"
os.environ["LLM_BASE_URL"] = "http://127.0.0.1:8100/v1"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, configure_sqlite, get_db
from app.main import app
from app.models import User
from app.services.auth import hash_password
from app.services.inventory import default_warehouse, provision_first_user

TEST_USERNAME = "testuser@example.com"
TEST_PASSWORD = "testpass123"


def csrf_from(response):
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', response.text)
    assert match, response.text
    return match.group(1)


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    configure_sqlite(engine)

    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine, autoflush=False)() as session:
        default_warehouse(session)
        session.commit()
        yield session
    engine.dispose()


@pytest.fixture
def client(db):
    def test_db():
        yield db

    app.dependency_overrides[get_db] = test_db
    with TestClient(app, follow_redirects=False) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture(scope="session")
def password_hash():
    return hash_password(TEST_PASSWORD)


@pytest.fixture
def user(db, password_hash):
    user = User(username=TEST_USERNAME, hashed_password=password_hash)
    db.add(user)
    db.flush()
    provision_first_user(db, user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture
def auth_client(client, user):
    response = client.post(
        "/api/auth/login", json={"username": user.username, "password": TEST_PASSWORD}
    )
    assert response.status_code == 200
    client.headers["Authorization"] = "Bearer " + response.json()["access_token"]
    return client


@pytest.fixture
def web_client(client, user):
    token = csrf_from(client.get("/login"))
    response = client.post(
        "/login", data={"username": user.username, "password": TEST_PASSWORD, "csrf_token": token}
    )
    assert response.status_code == 303
    return client


@pytest.fixture
def auth_headers(auth_client):
    return {"Authorization": auth_client.headers["Authorization"]}
