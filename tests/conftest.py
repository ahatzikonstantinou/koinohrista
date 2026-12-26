from __future__ import annotations

import shutil
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

import app.main as main_mod
from app.database import _run_alembic_upgrade_head, create_db_engine, get_db
from app.db.models import IamOrganization
from app.domain.building import BuildingRecord, LeasePayerRecord, LeaseRecord
from app.domain.ledger import PaymentAllocationRecord, PaymentRecord
from app.domain.rent import RentChargePayerRecord, RentChargeRecord
from app.main import app
from app.repositories import SQLAlchemyLedgerRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository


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
def record_verified_november_rent(db_session: Session):
    """Issue a payer share and record its verified November installment."""
    def record(
        building: BuildingRecord, lease: LeaseRecord, payer: LeasePayerRecord, amount: Decimal,
    ) -> PaymentRecord:
        assert building.id is not None and lease.id is not None and payer.id is not None
        rent_repo = SQLAlchemyRentRepository(db_session)
        ledger = SQLAlchemyLedgerRepository(db_session)
        charge = rent_repo.create_rent_charge(RentChargeRecord(
            organization_id=lease.organization_id, lease_id=lease.id,
            period_start=date(2026, 11, 1), period_end=date(2026, 12, 1),
            contractual_amount=amount, amount_due=amount,
        ))
        share = rent_repo.create_charge_payer(RentChargePayerRecord(
            organization_id=lease.organization_id, rent_charge_id=charge.id, payer_id=payer.id,
            amount_responsible=amount,
        ))
        payment = ledger.create_payment(PaymentRecord(
            organization_id=lease.organization_id, building_id=building.id, apartment_id=lease.apartment_id,
            lease_id=lease.id, lease_payer_id=payer.id, payment_domain="rent", payment_date=date(2026, 11, 5),
            payment_method="bank_transfer", amount_base=amount, amount_original=amount, verification_status="verified",
        ))
        ledger.create_payment_allocation(PaymentAllocationRecord(
            organization_id=lease.organization_id, payment_id=payment.id, payment_domain="rent",
            target_type="rent", lease_payer_id=payer.id, rent_charge_payer_id=share.id,
            billing_year=2026, billing_month=11, allocated_amount=amount,
        ))
        return payment

    return record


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
