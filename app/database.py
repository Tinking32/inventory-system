from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import settings

engine = create_engine(
    settings.database_url,
    connect_args={"check_same_thread": False} if "sqlite" in settings.database_url else {},
    echo=settings.app_env == "development",
)


def configure_sqlite(target):
    if target.dialect.name != "sqlite":
        return

    @event.listens_for(target, "connect")
    def enable_foreign_keys(connection, _):
        connection.isolation_level = None
        connection.execute("PRAGMA foreign_keys=ON")

    @event.listens_for(target, "begin")
    def explicit_transaction(connection):
        # A SAVEPOINT must belong to the outer transaction, including on Python's
        # legacy sqlite3 mode; releasing it must never commit inventory early.
        connection.exec_driver_sql("BEGIN")


def configure_postgres_utc(target):
    if target.dialect.name != "postgresql":
        return

    @event.listens_for(target, "connect")
    def session_timezone(connection, _):
        previous = connection.autocommit
        connection.autocommit = True
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET TIME ZONE 'UTC'")
        finally:
            connection.autocommit = previous


configure_sqlite(engine)
configure_postgres_utc(engine)


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def get_db():
    """FastAPI dependency — yields a DB session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
