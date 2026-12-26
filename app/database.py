from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import MetaData, create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

__all__ = [
    "BASE_DIR",
    "DATABASE_PATH",
    "DATABASE_URL",
    "NAMING_CONVENTION",
    "Base",
    "engine",
    "SessionLocal",
    "create_db_engine",
    "attach_sqlite_pragmas",
    "configure_sqlite",
    "init_database",
    "get_db",
]


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("KOINOHRISTA_DATA_DIR", str(BASE_DIR)))
DATABASE_PATH = DATA_DIR / "koinohrista.db"
_DEFAULT_DATABASE_URL = f"sqlite:///{DATABASE_PATH.as_posix()}"
DATABASE_URL = (os.getenv("DATABASE_URL") or "").strip() or _DEFAULT_DATABASE_URL

if DATABASE_URL == _DEFAULT_DATABASE_URL:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _is_sqlite_connection(dbapi_connection, connection_record) -> bool:
    """Return True only when the connection/record belongs to the SQLite dialect."""
    dialect = getattr(connection_record, "dialect", None)
    dialect_name = getattr(dialect, "name", None)
    if isinstance(dialect_name, str):
        return dialect_name == "sqlite"

    pool = getattr(connection_record, "_ConnectionRecord__pool", None) or getattr(connection_record, "pool", None)
    pool_dialect = getattr(pool, "_dialect", None) or getattr(pool, "dialect", None)
    pool_dialect_name = getattr(pool_dialect, "name", None)
    if isinstance(pool_dialect_name, str):
        return pool_dialect_name == "sqlite"

    return isinstance(dbapi_connection, sqlite3.Connection) or type(dbapi_connection).__module__.startswith("sqlite3")


@event.listens_for(Engine, "connect")
def configure_sqlite(dbapi_connection, connection_record=None) -> None:
    """Configure SQLite foreign keys, busy timeout, and WAL-related pragmas for SQLite connections only."""
    if not _is_sqlite_connection(dbapi_connection, connection_record):
        return
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA busy_timeout=5000;")
    finally:
        cursor.close()


def attach_sqlite_pragmas(target_engine: Engine) -> None:
    """Attach the SQLite PRAGMA listener to a SQLite engine when not already covered."""
    if target_engine.dialect.name != "sqlite":
        return
    if event.contains(Engine, "connect", configure_sqlite):
        return
    if not event.contains(target_engine, "connect", configure_sqlite):
        event.listen(target_engine, "connect", configure_sqlite)


def create_db_engine(url: str) -> Engine:
    """Create a SQLAlchemy Engine for SQLite (thread-safe + WAL/FK) or server RDBMS (pooled)."""
    parsed_url = make_url(url)
    if parsed_url.get_backend_name() == "sqlite":
        eng = create_engine(
            url,
            connect_args={"check_same_thread": False},
            pool_pre_ping=True,
        )
        attach_sqlite_pragmas(eng)
        return eng

    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=int(os.getenv("DB_POOL_SIZE", "5")),
        max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "10")),
    )


engine = create_db_engine(DATABASE_URL)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _run_alembic_upgrade_head(target_engine: Engine) -> None:
    """Apply Alembic migrations up to head against the target SQLAlchemy engine."""
    from alembic import command
    from alembic.config import Config

    alembic_ini = BASE_DIR / "alembic.ini"
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("script_location", (BASE_DIR / "alembic").as_posix())
    cfg.set_main_option("sqlalchemy.url", target_engine.url.render_as_string(hide_password=False))
    with target_engine.connect() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "head")


def init_database() -> None:
    """Apply Alembic migrations to head against the configured engine."""
    _run_alembic_upgrade_head(engine)


def get_db() -> Iterator[Session]:
    """FastAPI database-session dependency."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
