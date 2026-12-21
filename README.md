# Inventory Management System v2

A full-stack inventory application for tracking products and stock across warehouses, querying consumption, and planning replenishment. Built with FastAPI, SQLAlchemy, Alembic, PostgreSQL or SQLite, a server-rendered dashboard, and a React assistant.

[Demo deployment](https://inventory-system-v2-1lmj.onrender.com) | [API documentation](https://inventory-system-v2-1lmj.onrender.com/docs)

## Run locally

With Python 3.12, clone this repository and run `python -m venv .venv`. Activate it with `.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` on macOS/Linux, then run `python -m pip install -r requirements.txt`.

Create a local `.env` with `DATABASE_URL=sqlite:///inventory.db`, `APP_ENV=development`, and a fresh `SECRET_KEY` (generate one with `python -c "import secrets; print(secrets.token_hex(32))"`). Keep `.env` and databases private. Demo seeding and the model-backed assistant are disabled by default.

On a fresh local database, run `python -m alembic upgrade head`, then `python -m uvicorn app.main:app --reload`. Open `http://localhost:8000` or `/docs` for the API.

## Tests

Install test dependencies with `python -m pip install -r requirements-dev.txt` first. Run `python -m pytest -q`. The default suite uses isolated SQLite databases. PostgreSQL-specific tests are skipped unless `INVENTORY_TEST_POSTGRES_URL` points to a dedicated, disposable test database. Never point tests at production.


## Assistant frontend

With Node.js 24, run `npm ci` and `npm run build` in `frontend/` to build the assistant assets. The Dockerfile builds these assets as part of the image.