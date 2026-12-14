from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

import app.main as main_mod
from app.database import _run_alembic_upgrade_head, create_db_engine, get_db
from app.db.models import IamOrganization
from app.main import app


@pytest.fixture(scope="session")
def alembic_template_db(tmp_path_factory) -> Path:
    """Build a clean Alembic-migrated SQLite template database once per test session."""
    template_dir = tmp_path_factory.mktemp("alembic_template")
    template_path = template_dir / "template_koinohrista.db"
    template_engine = create_db_engine(f"sqlite:///{template_path.as_posix()}")
    try:
        _run_alembic_upgrade_head(template_engine)
        with template_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE);"))
    finally:
        template_engine.dispose()
    return template_path


@pytest.fixture()
def db_engine(tmp_path: Path, alembic_template_db: Path) -> Iterator[Engine]:
    """Provide an isolated SQLite Engine copied from the Alembic template DB."""
    db_path = tmp_path / "test_koinohrista.db"
    shutil.copy2(alembic_template_db, db_path)
    engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def db_session(db_engine: Engine) -> Iterator[Session]:
    """Provide a clean SQLAlchemy Session bound to the isolated test engine."""
    TestingSessionLocal = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def default_org(db_session: Session) -> IamOrganization:
    """Create and persist a primary tenant IamOrganization for isolated tests."""
    org = IamOrganization(name="Default Organization", subscription_tier="pro")
    db_session.add(org)
    db_session.commit()
    db_session.refresh(org)
    return org


@pytest.fixture()
def second_org(db_session: Session) -> IamOrganization:
    """Create and persist a secondary tenant IamOrganization for cross-tenant isolation tests."""
    org = IamOrganization(name="Second Organization", subscription_tier="free")
    db_session.add(org)
    db_session.commit()
    db_session.refresh(org)
    return org


@pytest.fixture()
def client(db_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Provide a FastAPI TestClient with get_db overridden to the isolated test engine."""
    monkeypatch.setattr(main_mod, "init_database", lambda: None)
    TestingSessionLocal = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    def override_get_db() -> Iterator[Session]:
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
