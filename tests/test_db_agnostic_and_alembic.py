"""Tests for DB-agnostic SQLAlchemy custom types (and later Alembic migrations)."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
import warnings
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import CheckConstraint, Integer, MetaData, Table, UniqueConstraint, create_engine, inspect, select, text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError, SAWarning, StatementError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.schema import CreateTable

import app.database as db_module
from app.db.types import MoneyDecimal, UTCDateTime, UUIDString

_ORG_LOCATION = {"property_country_code": "CA", "property_time_zone": "America/Toronto"}
_BUILDING_LOCATION = {
    "country_code": "CA",
    "time_zone": "America/Toronto",
    "jurisdiction_source": "organization",
    "jurisdiction_effective_from": date(2026, 1, 1),
    "policy_version": "test-1",
}
_INGESTION_TABLES = ("utility_supply_accounts", "ocr_monthly_quotas", "bill_ingestion_jobs")
_REVIEW_TABLES = {"indicator_observations", "rent_review_proposals"}
_SETTLEMENT_TABLES = {"deposit_movements", "payment_profiles"}
_OIL_SETTLEMENT_TABLES = {
    "oil_purchase_allocations",
    "oil_tank_settlements",
    "oil_tank_settlement_payers",
    "reserve_fund_entries",
    "expense_allocations",
}
_METERING_TABLES = {
    "submeters",
    "submeter_participants",
    "meter_reading_snapshots",
}
_EXPENSE_TABLES = {"provider_payments"}
_CREDIT_TABLES = {
    "credit_sources",
    "credit_entries",
    "inter_silo_settlements",
    "ledger_reversals",
}
_ADVANCE_TABLES = {
    "advance_requests",
    "advance_settlements",
    "advance_commitments",
}
_OCCUPANCY_LINKING_TABLES = {
    "apartment_occupancy_periods",
    "unit_join_codes",
    "building_link_requests",
}
_RENT_TABLES = {
    "lease_rent_terms",
    "rent_charges",
    "rent_charge_payers",
    "rent_charge_beneficiaries",
    "rent_settlements",
}
_EXPENSE_BILL_INGESTION_COLUMNS = (
    "contract_number",
    "payment_reference_code",
    "ingestion_source",
    "verification_status",
)
_ORG_SUBSCRIPTION_COLUMNS = (
    "subscription_status",
    "trial_ends_at",
    "grace_ends_at",
    "current_period_ends_at",
    "max_buildings",
    "max_units",
    "billing_customer_id",
)


class _TypeTestBase(DeclarativeBase):
    pass


class _TypeSample(_TypeTestBase):
    __tablename__ = "type_samples"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    amount: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    rate: Mapped[Decimal | None] = mapped_column(MoneyDecimal(8, 4), nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    external_id: Mapped[str | None] = mapped_column(UUIDString, nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(UUIDString(), nullable=True)


def test_custom_types_have_cache_ok_and_compile_for_sqlite_and_postgresql():
    assert MoneyDecimal.cache_ok is True
    assert UTCDateTime.cache_ok is True
    assert UUIDString.cache_ok is True

    sqlite_ddl = str(CreateTable(_TypeSample.__table__).compile(dialect=sqlite.dialect()))
    assert "NUMERIC(14, 4)" in sqlite_ddl
    assert "NUMERIC(8, 4)" in sqlite_ddl
    assert "DATETIME" in sqlite_ddl
    assert "VARCHAR(36)" in sqlite_ddl

    pg_ddl = str(CreateTable(_TypeSample.__table__).compile(dialect=postgresql.dialect()))
    assert "NUMERIC(14, 4)" in pg_ddl
    assert "NUMERIC(8, 4)" in pg_ddl
    assert "TIMESTAMP WITH TIME ZONE" in pg_ddl
    assert "VARCHAR(36)" in pg_ddl


def test_money_decimal_round_trip_and_precision_in_sqlite():
    engine = create_engine("sqlite:///:memory:")
    _TypeTestBase.metadata.create_all(engine)

    with warnings.catch_warnings():
        warnings.simplefilter("error", SAWarning)
        with Session(engine) as session:
            samples = [
                _TypeSample(amount=Decimal("1234567890.1234"), rate=Decimal("0.3000")),
                _TypeSample(amount=100, rate=0),
                _TypeSample(amount="42.5678", rate="-1.25"),
                _TypeSample(amount=0.1 + 0.2, rate=12.34),
                _TypeSample(amount=None, rate=None),
            ]
            session.add_all(samples)
            session.commit()

        with Session(engine) as session:
            rows = session.scalars(select(_TypeSample).order_by(_TypeSample.id)).all()
            assert len(rows) == 5

            assert isinstance(rows[0].amount, Decimal)
            assert rows[0].amount == Decimal("1234567890.1234")
            assert rows[0].rate == Decimal("0.3000")

            assert isinstance(rows[1].amount, Decimal)
            assert rows[1].amount == Decimal("100.0000")
            assert rows[1].rate == Decimal("0.0000")

            assert isinstance(rows[2].amount, Decimal)
            assert rows[2].amount == Decimal("42.5678")
            assert rows[2].rate == Decimal("-1.2500")

            assert isinstance(rows[3].amount, Decimal)
            assert rows[3].amount == Decimal("0.3000")
            assert rows[3].rate == Decimal("12.3400")

            assert rows[4].amount is None
            assert rows[4].rate is None

    engine.dispose()


def test_money_decimal_rejects_invalid_inputs():
    t = MoneyDecimal(14, 4)
    sq_dialect = sqlite.dialect()

    with pytest.raises(TypeError):
        t.process_bind_param(True, sq_dialect)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        t.process_bind_param(float("nan"), sq_dialect)
    with pytest.raises(ValueError):
        t.process_bind_param(float("inf"), sq_dialect)
    with pytest.raises(ValueError):
        t.process_bind_param("", sq_dialect)
    with pytest.raises(ValueError):
        t.process_bind_param("not-a-number", sq_dialect)
    with pytest.raises(ValueError):
        MoneyDecimal(0, 2)
    with pytest.raises(ValueError):
        MoneyDecimal(4, 5)


def test_utc_datetime_round_trip_sqlite_and_dialect_processors():
    engine = create_engine("sqlite:///:memory:")
    _TypeTestBase.metadata.create_all(engine)

    naive_dt = datetime(2026, 6, 15, 10, 30, 45)
    athens_tz = timezone(timedelta(hours=3))
    aware_non_utc = datetime(2026, 6, 15, 13, 30, 45, tzinfo=athens_tz)

    with warnings.catch_warnings():
        warnings.simplefilter("error", SAWarning)
        with Session(engine) as session:
            row = _TypeSample(created_at=naive_dt, updated_at=aware_non_utc)
            session.add(row)
            session.commit()

        with Session(engine) as session:
            loaded = session.scalars(select(_TypeSample)).one()
            assert loaded.created_at is not None
            assert loaded.created_at.tzinfo == timezone.utc
            assert loaded.created_at == datetime(2026, 6, 15, 10, 30, 45, tzinfo=timezone.utc)

            assert loaded.updated_at is not None
            assert loaded.updated_at.tzinfo == timezone.utc
            assert loaded.updated_at == datetime(2026, 6, 15, 10, 30, 45, tzinfo=timezone.utc)

    # Verify PostgreSQL bind retains UTC tzinfo while SQLite bind strips it
    utc_type = UTCDateTime()
    pg_bound = utc_type.process_bind_param(aware_non_utc, postgresql.dialect())
    assert pg_bound is not None
    assert pg_bound.tzinfo == timezone.utc
    assert pg_bound == datetime(2026, 6, 15, 10, 30, 45, tzinfo=timezone.utc)

    sq_bound = utc_type.process_bind_param(aware_non_utc, sqlite.dialect())
    assert sq_bound is not None
    assert sq_bound.tzinfo is None
    assert sq_bound == datetime(2026, 6, 15, 10, 30, 45)

    # Verify result conversion from aware non-UTC (e.g. Postgres server TZ)
    pg_result = utc_type.process_result_value(aware_non_utc, postgresql.dialect())
    assert pg_result == datetime(2026, 6, 15, 10, 30, 45, tzinfo=timezone.utc)
    assert utc_type.process_bind_param(None, postgresql.dialect()) is None
    assert utc_type.process_result_value(None, postgresql.dialect()) is None

    engine.dispose()


def test_uuid_string_round_trip_and_validation():
    engine = create_engine("sqlite:///:memory:")
    _TypeTestBase.metadata.create_all(engine)

    raw_uuid = uuid.UUID("550E8400-E29B-41D4-A716-446655440000")
    hex_no_hyphens = "550E8400E29B41D4A716446655440000"
    expected = "550e8400-e29b-41d4-a716-446655440000"

    with warnings.catch_warnings():
        warnings.simplefilter("error", SAWarning)
        with Session(engine) as session:
            session.add(_TypeSample(external_id=raw_uuid, correlation_id=hex_no_hyphens))
            session.add(_TypeSample(external_id=None, correlation_id=None))
            session.commit()

        with Session(engine) as session:
            rows = session.scalars(select(_TypeSample).order_by(_TypeSample.id)).all()
            assert rows[0].external_id == expected
            assert rows[0].correlation_id == expected
            assert isinstance(rows[0].external_id, str)
            assert len(rows[0].external_id) == 36
            assert rows[1].external_id is None
            assert rows[1].correlation_id is None

        with Session(engine) as session:
            session.add(_TypeSample(external_id="not-a-valid-uuid"))
            with pytest.raises(StatementError):
                session.commit()

    engine.dispose()


def test_configure_sqlite_runs_pragmas_only_for_sqlite():
    non_sqlite_conn = MagicMock()
    db_module.configure_sqlite(non_sqlite_conn, SimpleNamespace(dialect=SimpleNamespace(name="postgresql")))
    non_sqlite_conn.cursor.assert_not_called()

    unknown_conn = MagicMock()
    db_module.configure_sqlite(unknown_conn, MagicMock())
    unknown_conn.cursor.assert_not_called()

    mysql_pool_conn = MagicMock()
    db_module.configure_sqlite(
        mysql_pool_conn,
        SimpleNamespace(pool=SimpleNamespace(_dialect=SimpleNamespace(name="mysql"))),
    )
    mysql_pool_conn.cursor.assert_not_called()

    pg_engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    db_module.attach_sqlite_pragmas(pg_engine)  # type: ignore[arg-type]

    sqlite_cursor = MagicMock()
    sqlite_conn = MagicMock()
    sqlite_conn.cursor.return_value = sqlite_cursor
    db_module.configure_sqlite(sqlite_conn, SimpleNamespace(dialect=SimpleNamespace(name="sqlite")))

    executed = [call.args[0] for call in sqlite_cursor.execute.call_args_list]
    assert executed == [
        "PRAGMA foreign_keys=ON;",
        "PRAGMA journal_mode=WAL;",
        "PRAGMA synchronous=NORMAL;",
        "PRAGMA busy_timeout=5000;",
    ]
    sqlite_cursor.close.assert_called_once()


def test_create_db_engine_and_database_url_env_override(tmp_path, monkeypatch):
    sqlite_file = tmp_path / "engine_test.db"
    sq_engine = db_module.create_db_engine(f"sqlite:///{sqlite_file.as_posix()}")
    try:
        with sq_engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
    finally:
        sq_engine.dispose()

    captured: dict[str, object] = {}

    def fake_create_engine(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    monkeypatch.setattr(db_module, "create_engine", fake_create_engine)
    pg_url = "postgresql+psycopg://user:pass@localhost:5432/koinohrista"
    db_module.create_db_engine(pg_url)
    assert captured["url"] == pg_url
    assert captured["kwargs"] == {
        "pool_pre_ping": True,
        "pool_size": 5,
        "max_overflow": 10,
    }

    override_db = tmp_path / "env_override.db"
    override_url = f"sqlite:///{override_db.as_posix()}"
    env = os.environ.copy()
    env["DATABASE_URL"] = override_url
    proc = subprocess.run(
        [sys.executable, "-c", "import app.database as d; print(d.DATABASE_URL); print(d.engine.dialect.name)"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    lines = proc.stdout.strip().splitlines()
    assert lines == [override_url, "sqlite"]


def test_init_database_runs_alembic_idempotently(tmp_path, monkeypatch):
    import app.db.models  # noqa: F401
    from app.database import Base

    db_file = tmp_path / "init_v2.db"
    test_engine = db_module.create_db_engine(f"sqlite:///{db_file.as_posix()}")
    TestSessionLocal = sessionmaker(bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False)

    monkeypatch.setattr(db_module, "engine", test_engine)
    monkeypatch.setattr(db_module, "SessionLocal", TestSessionLocal)

    try:
        db_module.init_database()
        db_module.init_database()

        tables = set(inspect(test_engine).get_table_names())
        assert "alembic_version" in tables
        assert tables - {"alembic_version"} == set(Base.metadata.tables)
        assert len(tables - {"alembic_version"}) == 57
    finally:
        test_engine.dispose()


def test_all_v2_orm_models_use_custom_types_and_round_trip(tmp_path):
    from datetime import date

    from sqlalchemy import DateTime, Numeric

    import app.db.models  # noqa: F401
    from app.database import Base
    from app.db.models import (
        AllocationProfile,
        AllocationProfileShare,
        Apartment,
        AuditLogImmutableError,
        Building,
        BuildingTask,
        CommonChargeAssessment,
        CommonChargeStatement,
        DocumentTemplate,
        ExpenseBill,
        IamAuditLog,
        IamEmergencyDelegation,
        IamMagicLink,
        IamOrganization,
        IamSession,
        IamUser,
        IamUserRole,
        Lease,
        LeasePayer,
        OilPurchase,
        OilTankBalance,
        Payment,
        PaymentAllocation,
        UnitOwner,
    )

    assert len(Base.metadata.tables) == 57
    for table_name, table in Base.metadata.tables.items():
        for col in table.columns:
            assert not isinstance(col.type, Numeric), f"{table_name}.{col.name} still uses raw Numeric"
            assert not isinstance(col.type, DateTime), f"{table_name}.{col.name} still uses raw DateTime"
            if col.name == "public_uuid":
                assert isinstance(col.type, UUIDString), f"{table_name}.{col.name} must be UUIDString"

    assert isinstance(Building.__table__.c.initial_reserve_fund.type, MoneyDecimal)
    assert Building.__table__.c.initial_reserve_fund.type.precision == 14
    assert Building.__table__.c.initial_reserve_fund.type.scale == 4
    assert isinstance(UnitOwner.__table__.c.ownership_share_pct.type, MoneyDecimal)
    assert UnitOwner.__table__.c.ownership_share_pct.type.precision == 7
    assert isinstance(AllocationProfile.__table__.c.closed_unit_owner_pct.type, MoneyDecimal)
    assert AllocationProfile.__table__.c.closed_unit_owner_pct.type.precision == 7
    assert isinstance(AllocationProfileShare.__table__.c.share_value.type, MoneyDecimal)
    assert isinstance(Lease.__table__.c.monthly_rent.type, MoneyDecimal)
    assert isinstance(LeasePayer.__table__.c.split_value.type, MoneyDecimal)
    assert isinstance(OilPurchase.__table__.c.price_per_liter.type, MoneyDecimal)
    assert OilPurchase.__table__.c.price_per_liter.type.precision == 8
    assert isinstance(OilTankBalance.__table__.c.liters.type, MoneyDecimal)
    assert isinstance(CommonChargeStatement.__table__.c.total_amount.type, MoneyDecimal)
    assert isinstance(CommonChargeAssessment.__table__.c.amount_due.type, MoneyDecimal)
    assert isinstance(ExpenseBill.__table__.c.amount_base.type, MoneyDecimal)
    assert isinstance(ExpenseBill.__table__.c.exchange_rate_to_base.type, MoneyDecimal)
    assert ExpenseBill.__table__.c.exchange_rate_to_base.type.precision == 12
    assert ExpenseBill.__table__.c.exchange_rate_to_base.type.scale == 6
    assert isinstance(Payment.__table__.c.amount_base.type, MoneyDecimal)
    assert isinstance(PaymentAllocation.__table__.c.allocated_amount.type, MoneyDecimal)

    for col in (
        Building.__table__.c.created_at,
        Building.__table__.c.updated_at,
        Apartment.__table__.c.created_at,
        UnitOwner.__table__.c.created_at,
        AllocationProfile.__table__.c.created_at,
        Lease.__table__.c.created_at,
        LeasePayer.__table__.c.created_at,
        OilPurchase.__table__.c.created_at,
        OilTankBalance.__table__.c.measured_at,
        OilTankBalance.__table__.c.created_at,
        CommonChargeStatement.__table__.c.issued_at,
        CommonChargeStatement.__table__.c.created_at,
        CommonChargeAssessment.__table__.c.created_at,
        ExpenseBill.__table__.c.created_at,
        Payment.__table__.c.created_at,
        PaymentAllocation.__table__.c.created_at,
        IamOrganization.__table__.c.created_at,
        IamOrganization.__table__.c.updated_at,
        IamOrganization.__table__.c.trial_ends_at,
        IamOrganization.__table__.c.grace_ends_at,
        IamOrganization.__table__.c.current_period_ends_at,
        IamUser.__table__.c.last_active_at,
        IamUser.__table__.c.created_at,
        IamUserRole.__table__.c.expires_at,
        IamUserRole.__table__.c.revoked_at,
        IamUserRole.__table__.c.created_at,
        IamEmergencyDelegation.__table__.c.triggered_at,
        IamEmergencyDelegation.__table__.c.grace_ends_at,
        IamEmergencyDelegation.__table__.c.created_at,
        IamMagicLink.__table__.c.expires_at,
        IamMagicLink.__table__.c.created_at,
        IamSession.__table__.c.expires_at,
        IamSession.__table__.c.last_seen_at,
        IamSession.__table__.c.created_at,
        IamAuditLog.__table__.c.created_at,
        DocumentTemplate.__table__.c.created_at,
        DocumentTemplate.__table__.c.updated_at,
    ):
        assert isinstance(col.type, UTCDateTime), f"{col.table.name}.{col.name} must be UTCDateTime"

    db_file = tmp_path / "models_roundtrip.db"
    eng = db_module.create_db_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(bind=eng)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", SAWarning)
            with Session(eng) as session:
                org = IamOrganization(name="Οργανισμός Τύπων v2", **_ORG_LOCATION)
                user = IamUser(email="admin@example.com")
                session.add_all([org, user])
                session.flush()

                b = Building(
                    organization_id=org.id,
                    name="Κτήριο Τύπων v2",
                    **_BUILDING_LOCATION,
                    initial_reserve_fund=Decimal("125.50"),
                    oil_tank_length_cm=Decimal("210.25"),
                    iban_encrypted="gAAAAAB-encrypted-building-iban",
                    iban_hmac="c" * 64,
                )
                session.add(b)
                session.flush()

                apt = Apartment(
                    organization_id=org.id,
                    building_id=b.id,
                    name="Α1",
                    property_identifiers={"kaek": "050681234567/0/1", "atak": "12345678901"},
                )
                session.add(apt)
                session.flush()

                owner = UnitOwner(
                    organization_id=org.id,
                    apartment_id=apt.id,
                    user_id=user.id,
                    owner_name="Μαρία Παπαδοπούλου",
                    ownership_share_pct=Decimal("100"),
                    valid_from=date(2024, 1, 15),
                    valid_to=None,
                    deed_reference="Συμβ. 1234/2024",
                    payout_iban_encrypted="gAAAAAB-encrypted-owner-iban",
                    payout_iban_hmac="d" * 64,
                )
                profile = AllocationProfile(
                    organization_id=org.id,
                    building_id=b.id,
                    name="Γενικά",
                    code="general",
                    closed_unit_owner_pct=Decimal("30"),
                )
                lease = Lease(
                    organization_id=org.id,
                    apartment_id=apt.id,
                    tenant_name="Νίκος Γεωργίου",
                    start_date=date(2026, 1, 1),
                    monthly_rent=Decimal("650.00"),
                )
                session.add_all([owner, profile, lease])
                session.flush()

                payer = LeasePayer(
                    organization_id=org.id,
                    lease_id=lease.id,
                    user_id=user.id,
                    payer_name="Νίκος Γεωργίου",
                )
                purchase = OilPurchase(
                    organization_id=org.id,
                    building_id=b.id,
                    purchase_date=date(2026, 6, 1),
                    liters=Decimal("1000"),
                    price_per_liter=Decimal("1.2450"),
                    total_cost=Decimal("1245.00"),
                )
                athens_dt = datetime(2026, 6, 15, 14, 0, 0, tzinfo=timezone(timedelta(hours=3)))
                tank_bal = OilTankBalance(
                    organization_id=org.id,
                    building_id=b.id,
                    measured_at=athens_dt,
                    liters=Decimal("450.5"),
                    unit_price=Decimal("1.2450"),
                    estimated_value=Decimal("560.8725"),
                    reference_purchase_id=purchase.id,
                )
                stmt = CommonChargeStatement(
                    organization_id=org.id,
                    building_id=b.id,
                    year=2026,
                    month=6,
                    total_amount=Decimal("120.00"),
                    issued_at=athens_dt,
                )
                session.add_all([payer, purchase, tank_bal, stmt])
                session.flush()

                assessment = CommonChargeAssessment(
                    organization_id=org.id,
                    statement_id=stmt.id,
                    apartment_id=apt.id,
                    lease_id=lease.id,
                    lease_payer_id=payer.id,
                    amount_due=Decimal("120.00"),
                )
                bill = ExpenseBill(
                    organization_id=org.id,
                    building_id=b.id,
                    common_charge_statement_id=stmt.id,
                    allocation_profile_id=profile.id,
                    title="ΔΕΗ Κοινοχρήστων",
                    billing_year=2026,
                    billing_month=6,
                    bill_date=None,
                    amount_base=Decimal("120.00"),
                )
                payment = Payment(
                    organization_id=org.id,
                    building_id=b.id,
                    apartment_id=apt.id,
                    lease_id=lease.id,
                    lease_payer_id=payer.id,
                    payment_date=date(2026, 6, 20),
                    amount_base=Decimal("120.00"),
                )
                session.add_all([assessment, bill, payment])
                session.flush()

                alloc = PaymentAllocation(
                    organization_id=org.id,
                    payment_id=payment.id,
                    target_type="common_charge_assessment",
                    common_charge_assessment_id=assessment.id,
                    lease_payer_id=payer.id,
                    billing_year=2026,
                    billing_month=6,
                    allocated_amount=Decimal("120.00"),
                )
                role = IamUserRole(
                    organization_id=org.id,
                    user_id=user.id,
                    scope_type="organization",
                    role="building_admin",
                )
                deleg = IamEmergencyDelegation(
                    organization_id=org.id,
                    grantor_user_id=user.id,
                    delegate_email="heir@example.com",
                )
                magic_link = IamMagicLink(
                    token_hash="a" * 64,
                    organization_id=org.id,
                    user_id=user.id,
                    scope_type="unit",
                    scope_id=apt.id,
                    expires_at=athens_dt,
                )
                iam_session = IamSession(
                    token_hash="b" * 64,
                    organization_id=org.id,
                    user_id=user.id,
                    active_role="building_admin",
                    expires_at=athens_dt,
                )
                audit_log = IamAuditLog(
                    organization_id=org.id,
                    actor_user_id=user.id,
                    actor_magic_link_id=magic_link.id,
                    ip_address="127.0.0.1",
                    action="building.create",
                    entity_type="building",
                    entity_uuid=b.public_uuid,
                    new_value_json={"name": b.name},
                )
                session.add_all([alloc, role, deleg, magic_link, iam_session, audit_log])
                session.commit()

            with Session(eng) as session:
                b_db = session.scalars(select(Building)).one()
                assert b_db.initial_reserve_fund == Decimal("125.5000")
                assert b_db.oil_tank_length_cm == Decimal("210.2500")
                assert b_db.iban_encrypted == "gAAAAAB-encrypted-building-iban"
                assert b_db.iban_hmac == "c" * 64
                assert uuid.UUID(b_db.public_uuid)
                assert b_db.created_at.tzinfo == timezone.utc

                apt_db = session.scalars(select(Apartment)).one()
                assert apt_db.property_identifiers == {
                    "kaek": "050681234567/0/1",
                    "atak": "12345678901",
                }

                owner_db = session.scalars(select(UnitOwner)).one()
                assert owner_db.ownership_type == "full_ownership"
                assert owner_db.acquisition_reason == "initial"
                assert owner_db.valid_from == date(2024, 1, 15)
                assert owner_db.valid_to is None
                assert owner_db.deed_reference == "Συμβ. 1234/2024"
                assert owner_db.payout_iban_encrypted == "gAAAAAB-encrypted-owner-iban"
                assert owner_db.payout_iban_hmac == "d" * 64

                tank_db = session.scalars(select(OilTankBalance)).one()
                assert tank_db.measured_at == datetime(2026, 6, 15, 11, 0, 0, tzinfo=timezone.utc)
                assert tank_db.unit_price == Decimal("1.2450")

                stmt_db = session.scalars(select(CommonChargeStatement)).one()
                assert stmt_db.issued_at == datetime(2026, 6, 15, 11, 0, 0, tzinfo=timezone.utc)
                assert stmt_db.total_amount == Decimal("120.0000")

                bill_db = session.scalars(select(ExpenseBill)).one()
                assert bill_db.bill_date is None
                assert bill_db.exchange_rate_to_base == Decimal("1.000000")

                alloc_db = session.scalars(select(PaymentAllocation)).one()
                assert alloc_db.allocated_amount == Decimal("120.0000")
                assert uuid.UUID(alloc_db.public_uuid)

                org_db = session.scalars(select(IamOrganization)).one()
                assert uuid.UUID(org_db.public_uuid)
                assert org_db.created_at.tzinfo == timezone.utc

                sess_db = session.scalars(select(IamSession)).one()
                assert sess_db.expires_at == datetime(2026, 6, 15, 11, 0, 0, tzinfo=timezone.utc)
                assert uuid.UUID(sess_db.public_uuid)

                audit_db = session.scalars(select(IamAuditLog)).one()
                assert audit_db.action == "building.create"
                assert audit_db.entity_type == "building"
                assert audit_db.new_value_json == {"name": "Κτήριο Τύπων v2"}
                assert audit_db.created_at.tzinfo == timezone.utc
    finally:
        eng.dispose()


def test_rent_ledger_models_register_portable_metadata():
    import app.db.models as models
    from app.database import Base

    models_and_foreign_keys = {
        models.LeaseRentTerm: ("lease_rent_terms", {"lease_id": "leases.id"}),
        models.RentCharge: (
            "rent_charges", {"lease_id": "leases.id", "rent_term_id": "lease_rent_terms.id"}
        ),
        models.RentChargePayer: (
            "rent_charge_payers", {"rent_charge_id": "rent_charges.id", "payer_id": "lease_payers.id"}
        ),
        models.RentChargeBeneficiary: (
            "rent_charge_beneficiaries",
            {"rent_charge_id": "rent_charges.id", "beneficiary_id": "unit_owners.id"},
        ),
        models.RentSettlement: (
            "rent_settlements",
            {"rent_charge_payer_id": "rent_charge_payers.id", "actor_user_id": "iam_users.id"},
        ),
    }

    assert {name for name, _ in models_and_foreign_keys.values()} == _RENT_TABLES
    for model, (table_name, foreign_keys) in models_and_foreign_keys.items():
        table = Base.metadata.tables[table_name]
        assert model.__table__ is table
        assert model.__name__ in models.__all__
        assert not table.c.organization_id.nullable
        assert not table.c.public_uuid.nullable
        assert any(
            index.unique and list(index.columns.keys()) == ["public_uuid"]
            for index in table.indexes
        )
        assert {fk.parent.name: fk.target_fullname for fk in table.foreign_keys} == {
            "organization_id": "iam_organizations.id", **foreign_keys
        }
        assert all(fk.ondelete == "RESTRICT" for fk in table.foreign_keys)
        for dialect in (sqlite.dialect(), postgresql.dialect()):
            assert f"CREATE TABLE {table_name}" in str(CreateTable(table).compile(dialect=dialect))

    charges = models.RentCharge.__table__
    date_fields = (
        "period_start", "period_end", "coverage_from", "coverage_to"
    )
    assert all(not charges.c[name].nullable for name in date_fields)
    assert any(
        isinstance(constraint, UniqueConstraint)
        and tuple(constraint.columns.keys()) == ("organization_id", "lease_id", "period_start")
        for constraint in charges.constraints
    )


@pytest.mark.parametrize("schema", ["orm", "head"])
def test_rent_ledger_round_trip_and_charge_constraints(tmp_path, schema):
    from alembic import command
    from alembic.config import Config

    from app.database import Base
    from app.db.models import (
        Apartment,
        Building,
        IamOrganization,
        IamUser,
        Lease,
        LeasePayer,
        LeaseRentTerm,
        RentCharge,
        RentChargeBeneficiary,
        RentChargePayer,
        RentSettlement,
        UnitOwner,
    )

    url = f"sqlite:///{(tmp_path / 'ledger.db').as_posix()}"
    engine = db_module.create_db_engine(url)
    try:
        if schema == "orm":
            Base.metadata.create_all(engine)
        else:
            cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
            cfg.set_main_option("script_location", (db_module.BASE_DIR / "alembic").as_posix())
            cfg.set_main_option("sqlalchemy.url", url)
            command.upgrade(cfg, schema)
        cycle_start = date(2026, 6, 1)
        coverage_start = date(2026, 6, 16)
        cycle_end = date(2026, 7, 1)
        due_date = date(2026, 6, 20)
        recorded_at = datetime(2026, 6, 16, 11, tzinfo=timezone(timedelta(hours=3)))
        charge_amount = Decimal("300.062")
        with Session(engine) as session:
            org = IamOrganization(name="Rent ledger", **_ORG_LOCATION)
            session.add(org)
            session.flush()
            scope = {"organization_id": org.id}
            building = Building(name="Test building", **_BUILDING_LOCATION, **scope)
            unit = Apartment(name="1", building=building, **scope)
            lease = Lease(tenant_name="Tenant", start_date=coverage_start, apartment=unit, currency="KWD", **scope)
            lease_payer = LeasePayer(
                payer_name="Tenant", lease=lease, valid_from=coverage_start, **scope,
            )
            owner = UnitOwner(owner_name="Owner", apartment=unit, **scope)
            actor = IamUser(email="rent-admin@example.com")
            term = LeaseRentTerm(
                lease=lease, monthly_amount=Decimal("600.124"), currency="KWD",
                valid_from=coverage_start, snapshot={"policy_version": "test-1"}, **scope,
            )
            lease.monthly_rent = term.monthly_amount
            cycle = {
                "period_start": cycle_start, "period_end": cycle_end, "coverage_to": cycle_end,
                "contractual_amount": term.monthly_amount, "amount_due": charge_amount, "currency": "KWD",
            }
            charge = RentCharge(
                lease=lease, rent_term=term, coverage_from=coverage_start,
                issued_at=recorded_at, due_date=due_date,
                calculation_snapshot={"covered_days": 15}, **cycle, **scope,
            )
            payer = RentChargePayer(
                rent_charge=charge, payer=lease_payer, amount_responsible=charge_amount,
                due_date=due_date, grace_days=3, allocation_snapshot={"percentage": "100"}, **scope,
            )
            beneficiary = RentChargeBeneficiary(
                rent_charge=charge, beneficiary=owner, amount_expected=charge_amount,
                ownership_right="full_ownership", beneficiary_snapshot={"percentage": "100"}, **scope,
            )
            settlement = RentSettlement(
                rent_charge_payer=payer, actor_user=actor, amount=Decimal("-1.125"),
                settlement_type="correction", reason="Reverse a prior settlement",
                effective_at=recorded_at, snapshot={"reference": "reviewed"}, **scope,
            )
            session.add_all([beneficiary, settlement])
            session.commit()

            charge_values = {**cycle, **scope, "lease_id": lease.id}
            with pytest.raises(IntegrityError, match="UNIQUE constraint failed"), session.begin_nested():
                session.execute(RentCharge.__table__.insert(), {
                    **charge_values, "coverage_from": date(2026, 6, 17)
                })
            with pytest.raises(IntegrityError, match="ck_rent_charges_coverage_within_period"), session.begin_nested():
                session.execute(RentCharge.__table__.insert(), {
                    **charge_values, "period_start": coverage_start, "coverage_from": cycle_end
                })
            for entry in (term, charge, lease_payer, owner, payer, actor):
                with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"), session.begin_nested():
                    session.delete(entry)
                    session.flush()

            for invalid_end in (coverage_start, cycle_start):
                with pytest.raises(IntegrityError, match="ck_lease_payers_valid_interval"), session.begin_nested():
                    lease_payer.valid_to = invalid_end
                    session.flush()

            # A new term and payer take over exactly at the exclusive end of the old ones.
            term.valid_to = lease_payer.valid_to = cycle_end
            lease_payer.is_active = False
            new_term = LeaseRentTerm(
                lease=lease, valid_from=cycle_end, monthly_amount=Decimal("725.250"),
                currency="KWD", **scope,
            )
            lease.monthly_rent = new_term.monthly_amount
            session.add_all([
                new_term,
                LeasePayer(payer_name="Next payer", lease=lease, valid_from=cycle_end, **scope),
            ])
            session.commit()

        with Session(engine) as session:
            charge = session.scalars(select(RentCharge)).one()
            payer = session.scalars(select(RentChargePayer)).one()
            beneficiary = session.scalars(select(RentChargeBeneficiary)).one()
            settlement = session.scalars(select(RentSettlement)).one()
            assert charge.period_start == cycle_start
            assert charge.coverage_from == coverage_start
            assert charge.coverage_to == cycle_end
            assert charge.lease.monthly_rent == Decimal("725.250")
            assert charge.rent_term.valid_to == cycle_end
            assert charge.rent_term.monthly_amount == charge.contractual_amount == Decimal("600.124")
            assert charge.rent_term.snapshot == {"policy_version": "test-1"}
            assert charge.currency == "KWD"
            assert charge.issued_at == datetime(2026, 6, 16, 8, tzinfo=timezone.utc)
            assert charge.source == "generated"
            assert charge.calculation_snapshot == {"covered_days": 15}
            assert charge.amount_due == payer.amount_responsible == beneficiary.amount_expected == charge_amount
            assert payer.due_date == due_date and payer.grace_days == 3
            assert payer.payer.payer_name == "Tenant"
            assert not payer.payer.is_active
            assert (payer.payer.valid_from, payer.payer.valid_to) == (coverage_start, cycle_end)
            assert payer.allocation_snapshot == {"percentage": "100"}
            assert beneficiary.beneficiary.owner_name == "Owner"
            assert beneficiary.beneficiary_snapshot == {"percentage": "100"}
            assert settlement.rent_charge_payer is payer
            assert settlement.actor_user.email == "rent-admin@example.com"
            assert settlement.amount == Decimal("-1.125")
            assert settlement.snapshot == {"reference": "reviewed"}
            for entry in (charge.rent_term, charge, payer, beneficiary, settlement):
                assert uuid.UUID(entry.public_uuid).version == 4
    finally:
        engine.dispose()


def _payment_scope(session, name):
    meta = MetaData()
    bind = session.get_bind()
    orgs = Table("iam_organizations", meta, autoload_with=bind)
    bldgs = Table("buildings", meta, autoload_with=bind)
    apts = Table("apartments", meta, autoload_with=bind)
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    def _filter(tbl, values):
        return {k: v for k, v in values.items() if k in tbl.c}

    org_id = session.execute(
        orgs.insert().values(
            _filter(
                orgs,
                {
                    "public_uuid": str(uuid.uuid4()),
                    "name": name,
                    "subscription_tier": "free",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                    "subscription_status": "active",
                    "allow_multi_country": False,
                    "allow_address_discovery": False,
                    **_ORG_LOCATION,
                },
            )
        )
    ).inserted_primary_key[0]
    bldg_id = session.execute(
        bldgs.insert().values(
            _filter(
                bldgs,
                {
                    "public_uuid": str(uuid.uuid4()),
                    "organization_id": org_id,
                    "name": name,
                    "city": "",
                    "address": "",
                    "base_currency": "EUR",
                    "billing_model": "monthly_actual",
                    "rent_period_type": "calendar_month",
                    "includes_utilities": True,
                    "module_overrides_json": {},
                    "initial_reserve_fund": Decimal("0.0000"),
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                    "post_issue_correction_mode": "reissue",
                    **_BUILDING_LOCATION,
                },
            )
        )
    ).inserted_primary_key[0]
    apt_id = session.execute(
        apts.insert().values(
            _filter(
                apts,
                {
                    "public_uuid": str(uuid.uuid4()),
                    "organization_id": org_id,
                    "building_id": bldg_id,
                    "name": "1",
                    "unit_mode": "long_term",
                    "occupant_count": 1,
                    "property_identifiers_json": {},
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
            )
        )
    ).inserted_primary_key[0]
    session.flush()
    return dict(organization_id=org_id, building_id=bldg_id, apartment_id=apt_id)


@pytest.mark.parametrize("schema", ["orm", "head"])
def test_rent_payment_scope_targets_and_verified_beneficiaries(tmp_path, schema):
    from alembic import command
    from alembic.config import Config

    from app.db.models import (
        ExpenseBill, Lease, LeasePayer, Payment, PaymentAllocation,
        RentCharge, RentChargeBeneficiary, RentChargePayer, UnitOwner,
    )

    url = f"sqlite:///{(tmp_path / 'payments.db').as_posix()}"
    engine = db_module.create_db_engine(url)
    try:
        if schema == "orm":
            db_module.Base.metadata.create_all(engine)
        else:
            cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
            cfg.set_main_option("sqlalchemy.url", url)
            command.upgrade(cfg, schema)

        with Session(engine) as session:
            scope = _payment_scope(session, "Rent")
            other = _payment_scope(session, "Other")
            org = {"organization_id": scope["organization_id"]}
            unit = {"apartment_id": scope["apartment_id"], **org}
            start, end = date(2026, 6, 1), date(2026, 7, 1)
            lease = Lease(tenant_name="Tenant", start_date=start, monthly_rent=600, **unit)
            charge = RentCharge(
                lease=lease, period_start=start, period_end=end, coverage_from=start, coverage_to=end,
                contractual_amount=600, amount_due=600, **org,
            )
            payer = RentChargePayer(
                rent_charge=charge, payer=LeasePayer(lease=lease, payer_name="Tenant", **org),
                amount_responsible=600, **org,
            )
            rights = [
                RentChargeBeneficiary(
                    rent_charge=charge, beneficiary=UnitOwner(owner_name=name, **unit),
                    amount_expected=300, share_percentage=50, ownership_right="full_ownership", **org,
                )
                for name in ("First", "Second")
            ]
            values = dict(payment_date=end, amount_base=200, payment_domain="rent", idempotency_key="receipt-1")
            payment = Payment(**scope, **values, verification_status="pending_review")
            separate = Payment(**other, **values)
            quick = Payment(**scope, **values, idempotency_operation="quick")
            bill = ExpenseBill(title="Utility", billing_year=2026, billing_month=6, amount_base=10, **scope)
            private = Payment(**scope, payment_domain="private_bill", amount_base=10, payment_date=end)
            allocation = PaymentAllocation(
                payment=payment, payment_domain="rent", rent_charge_payer=payer,
                target_type="rent", allocated_amount=200,
            )
            session.add_all([*rights, allocation, separate, quick, PaymentAllocation(
                payment=private, payment_domain="private_bill", target_type="specific_bill",
                expense_bill=bill, allocated_amount=10,
            )])
            session.commit()

            assert allocation.rent_charge_payer is payer
            assert allocation.payment_domain == "rent"
            assert payment.idempotency_key == "receipt-1"
            assert allocation.verified_rent_beneficiaries == ()
            payment.verification_status = "verified"
            session.commit()
            assert set(allocation.verified_rent_beneficiaries) == set(rights)
            payment.verification_status = "rejected"
            session.commit()
            assert allocation.verified_rent_beneficiaries == ()

            for changes, error in (
                ({"amount_base": 201}, "UNIQUE constraint failed"),
                ({"payment_domain": "mixed", "idempotency_key": None}, "ck_payments_payment_domain"),
                ({"idempotency_key": "  "}, "ck_payments_idempotency"),
                ({"idempotency_operation": ""}, "ck_payments_idempotency"),
            ):
                with pytest.raises(IntegrityError, match=error), session.begin_nested():
                    session.execute(Payment.__table__.insert(), {**scope, **values, **changes})

            target = dict(
                payment_id=payment.id, payment_domain="rent", target_type="rent",
                rent_charge_payer_id=payer.id, allocated_amount=10, **org,
            )
            exclusive = "ck_payment_allocations_single_allocation_target"
            foreign = "FOREIGN KEY constraint failed"
            for changes, error in (
                ({"rent_charge_payer_id": None}, exclusive),
                ({"common_charge_assessment_id": 1}, exclusive),
                ({"expense_bill_id": bill.id}, exclusive),
                ({"target_type": "specific_bill", "payment_domain": "private_bill"}, exclusive),
                ({"target_type": "oil", "rent_charge_payer_id": None}, "ck_payment_allocations_domain_target"),
                ({"payment_domain": "common_charges"}, "ck_payment_allocations_domain_target"),
                ({"rent_charge_payer_id": payer.id + 1}, foreign),
                ({"payment_id": separate.id}, foreign),
                ({"payment_id": separate.id, "organization_id": separate.organization_id}, foreign),
            ):
                with pytest.raises(IntegrityError, match=error), session.begin_nested():
                    session.execute(PaymentAllocation.__table__.insert(), {**target, **changes})
            for row in (payer, bill):
                with pytest.raises(IntegrityError, match=foreign), session.begin_nested():
                    session.delete(row)
                    session.flush()
    finally:
        engine.dispose()


@pytest.fixture(params=["orm", "head"])
def review_session(tmp_path, request):
    yield from _rent_session(tmp_path, request.param)


@pytest.fixture(params=["orm", "head"])
def settlement_session(tmp_path, request):
    yield from _rent_session(tmp_path, request.param)


def _rent_session(tmp_path, revision):
    from alembic import command
    from alembic.config import Config

    import app.db.models  # noqa: F401

    url = f"sqlite:///{(tmp_path / 'rent.db').as_posix()}"
    engine = db_module.create_db_engine(url)
    try:
        if revision == "orm":
            db_module.Base.metadata.create_all(engine)
        else:
            cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
            cfg.set_main_option("sqlalchemy.url", url)
            command.upgrade(cfg, revision)
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def _observation(**changes):
    from app.db.models import IndicatorObservation

    return IndicatorObservation(**{
        "series_code": "DKT87_CHANGE", "reference_year": 2025, "reference_month": 7,
        "application_year": 2025, "application_month": 8, "published_on": date(2025, 8, 8),
        "version": 1, "source_url": "https://example.org/release.pdf",
        "retrieved_at": datetime(2025, 8, 9, 12, tzinfo=timezone(timedelta(hours=3))),
        "document_hash": "a" * 64, "parser_version": "pdf-1",
        "value": Decimal("3.1"), "unit": "percent", **changes,
    })


def test_indicator_publication_versions_and_corrections(review_session):
    from app.db.models import IndicatorObservation, RentReviewProposal

    session = review_session
    assert not IndicatorObservation.__table__.foreign_keys
    assert "organization_id" not in IndicatorObservation.__table__.c
    for model in (IndicatorObservation, RentReviewProposal):
        for dialect in (sqlite.dialect(), postgresql.dialect()):
            assert model.__tablename__ in str(CreateTable(model.__table__).compile(dialect=dialect))

    validated = datetime(2025, 8, 10, tzinfo=timezone.utc)
    first = _observation(validated_at=validated)
    session.add(first)
    session.flush()
    for change, error in (
        ({"version": 2, "parser_version": "pdf-2"}, "UNIQUE"),
        ({"document_hash": "b" * 64}, "UNIQUE"),
        ({"version": 0, "document_hash": "b" * 64}, "positive_version"),
        ({"reference_month": 13}, "valid_months"),
        ({"document_hash": " "}, "required_source"),
    ):
        with pytest.raises(IntegrityError, match=error), session.begin_nested():
            session.add(_observation(**change))
            session.flush()

    # One release can provide multiple series. A correction preserves the validated value.
    second = _observation(version=2, document_hash="b" * 64, value=Decimal("-0.12345678"))
    session.add_all([second, _observation(series_code="DKT87_RATE", value=Decimal("2.3"))])
    session.commit()
    history = session.scalars(
        select(IndicatorObservation).where(IndicatorObservation.series_code == "DKT87_CHANGE")
        .order_by(IndicatorObservation.version)
    ).all()
    assert [(row.version, row.value, row.validated_at) for row in history] == [
        (1, Decimal("3.1"), validated), (2, Decimal("-0.12345678"), None),
    ]
    assert first.retrieved_at == datetime(2025, 8, 9, 9, tzinfo=timezone.utc)
    assert (first.reference_month, first.published_on, first.application_month) == (7, date(2025, 8, 8), 8)


def test_rent_review_event_scope_and_approval(review_session):
    from app.db.models import IamUser, Lease, LeaseRentTerm, RentReviewProposal

    session = review_session
    start, event = date(2024, 8, 1), date(2025, 8, 1)

    def contract(scope):
        org_id = scope["organization_id"]
        lease = Lease(
            organization_id=org_id, apartment_id=scope["apartment_id"],
            tenant_name="Tenant", start_date=start, monthly_rent=600,
        )
        return LeaseRentTerm(organization_id=org_id, lease=lease, valid_from=start, monthly_amount=600)

    scope = _payment_scope(session, "First")
    term, another = contract(scope), contract(scope)
    other = contract(_payment_scope(session, "Second"))
    actor = IamUser(email="owner@example.com")
    first, corrected = _observation(), _observation(version=2, document_hash="b" * 64, value=Decimal("3"))
    session.add_all([term, another, other, actor, first, corrected])
    session.flush()
    base = dict(
        organization_id=term.organization_id, lease_id=term.lease_id, rent_term_id=term.id,
        review_date=event, policy_version="rule-1", data_version="contract",
    )
    reminder = RentReviewProposal(**base)
    original = RentReviewProposal(**{
        **base, "observation_id": first.id, "data_version": first.public_uuid,
        "proposed_amount": Decimal("618.60"),
    })
    session.add_all([reminder, original])
    session.flush()
    assert reminder.decision == original.decision == "pending"
    assert term.lease.monthly_rent == Decimal("600")
    approval = dict(
        decision="approved", decided_at=datetime(2025, 8, 11, tzinfo=timezone.utc),
        decided_by_user_id=actor.id, effective_from=event, proposed_amount=Decimal("618"),
    )
    for change, error in (
        ({"data_version": "contract"}, "UNIQUE"),
        ({"data_version": first.public_uuid, "observation_id": first.id}, "UNIQUE"),
        ({"organization_id": other.organization_id}, "FOREIGN KEY"),
        ({"rent_term_id": another.id}, "FOREIGN KEY"),
        ({"decided_at": approval["decided_at"], "decided_by_user_id": actor.id}, "decision_audit"),
        ({"decision": "stale", "decided_by_user_id": actor.id}, "decision_audit"),
        ({"decision": "rejected"}, "decision_audit"),
        ({"new_term_id": another.id}, "approved_term"),
        (approval, "approved_term"),
        ({**approval, "new_term_id": term.id}, "approved_term"),
        ({**approval, "new_term_id": another.id}, "FOREIGN KEY"),
        ({**approval, "new_term_id": other.id}, "FOREIGN KEY"),
    ):
        with pytest.raises(IntegrityError, match=error), session.begin_nested():
            session.add(RentReviewProposal(**{**base, "data_version": "test", **change}))
            session.flush()

    original.decision = "stale"
    term.valid_to = event
    replacement = LeaseRentTerm(
        organization_id=term.organization_id, lease=term.lease, valid_from=event, monthly_amount=618,
    )
    approved = RentReviewProposal(**{
        **base, **approval, "new_term": replacement, "data_version": corrected.public_uuid,
        "observation_id": corrected.id, "calculation_snapshot": {"rate": "3"},
    })
    session.add(approved)
    session.commit()
    assert original.observation is first and original.decision == "stale"
    assert approved.observation is corrected and approved.rent_term is term
    assert approved.new_term is replacement and replacement.monthly_amount == approved.proposed_amount
    assert approved.calculation_snapshot == {"rate": "3"}
    assert approved.decided_by_user_id == actor.id
    with pytest.raises(IntegrityError, match="FOREIGN KEY"), session.begin_nested():
        session.delete(first)
        session.flush()
    with pytest.raises(IntegrityError, match="UNIQUE"), session.begin_nested():
        session.add(RentReviewProposal(**{
            **base, **approval, "new_term_id": replacement.id, "data_version": "retry",
        }))
        session.flush()


def test_settlement_models_are_portable_and_keep_iban_at_source():
    import app.db.models as models

    for model in (models.DepositMovement, models.PaymentProfile):
        table = model.__table__
        assert model.__name__ in models.__all__
        assert table.name in _SETTLEMENT_TABLES
        assert all(fk.ondelete == "RESTRICT" for fk in table.foreign_keys)
        for dialect in (sqlite.dialect(), postgresql.dialect()):
            assert f"CREATE TABLE {table.name}" in str(CreateTable(table).compile(dialect=dialect))
    assert not any("iban" in name for name in models.PaymentProfile.__table__.columns.keys())
    assert isinstance(models.DepositMovement.__table__.c.amount.type, MoneyDecimal)


def test_approved_payment_profile_destination_and_protocol(settlement_session):
    from app.db.models import Building, IamUser, PaymentProfile, UnitOwner

    session = settlement_session
    scope = _payment_scope(session, "Collections")
    other = _payment_scope(session, "Other")
    building = session.get(Building, scope["building_id"])
    building.iban_encrypted, building.iban_hmac = "encrypted-building", "a" * 64
    owner = UnitOwner(
        organization_id=scope["organization_id"], apartment_id=scope["apartment_id"],
        owner_name="Owner", payout_iban_encrypted="encrypted-owner", payout_iban_hmac="b" * 64,
    )
    actor = IamUser(email="approver@example.com")
    session.add_all([owner, actor])
    session.flush()
    rent = dict(
        organization_id=scope["organization_id"], unit_owner_id=owner.id, payment_domain="rent",
        beneficiary_name=owner.owner_name, destination_hmac=owner.payout_iban_hmac, currency="EUR",
        method="bank_transfer", approved_by_user_id=actor.id, approved_at=datetime.now(timezone.utc),
    )
    common = dict(
        rent, building_id=building.id, unit_owner_id=None, payment_domain="common_charges",
        beneficiary_name="Manager", destination_hmac=building.iban_hmac,
    )
    iris = dict(rent, method="iris_static", static_qr_encrypted="encrypted-provider-payload")
    for invalid in (
        dict(rent, unit_owner_id=None), dict(rent, building_id=building.id),
        dict(common, payment_domain="rent"), dict(rent, payment_domain="common_charges"),
        dict(common, organization_id=other["organization_id"]), dict(rent, organization_id=other["organization_id"]),
        dict(rent, destination_hmac=building.iban_hmac), dict(common, destination_hmac=owner.payout_iban_hmac),
        dict(rent, approved_by_user_id=None), dict(rent, approved_at=None), dict(rent, beneficiary_name=" "),
        dict(rent, method="unknown"), dict(rent, static_qr_encrypted="unexpected"),
        dict(iris, currency="USD"), dict(iris, static_qr_encrypted=None), dict(iris, static_qr_encrypted=" "),
        dict(rent, method="epc_sct", currency="USD"),
    ):
        with pytest.raises(IntegrityError), session.begin_nested():
            session.execute(PaymentProfile.__table__.insert(), invalid)

    session.add_all(PaymentProfile(**fields) for fields in (rent, common, iris, dict(common, method="epc_sct")))
    session.commit()
    for duplicate in (rent, common):
        with pytest.raises(IntegrityError, match="UNIQUE"), session.begin_nested():
            session.execute(PaymentProfile.__table__.insert(), duplicate)
    with pytest.raises(IntegrityError, match="FOREIGN KEY"), session.begin_nested():
        owner.payout_iban_hmac = "c" * 64
        session.flush()
    profiles = session.scalars(select(PaymentProfile).where(PaymentProfile.unit_owner_id == owner.id)).all()
    assert {row.method: row.static_qr_encrypted for row in profiles} == {
        "bank_transfer": None, "iris_static": iris["static_qr_encrypted"],
    }


def test_deposit_history_and_single_matching_offset(settlement_session):
    from app.db.models import (
        DepositMovement, IamUser, Lease, LeasePayer, RentCharge, RentChargePayer, RentSettlement,
    )

    session = settlement_session
    scope = _payment_scope(session, "Lease")
    other = _payment_scope(session, "Other")
    org = scope["organization_id"]
    start, end = date(2026, 6, 1), date(2026, 7, 1)
    now = datetime.now(timezone.utc)
    actor = IamUser(email="settlement@example.com")
    lease, second = [
        Lease(tenant_name=name, start_date=start, organization_id=org, apartment_id=scope["apartment_id"],
              monthly_rent=600, deposit_amount=700, currency="EUR")
        for name in ("Tenant", "Second")
    ]
    charge = RentCharge(
        lease=lease, period_start=start, period_end=end, coverage_from=start, coverage_to=end,
        contractual_amount=600, amount_due=600, organization_id=org,
    )
    payer = RentChargePayer(
        rent_charge=charge, payer=LeasePayer(lease=lease, payer_name="Tenant", organization_id=org),
        amount_responsible=600, organization_id=org,
    )
    settlement = dict(
        organization_id=org, rent_charge_payer=payer, actor_user=actor, amount=200,
        reason="Agreed settlement", effective_at=now,
    )
    historical = RentSettlement(settlement_type="historical", **settlement)
    offset = RentSettlement(settlement_type="deposit_offset", **settlement)
    session.add_all([second, historical, offset])
    session.flush()
    receipt = dict(
        organization_id=org, lease_id=lease.id, amount=600, currency="EUR", movement_type="receipt",
        actor_user_id=actor.id, reason="Paid deposit", effective_at=now,
    )
    debit = dict(
        receipt, movement_type="deposit_offset", amount=200, reason=offset.reason,
        rent_settlement_id=offset.id, rent_charge_payer_id=payer.id, rent_charge_id=charge.id,
    )
    for invalid in (
        dict(receipt, organization_id=other["organization_id"]), dict(receipt, currency="USD"),
        dict(receipt, amount=0), dict(receipt, amount=-1), dict(receipt, reason=" "),
        dict(receipt, movement_type="pending"), dict(receipt, movement_type="deposit_offset"),
        dict(debit, movement_type="refund"), dict(debit, rent_charge_id=None),
        dict(debit, rent_charge_payer_id=None), dict(debit, rent_settlement_id=None),
        dict(debit, rent_settlement_id=historical.id), dict(debit, lease_id=second.id),
        dict(debit, amount=199), dict(debit, rent_charge_payer_id=payer.id + 1),
    ):
        with pytest.raises(IntegrityError), session.begin_nested():
            session.execute(DepositMovement.__table__.insert(), invalid)
    session.add_all(DepositMovement(**fields) for fields in (
        receipt, debit, dict(receipt, movement_type="deduction", reason="Damages", amount=50),
        dict(receipt, movement_type="interest", reason="Interest", amount=Decimal("0.125")),
        dict(receipt, movement_type="refund", reason="Returned", amount=Decimal("350.125")),
    ))
    session.commit()
    with pytest.raises(IntegrityError, match="UNIQUE"), session.begin_nested():
        session.execute(DepositMovement.__table__.insert(), debit)
    with pytest.raises(IntegrityError, match="UNIQUE"), session.begin_nested():
        retry = RentSettlement(settlement_type="deposit_offset", **settlement)
        session.add(retry)
        session.flush()
        session.execute(DepositMovement.__table__.insert(), dict(debit, rent_settlement_id=retry.id))
    with pytest.raises(IntegrityError, match="FOREIGN KEY"), session.begin_nested():
        session.delete(offset)
        session.flush()
    assert set(session.scalars(select(RentSettlement))) == {historical, offset}
    history = session.scalars(select(DepositMovement).order_by(DepositMovement.id)).all()
    assert [row.amount for row in history] == [600, 200, 50, Decimal("0.125"), Decimal("350.125")]
    assert history[1].rent_settlement_id == offset.id
    assert history[0].effective_at == now


def test_migration_0006_backfills_profile_shares_and_removes_mill_columns(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import AllocationProfile, Apartment

    db_file = tmp_path / "migration_0006.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", (db_module.BASE_DIR / "alembic").as_posix())
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "0005")

    eng = db_module.create_db_engine(db_url)
    try:
        with Session(eng) as session:
            # Seed the actual 0005 schema, before jurisdiction columns existed.
            schema = MetaData()
            orgs = Table("iam_organizations", schema, autoload_with=eng)
            buildings = Table("buildings", schema, autoload_with=eng)
            now = datetime.now(timezone.utc)
            org_id = session.execute(orgs.insert().values(
                public_uuid=str(uuid.uuid4()), name="Mill Migration Org", subscription_tier="free",
                is_active=True, created_at=now, updated_at=now,
            )).inserted_primary_key[0]
            building_id = session.execute(buildings.insert().values(
                public_uuid=str(uuid.uuid4()), organization_id=org_id, name="Mill Migration Building",
                city="Athens", address="Test 1", country_code="GR", base_currency="EUR",
                billing_model="monthly_actual", rent_period_type="calendar_month",
                includes_utilities=True, module_overrides_json={}, initial_reserve_fund=0,
                is_active=True, created_at=now, updated_at=now,
            )).inserted_primary_key[0]

            now_iso = now.isoformat()
            for apt_name in ("A", "B"):
                session.execute(
                    text(
                        "INSERT INTO apartments (public_uuid, organization_id, building_id, name, "
                        "unit_mode, occupant_count, property_identifiers_json, utility_meters_json, "
                        "is_active, created_at, updated_at) "
                        "VALUES (:uuid, :org_id, :bld_id, :name, 'long_term', 1, '{}', '{}', 1, :ts, :ts)"
                    ),
                    {
                        "uuid": str(uuid.uuid4()),
                        "org_id": org_id,
                        "bld_id": building_id,
                        "name": apt_name,
                        "ts": now_iso,
                    },
                )
            session.flush()
            apartment_a = session.scalars(select(Apartment).where(Apartment.name == "A")).one()
            apartment_b = session.scalars(select(Apartment).where(Apartment.name == "B")).one()

            session.execute(
                text(
                    "UPDATE apartments SET general_mills=:ga, heating_mills=:ha, "
                    "elevator_mills=:ea WHERE id=:apartment_id"
                ),
                {
                    "ga": "600.0000",
                    "ha": "300.0000",
                    "ea": "100.0000",
                    "apartment_id": apartment_a.id,
                },
            )
            session.execute(
                text(
                    "UPDATE apartments SET general_mills=:gb, heating_mills=:hb, "
                    "elevator_mills=:eb WHERE id=:apartment_id"
                ),
                {
                    "gb": "400.0000",
                    "hb": "700.0000",
                    "eb": "900.0000",
                    "apartment_id": apartment_b.id,
                },
            )

            existing_general_id = session.execute(
                text(
                    "INSERT INTO allocation_profiles "
                    "(public_uuid, organization_id, building_id, name, code, allocation_method, "
                    "closed_unit_owner_pct, is_default, created_at, updated_at) "
                    "VALUES (:pu, :oid, :bid, 'Existing General', 'general', 'per_mill', 30, 0, :ts, :ts) "
                    "RETURNING id"
                ),
                {
                    "pu": str(uuid.uuid4()),
                    "oid": org_id,
                    "bid": building_id,
                    "ts": datetime(2026, 1, 1),
                },
            ).scalar_one()
            for apt_id, val in ((apartment_a.id, "111.0000"), (apartment_b.id, "222.0000")):
                session.execute(
                    text(
                        "INSERT INTO allocation_profile_shares (profile_id, apartment_id, share_value) "
                        "VALUES (:pid, :aid, :val)"
                    ),
                    {"pid": existing_general_id, "aid": apt_id, "val": val},
                )
            session.commit()

        command.upgrade(cfg, "0006")

        insp = inspect(eng)
        apartment_columns = {column["name"] for column in insp.get_columns("apartments")}
        assert "general_mills" not in apartment_columns
        assert "heating_mills" not in apartment_columns
        assert "elevator_mills" not in apartment_columns

        with Session(eng) as session:
            profiles = {
                code: pid
                for pid, code in session.execute(
                    text("SELECT id, code FROM allocation_profiles")
                ).all()
            }
            assert set(profiles) >= {"general", "heating", "elevator"}

            general_shares = sorted(
                Decimal(str(val))
                for val in session.execute(
                    text("SELECT share_value FROM allocation_profile_shares WHERE profile_id = :pid"),
                    {"pid": profiles["general"]},
                ).scalars().all()
            )
            assert general_shares == [Decimal("111.0000"), Decimal("222.0000")]

            for code, expected in (
                ("heating", (Decimal("300.0000"), Decimal("700.0000"))),
                ("elevator", (Decimal("100.0000"), Decimal("900.0000"))),
            ):
                share_vals = tuple(
                    Decimal(str(val))
                    for val in session.execute(
                        text(
                            "SELECT share_value FROM allocation_profile_shares "
                            "WHERE profile_id = :pid ORDER BY apartment_id"
                        ),
                        {"pid": profiles[code]},
                    ).scalars().all()
                )
                assert share_vals == expected
                assert sum(share_vals, Decimal("0")) == Decimal("1000.0000")

        command.downgrade(cfg, "0005")

        insp = inspect(eng)
        restored_columns = {column["name"] for column in insp.get_columns("apartments")}
        assert {"general_mills", "heating_mills", "elevator_mills"} <= restored_columns

        with eng.begin() as conn:
            rows = conn.execute(text(
                "SELECT name, general_mills, heating_mills, elevator_mills "
                "FROM apartments ORDER BY name"
            )).fetchall()
            assert rows[0][1:] == (Decimal("111.0000"), Decimal("300.0000"), Decimal("100.0000"))
            assert rows[1][1:] == (Decimal("222.0000"), Decimal("700.0000"), Decimal("900.0000"))
    finally:
        eng.dispose()


def test_apartment_json_defaults_and_unit_owner_check_constraints(tmp_path):
    from datetime import date

    from alembic import command
    from alembic.config import Config

    from app.db.models import Apartment, Building, IamOrganization, UnitOwner

    db_file = tmp_path / "constraints_v2.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", (db_module.BASE_DIR / "alembic").as_posix())
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    eng = db_module.create_db_engine(db_url)
    try:
        with Session(eng) as session:
            org = IamOrganization(name="Οργανισμός Περιορισμών", **_ORG_LOCATION)
            session.add(org)
            session.flush()

            b = Building(organization_id=org.id, name="Κτήριο Ελέγχου Περιορισμών", **_BUILDING_LOCATION)
            session.add(b)
            session.flush()

            apt_defaults = Apartment(organization_id=org.id, building_id=b.id, name="Α1")
            session.add(apt_defaults)
            session.flush()

            valid_owner_1 = UnitOwner(
                organization_id=org.id,
                apartment_id=apt_defaults.id,
                owner_name="Ιδιοκτήτης 1",
                ownership_share_pct=Decimal("50"),
                ownership_type="bare_ownership",
                acquisition_reason="inheritance",
                valid_from=date(2025, 1, 1),
                valid_to=date(2025, 1, 1),
                deed_reference="Κληρ. 45/2025",
            )
            valid_owner_2 = UnitOwner(
                organization_id=org.id,
                apartment_id=apt_defaults.id,
                owner_name="Επικαρπωτής 2",
                ownership_share_pct=Decimal("50"),
                ownership_type="usufruct",
                acquisition_reason="gift_grant",
                valid_from=date(2025, 1, 1),
                valid_to=date(2030, 12, 31),
                deed_reference="Γον. Παροχή 88/2025",
            )
            session.add_all([valid_owner_1, valid_owner_2])
            session.commit()
            org_id = org.id

        with Session(eng) as session:
            apt_db = session.scalars(select(Apartment)).one()
            assert apt_db.property_identifiers == {}

            owners_db = session.scalars(select(UnitOwner).order_by(UnitOwner.id)).all()
            assert len(owners_db) == 2
            assert owners_db[0].ownership_type == "bare_ownership"
            assert owners_db[0].acquisition_reason == "inheritance"
            assert owners_db[0].valid_from == date(2025, 1, 1)
            assert owners_db[0].valid_to == date(2025, 1, 1)
            assert owners_db[1].ownership_type == "usufruct"
            assert owners_db[1].acquisition_reason == "gift_grant"
            apt_id = apt_db.id

        # CheckConstraint 1: invalid ownership_type
        with Session(eng) as session:
            session.add(
                UnitOwner(
                    organization_id=org_id,
                    apartment_id=apt_id,
                    owner_name="Invalid Ownership Type",
                    ownership_type="full",
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # CheckConstraint 2: invalid acquisition_reason
        with Session(eng) as session:
            session.add(
                UnitOwner(
                    organization_id=org_id,
                    apartment_id=apt_id,
                    owner_name="Invalid Acquisition Reason",
                    acquisition_reason="auction",
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # CheckConstraint 3: valid_to < valid_from
        with Session(eng) as session:
            session.add(
                UnitOwner(
                    organization_id=org_id,
                    apartment_id=apt_id,
                    owner_name="Invalid Dates",
                    valid_from=date(2026, 6, 10),
                    valid_to=date(2026, 6, 9),
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()
    finally:
        eng.dispose()


def test_0010_jurisdiction_cycle_and_constraints(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import Building, IamOrganization

    url = f"sqlite:///{(tmp_path / 'jurisdiction.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", (db_module.BASE_DIR / "alembic").as_posix())
    cfg.set_main_option("sqlalchemy.url", url)
    previous = "0009_building_tasks"
    revision = "0010_jurisdiction"
    command.upgrade(cfg, previous)
    eng = db_module.create_db_engine(url)
    try:
        tables = ("iam_organizations", "buildings")
        before = {name: inspect(eng).get_columns(name) for name in tables}
        command.upgrade(cfg, revision)
        command.downgrade(cfg, previous)
        for name in tables:
            assert [c["name"] for c in inspect(eng).get_columns(name)] == [c["name"] for c in before[name]]
        command.upgrade(cfg, revision)
        inspector = inspect(eng)
        for table_name, column_name in (
            ("buildings", "country_code"),
            ("iam_organizations", "property_country_code"),
            ("iam_organizations", "property_time_zone"),
        ):
            columns = {column["name"]: column for column in inspector.get_columns(table_name)}
            assert columns[column_name]["default"] is None
        meta_0010 = MetaData()
        orgs_0010 = Table("iam_organizations", meta_0010, autoload_with=eng)
        bldgs_0010 = Table("buildings", meta_0010, autoload_with=eng)
        now = datetime(2026, 1, 1, 12, 0)
        with Session(eng) as session:
            org_id = session.execute(
                orgs_0010.insert().values(
                    public_uuid=str(uuid.uuid4()),
                    name="Ontario",
                    subscription_tier="free",
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                    subscription_status="active",
                    property_subdivision="CA-ON",
                    **_ORG_LOCATION,
                )
            ).inserted_primary_key[0]
            bldg_id = session.execute(
                bldgs_0010.insert().values(
                    public_uuid=str(uuid.uuid4()),
                    organization_id=org_id,
                    name="Residence",
                    city="",
                    address="",
                    base_currency="EUR",
                    billing_model="monthly_actual",
                    rent_period_type="calendar_month",
                    includes_utilities=True,
                    module_overrides_json={},
                    initial_reserve_fund=Decimal("0.0000"),
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                    subdivision="CA-ON",
                    locality="Toronto",
                    **_BUILDING_LOCATION,
                )
            ).inserted_primary_key[0]
            session.commit()
            org_row = session.execute(select(orgs_0010).where(orgs_0010.c.id == org_id)).mappings().one()
            bldg_row = session.execute(select(bldgs_0010).where(bldgs_0010.c.id == bldg_id)).mappings().one()
            assert bool(org_row["allow_multi_country"]) is False
            assert org_row["property_subdivision"] == bldg_row["subdivision"] == "CA-ON"
            assert bldg_row["locality"] == "Toronto"
            assert all(bldg_row[key] == value for key, value in _BUILDING_LOCATION.items())
            for tbl, row_id, field, invalid in (
                (orgs_0010, org_id, "property_country_code", "ca"),
                (orgs_0010, org_id, "property_time_zone", " "),
                (orgs_0010, org_id, "property_subdivision", ""),
                (bldgs_0010, bldg_id, "country_code", None),
                (bldgs_0010, bldg_id, "country_code", "C"),
                (bldgs_0010, bldg_id, "time_zone", ""),
                (bldgs_0010, bldg_id, "jurisdiction_source", "locale"),
                (bldgs_0010, bldg_id, "jurisdiction_effective_from", None),
                (bldgs_0010, bldg_id, "policy_version", " "),
            ):
                with pytest.raises(IntegrityError), session.begin_nested():
                    session.execute(tbl.update().where(tbl.c.id == row_id).values({field: invalid}))
    finally:
        eng.dispose()


def test_0011_empty_cycle_and_rejection_before_ddl(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import Apartment, Building, IamOrganization, Lease

    url = f"sqlite:///{(tmp_path / 'rent_cycle.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", (db_module.BASE_DIR / "alembic").as_posix())
    cfg.set_main_option("sqlalchemy.url", url)
    previous = "0010_jurisdiction"
    revision = "0011_rent_ledger"
    command.upgrade(cfg, previous)
    engine = db_module.create_db_engine(url)
    try:
        def payer_schema():
            inspector = inspect(engine)
            return (
                [c["name"] for c in inspector.get_columns("lease_payers")],
                {idx["name"]: idx for idx in inspector.get_indexes("lease_payers")},
                {ck["name"]: ck for ck in inspector.get_check_constraints("lease_payers")},
                {fk["name"]: fk for fk in inspector.get_foreign_keys("lease_payers")},
            )

        before = payer_schema()
        command.upgrade(cfg, revision)
        assert _RENT_TABLES <= set(inspect(engine).get_table_names())
        assert payer_schema()[0] == before[0] + ["valid_from", "valid_to"]
        command.downgrade(cfg, previous)
        assert payer_schema() == before
        assert not _RENT_TABLES.intersection(inspect(engine).get_table_names())

        with Session(engine) as session:
            scope = _payment_scope(session, "Existing contract")
            session.add(Lease(
                tenant_name="Tenant", start_date=date(2026, 6, 1),
                organization_id=scope["organization_id"], apartment_id=scope["apartment_id"],
                monthly_rent=Decimal("600"),
            ))
            session.commit()

        with pytest.raises(RuntimeError, match="requires an empty leases table"):
            command.upgrade(cfg, revision)
        assert payer_schema() == before
        assert not _RENT_TABLES.intersection(inspect(engine).get_table_names())
        with Session(engine) as session:
            assert session.scalar(select(Lease.monthly_rent)) == Decimal("600")
    finally:
        engine.dispose()


def test_0012_empty_cycle_and_rejection_before_ddl(tmp_path):
    from alembic import command
    from alembic.config import Config

    url = f"sqlite:///{(tmp_path / 'payment_cycle.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    previous, revision = "0011_rent_ledger", "0012_rent_payments"
    command.upgrade(cfg, previous)
    engine = db_module.create_db_engine(url)

    def schema():
        inspector = inspect(engine)
        return {
            table: (
                [c["name"] for c in inspector.get_columns(table)],
                {idx["name"]: idx for idx in inspector.get_indexes(table)},
                {ck["name"]: ck for ck in inspector.get_check_constraints(table)},
                {fk["name"]: fk for fk in inspector.get_foreign_keys(table)},
                {uq["name"]: uq for uq in inspector.get_unique_constraints(table)},
            )
            for table in ("payments", "payment_allocations", "rent_charge_payers")
        }

    try:
        before = schema()
        command.upgrade(cfg, revision)
        command.downgrade(cfg, previous)
        assert schema() == before

        metadata = MetaData()
        payments = Table("payments", metadata, autoload_with=engine)
        allocations = Table("payment_allocations", metadata, autoload_with=engine)
        now = datetime(2026, 6, 1)
        with Session(engine) as session:
            scope = _payment_scope(session, "Existing receipts")
            payment_id = session.execute(payments.insert().values(
                **scope, public_uuid=str(uuid.uuid4()), payer_type="tenant", payment_date=now.date(),
                payment_method="cash", amount_base=50, currency_original="EUR", base_currency="EUR",
                exchange_rate_to_base=1, withholding_tax_amount=0, verification_status="verified",
                created_at=now, updated_at=now,
            )).inserted_primary_key[0]
            session.commit()
        with pytest.raises(RuntimeError, match="requires an empty payments table"):
            command.upgrade(cfg, revision)
        assert schema() == before

        with engine.begin() as conn:
            conn.execute(allocations.insert().values(
                public_uuid=str(uuid.uuid4()), organization_id=scope["organization_id"], payment_id=payment_id,
                target_type="rent", allocated_amount=50, created_at=now,
            ))
        with pytest.raises(RuntimeError, match="requires an empty payment_allocations table"):
            command.upgrade(cfg, revision)
        assert schema() == before
        with engine.connect() as conn:
            assert conn.scalar(select(allocations.c.allocated_amount)) == Decimal("50")
            assert conn.scalar(select(payments.c.amount_base)) == Decimal("50")
    finally:
        engine.dispose()


def test_0013_preserves_terms_and_guards_review_history(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import IndicatorObservation, Lease, LeaseRentTerm, RentReviewProposal

    url = f"sqlite:///{(tmp_path / 'review_cycle.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    previous, revision = "0012_rent_payments", "0013_rent_reviews"
    command.upgrade(cfg, previous)
    engine = db_module.create_db_engine(url)
    try:
        before = inspect(engine).get_indexes("lease_rent_terms")
        with Session(engine) as session:
            scope = _payment_scope(session, "Existing contract")
            org_id = scope["organization_id"]
            lease = Lease(
                organization_id=org_id, apartment_id=scope["apartment_id"],
                tenant_name="Tenant", start_date=date(2024, 8, 1), monthly_rent=600,
            )
            term = LeaseRentTerm(
                organization_id=org_id, lease=lease, valid_from=lease.start_date, monthly_amount=600,
            )
            session.add(term)
            session.flush()
            lease_id, term_id = lease.id, term.id
            session.commit()

        command.upgrade(cfg, revision)
        command.downgrade(cfg, previous)
        assert not _REVIEW_TABLES.intersection(inspect(engine).get_table_names())
        assert inspect(engine).get_indexes("lease_rent_terms") == before
        command.upgrade(cfg, revision)
        with Session(engine) as session:
            assert session.get(LeaseRentTerm, term_id).monthly_amount == Decimal("600")
            session.add(_observation())
            session.commit()

        with pytest.raises(RuntimeError, match="empty indicator_observations table"):
            command.downgrade(cfg, previous)
        with Session(engine) as session:
            observation = session.scalars(select(IndicatorObservation)).one()
            session.add(RentReviewProposal(
                organization_id=org_id, lease_id=lease_id, rent_term_id=term_id,
                review_date=date(2025, 8, 1), policy_version="rule-1",
                observation=observation, data_version=observation.public_uuid,
            ))
            session.commit()

        with pytest.raises(RuntimeError, match="empty rent_review_proposals table"):
            command.downgrade(cfg, previous)
        with Session(engine) as session:
            proposal = session.scalars(select(RentReviewProposal)).one()
            assert proposal.observation.value == Decimal("3.1")
            assert proposal.rent_term.id == term_id
    finally:
        engine.dispose()


def test_0014_preserves_accounts_and_requires_empty_history_before_downgrade(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import Building, DepositMovement, IamUser, Lease, PaymentProfile

    url = f"sqlite:///{(tmp_path / 'deposit_cycle.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    previous, revision = "0013_rent_reviews", "0014_rent_settlement"
    command.upgrade(cfg, previous)
    engine = db_module.create_db_engine(url)
    try:
        parents = ("leases", "rent_charges", "rent_charge_payers", "rent_settlements", "buildings", "unit_owners")
        before = {name: inspect(engine).get_indexes(name) for name in parents}
        bldgs_0013 = Table("buildings", MetaData(), autoload_with=engine)
        with Session(engine) as session:
            scope = _payment_scope(session, "Existing")
            session.execute(
                bldgs_0013.update()
                .where(bldgs_0013.c.id == scope["building_id"])
                .values(iban_encrypted="existing-ciphertext", iban_hmac="d" * 64)
            )
            lease = Lease(
                organization_id=scope["organization_id"], apartment_id=scope["apartment_id"],
                tenant_name="Tenant", start_date=date(2026, 1, 1), monthly_rent=600, deposit_amount=600,
            )
            session.add(lease)
            session.flush()
            lease_id = lease.id
            session.commit()

        command.upgrade(cfg, revision)
        command.downgrade(cfg, previous)
        assert _SETTLEMENT_TABLES.isdisjoint(inspect(engine).get_table_names())
        assert {name: inspect(engine).get_indexes(name) for name in parents} == before
        command.upgrade(cfg, revision)
        now = datetime.now(timezone.utc)
        bldgs_0014 = Table("buildings", MetaData(), autoload_with=engine)
        with Session(engine) as session:
            assert session.get(Lease, lease_id).deposit_amount == 600
            assert session.scalar(select(DepositMovement)) is None
            bldg_row = session.execute(
                select(bldgs_0014).where(bldgs_0014.c.id == scope["building_id"])
            ).mappings().one()
            assert bldg_row["iban_encrypted"] == "existing-ciphertext"
            actor = IamUser(email="admin@example.com")
            session.add(actor)
            session.flush()
            actor_id = actor.id
            session.add(PaymentProfile(
                organization_id=bldg_row["organization_id"], building_id=bldg_row["id"],
                destination_hmac=bldg_row["iban_hmac"],
                payment_domain="common_charges", currency="EUR", method="bank_transfer", beneficiary_name="Manager",
                approved_by_user_id=actor_id, approved_at=now,
            ))
            session.commit()
        with pytest.raises(RuntimeError, match="empty payment_profiles table"):
            command.downgrade(cfg, previous)
        with Session(engine) as session:
            session.add(DepositMovement(
                organization_id=scope["organization_id"], lease_id=lease_id, amount=300, currency="EUR",
                movement_type="receipt", reason="Part paid", effective_at=now, actor_user_id=actor_id,
            ))
            session.commit()
        with pytest.raises(RuntimeError, match="empty deposit_movements table"):
            command.downgrade(cfg, previous)
        with Session(engine) as session:
            assert session.scalars(select(DepositMovement)).one().amount == 300
            assert session.scalars(select(PaymentProfile)).one().building_id == scope["building_id"]
    finally:
        engine.dispose()


def test_alembic_upgrade_downgrade_cycle_and_metadata_parity(tmp_path):
    from alembic import command
    from alembic.config import Config

    import app.db.models  # noqa: F401
    from app.database import Base

    db_file = tmp_path / "alembic_cycle.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", (db_module.BASE_DIR / "alembic").as_posix())
    cfg.set_main_option("sqlalchemy.url", db_url)

    # 1. Incremental round-trip: 0001 -> 0002 -> 0001 -> 0002 -> 0003 -> 0002 -> 0003 -> 0004 -> 0003 -> 0004
    command.upgrade(cfg, "0001")
    eng = db_module.create_db_engine(db_url)
    try:
        insp_0001 = inspect(eng)
        assert len(set(insp_0001.get_table_names()) - {"alembic_version"}) == 14
        b_org_col = next(c for c in insp_0001.get_columns("buildings") if c["name"] == "organization_id")
        assert b_org_col["nullable"] is True
        assert insp_0001.get_foreign_keys("buildings") == []
    finally:
        eng.dispose()

    command.upgrade(cfg, "0002")

    eng = db_module.create_db_engine(db_url)
    try:
        insp_0002 = inspect(eng)
        tables_after_0002 = set(insp_0002.get_table_names()) - {"alembic_version"}
        assert len(tables_after_0002) == 20
        assert "iam_audit_logs" not in tables_after_0002
        b_cols_0002 = {c["name"] for c in insp_0002.get_columns("buildings")}
        assert "iban_encrypted" not in b_cols_0002
        assert "iban_hmac" not in b_cols_0002
    finally:
        eng.dispose()

    command.downgrade(cfg, "0001")
    eng = db_module.create_db_engine(db_url)
    try:
        insp_back_0001 = inspect(eng)
        assert len(set(insp_back_0001.get_table_names()) - {"alembic_version"}) == 14
        b_org_col = next(c for c in insp_back_0001.get_columns("buildings") if c["name"] == "organization_id")
        assert b_org_col["nullable"] is True
        assert insp_back_0001.get_foreign_keys("buildings") == []
    finally:
        eng.dispose()

    command.upgrade(cfg, "0002")
    command.upgrade(cfg, "0003")

    eng = db_module.create_db_engine(db_url)
    try:
        insp_0003 = inspect(eng)
        tables_after_0003 = set(insp_0003.get_table_names())
        assert "alembic_version" in tables_after_0003
        assert len(tables_after_0003 - {"alembic_version"}) == 21
        assert not set(_INGESTION_TABLES) & tables_after_0003
        assert not set(_EXPENSE_BILL_INGESTION_COLUMNS) & {
            c["name"] for c in insp_0003.get_columns("expense_bills")
        }
        assert {"iban_encrypted", "iban_hmac"}.issubset({c["name"] for c in insp_0003.get_columns("buildings")})
        assert {"payout_iban_encrypted", "payout_iban_hmac"}.issubset(
            {c["name"] for c in insp_0003.get_columns("unit_owners")}
        )
    finally:
        eng.dispose()

    command.downgrade(cfg, "0002")
    eng = db_module.create_db_engine(db_url)
    try:
        insp_back_0002 = inspect(eng)
        tables_back_0002 = set(insp_back_0002.get_table_names()) - {"alembic_version"}
        assert len(tables_back_0002) == 20
        assert "iam_audit_logs" not in tables_back_0002
        assert "iban_encrypted" not in {c["name"] for c in insp_back_0002.get_columns("buildings")}
        assert "payout_iban_encrypted" not in {c["name"] for c in insp_back_0002.get_columns("unit_owners")}
    finally:
        eng.dispose()

    command.upgrade(cfg, "0003")
    command.upgrade(cfg, "0004")

    eng = db_module.create_db_engine(db_url)
    try:
        insp_0004 = inspect(eng)
        tables_after_0004 = set(insp_0004.get_table_names()) - {"alembic_version"}
        assert len(tables_after_0004) == 24
        assert "document_templates" not in tables_after_0004
        assert set(_INGESTION_TABLES).issubset(tables_after_0004)
        eb_cols = [c["name"] for c in insp_0004.get_columns("expense_bills")]
        assert eb_cols[-4:] == list(_EXPENSE_BILL_INGESTION_COLUMNS)
        eb_checks = {ck["name"] for ck in insp_0004.get_check_constraints("expense_bills")}
        assert {
            "ck_expense_bills_ingestion_source",
            "ck_expense_bills_verification_status",
            "ck_expense_bills_payer_responsibility",
            "ck_expense_bills_positive_exchange_rate",
        }.issubset(eb_checks)
        job_indexes = {idx["name"]: idx for idx in insp_0004.get_indexes("bill_ingestion_jobs")}
        assert job_indexes["ix_bill_ingestion_jobs_scope_sha256"]["column_names"] == [
            "organization_id",
            "scope_type",
            "scope_id",
            "file_sha256",
        ]
        assert not job_indexes["ix_bill_ingestion_jobs_scope_sha256"]["unique"]
        quota_uniques = {tuple(uq["column_names"]) for uq in insp_0004.get_unique_constraints("ocr_monthly_quotas")}
        assert ("organization_id", "scope_type", "scope_id", "year", "month") in quota_uniques
    finally:
        eng.dispose()

    command.downgrade(cfg, "0003")
    eng = db_module.create_db_engine(db_url)
    try:
        insp_back_0003 = inspect(eng)
        tables_back_0003 = set(insp_back_0003.get_table_names()) - {"alembic_version"}
        assert len(tables_back_0003) == 21
        assert not set(_INGESTION_TABLES) & tables_back_0003
        assert not set(_EXPENSE_BILL_INGESTION_COLUMNS) & {
            c["name"] for c in insp_back_0003.get_columns("expense_bills")
        }
        eb_checks_back = {ck["name"] for ck in insp_back_0003.get_check_constraints("expense_bills")}
        assert "ck_expense_bills_ingestion_source" not in eb_checks_back
        assert "ck_expense_bills_payer_responsibility" in eb_checks_back
    finally:
        eng.dispose()

    command.upgrade(cfg, "0004")
    command.upgrade(cfg, "0005")
    command.upgrade(cfg, "0006")
    command.upgrade(cfg, "0007")

    eng = db_module.create_db_engine(db_url)
    try:
        insp_0005 = inspect(eng)
        tables_after_0005 = set(insp_0005.get_table_names()) - {"alembic_version"}
        assert len(tables_after_0005) == 25
        assert "document_templates" in tables_after_0005
        org_cols = [c["name"] for c in insp_0005.get_columns("iam_organizations")]
        assert org_cols[-7:] == list(_ORG_SUBSCRIPTION_COLUMNS)
        assert "is_platform_admin" in {c["name"] for c in insp_0005.get_columns("iam_users")}
        org_checks = {ck["name"] for ck in insp_0005.get_check_constraints("iam_organizations")}
        assert {
            "ck_iam_organizations_subscription_status",
            "ck_iam_organizations_positive_max_buildings",
            "ck_iam_organizations_positive_max_units",
        }.issubset(org_checks)
        tpl_indexes = {idx["name"]: idx for idx in insp_0005.get_indexes("document_templates")}
        assert tpl_indexes["ix_document_templates_lookup"]["column_names"] == [
            "organization_id",
            "scope_type",
            "scope_id",
            "template_key",
            "lang",
        ]
        assert not tpl_indexes["ix_document_templates_lookup"]["unique"]
        assert "general_mills" not in {c["name"] for c in insp_0005.get_columns("apartments")}
        assert "heating_mills" not in {c["name"] for c in insp_0005.get_columns("apartments")}
        assert "elevator_mills" not in {c["name"] for c in insp_0005.get_columns("apartments")}
    finally:
        eng.dispose()

    command.downgrade(cfg, "0006")
    command.downgrade(cfg, "0005")
    eng = db_module.create_db_engine(db_url)
    try:
        insp_back_0005 = inspect(eng)
        assert {"general_mills", "heating_mills", "elevator_mills"} <= {
            c["name"] for c in insp_back_0005.get_columns("apartments")
        }
    finally:
        eng.dispose()

    command.downgrade(cfg, "0004")
    eng = db_module.create_db_engine(db_url)
    try:
        insp_back_0004 = inspect(eng)
        tables_back_0004 = set(insp_back_0004.get_table_names()) - {"alembic_version"}
        assert len(tables_back_0004) == 24
        assert "document_templates" not in tables_back_0004
        assert not set(_ORG_SUBSCRIPTION_COLUMNS) & {
            c["name"] for c in insp_back_0004.get_columns("iam_organizations")
        }
        assert "is_platform_admin" not in {c["name"] for c in insp_back_0004.get_columns("iam_users")}
    finally:
        eng.dispose()

    command.upgrade(cfg, "0005")
    command.upgrade(cfg, "0006")
    command.upgrade(cfg, "0007")
    command.upgrade(cfg, "head")
    command.check(cfg)

    # 2. Full cycle: head -> base -> head
    command.downgrade(cfg, "base")

    eng = db_module.create_db_engine(db_url)
    try:
        tables_after_down = set(inspect(eng).get_table_names())
        assert tables_after_down - {"alembic_version"} == set()
    finally:
        eng.dispose()

    command.upgrade(cfg, "head")
    command.check(cfg)

    # 3. Structural 100% parity between migrated schema and Base.metadata
    eng = db_module.create_db_engine(db_url)
    sq_dialect = sqlite.dialect()
    try:
        insp = inspect(eng)
        migrated_tables = set(insp.get_table_names()) - {"alembic_version"}
        assert len(migrated_tables) == 57
        assert migrated_tables == set(Base.metadata.tables.keys())

        for table_name, orm_table in Base.metadata.tables.items():
            db_cols = insp.get_columns(table_name)
            orm_cols = list(orm_table.columns)
            assert [c["name"] for c in db_cols] == [c.name for c in orm_cols], f"Column mismatch in {table_name}"

            for db_col, orm_col in zip(db_cols, orm_cols):
                assert db_col["nullable"] == orm_col.nullable, f"Nullability mismatch on {table_name}.{orm_col.name}"
                db_type_sql = str(db_col["type"].compile(dialect=sq_dialect))
                orm_type_sql = str(orm_col.type.compile(dialect=sq_dialect))
                assert db_type_sql == orm_type_sql, (
                    f"Type mismatch on {table_name}.{orm_col.name}: {db_type_sql} != {orm_type_sql}"
                )

            db_pk = insp.get_pk_constraint(table_name)
            orm_pk_cols = [c.name for c in orm_table.primary_key.columns]
            assert db_pk["constrained_columns"] == orm_pk_cols, f"PK mismatch in {table_name}"

            db_fks = {
                (fk["referred_table"], tuple(fk["constrained_columns"]), tuple(fk["referred_columns"]))
                for fk in insp.get_foreign_keys(table_name)
            }
            orm_fks = {
                (
                    fk.referred_table.name,
                    tuple(fk.column_keys),
                    tuple(element.column.name for element in fk.elements),
                )
                for fk in orm_table.foreign_key_constraints
            }
            assert db_fks == orm_fks, f"FK mismatch in {table_name}: {db_fks} != {orm_fks}"

            if table_name in (
                _RENT_TABLES
                | _REVIEW_TABLES
                | _SETTLEMENT_TABLES
                | _OIL_SETTLEMENT_TABLES
                | _METERING_TABLES
                | _EXPENSE_TABLES
                | _CREDIT_TABLES
                | _ADVANCE_TABLES
                | _OCCUPANCY_LINKING_TABLES
                | {
                    "lease_payers",
                    "expense_bills",
                    "payments",
                    "payment_allocations",
                    "allocation_profiles",
                }
            ):
                assert {
                    (ck["name"], ck["sqltext"]) for ck in insp.get_check_constraints(table_name)
                } == {
                    (ck.name, str(ck.sqltext)) for ck in orm_table.constraints
                    if isinstance(ck, CheckConstraint)
                }
                assert {
                    (tuple(fk["constrained_columns"]), fk["options"].get("ondelete"))
                    for fk in insp.get_foreign_keys(table_name)
                } == {(tuple(fk.column_keys), fk.ondelete) for fk in orm_table.foreign_key_constraints}

            db_uniques = {tuple(uq["column_names"]) for uq in insp.get_unique_constraints(table_name)}
            orm_uniques = {
                tuple(c.name for c in uc.columns)
                for uc in orm_table.constraints
                if isinstance(uc, UniqueConstraint)
            }
            # Column-level unique=True in SQLite can materialize either as unique constraint or unique index
            db_unique_indexes = {
                tuple(idx["column_names"])
                for idx in insp.get_indexes(table_name)
                if idx.get("unique")
            }
            assert orm_uniques.issubset(db_uniques | db_unique_indexes), (
                f"Unique constraint mismatch in {table_name}: {orm_uniques} not in {db_uniques | db_unique_indexes}"
            )

            db_indexes = {
                (idx["name"], tuple(idx["column_names"]), bool(idx.get("unique")))
                for idx in insp.get_indexes(table_name)
                if not str(idx["name"]).startswith("sqlite_autoindex_")
            }
            orm_indexes = {
                (idx.name, tuple(c.name for c in idx.columns), bool(idx.unique))
                for idx in orm_table.indexes
            }
            assert orm_indexes.issubset(db_indexes), (
                f"Index mismatch in {table_name}: {orm_indexes} not in {db_indexes}"
            )

        unit_owner_checks = {ck["name"] for ck in insp.get_check_constraints("unit_owners")}
        assert {
            "ck_unit_owners_ownership_share_pct_range",
            "ck_unit_owners_ownership_type",
            "ck_unit_owners_acquisition_reason",
            "ck_unit_owners_valid_ownership_dates",
        }.issubset(unit_owner_checks)
    finally:
        eng.dispose()


def test_alembic_cli_uses_database_url_env_override(tmp_path):
    env_db = tmp_path / "alembic_env_override.db"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{env_db.as_posix()}"

    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; "
                "sys.path = [p for p in sys.path if p not in ('', '.')]; "
                "from alembic.config import main; "
                "sys.argv = ['alembic', 'upgrade', 'head']; "
                "main()"
            ),
        ],
        cwd=str(db_module.BASE_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    eng = db_module.create_db_engine(env["DATABASE_URL"])
    try:
        tables = set(inspect(eng).get_table_names())
        assert "alembic_version" in tables
        assert len(tables - {"alembic_version"}) == 57
    finally:
        eng.dispose()


def test_iam_foreign_keys_enforcement_and_ondelete_behaviors(tmp_path):
    from datetime import date

    from alembic import command
    from alembic.config import Config

    from app.db.models import (
        Apartment,
        Building,
        IamOrganization,
        IamUser,
        Lease,
        LeasePayer,
        UnitOwner,
    )

    db_file = tmp_path / "iam_fk_enforcement.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", (db_module.BASE_DIR / "alembic").as_posix())
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    eng = db_module.create_db_engine(db_url)
    try:
        # 1. organization_id NOT NULL & FK enforcement
        with Session(eng) as session:
            session.add(Building(organization_id=999999, name="Invalid Org Building", **_BUILDING_LOCATION))
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # 2. Setup org, user, building, apartment, unit_owner, lease, lease_payer
        with Session(eng) as session:
            org = IamOrganization(name="Test Org", **_ORG_LOCATION)
            user = IamUser(email="owner@example.com")
            session.add_all([org, user])
            session.flush()

            b = Building(organization_id=org.id, name="Building A", **_BUILDING_LOCATION)
            session.add(b)
            session.flush()

            apt = Apartment(organization_id=org.id, building_id=b.id, name="A1")
            session.add(apt)
            session.flush()

            owner = UnitOwner(
                organization_id=org.id,
                apartment_id=apt.id,
                user_id=user.id,
                owner_name="Owner One",
            )
            lease = Lease(
                organization_id=org.id,
                apartment_id=apt.id,
                tenant_name="Tenant One",
                start_date=date(2026, 1, 1),
            )
            session.add_all([owner, lease])
            session.flush()

            payer = LeasePayer(
                organization_id=org.id,
                lease_id=lease.id,
                user_id=user.id,
                payer_name="Tenant One",
            )
            session.add(payer)
            session.commit()
            org_id, user_id, owner_id, payer_id = org.id, user.id, owner.id, payer.id

        # 3. ondelete="RESTRICT": deleting an organization with domain rows must fail
        with Session(eng) as session:
            org_db = session.get(IamOrganization, org_id)
            assert org_db is not None
            session.delete(org_db)
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # 4. ondelete="SET NULL": deleting a user nulls out unit_owners.user_id & lease_payers.user_id
        with Session(eng) as session:
            user_db = session.get(IamUser, user_id)
            assert user_db is not None
            session.delete(user_db)
            session.commit()

        with Session(eng) as session:
            owner_db = session.get(UnitOwner, owner_id)
            payer_db = session.get(LeasePayer, payer_id)
            assert owner_db is not None and owner_db.user_id is None
            assert payer_db is not None and payer_db.user_id is None
    finally:
        eng.dispose()


def test_iam_audit_log_append_only_immutability_guards(tmp_path):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import delete as sa_delete
    from sqlalchemy import update as sa_update

    from app.db.models import AuditLogImmutableError, IamAuditLog, IamOrganization, IamUser

    db_file = tmp_path / "audit_immutability.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", (db_module.BASE_DIR / "alembic").as_posix())
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    eng = db_module.create_db_engine(db_url)
    try:
        with Session(eng) as session:
            org = IamOrganization(name="Audit Org", **_ORG_LOCATION)
            user = IamUser(email="auditor@example.com")
            session.add_all([org, user])
            session.flush()

            entry = IamAuditLog(
                organization_id=org.id,
                actor_user_id=user.id,
                ip_address="192.168.1.10",
                action="break_glass_access",
                entity_type="building",
                entity_uuid=str(uuid.uuid4()),
                new_value_json={"status": "active"},
            )
            session.add(entry)
            session.commit()
            entry_id = entry.id

        # 1. Instance UPDATE is blocked
        with Session(eng) as session:
            row = session.get(IamAuditLog, entry_id)
            assert row is not None
            row.action = "tampered_action"
            with pytest.raises(AuditLogImmutableError):
                session.commit()
            session.rollback()

        # 2. Instance DELETE is blocked
        with Session(eng) as session:
            row = session.get(IamAuditLog, entry_id)
            assert row is not None
            session.delete(row)
            with pytest.raises(AuditLogImmutableError):
                session.commit()
            session.rollback()

        # 3. Bulk ORM UPDATE and DELETE are blocked
        with Session(eng) as session:
            with pytest.raises(AuditLogImmutableError):
                session.execute(
                    sa_update(IamAuditLog)
                    .where(IamAuditLog.id == entry_id)
                    .values(action="bulk_tampered")
                )
            session.rollback()

            with pytest.raises(AuditLogImmutableError):
                session.execute(sa_delete(IamAuditLog).where(IamAuditLog.id == entry_id))
            session.rollback()

        # 4. Original record remains intact
        with Session(eng) as session:
            row = session.get(IamAuditLog, entry_id)
            assert row is not None
            assert row.action == "break_glass_access"
            assert row.new_value_json == {"status": "active"}
    finally:
        eng.dispose()


def test_bill_ingestion_models_constraints_defaults_and_ondelete(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import (
        BillIngestionJob,
        Building,
        ExpenseBill,
        IamOrganization,
        IamUser,
        OcrMonthlyQuota,
        UtilitySupplyAccount,
    )

    db_file = tmp_path / "ingestion_core.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", (db_module.BASE_DIR / "alembic").as_posix())
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    sha = "a" * 64
    eng = db_module.create_db_engine(db_url)
    try:
        with Session(eng) as session:
            org = IamOrganization(name="Ingestion Org", **_ORG_LOCATION)
            user = IamUser(email="uploader@example.com")
            session.add_all([org, user])
            session.flush()
            building = Building(organization_id=org.id, name="Ingestion Building", **_BUILDING_LOCATION)
            session.add(building)
            session.flush()

            # 1. ExpenseBill ingestion defaults (manual / verified) & RF code persistence
            bill = ExpenseBill(
                organization_id=org.id,
                building_id=building.id,
                title="ΔΕΗ Κοινόχρηστα",
                billing_year=2026,
                billing_month=12,
                amount_base=Decimal("120.50"),
                contract_number="123456789012",
                payment_reference_code="RF18539007547034",
            )
            session.add(bill)
            session.flush()
            assert bill.ingestion_source == "manual"
            assert bill.verification_status == "verified"

            # 2. Defaults on supply accounts, quotas & jobs
            account = UtilitySupplyAccount(
                organization_id=org.id,
                scope_type="building",
                scope_id=building.id,
                provider_code="gr_dei_common",
                identifier_config_enc="gAAAA-encrypted",
                notify_user_id=user.id,
            )
            quota = OcrMonthlyQuota(
                organization_id=org.id,
                scope_type="building",
                scope_id=building.id,
                year=2026,
                month=12,
                limit_count=25,
            )
            job = BillIngestionJob(
                organization_id=org.id,
                scope_type="building",
                scope_id=building.id,
                source_type="camera_ocr",
                file_sha256=sha,
                linked_expense_bill_id=bill.id,
                created_by_user_id=user.id,
            )
            session.add_all([account, quota, job])
            session.commit()

            assert account.polling_interval_hours == 24
            assert account.last_status == "ok"
            assert account.consecutive_failures == 0
            assert account.polling_enabled is True
            assert quota.used_count == 0
            assert job.status == "pending_review"
            assert job.parser_tier == "deterministic"
            assert job.extracted_payload_json == {}
            assert job.validation_warnings_json == []
            org_id, building_id, bill_id, user_id = org.id, building.id, bill.id, user.id
            job_id, account_id = job.id, account.id

        # 3. Composite SHA-256 index is NOT unique (retry after failed/discarded allowed)
        with Session(eng) as session:
            session.add(
                BillIngestionJob(
                    organization_id=org_id,
                    scope_type="building",
                    scope_id=building_id,
                    source_type="camera_ocr",
                    file_sha256=sha,
                    status="failed",
                )
            )
            session.commit()

        # 4. CHECK & UNIQUE constraint violations
        invalid_rows = [
            ExpenseBill(
                organization_id=org_id,
                building_id=building_id,
                title="Bad source",
                billing_year=2026,
                billing_month=12,
                amount_base=Decimal("1"),
                ingestion_source="fax",
            ),
            ExpenseBill(
                organization_id=org_id,
                building_id=building_id,
                title="Bad verification",
                billing_year=2026,
                billing_month=12,
                amount_base=Decimal("1"),
                verification_status="maybe",
            ),
            UtilitySupplyAccount(
                organization_id=org_id,
                scope_type="building",
                scope_id=building_id,
                provider_code="gr_eydap_common",
                polling_interval_hours=12,
            ),
            UtilitySupplyAccount(
                organization_id=org_id,
                scope_type="lease",
                scope_id=building_id,
                provider_code="gr_eydap_common",
            ),
            UtilitySupplyAccount(
                organization_id=org_id,
                scope_type="building",
                scope_id=building_id,
                provider_code="gr_eydap_common",
                last_status="unknown",
            ),
            OcrMonthlyQuota(
                organization_id=org_id,
                scope_type="building",
                scope_id=building_id,
                year=2026,
                month=12,
                limit_count=25,
            ),
            OcrMonthlyQuota(
                organization_id=org_id,
                scope_type="apartment",
                scope_id=1,
                year=2026,
                month=13,
                limit_count=15,
            ),
            OcrMonthlyQuota(
                organization_id=org_id,
                scope_type="apartment",
                scope_id=1,
                year=2026,
                month=11,
                used_count=-1,
                limit_count=15,
            ),
            BillIngestionJob(
                organization_id=org_id,
                scope_type="building",
                scope_id=building_id,
                source_type="camera_ocr",
                file_sha256="short",
            ),
            BillIngestionJob(
                organization_id=org_id,
                scope_type="building",
                scope_id=building_id,
                source_type="carrier_pigeon",
                file_sha256=sha,
            ),
            BillIngestionJob(
                organization_id=org_id,
                scope_type="building",
                scope_id=building_id,
                source_type="email_inbox",
                file_sha256=sha,
                status="archived",
            ),
            BillIngestionJob(
                organization_id=org_id,
                scope_type="building",
                scope_id=building_id,
                source_type="email_inbox",
                file_sha256=sha,
                parser_tier="magic",
            ),
            BillIngestionJob(
                organization_id=999999,
                scope_type="building",
                scope_id=building_id,
                source_type="email_inbox",
                file_sha256=sha,
            ),
        ]
        for row in invalid_rows:
            with Session(eng) as session:
                session.add(row)
                with pytest.raises(IntegrityError):
                    session.commit()
                session.rollback()

        # 5. ON DELETE SET NULL for linked_expense_bill_id / created_by_user_id / notify_user_id
        with Session(eng) as session:
            session.delete(session.get(ExpenseBill, bill_id))
            session.delete(session.get(IamUser, user_id))
            session.commit()

        with Session(eng) as session:
            job_db = session.get(BillIngestionJob, job_id)
            assert job_db.linked_expense_bill_id is None
            assert job_db.created_by_user_id is None
            assert session.get(UtilitySupplyAccount, account_id).notify_user_id is None

        # 6. organization_id RESTRICT protects ingestion rows
        with Session(eng) as session:
            session.execute(text("DELETE FROM buildings"))
            session.execute(text("DELETE FROM expense_bills"))
            with pytest.raises(IntegrityError):
                session.execute(text("DELETE FROM iam_organizations WHERE id = :id"), {"id": org_id})
            session.rollback()
    finally:
        eng.dispose()


def test_migration_0005_org_admin_templates_and_subscriptions(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import DocumentTemplate, IamOrganization, IamUser, IamUserRole

    db_file = tmp_path / "migration_0005.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", (db_module.BASE_DIR / "alembic").as_posix())
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    athens_tz = timezone(timedelta(hours=3))
    trial_dt = datetime(2027, 1, 15, 12, 0, 0, tzinfo=athens_tz)
    grace_dt = datetime(2027, 1, 25, 12, 0, 0, tzinfo=athens_tz)
    period_dt = datetime(2027, 2, 15, 12, 0, 0, tzinfo=athens_tz)

    eng = db_module.create_db_engine(db_url)
    try:
        with Session(eng) as session:
            org = IamOrganization(name="Default Sub Org", **_ORG_LOCATION)
            saas_org = IamOrganization(
                name="SaaS Trial Org",
                **_ORG_LOCATION,
                subscription_status="trialing",
                trial_ends_at=trial_dt,
                grace_ends_at=grace_dt,
                current_period_ends_at=period_dt,
                max_buildings=5,
                max_units=50,
                billing_customer_id="cus_test_12345",
            )
            admin_user = IamUser(email="platform@example.com", is_platform_admin=True)
            regular_user = IamUser(email="regular@example.com")
            session.add_all([org, saas_org, admin_user, regular_user])
            session.flush()

            org_admin_role = IamUserRole(
                organization_id=org.id,
                user_id=admin_user.id,
                scope_type="organization",
                role="org_admin",
            )
            tpl_org = DocumentTemplate(
                organization_id=org.id,
                scope_type="organization",
                scope_id=None,
                template_key="receipt",
                lang="el",
                custom_title="Απόδειξη Είσπραξης",
                custom_body="<p>Ευχαριστούμε {{tenant_name}}</p>",
                custom_css="body { font-size: 12pt; }",
                updated_by_user_id=admin_user.id,
            )
            tpl_building = DocumentTemplate(
                organization_id=org.id,
                scope_type="building",
                scope_id=42,
                template_key="notice",
                lang="en",
                custom_title="Common Charges Notice",
            )
            tpl_owner = DocumentTemplate(
                organization_id=saas_org.id,
                scope_type="owner",
                scope_id=regular_user.id,
                template_key="receipt",
                lang="el",
            )
            session.add_all([org_admin_role, tpl_org, tpl_building, tpl_owner])
            session.commit()

            org_id, saas_org_id = org.id, saas_org.id
            admin_user_id = admin_user.id
            tpl_org_id, tpl_owner_id = tpl_org.id, tpl_owner.id

        with Session(eng) as session:
            org_db = session.get(IamOrganization, org_id)
            assert org_db is not None
            assert org_db.subscription_status == "active"
            assert org_db.trial_ends_at is None
            assert org_db.grace_ends_at is None
            assert org_db.current_period_ends_at is None
            assert org_db.max_buildings is None
            assert org_db.max_units is None
            assert org_db.billing_customer_id is None

            saas_db = session.get(IamOrganization, saas_org_id)
            assert saas_db is not None
            assert saas_db.subscription_status == "trialing"
            assert saas_db.trial_ends_at == datetime(2027, 1, 15, 9, 0, 0, tzinfo=timezone.utc)
            assert saas_db.grace_ends_at == datetime(2027, 1, 25, 9, 0, 0, tzinfo=timezone.utc)
            assert saas_db.current_period_ends_at == datetime(2027, 2, 15, 9, 0, 0, tzinfo=timezone.utc)
            assert saas_db.max_buildings == 5
            assert saas_db.max_units == 50
            assert saas_db.billing_customer_id == "cus_test_12345"

            admin_db = session.get(IamUser, admin_user_id)
            assert admin_db is not None and admin_db.is_platform_admin is True
            regular_db = session.scalars(select(IamUser).where(IamUser.email == "regular@example.com")).one()
            assert regular_db.is_platform_admin is False

            role_db = session.scalars(select(IamUserRole).where(IamUserRole.role == "org_admin")).one()
            assert role_db.organization_id == org_id

            tpl_db = session.get(DocumentTemplate, tpl_org_id)
            assert tpl_db is not None
            assert uuid.UUID(tpl_db.public_uuid)
            assert tpl_db.created_at.tzinfo == timezone.utc
            assert tpl_db.updated_at.tzinfo == timezone.utc
            assert tpl_db.updated_by_user_id == admin_user_id

        # CheckConstraint violations
        invalid_rows = [
            IamOrganization(name="Bad Status Org", subscription_status="cancelled", **_ORG_LOCATION),
            IamOrganization(name="Zero Buildings Org", max_buildings=0, **_ORG_LOCATION),
            IamOrganization(name="Negative Units Org", max_units=-5, **_ORG_LOCATION),
            IamUserRole(
                organization_id=org_id,
                user_id=admin_user_id,
                scope_type="organization",
                role="super_root",
            ),
            DocumentTemplate(
                organization_id=org_id,
                scope_type="lease",
                template_key="receipt",
            ),
            DocumentTemplate(
                organization_id=org_id,
                scope_type="organization",
                template_key="invoice",
            ),
        ]
        for row in invalid_rows:
            with Session(eng) as session:
                session.add(row)
                with pytest.raises(IntegrityError):
                    session.commit()
                session.rollback()

        # ON DELETE SET NULL for updated_by_user_id
        with Session(eng) as session:
            session.delete(session.get(IamUser, admin_user_id))
            session.commit()

        with Session(eng) as session:
            tpl_db = session.get(DocumentTemplate, tpl_org_id)
            assert tpl_db is not None
            assert tpl_db.updated_by_user_id is None

        # ON DELETE CASCADE for organization_id on document_templates
        with Session(eng) as session:
            session.delete(session.get(IamOrganization, saas_org_id))
            session.commit()

        with Session(eng) as session:
            assert session.get(DocumentTemplate, tpl_owner_id) is None
    finally:
        eng.dispose()


@pytest.mark.parametrize("schema", ["orm", "head"])
def test_0015_oil_tank_settlements_models_metadata_and_constraints(tmp_path, schema):
    from alembic import command
    from alembic.config import Config

    import app.db.models as models
    from app.database import Base
    from app.db.models import (
        AllocationProfile,
        ExpenseAllocation,
        ExpenseBill,
        IamUser,
        Lease,
        LeasePayer,
        OilPurchase,
        OilPurchaseAllocation,
        OilTankBalance,
        OilTankSettlement,
        OilTankSettlementPayer,
        Payment,
        PaymentAllocation,
        ReserveFundEntry,
        UnitOwner,
    )

    new_models = {
        OilPurchaseAllocation: "oil_purchase_allocations",
        OilTankSettlement: "oil_tank_settlements",
        OilTankSettlementPayer: "oil_tank_settlement_payers",
        ReserveFundEntry: "reserve_fund_entries",
        ExpenseAllocation: "expense_allocations",
    }
    assert set(new_models.values()) == _OIL_SETTLEMENT_TABLES
    for model, table_name in new_models.items():
        table = Base.metadata.tables[table_name]
        assert model.__table__ is table
        assert model.__name__ in models.__all__
        for dialect in (sqlite.dialect(), postgresql.dialect()):
            assert f"CREATE TABLE {table_name}" in str(CreateTable(table).compile(dialect=dialect))

    url = f"sqlite:///{(tmp_path / 'oil_settlements.db').as_posix()}"
    engine = db_module.create_db_engine(url)
    try:
        if schema == "orm":
            Base.metadata.create_all(engine)
        else:
            cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
            cfg.set_main_option("sqlalchemy.url", url)
            command.upgrade(cfg, schema)

        now = datetime(2026, 11, 15, 10, 30, tzinfo=timezone(timedelta(hours=2)))
        with warnings.catch_warnings():
            warnings.simplefilter("error", SAWarning)
            with Session(engine) as session:
                scope = _payment_scope(session, "Oil Org")
                other = _payment_scope(session, "Other Oil Org")
                org_id = scope["organization_id"]
                building_id = scope["building_id"]
                apt_id = scope["apartment_id"]

                user = IamUser(email="oil-admin@example.com")
                profile = AllocationProfile(
                    organization_id=org_id, building_id=building_id, name="Θέρμανση", code="heating"
                )
                session.add(profile)
                session.flush()
                profile_id = profile.id
                owner = UnitOwner(organization_id=org_id, apartment_id=apt_id, owner_name="Owner A")
                lease = Lease(
                    organization_id=org_id, apartment_id=apt_id, tenant_name="Tenant A",
                    start_date=date(2026, 1, 1), monthly_rent=Decimal("600.00"),
                )
                other_lease = Lease(
                    organization_id=other["organization_id"], apartment_id=other["apartment_id"],
                    tenant_name="Other Tenant", start_date=date(2026, 1, 1), monthly_rent=Decimal("500.00"),
                )
                session.add_all([user, owner, lease, other_lease])
                session.flush()

                payer_1 = LeasePayer(
                    organization_id=org_id, lease_id=lease.id, payer_name="Roommate 1", split_value=Decimal("50"),
                )
                payer_2 = LeasePayer(
                    organization_id=org_id, lease_id=lease.id, payer_name="Roommate 2", split_value=Decimal("50"),
                )
                other_payer = LeasePayer(
                    organization_id=other["organization_id"], lease_id=other_lease.id, payer_name="Other Payer",
                )
                purchase = OilPurchase(
                    organization_id=org_id, building_id=building_id, purchase_date=date(2026, 10, 1),
                    liters=Decimal("1000.00"), price_per_liter=Decimal("1.3000"), total_cost=Decimal("1300.00"),
                )
                tank_bal = OilTankBalance(
                    organization_id=org_id, building_id=building_id, measured_at=now,
                    level_cm=Decimal("50.00"), liters=Decimal("1000.00"), unit_price=Decimal("1.3000"),
                    estimated_value=Decimal("1300.00"), measurement_type="move_out",
                    apartment_id=apt_id, lease_id=lease.id, reference_purchase=purchase,
                )
                other_bal = OilTankBalance(
                    organization_id=other["organization_id"], building_id=other["building_id"],
                    measured_at=now, liters=Decimal("100.00"), estimated_value=Decimal("120.00"),
                )
                session.add_all([payer_1, payer_2, other_payer, purchase, tank_bal, other_bal])
                session.flush()

                oil_bill = ExpenseBill(
                    organization_id=org_id, building_id=building_id, apartment_id=apt_id,
                    lease_id=lease.id, title="Πετρέλαιο 10/2026",
                    payer_responsibility="tenant", collection_mode="standalone",
                    billing_year=2026, billing_month=10, amount_base=Decimal("325.00"),
                    entry_direction="charge", origin_type="oil_purchase", manual_override=False,
                )
                refund_bill = ExpenseBill(
                    organization_id=org_id, building_id=building_id, apartment_id=apt_id,
                    lease_id=lease.id, title="Επιστροφή Move-Out",
                    payer_responsibility="tenant", collection_mode="standalone",
                    billing_year=2026, billing_month=11, amount_base=Decimal("180.00"),
                    entry_direction="refund", origin_type="oil_move_out",
                )
                session.add_all([oil_bill, refund_bill])
                session.flush()

                purchase_alloc = OilPurchaseAllocation(
                    organization_id=org_id, oil_purchase_id=purchase.id, apartment_id=apt_id,
                    lease_id=lease.id, allocation_profile_id=profile_id, expense_bill_id=oil_bill.id,
                    payer_responsibility="tenant", share_pct=Decimal("25.0000"),
                    allocated_liters=Decimal("250.00"), allocated_amount=Decimal("325.00"),
                )
                exp_alloc_1 = ExpenseAllocation(
                    organization_id=org_id, building_id=building_id, expense_bill_id=oil_bill.id,
                    apartment_id=apt_id, collection_mode="standalone",
                    lease_id=lease.id, lease_payer_id=payer_1.id, payer_responsibility="tenant",
                    payer_name="Roommate 1", share_pct=Decimal("50.0000"), currency="EUR",
                    amount_due=Decimal("162.50"),
                )
                exp_alloc_2 = ExpenseAllocation(
                    organization_id=org_id, building_id=building_id, expense_bill_id=oil_bill.id,
                    apartment_id=apt_id, collection_mode="standalone",
                    lease_id=lease.id, lease_payer_id=payer_2.id, payer_responsibility="tenant",
                    payer_name="Roommate 2", share_pct=Decimal("50.0000"), currency="EUR",
                    amount_due=Decimal("162.50"),
                )
                owner_alloc = ExpenseAllocation(
                    organization_id=org_id, building_id=building_id, expense_bill_id=refund_bill.id,
                    apartment_id=apt_id, collection_mode="standalone",
                    unit_owner_id=owner.id, payer_responsibility="owner", payer_name="Owner A",
                    share_pct=Decimal("100.0000"), currency="EUR", amount_due=Decimal("180.00"),
                )
                settlement = OilTankSettlement(
                    organization_id=org_id, building_id=building_id, apartment_id=apt_id,
                    lease_id=lease.id, oil_tank_balance_id=tank_bal.id, expense_bill_id=refund_bill.id,
                    settlement_type="move_out", settlement_date=date(2026, 11, 15), currency="EUR",
                    valuation_method="fifo_layers", remaining_liters=Decimal("1000.00"),
                    effective_unit_price=Decimal("1.3000"), tank_total_value=Decimal("1300.00"),
                    share_pct=Decimal("25.0000"), gross_amount=Decimal("325.00"),
                    offset_amount=Decimal("145.00"), net_amount=Decimal("180.00"),
                    valuation_snapshot={"layers": [{"purchase_id": purchase.id, "liters": "1000.00"}]},
                    created_by_user_id=user.id,
                )
                session.add_all([purchase_alloc, exp_alloc_1, exp_alloc_2, owner_alloc, settlement])
                session.flush()

                sp_1 = OilTankSettlementPayer(
                    organization_id=org_id, settlement_id=settlement.id, lease_payer_id=payer_1.id,
                    payer_name="Roommate 1", split_pct=Decimal("50.0000"),
                    gross_amount=Decimal("162.50"), offset_amount=Decimal("145.00"), net_amount=Decimal("17.50"),
                    offset_details=[{"expense_allocation_id": exp_alloc_1.id, "amount": "145.00"}],
                )
                payment = Payment(
                    organization_id=org_id, building_id=building_id, apartment_id=apt_id,
                    lease_id=lease.id, lease_payer_id=payer_1.id, payment_date=date(2026, 10, 10),
                    payment_domain="private_bill", amount_base=Decimal("162.50"),
                )
                common_payment = Payment(
                    organization_id=org_id, building_id=building_id, apartment_id=apt_id,
                    lease_id=lease.id, lease_payer_id=payer_1.id, payment_date=date(2026, 10, 11),
                    payment_domain="common_charges", amount_base=Decimal("20.00"),
                )
                session.add_all([sp_1, payment, common_payment])
                session.flush()

                pay_alloc = PaymentAllocation(
                    organization_id=org_id, payment_id=payment.id, payment_domain="private_bill",
                    target_type="specific_bill", expense_bill_id=oil_bill.id,
                    expense_allocation_id=exp_alloc_1.id, lease_payer_id=payer_1.id,
                    allocated_amount=Decimal("162.50"),
                )
                rf_withdrawal = ReserveFundEntry(
                    organization_id=org_id, building_id=building_id, apartment_id=apt_id,
                    lease_id=lease.id, lease_payer_id=payer_1.id, oil_tank_settlement_id=settlement.id,
                    entry_date=date(2026, 11, 15), entry_type="withdrawal", party_type="tenant",
                    source_type="oil_move_out", currency="EUR", amount=Decimal("325.00"),
                    description="Move-Out gross refund", created_by_user_id=user.id,
                )
                rf_offset = ReserveFundEntry(
                    organization_id=org_id, building_id=building_id, apartment_id=apt_id,
                    lease_id=lease.id, lease_payer_id=payer_1.id, oil_tank_settlement_id=settlement.id,
                    entry_date=date(2026, 11, 15), entry_type="offset_recovery", party_type="tenant",
                    source_type="oil_move_out_offset", currency="EUR", amount=Decimal("145.00"),
                    description="Move-Out offset recovery", created_by_user_id=user.id,
                )
                rf_contrib = ReserveFundEntry(
                    organization_id=org_id, building_id=building_id, apartment_id=apt_id,
                    lease_id=lease.id, lease_payer_id=payer_1.id, payment_id=payment.id,
                    entry_date=date(2026, 10, 10), entry_type="contribution", party_type="tenant",
                    source_type="oil_move_in", currency="EUR", amount=Decimal("162.50"),
                    description="Move-In payment contribution",
                )
                session.add_all([pay_alloc, rf_withdrawal, rf_offset, rf_contrib])
                session.commit()

                # Verify round-trip values and UTC timestamps
                assert purchase_alloc.share_pct == Decimal("25.0000")
                assert purchase_alloc.created_at.tzinfo == timezone.utc
                assert settlement.offset_amount == Decimal("145.0000")
                assert settlement.manual_override is False
                assert pay_alloc.expense_allocation is exp_alloc_1
                assert oil_bill.entry_direction == "charge"
                assert oil_bill.origin_type == "oil_purchase"
                assert refund_bill.entry_direction == "refund"

                # CHECK & composite FK constraint rejections
                invalid_ops = [
                    # Invalid ExpenseBill direction & origin
                    (ExpenseBill(
                        organization_id=org_id, building_id=building_id, title="Bad dir",
                        billing_year=2026, billing_month=10, amount_base=Decimal("10"), entry_direction="credit",
                    ), "ck_expense_bills_entry_direction"),
                    (ExpenseBill(
                        organization_id=org_id, building_id=building_id, title="Bad origin",
                        billing_year=2026, billing_month=10, amount_base=Decimal("10"), origin_type="unknown",
                    ), "ck_expense_bills_origin_type"),
                    # Move-in with non-zero offset
                    (OilTankSettlement(
                        organization_id=org_id, building_id=building_id, apartment_id=apt_id,
                        lease_id=lease.id, oil_tank_balance_id=tank_bal.id,
                        settlement_type="move_in", settlement_date=date(2026, 11, 15),
                        remaining_liters=Decimal("100"), share_pct=Decimal("25"),
                        gross_amount=Decimal("100"), offset_amount=Decimal("10"), net_amount=Decimal("90"),
                    ), "ck_oil_tank_settlements_offset_bounds"),
                    # Move-out with offset > gross
                    (OilTankSettlement(
                        organization_id=org_id, building_id=building_id, apartment_id=apt_id,
                        lease_id=lease.id, oil_tank_balance_id=tank_bal.id,
                        settlement_type="move_out", settlement_date=date(2026, 11, 15),
                        remaining_liters=Decimal("100"), share_pct=Decimal("25"),
                        gross_amount=Decimal("100"), offset_amount=Decimal("101"), net_amount=Decimal("0"),
                    ), "ck_oil_tank_settlements_offset_bounds"),
                    # Cross-org oil_tank_balance_id on OilTankSettlement
                    (OilTankSettlement(
                        organization_id=org_id, building_id=building_id, apartment_id=apt_id,
                        lease_id=lease.id, oil_tank_balance_id=other_bal.id,
                        settlement_type="move_in", settlement_date=date(2026, 11, 15),
                        remaining_liters=Decimal("100"), share_pct=Decimal("25"),
                        gross_amount=Decimal("100"), offset_amount=Decimal("0"), net_amount=Decimal("100"),
                    ), "FOREIGN KEY constraint failed"),
                    # Duplicate settlement payer
                    (OilTankSettlementPayer(
                        organization_id=org_id, settlement_id=settlement.id, lease_payer_id=payer_1.id,
                        payer_name="Dup", split_pct=Decimal("50"), gross_amount=Decimal("10"),
                    ), "UNIQUE constraint failed"),
                    # Cross-org lease_payer on settlement payer
                    (OilTankSettlementPayer(
                        organization_id=org_id, settlement_id=settlement.id, lease_payer_id=other_payer.id,
                        payer_name="Cross Org", split_pct=Decimal("50"), gross_amount=Decimal("10"),
                    ), "FOREIGN KEY constraint failed"),
                    # ReserveFundEntry non-positive amount & invalid entry_type
                    (ReserveFundEntry(
                        organization_id=org_id, building_id=building_id, entry_date=date(2026, 11, 15),
                        entry_type="contribution", amount=Decimal("0"),
                    ), "ck_reserve_fund_entries_positive_amount"),
                    (ReserveFundEntry(
                        organization_id=org_id, building_id=building_id, entry_date=date(2026, 11, 15),
                        entry_type="bonus", amount=Decimal("10"),
                    ), "ck_reserve_fund_entries_entry_type"),
                    # ExpenseAllocation mismatched responsibility/target
                    (ExpenseAllocation(
                        organization_id=org_id, building_id=building_id, expense_bill_id=oil_bill.id,
                        apartment_id=apt_id, collection_mode="standalone",
                        unit_owner_id=owner.id, payer_responsibility="tenant",
                        payer_name="Bad", share_pct=Decimal("10"), amount_due=Decimal("10"),
                    ), "ck_expense_allocations_responsibility_target"),
                    # PaymentAllocation targeting an ExpenseAllocation belonging to a different bill
                    (PaymentAllocation(
                        organization_id=org_id, payment_id=payment.id, payment_domain="private_bill",
                        target_type="specific_bill", expense_bill_id=refund_bill.id,
                        expense_allocation_id=exp_alloc_1.id, allocated_amount=Decimal("10"),
                    ), "FOREIGN KEY constraint failed"),
                    # PaymentAllocation with expense_allocation_id on non-specific_bill target
                    (PaymentAllocation(
                        organization_id=org_id, payment_id=common_payment.id, payment_domain="common_charges",
                        target_type="oil", expense_allocation_id=exp_alloc_1.id,
                        allocated_amount=Decimal("10"),
                    ), "ck_payment_allocations_single_allocation_target"),
                ]
                for bad_row, pattern in invalid_ops:
                    with pytest.raises(IntegrityError, match=pattern), session.begin_nested():
                        session.add(bad_row)
                        session.flush()

                # ON DELETE RESTRICT checks
                for protected in (exp_alloc_1, tank_bal, settlement, payment, payer_1):
                    with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"), session.begin_nested():
                        session.delete(protected)
                        session.flush()

                # ON DELETE SET NULL on ExpenseBill.lease_id
                disposable_lease = Lease(
                    organization_id=org_id, apartment_id=apt_id, tenant_name="Temp",
                    start_date=date(2027, 1, 1),
                )
                session.add(disposable_lease)
                session.flush()
                disposable_bill = ExpenseBill(
                    organization_id=org_id, building_id=building_id, apartment_id=apt_id,
                    lease_id=disposable_lease.id, title="Temp bill", billing_year=2027,
                    billing_month=1, amount_base=Decimal("50.00"),
                )
                session.add(disposable_bill)
                session.commit()
                disposable_bill_id = disposable_bill.id

                session.delete(disposable_lease)
                session.commit()
                session.expire_all()
                assert session.get(ExpenseBill, disposable_bill_id).lease_id is None
    finally:
        engine.dispose()


def test_0015_preserves_existing_ledger_and_guards_downgrade(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import (
        ExpenseAllocation,
        ExpenseBill,
        Lease,
        LeasePayer,
        OilPurchase,
        OilPurchaseAllocation,
        OilTankBalance,
        OilTankSettlement,
        OilTankSettlementPayer,
        Payment,
        PaymentAllocation,
        ReserveFundEntry,
    )

    url = f"sqlite:///{(tmp_path / 'oil_0015_cycle.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    previous, revision = "0014_rent_settlement", "0015_oil_tank_settlements"
    command.upgrade(cfg, previous)
    engine = db_module.create_db_engine(url)

    def snapshot_schema():
        insp = inspect(engine)
        return {
            table: (
                [c["name"] for c in insp.get_columns(table)],
                {idx["name"]: idx for idx in insp.get_indexes(table)},
                {ck["name"]: ck for ck in insp.get_check_constraints(table)},
                {fk["name"]: fk for fk in insp.get_foreign_keys(table)},
            )
            for table in (
                "expense_bills", "payment_allocations", "buildings", "apartments",
                "unit_owners", "leases", "lease_payers", "oil_purchases", "oil_tank_balances", "payments",
            )
        }

    try:
        before = snapshot_schema()
        now = datetime(2026, 6, 1)
        metadata = MetaData()
        expense_bills_t = Table("expense_bills", metadata, autoload_with=engine)
        payments_t = Table("payments", metadata, autoload_with=engine)
        payment_allocs_t = Table("payment_allocations", metadata, autoload_with=engine)

        with Session(engine) as session:
            scope = _payment_scope(session, "Pre-0015 Org")
            bill_id = session.execute(expense_bills_t.insert().values(
                public_uuid=str(uuid.uuid4()), organization_id=scope["organization_id"],
                building_id=scope["building_id"], apartment_id=scope["apartment_id"],
                title="Existing bill", category="general", payer_responsibility="tenant",
                include_in_monthly_sheet=False, track_settlement=True,
                billing_year=2026, billing_month=6, currency_original="EUR",
                exchange_rate_to_base=Decimal("1.000000"), base_currency="EUR",
                amount_base=Decimal("40.00"), created_at=now, updated_at=now,
                ingestion_source="manual", verification_status="verified",
            )).inserted_primary_key[0]
            payment_id = session.execute(payments_t.insert().values(
                public_uuid=str(uuid.uuid4()), **scope, payer_type="tenant",
                payment_date=now.date(), payment_method="cash", currency_original="EUR",
                exchange_rate_to_base=Decimal("1.000000"), base_currency="EUR",
                amount_base=Decimal("40.00"), withholding_tax_amount=Decimal("0.00"),
                verification_status="verified", created_at=now, updated_at=now,
                payment_domain="private_bill", idempotency_operation="create",
            )).inserted_primary_key[0]
            pa_id = session.execute(payment_allocs_t.insert().values(
                public_uuid=str(uuid.uuid4()), organization_id=scope["organization_id"],
                payment_id=payment_id, target_type="specific_bill", expense_bill_id=bill_id,
                allocated_amount=Decimal("40.00"), created_at=now, payment_domain="private_bill",
            )).inserted_primary_key[0]
            session.commit()

        # Upgrade preserves existing rows with clean defaults
        command.upgrade(cfg, revision)
        assert _OIL_SETTLEMENT_TABLES <= set(inspect(engine).get_table_names())
        eb_0015 = Table("expense_bills", MetaData(), autoload_with=engine)
        ea_0015 = Table("expense_allocations", MetaData(), autoload_with=engine)
        pa_0015 = Table("payment_allocations", MetaData(), autoload_with=engine)
        with Session(engine) as session:
            bill_row = session.execute(select(eb_0015).where(eb_0015.c.id == bill_id)).mappings().one()
            assert bill_row["lease_id"] is None
            assert bill_row["entry_direction"] == "charge"
            assert bill_row["origin_type"] == "manual"
            assert bill_row["manual_override"] is False
            pa_row = session.execute(select(pa_0015).where(pa_0015.c.id == pa_id)).mappings().one()
            assert pa_row["expense_allocation_id"] is None

        # Downgrade works when no 0015 data is populated and restores exact schema
        command.downgrade(cfg, previous)
        assert _OIL_SETTLEMENT_TABLES.isdisjoint(inspect(engine).get_table_names())
        assert snapshot_schema() == before

        # Re-upgrade and verify downgrade guards
        command.upgrade(cfg, revision)
        with Session(engine) as session:
            session.execute(eb_0015.update().where(eb_0015.c.id == bill_id).values(origin_type="oil_move_in"))
            session.commit()
        with pytest.raises(RuntimeError, match="expense_bills using 0015 fields"):
            command.downgrade(cfg, previous)

        with Session(engine) as session:
            session.execute(eb_0015.update().where(eb_0015.c.id == bill_id).values(origin_type="manual"))
            lease = Lease(
                organization_id=scope["organization_id"], apartment_id=scope["apartment_id"],
                tenant_name="T", start_date=date(2026, 1, 1),
            )
            session.add(lease)
            session.flush()
            payer = LeasePayer(organization_id=scope["organization_id"], lease_id=lease.id, payer_name="T")
            op_0015 = Table("oil_purchases", MetaData(), autoload_with=engine)
            purchase_id = session.execute(op_0015.insert().values(
                public_uuid=str(uuid.uuid4()),
                organization_id=scope["organization_id"],
                building_id=scope["building_id"],
                purchase_date=date(2026, 5, 1),
                liters=Decimal("100"),
                price_per_liter=Decimal("1.2"),
                total_cost=Decimal("120"),
                created_at=now,
                updated_at=now,
            )).inserted_primary_key[0]
            otb_0015 = Table("oil_tank_balances", MetaData(), autoload_with=engine)
            tank_bal_id = session.execute(otb_0015.insert().values(
                public_uuid=str(uuid.uuid4()),
                organization_id=scope["organization_id"],
                building_id=scope["building_id"],
                measured_at=datetime(2026, 6, 1),
                liters=Decimal("50"),
                estimated_value=Decimal("60"),
                measurement_type="periodic",
                created_at=now,
            )).inserted_primary_key[0]
            session.add(payer)
            session.flush()
            purchase_alloc = OilPurchaseAllocation(
                organization_id=scope["organization_id"], oil_purchase_id=purchase_id,
                apartment_id=scope["apartment_id"], share_pct=Decimal("100"),
            )
            session.add(purchase_alloc)
            session.commit()
            org_id, building_id, apt_id = scope["organization_id"], scope["building_id"], scope["apartment_id"]
            lease_id, payer_id, bal_id, purchase_alloc_id = lease.id, payer.id, tank_bal_id, purchase_alloc.id

        with pytest.raises(RuntimeError, match="empty oil_purchase_allocations table"):
            command.downgrade(cfg, previous)

        with Session(engine) as session:
            opa_0015 = Table("oil_purchase_allocations", MetaData(), autoload_with=engine)
            session.execute(opa_0015.delete().where(opa_0015.c.id == purchase_alloc_id))
            settlement = OilTankSettlement(
                organization_id=org_id, building_id=building_id, apartment_id=apt_id,
                lease_id=lease_id, oil_tank_balance_id=bal_id, settlement_type="move_in",
                settlement_date=date(2026, 6, 1), remaining_liters=Decimal("50"), share_pct=Decimal("100"),
                gross_amount=Decimal("60"), offset_amount=Decimal("0"), net_amount=Decimal("60"),
            )
            session.add(settlement)
            session.flush()
            sp = OilTankSettlementPayer(
                organization_id=org_id, settlement_id=settlement.id, lease_payer_id=payer_id,
                payer_name="T", split_pct=Decimal("100"), gross_amount=Decimal("60"), net_amount=Decimal("60"),
            )
            rf = ReserveFundEntry(
                organization_id=org_id, building_id=building_id, entry_date=date(2026, 6, 1),
                entry_type="contribution", amount=Decimal("60"), oil_tank_settlement_id=settlement.id,
            )
            ea_id = session.execute(ea_0015.insert().values(
                public_uuid=str(uuid.uuid4()), organization_id=org_id, expense_bill_id=bill_id,
                apartment_id=apt_id, lease_id=lease_id, lease_payer_id=payer_id,
                payer_responsibility="tenant", payer_name="T", share_pct=Decimal("100.0000"),
                currency="EUR", amount_due=Decimal("40.0000"), amount_paid=Decimal("0.0000"),
                status="unpaid", created_at=now, updated_at=now,
            )).inserted_primary_key[0]
            session.add_all([sp, rf])
            session.flush()
            pa_0015 = Table("payment_allocations", MetaData(), autoload_with=engine)
            session.execute(
                pa_0015.update()
                .where(pa_0015.c.id == pa_id)
                .values(expense_allocation_id=ea_id)
            )
            session.commit()

        with pytest.raises(RuntimeError, match="empty expense_allocations table"):
            command.downgrade(cfg, previous)
    finally:
        engine.dispose()


def test_0016_metering_models_portable_metadata():
    import app.db.models as models
    from app.database import Base

    assert _METERING_TABLES <= set(Base.metadata.tables)
    for model, table_name in (
        (models.Submeter, "submeters"),
        (models.SubmeterParticipant, "submeter_participants"),
        (models.MeterReadingSnapshot, "meter_reading_snapshots"),
    ):
        table = Base.metadata.tables[table_name]
        assert model.__table__ is table
        assert model.__name__ in models.__all__
        assert not table.c.organization_id.nullable
        assert not table.c.public_uuid.nullable
        assert isinstance(table.c.public_uuid.type, UUIDString)
        assert isinstance(table.c.created_at.type, UTCDateTime)
        for dialect in (sqlite.dialect(), postgresql.dialect()):
            assert f"CREATE TABLE {table_name}" in str(CreateTable(table).compile(dialect=dialect))

    ap_table = models.AllocationProfile.__table__
    assert "default_collection_mode" in ap_table.c
    assert not ap_table.c.default_collection_mode.nullable

    share_cols = set(models.AllocationProfileShare.__table__.c.keys())
    assert {"previous_reading", "current_reading", "rollover_max"}.isdisjoint(share_cols)


@pytest.mark.parametrize("schema", ["orm", "head"])
def test_0016_metering_round_trip_and_constraints(tmp_path, schema):
    from alembic import command
    from alembic.config import Config

    from app.database import Base
    from app.db.models import (
        AllocationProfile,
        Apartment,
        Building,
        ExpenseBill,
        IamOrganization,
        MeterReadingSnapshot,
        Submeter,
        SubmeterParticipant,
    )

    url = f"sqlite:///{(tmp_path / f'metering_{schema}.db').as_posix()}"
    engine = db_module.create_db_engine(url)
    try:
        if schema == "orm":
            Base.metadata.create_all(engine)
        else:
            cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
            cfg.set_main_option("script_location", (db_module.BASE_DIR / "alembic").as_posix())
            cfg.set_main_option("sqlalchemy.url", url)
            command.upgrade(cfg, schema)

        with warnings.catch_warnings():
            warnings.simplefilter("error", SAWarning)
            with Session(engine) as session:
                org_a = IamOrganization(name="Org Metering A", **_ORG_LOCATION)
                org_b = IamOrganization(name="Org Metering B", **_ORG_LOCATION)
                session.add_all([org_a, org_b])
                session.flush()

                b1 = Building(organization_id=org_a.id, name="Building 1", **_BUILDING_LOCATION)
                b2 = Building(organization_id=org_a.id, name="Building 2", **_BUILDING_LOCATION)
                b_other = Building(organization_id=org_b.id, name="Other Org Building", **_BUILDING_LOCATION)
                session.add_all([b1, b2, b_other])
                session.flush()

                apt_1 = Apartment(organization_id=org_a.id, building_id=b1.id, name="4ος")
                apt_2 = Apartment(organization_id=org_a.id, building_id=b1.id, name="Γκαρσονιέρα")
                apt_b2 = Apartment(organization_id=org_a.id, building_id=b2.id, name="Β1")
                apt_other = Apartment(organization_id=org_b.id, building_id=b_other.id, name="Ο1")
                session.add_all([apt_1, apt_2, apt_b2, apt_other])
                session.flush()

                profile_gas = AllocationProfile(
                    organization_id=org_a.id,
                    building_id=b1.id,
                    name="Φυσικό Αέριο",
                    code="gas",
                    allocation_method="submeter",
                    default_collection_mode="standalone",
                    closed_unit_owner_pct=Decimal("0"),
                )
                profile_b2 = AllocationProfile(
                    organization_id=org_a.id,
                    building_id=b2.id,
                    name="Νερό B2",
                    code="water",
                    allocation_method="submeter",
                    default_collection_mode="common_charges",
                )
                session.add_all([profile_gas, profile_b2])
                session.flush()

                m1_old = Submeter(
                    organization_id=org_a.id,
                    building_id=b1.id,
                    apartment_id=apt_1.id,
                    profile_id=profile_gas.id,
                    meter_code="GAS-4F-01",
                    unit="m3",
                    initial_reading=Decimal("100.0000"),
                    initial_reading_date=date(2025, 10, 1),
                    rollover_max=Decimal("9999.0000"),
                    final_reading=Decimal("9998.0000"),
                    final_reading_date=date(2026, 1, 10),
                    is_active=False,
                )
                m2 = Submeter(
                    organization_id=org_a.id,
                    building_id=b1.id,
                    apartment_id=apt_2.id,
                    profile_id=profile_gas.id,
                    meter_code="GAS-STUDIO-01",
                    unit="m3",
                    initial_reading=Decimal("50.0000"),
                    initial_reading_date=date(2025, 10, 1),
                )
                session.add_all([m1_old, m2])
                session.flush()

                m1_new = Submeter(
                    organization_id=org_a.id,
                    building_id=b1.id,
                    apartment_id=apt_1.id,
                    profile_id=profile_gas.id,
                    replaces_meter_id=m1_old.id,
                    meter_code="GAS-4F-02",
                    unit="m3",
                    initial_reading=Decimal("0.0000"),
                    initial_reading_date=date(2026, 1, 10),
                    rollover_max=Decimal("9999.0000"),
                )
                session.add(m1_new)
                session.flush()

                part_1 = SubmeterParticipant(
                    organization_id=org_a.id,
                    building_id=b1.id,
                    profile_id=profile_gas.id,
                    apartment_id=apt_1.id,
                    meter_id=m1_new.id,
                )
                part_2 = SubmeterParticipant(
                    organization_id=org_a.id,
                    building_id=b1.id,
                    profile_id=profile_gas.id,
                    apartment_id=apt_2.id,
                    meter_id=m2.id,
                )
                session.add_all([part_1, part_2])
                session.flush()

                bill_1 = ExpenseBill(
                    organization_id=org_a.id,
                    building_id=b1.id,
                    allocation_profile_id=profile_gas.id,
                    title="Λογαριασμός Αερίου",
                    billing_year=2026,
                    billing_month=2,
                    amount_base=Decimal("100.00"),
                )
                bill_other = ExpenseBill(
                    organization_id=org_b.id,
                    building_id=b_other.id,
                    title="Other Org Bill",
                    billing_year=2026,
                    billing_month=2,
                    amount_base=Decimal("50.00"),
                )
                session.add_all([bill_1, bill_other])
                session.flush()

                # Baseline reading without expense bill
                snap_init = MeterReadingSnapshot(
                    organization_id=org_a.id,
                    building_id=b1.id,
                    apartment_id=apt_1.id,
                    meter_id=m1_old.id,
                    expense_bill_id=None,
                    reading_date=date(2025, 10, 1),
                    current_reading=Decimal("100.0000"),
                    reading_type="initial",
                    unit="m3",
                )
                snap_rep_final = MeterReadingSnapshot(
                    organization_id=org_a.id,
                    building_id=b1.id,
                    apartment_id=apt_1.id,
                    meter_id=m1_old.id,
                    expense_bill_id=None,
                    reading_date=date(2026, 1, 10),
                    current_reading=Decimal("9998.0000"),
                    reading_type="replacement_final",
                    unit="m3",
                )
                snap_rep_init = MeterReadingSnapshot(
                    organization_id=org_a.id,
                    building_id=b1.id,
                    apartment_id=apt_1.id,
                    meter_id=m1_new.id,
                    expense_bill_id=None,
                    reading_date=date(2026, 1, 10),
                    current_reading=Decimal("0.0000"),
                    reading_type="replacement_initial",
                    unit="m3",
                )
                snap_m2_init = MeterReadingSnapshot(
                    organization_id=org_a.id,
                    building_id=b1.id,
                    apartment_id=apt_2.id,
                    meter_id=m2.id,
                    expense_bill_id=None,
                    reading_date=date(2025, 10, 1),
                    current_reading=Decimal("50.0000"),
                    reading_type="initial",
                    unit="m3",
                )
                session.add_all([snap_init, snap_rep_final, snap_rep_init, snap_m2_init])
                session.flush()

                snap_billed = MeterReadingSnapshot(
                    organization_id=org_a.id,
                    building_id=b1.id,
                    apartment_id=apt_1.id,
                    meter_id=m1_new.id,
                    expense_bill_id=bill_1.id,
                    base_reading_id=snap_rep_init.id,
                    reading_date=date(2026, 2, 1),
                    current_reading=Decimal("25.0000"),
                    reading_type="settlement",
                    previous_reading=Decimal("0.0000"),
                    previous_reading_date=date(2026, 1, 10),
                    rollover_max=Decimal("9999.0000"),
                    consumption_delta=Decimal("25.0000"),
                    allocated_share_pct=Decimal("40.0000"),
                    allocated_amount=Decimal("40.0000"),
                    unit="m3",
                    period_start=date(2026, 1, 10),
                    period_end=date(2026, 2, 1),
                    is_frozen=True,
                )
                session.add(snap_billed)
                session.commit()

                assert profile_gas.default_collection_mode == "standalone"
                assert len(profile_gas.submeter_participants) == 2
                assert m1_new.replaces_meter_id == m1_old.id
                assert snap_init.expense_bill_id is None
                assert snap_billed.is_frozen is True
                assert snap_billed.created_at.tzinfo == timezone.utc

                invalid_ops = [
                    # Invalid default_collection_mode
                    (AllocationProfile(
                        organization_id=org_a.id, building_id=b1.id, name="Bad Mode",
                        allocation_method="submeter", default_collection_mode="direct",
                    ), "ck_allocation_profiles_default_collection_mode"),
                    # Duplicate participant (profile_id, apartment_id)
                    (SubmeterParticipant(
                        organization_id=org_a.id, building_id=b1.id,
                        profile_id=profile_gas.id, apartment_id=apt_1.id,
                    ), "UNIQUE constraint failed"),
                    # Cross-building apartment in SubmeterParticipant
                    (SubmeterParticipant(
                        organization_id=org_a.id, building_id=b1.id,
                        profile_id=profile_gas.id, apartment_id=apt_b2.id,
                    ), "FOREIGN KEY constraint failed"),
                    # Cross-building profile in SubmeterParticipant
                    (SubmeterParticipant(
                        organization_id=org_a.id, building_id=b1.id,
                        profile_id=profile_b2.id, apartment_id=apt_1.id,
                    ), "FOREIGN KEY constraint failed"),
                    # Cross-org apartment in SubmeterParticipant
                    (SubmeterParticipant(
                        organization_id=org_a.id, building_id=b1.id,
                        profile_id=profile_gas.id, apartment_id=apt_other.id,
                    ), "FOREIGN KEY constraint failed"),
                    # Cross-apartment meter_id in SubmeterParticipant
                    (SubmeterParticipant(
                        organization_id=org_a.id, building_id=b1.id,
                        profile_id=profile_gas.id, apartment_id=apt_b2.id, meter_id=m2.id,
                    ), "FOREIGN KEY constraint failed"),
                    # Cross-building apartment in Submeter
                    (Submeter(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_b2.id,
                        meter_code="X-BLDG", unit="m3",
                        initial_reading=Decimal("0"), initial_reading_date=date(2026, 1, 1),
                    ), "FOREIGN KEY constraint failed"),
                    # Cross-building profile_id in Submeter
                    (Submeter(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        profile_id=profile_b2.id, meter_code="X-PROF", unit="m3",
                        initial_reading=Decimal("0"), initial_reading_date=date(2026, 1, 1),
                    ), "FOREIGN KEY constraint failed"),
                    # Cross-apartment replacement meter (m2 belongs to apt_2 and is not yet replaced)
                    (Submeter(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        replaces_meter_id=m2.id, meter_code="X-REP-APT", unit="m3",
                        initial_reading=Decimal("0"), initial_reading_date=date(2026, 1, 1),
                    ), "FOREIGN KEY constraint failed"),
                    # Duplicate replacement of same predecessor meter
                    (Submeter(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        replaces_meter_id=m1_old.id, meter_code="GAS-4F-DUP-REP", unit="m3",
                        initial_reading=Decimal("0"), initial_reading_date=date(2026, 1, 15),
                    ), "UNIQUE constraint failed"),
                    # Duplicate meter_code within building
                    (Submeter(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        meter_code="GAS-4F-02", unit="m3",
                        initial_reading=Decimal("0"), initial_reading_date=date(2026, 1, 1),
                    ), "UNIQUE constraint failed"),
                    # Initial reading exceeding rollover_max
                    (Submeter(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        meter_code="BAD-ROLL", unit="m3",
                        initial_reading=Decimal("1000"), initial_reading_date=date(2026, 1, 1),
                        rollover_max=Decimal("999"),
                    ), "ck_submeters_initial_reading_within_rollover"),
                    # Final reading without final_reading_date
                    (Submeter(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        meter_code="BAD-FINAL-PAIR", unit="m3",
                        initial_reading=Decimal("10"), initial_reading_date=date(2026, 1, 1),
                        final_reading=Decimal("20"), final_reading_date=None,
                    ), "ck_submeters_final_reading_pair"),
                    # Final reading date before initial reading date
                    (Submeter(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        meter_code="BAD-FINAL-DATE", unit="m3",
                        initial_reading=Decimal("10"), initial_reading_date=date(2026, 2, 1),
                        final_reading=Decimal("20"), final_reading_date=date(2026, 1, 1),
                    ), "ck_submeters_valid_final_reading_date"),
                    # Baseline reading ('initial') attached to an expense bill
                    (MeterReadingSnapshot(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_2.id,
                        meter_id=m2.id, expense_bill_id=bill_1.id,
                        reading_date=date(2026, 2, 1), current_reading=Decimal("60"),
                        reading_type="initial", unit="m3",
                    ), "ck_meter_reading_snapshots_baseline_without_expense"),
                    # Baseline reading ('replacement_initial') attached to an expense bill
                    (MeterReadingSnapshot(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_2.id,
                        meter_id=m2.id, expense_bill_id=bill_1.id,
                        reading_date=date(2026, 2, 1), current_reading=Decimal("60"),
                        reading_type="replacement_initial", unit="m3",
                    ), "ck_meter_reading_snapshots_baseline_without_expense"),
                    # Duplicate (expense_bill_id, meter_id)
                    (MeterReadingSnapshot(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        meter_id=m1_new.id, expense_bill_id=bill_1.id,
                        reading_date=date(2026, 2, 2), current_reading=Decimal("30"),
                        reading_type="estimate", unit="m3",
                    ), "UNIQUE constraint failed"),
                    # Cross-apartment base_reading_id
                    (MeterReadingSnapshot(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        meter_id=m1_new.id, base_reading_id=snap_m2_init.id,
                        reading_date=date(2026, 3, 1), current_reading=Decimal("40"),
                        reading_type="estimate", unit="m3",
                    ), "FOREIGN KEY constraint failed"),
                    # Cross-org expense_bill_id
                    (MeterReadingSnapshot(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_2.id,
                        meter_id=m2.id, expense_bill_id=bill_other.id,
                        reading_date=date(2026, 2, 1), current_reading=Decimal("60"),
                        reading_type="settlement", unit="m3",
                    ), "FOREIGN KEY constraint failed"),
                    # Invalid reading_type
                    (MeterReadingSnapshot(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_2.id,
                        meter_id=m2.id, reading_date=date(2026, 2, 1),
                        current_reading=Decimal("60"), reading_type="manual", unit="m3",
                    ), "ck_meter_reading_snapshots_reading_type"),
                    # Inverted period dates
                    (MeterReadingSnapshot(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_2.id,
                        meter_id=m2.id, reading_date=date(2026, 2, 1),
                        current_reading=Decimal("60"), reading_type="estimate", unit="m3",
                        period_start=date(2026, 3, 1), period_end=date(2026, 2, 1),
                    ), "ck_meter_reading_snapshots_valid_period_dates"),
                ]
                for bad_row, pattern in invalid_ops:
                    with pytest.raises(IntegrityError, match=pattern), session.begin_nested():
                        session.add(bad_row)
                        session.flush()

                # ON DELETE RESTRICT checks
                for protected in (m1_old, m1_new, snap_rep_init):
                    with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"), session.begin_nested():
                        session.delete(protected)
                        session.flush()
    finally:
        engine.dispose()


def test_0016_empty_db_upgrade_downgrade_and_guards(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import (
        AllocationProfile,
        Apartment,
        Building,
        IamOrganization,
        MeterReadingSnapshot,
        Submeter,
        SubmeterParticipant,
    )

    url = f"sqlite:///{(tmp_path / 'metering_0016_cycle.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    previous, revision = "0015_oil_tank_settlements", "0016_metering"
    command.upgrade(cfg, previous)
    engine = db_module.create_db_engine(url)

    def snapshot_schema():
        insp = inspect(engine)
        return {
            table: (
                [c["name"] for c in insp.get_columns(table)],
                {idx["name"]: idx for idx in insp.get_indexes(table)},
                {ck["name"]: ck for ck in insp.get_check_constraints(table)},
                {fk["name"]: fk for fk in insp.get_foreign_keys(table)},
            )
            for table in ("apartments", "allocation_profiles", "allocation_profile_shares")
        }

    try:
        # 1. Empty database upgrade -> downgrade round-trip restores exact 0015 schema
        before = snapshot_schema()
        command.upgrade(cfg, revision)
        assert _METERING_TABLES <= set(inspect(engine).get_table_names())
        assert "default_collection_mode" in [c["name"] for c in inspect(engine).get_columns("allocation_profiles")]
        share_cols = {c["name"] for c in inspect(engine).get_columns("allocation_profile_shares")}
        assert {"previous_reading", "current_reading", "rollover_max"}.isdisjoint(share_cols)

        command.downgrade(cfg, previous)
        assert _METERING_TABLES.isdisjoint(inspect(engine).get_table_names())
        assert snapshot_schema() == before

        # 2. Existing allocation profile survives upgrade with default_collection_mode='common_charges'
        now = datetime(2026, 6, 1)
        metadata = MetaData()
        ap_t = Table("allocation_profiles", metadata, autoload_with=engine)
        with Session(engine) as session:
            scope = _payment_scope(session, "Pre-0016 Org")
            profile_id = session.execute(ap_t.insert().values(
                public_uuid=str(uuid.uuid4()),
                organization_id=scope["organization_id"],
                building_id=scope["building_id"],
                name="Γενικά",
                code="general",
                allocation_method="per_mill",
                closed_unit_owner_pct=Decimal("30.0000"),
                is_default=True,
                created_at=now,
                updated_at=now,
            )).inserted_primary_key[0]
            session.commit()

        command.upgrade(cfg, revision)
        with Session(engine) as session:
            ap_db = session.get(AllocationProfile, profile_id)
            assert ap_db is not None
            assert ap_db.default_collection_mode == "common_charges"

            # Guard: standalone profile blocks downgrade
            ap_db.default_collection_mode = "standalone"
            session.commit()

        with pytest.raises(RuntimeError, match="standalone collection mode"):
            command.downgrade(cfg, previous)

        # Guard: populated submeters / participants / snapshots block downgrade
        with Session(engine) as session:
            ap_db = session.get(AllocationProfile, profile_id)
            ap_db.default_collection_mode = "common_charges"
            meter = Submeter(
                organization_id=scope["organization_id"],
                building_id=scope["building_id"],
                apartment_id=scope["apartment_id"],
                profile_id=profile_id,
                meter_code="M-01",
                unit="m3",
                initial_reading=Decimal("0"),
                initial_reading_date=date(2026, 1, 1),
            )
            session.add(meter)
            session.flush()
            part = SubmeterParticipant(
                organization_id=scope["organization_id"],
                building_id=scope["building_id"],
                profile_id=profile_id,
                apartment_id=scope["apartment_id"],
                meter_id=meter.id,
            )
            snap = MeterReadingSnapshot(
                organization_id=scope["organization_id"],
                building_id=scope["building_id"],
                apartment_id=scope["apartment_id"],
                meter_id=meter.id,
                reading_date=date(2026, 1, 1),
                current_reading=Decimal("0"),
                reading_type="initial",
                unit="m3",
            )
            session.add_all([part, snap])
            session.commit()

        with pytest.raises(RuntimeError, match="empty meter_reading_snapshots table"):
            command.downgrade(cfg, previous)
    finally:
        engine.dispose()


def test_0017_expenses_models_portable_metadata():
    import app.db.models as models
    from app.database import Base

    assert _EXPENSE_TABLES <= set(Base.metadata.tables)
    pp_table = Base.metadata.tables["provider_payments"]
    assert models.ProviderPayment.__table__ is pp_table
    assert models.ProviderPayment.__name__ in models.__all__
    assert not pp_table.c.organization_id.nullable
    assert not pp_table.c.public_uuid.nullable
    assert isinstance(pp_table.c.public_uuid.type, UUIDString)
    assert isinstance(pp_table.c.amount.type, MoneyDecimal)
    assert isinstance(pp_table.c.created_at.type, UTCDateTime)
    for dialect in (sqlite.dialect(), postgresql.dialect()):
        assert "CREATE TABLE provider_payments" in str(CreateTable(pp_table).compile(dialect=dialect))

    eb_cols = set(models.ExpenseBill.__table__.c.keys())
    assert {"category", "include_in_monthly_sheet", "track_settlement"}.isdisjoint(eb_cols)
    assert {
        "collection_mode",
        "status",
        "issued_at",
        "silo",
        "beneficiary_type",
        "beneficiary_unit_owner_id",
    } <= eb_cols

    ea_cols = set(models.ExpenseAllocation.__table__.c.keys())
    assert {
        "building_id",
        "collection_mode",
        "beneficiary_type",
        "beneficiary_unit_owner_id",
        "common_charge_assessment_id",
        "meter_reading_snapshot_id",
    } <= ea_cols


@pytest.mark.parametrize("schema", ["orm", "head"])
def test_0017_expenses_round_trip_and_constraints(tmp_path, schema):
    from alembic import command
    from alembic.config import Config

    from app.database import Base
    from app.db.models import (
        AllocationProfile,
        Apartment,
        Building,
        CommonChargeAssessment,
        CommonChargeStatement,
        ExpenseAllocation,
        ExpenseBill,
        IamOrganization,
        IamUser,
        Lease,
        LeasePayer,
        MeterReadingSnapshot,
        ProviderPayment,
        Submeter,
        UnitOwner,
    )

    url = f"sqlite:///{(tmp_path / f'expenses_{schema}.db').as_posix()}"
    engine = db_module.create_db_engine(url)
    try:
        if schema == "orm":
            Base.metadata.create_all(engine)
        else:
            cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
            cfg.set_main_option("script_location", (db_module.BASE_DIR / "alembic").as_posix())
            cfg.set_main_option("sqlalchemy.url", url)
            command.upgrade(cfg, schema)

        with warnings.catch_warnings():
            warnings.simplefilter("error", SAWarning)
            with Session(engine) as session:
                org_a = IamOrganization(name="Org Expenses A", **_ORG_LOCATION)
                org_b = IamOrganization(name="Org Expenses B", **_ORG_LOCATION)
                user = IamUser(email="expenses-admin@example.com")
                session.add_all([org_a, org_b, user])
                session.flush()

                b1 = Building(organization_id=org_a.id, name="Building 1", **_BUILDING_LOCATION)
                b2 = Building(organization_id=org_a.id, name="Building 2", **_BUILDING_LOCATION)
                b_other = Building(organization_id=org_b.id, name="Other Org Building", **_BUILDING_LOCATION)
                session.add_all([b1, b2, b_other])
                session.flush()

                apt_1 = Apartment(organization_id=org_a.id, building_id=b1.id, name="4ος")
                apt_2 = Apartment(organization_id=org_a.id, building_id=b1.id, name="Γκαρσονιέρα")
                apt_b2 = Apartment(organization_id=org_a.id, building_id=b2.id, name="Β1")
                apt_other = Apartment(organization_id=org_b.id, building_id=b_other.id, name="Ο1")
                session.add_all([apt_1, apt_2, apt_b2, apt_other])
                session.flush()

                owner_1 = UnitOwner(organization_id=org_a.id, apartment_id=apt_1.id, owner_name="Ιδιοκτήτης 4ου")
                owner_other = UnitOwner(
                    organization_id=org_b.id, apartment_id=apt_other.id, owner_name="Ξένος Ιδιοκτήτης"
                )
                lease_1 = Lease(
                    organization_id=org_a.id, apartment_id=apt_1.id, tenant_name="Μισθωτές 4ου",
                    start_date=date(2026, 1, 1),
                )
                lease_2 = Lease(
                    organization_id=org_a.id, apartment_id=apt_2.id, tenant_name="Μισθωτής Γκαρσονιέρας",
                    start_date=date(2026, 1, 1),
                )
                profile_gas = AllocationProfile(
                    organization_id=org_a.id, building_id=b1.id, name="Φυσικό Αέριο",
                    code="gas", allocation_method="submeter", default_collection_mode="standalone",
                )
                profile_gen = AllocationProfile(
                    organization_id=org_a.id, building_id=b1.id, name="Γενικά",
                    code="general", allocation_method="per_mill", default_collection_mode="common_charges",
                )
                profile_b2 = AllocationProfile(
                    organization_id=org_a.id, building_id=b2.id, name="Γενικά B2",
                    code="general", allocation_method="per_mill",
                )
                session.add_all([owner_1, owner_other, lease_1, lease_2, profile_gas, profile_gen, profile_b2])
                session.flush()

                payer_1a = LeasePayer(
                    organization_id=org_a.id, lease_id=lease_1.id, payer_name="Συγκάτοικος Α",
                    split_value=Decimal("50"),
                )
                payer_1b = LeasePayer(
                    organization_id=org_a.id, lease_id=lease_1.id, payer_name="Συγκάτοικος Β",
                    split_value=Decimal("50"),
                )
                payer_2 = LeasePayer(
                    organization_id=org_a.id, lease_id=lease_2.id, payer_name="Ενοικιαστής Γκαρσονιέρας",
                    split_value=Decimal("100"),
                )
                stmt_b1 = CommonChargeStatement(
                    organization_id=org_a.id, building_id=b1.id, year=2026, month=3,
                    status="issued", total_amount=Decimal("100.00"),
                )
                stmt_b2 = CommonChargeStatement(
                    organization_id=org_a.id, building_id=b2.id, year=2026, month=3,
                    status="draft", total_amount=Decimal("50.00"),
                )
                meter_1 = Submeter(
                    organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                    profile_id=profile_gas.id, meter_code="GAS-4F", unit="m3",
                    initial_reading=Decimal("100"), initial_reading_date=date(2026, 1, 1),
                )
                meter_2 = Submeter(
                    organization_id=org_a.id, building_id=b1.id, apartment_id=apt_2.id,
                    profile_id=profile_gas.id, meter_code="GAS-ST", unit="m3",
                    initial_reading=Decimal("50"), initial_reading_date=date(2026, 1, 1),
                )
                session.add_all([payer_1a, payer_1b, payer_2, stmt_b1, stmt_b2, meter_1, meter_2])
                session.flush()

                assess_1a = CommonChargeAssessment(
                    organization_id=org_a.id, statement_id=stmt_b1.id, apartment_id=apt_1.id,
                    lease_id=lease_1.id, lease_payer_id=payer_1a.id, amount_due=Decimal("50.00"),
                )
                assess_2 = CommonChargeAssessment(
                    organization_id=org_a.id, statement_id=stmt_b1.id, apartment_id=apt_2.id,
                    lease_id=lease_2.id, lease_payer_id=payer_2.id, amount_due=Decimal("50.00"),
                )
                session.add_all([assess_1a, assess_2])
                session.flush()

                # 1. Monthly common-charge bill linked to statement + cost breakdown line linked to assessment
                cc_bill = ExpenseBill(
                    organization_id=org_a.id, building_id=b1.id,
                    common_charge_statement_id=stmt_b1.id, allocation_profile_id=profile_gen.id,
                    title="ΔΕΗ Κοινοχρήστων", billing_year=2026, billing_month=3,
                    amount_base=Decimal("100.00"), collection_mode="common_charges",
                    status="issued", issued_at=datetime(2026, 3, 5, 10, 0, tzinfo=timezone.utc),
                    silo="building", beneficiary_type="building",
                )
                # 2. Standalone multi-apartment, multi-obligor submeter bill in BUILDING_SILO
                gas_bill = ExpenseBill(
                    organization_id=org_a.id, building_id=b1.id,
                    allocation_profile_id=profile_gas.id,
                    title="Φυσικό Αέριο 03/2026", billing_year=2026, billing_month=3,
                    amount_base=Decimal("100.00"), collection_mode="standalone",
                    status="issued", issued_at=datetime(2026, 3, 6, 10, 0, tzinfo=timezone.utc),
                    silo="building", beneficiary_type="building",
                )
                # 3. Ownership-silo standalone bill with unit_owner beneficiary
                owner_bill = ExpenseBill(
                    organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                    title="Ιδιωτική Επισκευή", billing_year=2026, billing_month=3,
                    amount_base=Decimal("80.00"), collection_mode="standalone",
                    status="issued", silo="ownership",
                    beneficiary_type="unit_owner", beneficiary_unit_owner_id=owner_1.id,
                    origin_type="correction",
                )
                other_org_bill = ExpenseBill(
                    organization_id=org_b.id, building_id=b_other.id,
                    title="Other Org Bill", billing_year=2026, billing_month=3,
                    amount_base=Decimal("40.00"), collection_mode="standalone",
                )
                session.add_all([cc_bill, gas_bill, owner_bill, other_org_bill])
                session.flush()

                snap_1 = MeterReadingSnapshot(
                    organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                    meter_id=meter_1.id, expense_bill_id=gas_bill.id,
                    reading_date=date(2026, 3, 1), current_reading=Decimal("140"),
                    reading_type="settlement", consumption_delta=Decimal("40"),
                    allocated_share_pct=Decimal("40"), allocated_amount=Decimal("40"),
                    unit="m3", is_frozen=True,
                )
                snap_2 = MeterReadingSnapshot(
                    organization_id=org_a.id, building_id=b1.id, apartment_id=apt_2.id,
                    meter_id=meter_2.id, expense_bill_id=gas_bill.id,
                    reading_date=date(2026, 3, 1), current_reading=Decimal("110"),
                    reading_type="settlement", consumption_delta=Decimal("60"),
                    allocated_share_pct=Decimal("60"), allocated_amount=Decimal("60"),
                    unit="m3", is_frozen=True,
                )
                session.add_all([snap_1, snap_2])
                session.flush()

                # Cost-breakdown line for common_charges linked to CommonChargeAssessment
                cc_line = ExpenseAllocation(
                    organization_id=org_a.id, building_id=b1.id, expense_bill_id=cc_bill.id,
                    apartment_id=apt_1.id, lease_id=lease_1.id, lease_payer_id=payer_1a.id,
                    collection_mode="common_charges", common_charge_assessment_id=assess_1a.id,
                    payer_responsibility="tenant", payer_name="Συγκάτοικος Α",
                    share_pct=Decimal("50"), amount_due=Decimal("50.00"),
                )
                # Standalone multi-obligor receivables linked to meter snapshots
                gas_alloc_1a = ExpenseAllocation(
                    organization_id=org_a.id, building_id=b1.id, expense_bill_id=gas_bill.id,
                    apartment_id=apt_1.id, lease_id=lease_1.id, lease_payer_id=payer_1a.id,
                    collection_mode="standalone", meter_reading_snapshot_id=snap_1.id,
                    payer_responsibility="tenant", payer_name="Συγκάτοικος Α",
                    share_pct=Decimal("20"), amount_due=Decimal("20.00"),
                )
                gas_alloc_1b = ExpenseAllocation(
                    organization_id=org_a.id, building_id=b1.id, expense_bill_id=gas_bill.id,
                    apartment_id=apt_1.id, lease_id=lease_1.id, lease_payer_id=payer_1b.id,
                    collection_mode="standalone", meter_reading_snapshot_id=snap_1.id,
                    payer_responsibility="tenant", payer_name="Συγκάτοικος Β",
                    share_pct=Decimal("20"), amount_due=Decimal("20.00"),
                )
                gas_alloc_2 = ExpenseAllocation(
                    organization_id=org_a.id, building_id=b1.id, expense_bill_id=gas_bill.id,
                    apartment_id=apt_2.id, lease_id=lease_2.id, lease_payer_id=payer_2.id,
                    collection_mode="standalone", meter_reading_snapshot_id=snap_2.id,
                    payer_responsibility="tenant", payer_name="Ενοικιαστής Γκαρσονιέρας",
                    share_pct=Decimal("60"), amount_due=Decimal("60.00"),
                )
                owner_alloc = ExpenseAllocation(
                    organization_id=org_a.id, building_id=b1.id, expense_bill_id=owner_bill.id,
                    apartment_id=apt_1.id, lease_id=lease_1.id, lease_payer_id=payer_1a.id,
                    collection_mode="standalone",
                    beneficiary_type="unit_owner", beneficiary_unit_owner_id=owner_1.id,
                    payer_responsibility="tenant", payer_name="Συγκάτοικος Α",
                    share_pct=Decimal("100"), amount_due=Decimal("80.00"),
                )
                # Partial provider payments (70 + 30) with funding sources + reversal
                pp_1 = ProviderPayment(
                    organization_id=org_a.id, building_id=b1.id, expense_bill_id=gas_bill.id,
                    payment_date=date(2026, 3, 10), amount=Decimal("70.00"), currency="EUR",
                    funding_source="building_bank", payment_method="bank_transfer",
                    payer_name="Διαχειριστής", paid_by_user_id=user.id, recorded_by_user_id=user.id,
                    idempotency_key="pp-gas-1",
                )
                pp_2 = ProviderPayment(
                    organization_id=org_a.id, building_id=b1.id, expense_bill_id=gas_bill.id,
                    payment_date=date(2026, 3, 15), amount=Decimal("30.00"), currency="EUR",
                    funding_source="manager_personal", payment_method="cash",
                    payer_name="Διαχειριστής (Προσωπικά)", recorded_by_user_id=user.id,
                    idempotency_key="pp-gas-2",
                )
                session.add_all([cc_line, gas_alloc_1a, gas_alloc_1b, gas_alloc_2, owner_alloc, pp_1, pp_2])
                session.flush()

                pp_rev = ProviderPayment(
                    organization_id=org_a.id, building_id=b1.id, expense_bill_id=gas_bill.id,
                    payment_date=date(2026, 3, 16), amount=Decimal("30.00"), currency="EUR",
                    funding_source="manager_personal", payment_method="cash",
                    reverses_id=pp_2.id, notes="Αντιλογισμός διόρθωσης",
                )
                session.add(pp_rev)
                session.commit()

                assert len(gas_bill.allocations) == 3
                assert len(gas_bill.meter_reading_snapshots) == 2
                assert len(gas_bill.provider_payments) == 3
                assert gas_alloc_1a.meter_reading_snapshot is snap_1
                assert cc_line.common_charge_assessment is assess_1a
                assert owner_bill.beneficiary_unit_owner is owner_1
                assert pp_1.created_at.tzinfo == timezone.utc

                invalid_ops = [
                    # Standalone bill linked to CommonChargeStatement
                    (ExpenseBill(
                        organization_id=org_a.id, building_id=b1.id,
                        common_charge_statement_id=stmt_b1.id,
                        title="Bad Standalone Stmt", billing_year=2026, billing_month=3,
                        amount_base=Decimal("10"), collection_mode="standalone",
                    ), "ck_expense_bills_collection_statement_exclusivity"),
                    # Ownership-silo bill using common_charges
                    (ExpenseBill(
                        organization_id=org_a.id, building_id=b1.id,
                        title="Bad Owner CC", billing_year=2026, billing_month=3,
                        amount_base=Decimal("10"), collection_mode="common_charges",
                        silo="ownership", beneficiary_type="unit_owner",
                        beneficiary_unit_owner_id=owner_1.id,
                    ), "ck_expense_bills_ownership_standalone_only"),
                    # Beneficiary mismatch (unit_owner without beneficiary_unit_owner_id)
                    (ExpenseBill(
                        organization_id=org_a.id, building_id=b1.id,
                        title="Missing Owner Beneficiary", billing_year=2026, billing_month=3,
                        amount_base=Decimal("10"), collection_mode="standalone",
                        silo="ownership", beneficiary_type="unit_owner",
                        beneficiary_unit_owner_id=None,
                    ), "ck_expense_bills_beneficiary_target"),
                    # Both apartment_id and allocation_profile_id set
                    (ExpenseBill(
                        organization_id=org_a.id, building_id=b1.id,
                        apartment_id=apt_1.id, allocation_profile_id=profile_gas.id,
                        title="Dual Target", billing_year=2026, billing_month=3,
                        amount_base=Decimal("10"), collection_mode="standalone",
                    ), "ck_expense_bills_single_distribution_target"),
                    # Cross-building apartment_id on ExpenseBill
                    (ExpenseBill(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_b2.id,
                        title="Cross Bldg Apt", billing_year=2026, billing_month=3,
                        amount_base=Decimal("10"), collection_mode="standalone",
                    ), "FOREIGN KEY constraint failed"),
                    # Cross-building allocation_profile_id on ExpenseBill
                    (ExpenseBill(
                        organization_id=org_a.id, building_id=b1.id, allocation_profile_id=profile_b2.id,
                        title="Cross Bldg Profile", billing_year=2026, billing_month=3,
                        amount_base=Decimal("10"), collection_mode="common_charges",
                    ), "FOREIGN KEY constraint failed"),
                    # Cross-building statement on ExpenseBill
                    (ExpenseBill(
                        organization_id=org_a.id, building_id=b1.id, common_charge_statement_id=stmt_b2.id,
                        title="Cross Bldg Stmt", billing_year=2026, billing_month=3,
                        amount_base=Decimal("10"), collection_mode="common_charges",
                    ), "FOREIGN KEY constraint failed"),
                    # Cross-org beneficiary_unit_owner_id on ExpenseBill
                    (ExpenseBill(
                        organization_id=org_a.id, building_id=b1.id,
                        title="Cross Org Owner", billing_year=2026, billing_month=3,
                        amount_base=Decimal("10"), collection_mode="standalone",
                        silo="ownership", beneficiary_type="unit_owner",
                        beneficiary_unit_owner_id=owner_other.id,
                    ), "FOREIGN KEY constraint failed"),
                    # ExpenseAllocation collection_mode mismatch vs parent bill
                    (ExpenseAllocation(
                        organization_id=org_a.id, building_id=b1.id, expense_bill_id=cc_bill.id,
                        apartment_id=apt_2.id, lease_id=lease_2.id, lease_payer_id=payer_2.id,
                        collection_mode="standalone", payer_responsibility="tenant",
                        payer_name="Mismatch", share_pct=Decimal("50"), amount_due=Decimal("50"),
                    ), "FOREIGN KEY constraint failed"),
                    # Standalone ExpenseAllocation linked to CommonChargeAssessment
                    (ExpenseAllocation(
                        organization_id=org_a.id, building_id=b1.id, expense_bill_id=owner_bill.id,
                        apartment_id=apt_1.id, lease_id=lease_1.id, lease_payer_id=payer_1b.id,
                        collection_mode="standalone", common_charge_assessment_id=assess_1a.id,
                        payer_responsibility="tenant", payer_name="Dual Billed",
                        share_pct=Decimal("50"), amount_due=Decimal("40"),
                    ), "ck_expense_allocations_standalone_no_assessment"),
                    # Common-charges ExpenseAllocation with direct payment amount
                    (ExpenseAllocation(
                        organization_id=org_a.id, building_id=b1.id, expense_bill_id=cc_bill.id,
                        apartment_id=apt_2.id, lease_id=lease_2.id, lease_payer_id=payer_2.id,
                        collection_mode="common_charges", payer_responsibility="tenant",
                        payer_name="Direct Paid CC", share_pct=Decimal("50"),
                        amount_due=Decimal("50"), amount_paid=Decimal("10"), status="partially_paid",
                    ), "ck_expense_allocations_common_charges_no_direct_payment"),
                    # Cross-apartment meter_reading_snapshot_id on ExpenseAllocation
                    (ExpenseAllocation(
                        organization_id=org_a.id, building_id=b1.id, expense_bill_id=owner_bill.id,
                        apartment_id=apt_1.id, lease_id=lease_1.id, lease_payer_id=payer_1b.id,
                        collection_mode="standalone", meter_reading_snapshot_id=snap_2.id,
                        payer_responsibility="tenant", payer_name="Wrong Snap",
                        share_pct=Decimal("50"), amount_due=Decimal("40"),
                    ), "FOREIGN KEY constraint failed"),
                    # Cross-apartment common_charge_assessment_id on ExpenseAllocation
                    (ExpenseAllocation(
                        organization_id=org_a.id, building_id=b1.id, expense_bill_id=cc_bill.id,
                        apartment_id=apt_1.id, lease_id=lease_1.id, lease_payer_id=payer_1b.id,
                        collection_mode="common_charges", common_charge_assessment_id=assess_2.id,
                        payer_responsibility="tenant", payer_name="Wrong Assess",
                        share_pct=Decimal("50"), amount_due=Decimal("50"),
                    ), "FOREIGN KEY constraint failed"),
                    # ProviderPayment non-positive amount
                    (ProviderPayment(
                        organization_id=org_a.id, building_id=b1.id, expense_bill_id=gas_bill.id,
                        payment_date=date(2026, 3, 11), amount=Decimal("0"),
                    ), "ck_provider_payments_positive_amount"),
                    # ProviderPayment invalid funding_source
                    (ProviderPayment(
                        organization_id=org_a.id, building_id=b1.id, expense_bill_id=gas_bill.id,
                        payment_date=date(2026, 3, 11), amount=Decimal("10"),
                        funding_source="petty_cash",
                    ), "ck_provider_payments_funding_source"),
                    # ProviderPayment cross-building expense_bill_id
                    (ProviderPayment(
                        organization_id=org_a.id, building_id=b2.id, expense_bill_id=gas_bill.id,
                        payment_date=date(2026, 3, 11), amount=Decimal("10"),
                    ), "FOREIGN KEY constraint failed"),
                    # ProviderPayment cross-org expense_bill_id
                    (ProviderPayment(
                        organization_id=org_a.id, building_id=b1.id, expense_bill_id=other_org_bill.id,
                        payment_date=date(2026, 3, 11), amount=Decimal("10"),
                    ), "FOREIGN KEY constraint failed"),
                    # ProviderPayment duplicate idempotency_key within org
                    (ProviderPayment(
                        organization_id=org_a.id, building_id=b1.id, expense_bill_id=cc_bill.id,
                        payment_date=date(2026, 3, 11), amount=Decimal("10"),
                        idempotency_key="pp-gas-1",
                    ), "UNIQUE constraint failed"),
                    # ProviderPayment duplicate reversal of same payment
                    (ProviderPayment(
                        organization_id=org_a.id, building_id=b1.id, expense_bill_id=gas_bill.id,
                        payment_date=date(2026, 3, 17), amount=Decimal("30"),
                        reverses_id=pp_2.id,
                    ), "UNIQUE constraint failed"),
                    # ProviderPayment cross-bill reversal
                    (ProviderPayment(
                        organization_id=org_a.id, building_id=b1.id, expense_bill_id=cc_bill.id,
                        payment_date=date(2026, 3, 17), amount=Decimal("70"),
                        reverses_id=pp_1.id,
                    ), "FOREIGN KEY constraint failed"),
                ]
                for bad_row, pattern in invalid_ops:
                    with pytest.raises(IntegrityError, match=pattern), session.begin_nested():
                        session.add(bad_row)
                        session.flush()

                # ON DELETE RESTRICT checks
                for protected in (gas_bill, pp_2, snap_1, assess_1a):
                    with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"), session.begin_nested():
                        session.delete(protected)
                        session.flush()
    finally:
        engine.dispose()


def test_0017_empty_db_upgrade_downgrade_and_guards(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import (
        ExpenseAllocation,
        ExpenseBill,
        ProviderPayment,
        UnitOwner,
    )

    url = f"sqlite:///{(tmp_path / 'expenses_0017_cycle.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    previous, revision = "0016_metering", "0017_expenses"
    command.upgrade(cfg, previous)
    engine = db_module.create_db_engine(url)

    def snapshot_schema():
        insp = inspect(engine)
        return {
            table: (
                {c["name"] for c in insp.get_columns(table)},
                {idx["name"]: idx for idx in insp.get_indexes(table)},
                {ck["name"]: ck for ck in insp.get_check_constraints(table)},
                {
                    (
                        fk["name"],
                        tuple(fk["constrained_columns"]),
                        fk["referred_table"],
                        tuple(fk["referred_columns"]),
                        fk["options"].get("ondelete"),
                    )
                    for fk in insp.get_foreign_keys(table)
                },
            )
            for table in (
                "common_charge_statements",
                "common_charge_assessments",
                "expense_bills",
                "expense_allocations",
            )
        }

    try:
        # 1. Empty DB upgrade -> downgrade restores exact 0016 schema
        before = snapshot_schema()
        command.upgrade(cfg, revision)
        assert _EXPENSE_TABLES <= set(inspect(engine).get_table_names())
        eb_cols = {c["name"] for c in inspect(engine).get_columns("expense_bills")}
        assert {"category", "include_in_monthly_sheet", "track_settlement"}.isdisjoint(eb_cols)
        assert {"collection_mode", "status", "silo", "beneficiary_type"}.issubset(eb_cols)

        command.downgrade(cfg, previous)
        assert _EXPENSE_TABLES.isdisjoint(inspect(engine).get_table_names())
        assert snapshot_schema() == before

        # 2. Pre-0017 rows upgrade cleanly with backfilled collection_mode and building_id
        now = datetime(2026, 6, 1)
        metadata = MetaData()
        eb_t = Table("expense_bills", metadata, autoload_with=engine)
        ea_t = Table("expense_allocations", metadata, autoload_with=engine)
        uo_t = Table("unit_owners", metadata, autoload_with=engine)
        with Session(engine) as session:
            scope = _payment_scope(session, "Pre-0017 Org")
            owner_id = session.execute(uo_t.insert().values(
                public_uuid=str(uuid.uuid4()),
                organization_id=scope["organization_id"],
                apartment_id=scope["apartment_id"],
                owner_name="Owner Pre-0017",
                ownership_share_pct=Decimal("100.0000"),
                ownership_type="full_ownership",
                acquisition_reason="initial",
                is_active=True,
                created_at=now,
                updated_at=now,
            )).inserted_primary_key[0]
            bill_id = session.execute(eb_t.insert().values(
                public_uuid=str(uuid.uuid4()),
                organization_id=scope["organization_id"],
                building_id=scope["building_id"],
                apartment_id=scope["apartment_id"],
                title="Pre-0017 Standalone Bill",
                category="general",
                payer_responsibility="owner",
                include_in_monthly_sheet=False,
                track_settlement=True,
                billing_year=2026,
                billing_month=6,
                currency_original="EUR",
                exchange_rate_to_base=Decimal("1.000000"),
                base_currency="EUR",
                amount_base=Decimal("100.00"),
                created_at=now,
                updated_at=now,
                ingestion_source="manual",
                verification_status="verified",
                entry_direction="charge",
                origin_type="manual",
                manual_override=False,
            )).inserted_primary_key[0]
            ea_id = session.execute(ea_t.insert().values(
                public_uuid=str(uuid.uuid4()),
                organization_id=scope["organization_id"],
                expense_bill_id=bill_id,
                apartment_id=scope["apartment_id"],
                unit_owner_id=owner_id,
                payer_responsibility="owner",
                payer_name="Owner Pre-0017",
                share_pct=Decimal("100.0000"),
                currency="EUR",
                amount_due=Decimal("100.0000"),
                amount_paid=Decimal("0.0000"),
                status="unpaid",
                created_at=now,
                updated_at=now,
            )).inserted_primary_key[0]
            session.commit()

        command.upgrade(cfg, revision)
        with Session(engine) as session:
            bill_db = session.get(ExpenseBill, bill_id)
            ea_db = session.execute(
                select(ExpenseAllocation.building_id, ExpenseAllocation.collection_mode)
                .where(ExpenseAllocation.id == ea_id)
            ).one()
            assert bill_db is not None and bill_db.collection_mode == "standalone"
            assert ea_db is not None
            assert ea_db.building_id == scope["building_id"]
            assert ea_db.collection_mode == "standalone"

            # Guard 1: provider_payments blocks downgrade
            pp = ProviderPayment(
                organization_id=scope["organization_id"],
                building_id=scope["building_id"],
                expense_bill_id=bill_id,
                payment_date=date(2026, 6, 5),
                amount=Decimal("50.00"),
                funding_source="building_bank",
            )
            session.add(pp)
            session.commit()
            pp_id = pp.id

        with pytest.raises(RuntimeError, match="empty provider_payments table"):
            command.downgrade(cfg, previous)

        # Guard 2: expense_bills using 0017 fields blocks downgrade
        with Session(engine) as session:
            session.execute(ProviderPayment.__table__.delete().where(ProviderPayment.id == pp_id))
            bill_db = session.get(ExpenseBill, bill_id)
            bill_db.silo = "ownership"
            bill_db.beneficiary_type = "unit_owner"
            bill_db.beneficiary_unit_owner_id = owner_id
            session.commit()

        with pytest.raises(RuntimeError, match="expense_bills using 0017 fields"):
            command.downgrade(cfg, previous)

        # Guard 3: expense_allocations using 0017 links blocks downgrade
        with Session(engine) as session:
            bill_db = session.get(ExpenseBill, bill_id)
            bill_db.silo = "building"
            bill_db.beneficiary_type = "building"
            bill_db.beneficiary_unit_owner_id = None
            session.execute(ExpenseAllocation.__table__.update().where(ExpenseAllocation.id == ea_id).values(
                beneficiary_type="unit_owner", beneficiary_unit_owner_id=owner_id,
            ))
            session.commit()

        with pytest.raises(RuntimeError, match="expense_allocations using 0017 links"):
            command.downgrade(cfg, previous)
    finally:
        engine.dispose()


def test_0018_credits_models_portable_metadata():
    import app.db.models as models
    from app.database import Base

    assert _CREDIT_TABLES <= set(Base.metadata.tables)
    for model_name, table_name in (
        ("CreditSource", "credit_sources"),
        ("CreditEntry", "credit_entries"),
        ("InterSiloSettlement", "inter_silo_settlements"),
        ("LedgerReversal", "ledger_reversals"),
    ):
        model = getattr(models, model_name)
        table = Base.metadata.tables[table_name]
        assert model.__table__ is table
        assert model_name in models.__all__
        assert not table.c.organization_id.nullable
        assert not table.c.public_uuid.nullable
        assert isinstance(table.c.public_uuid.type, UUIDString)
        assert isinstance(table.c.created_at.type, UTCDateTime)
        for dialect in (sqlite.dialect(), postgresql.dialect()):
            assert f"CREATE TABLE {table_name}" in str(CreateTable(table).compile(dialect=dialect))

    assert isinstance(models.CreditSource.__table__.c.original_amount.type, MoneyDecimal)
    assert isinstance(models.CreditEntry.__table__.c.amount.type, MoneyDecimal)
    assert isinstance(models.InterSiloSettlement.__table__.c.amount.type, MoneyDecimal)
    assert isinstance(models.LedgerReversal.__table__.c.amount.type, MoneyDecimal)

    payment_cols = set(models.Payment.__table__.c.keys())
    assert {
        "actual_payer_name",
        "actual_payer_kind",
        "actual_payer_user_id",
        "recorded_by_user_id",
        "beneficiary_type",
        "beneficiary_unit_owner_id",
        "reverses_payment_id",
    } <= payment_cols


@pytest.mark.parametrize("schema", ["orm", "head"])
def test_0018_credits_round_trip_and_constraints(tmp_path, schema):
    from alembic import command
    from alembic.config import Config

    from app.database import Base
    from app.db.models import (
        Apartment,
        Building,
        CommonChargeAssessment,
        CommonChargeStatement,
        CreditEntry,
        CreditSource,
        ExpenseAllocation,
        ExpenseBill,
        IamOrganization,
        IamUser,
        InterSiloSettlement,
        Lease,
        LeasePayer,
        LedgerReversal,
        Payment,
        PaymentAllocation,
        RentCharge,
        RentChargePayer,
        UnitOwner,
    )

    url = f"sqlite:///{(tmp_path / f'credits_0018_{schema}.db').as_posix()}"
    engine = db_module.create_db_engine(url)
    try:
        if schema == "orm":
            Base.metadata.create_all(engine)
        else:
            cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
            cfg.set_main_option("sqlalchemy.url", url)
            command.upgrade(cfg, schema)

        with warnings.catch_warnings():
            warnings.simplefilter("error", SAWarning)
            with Session(engine) as session:
                org_a = IamOrganization(name="Org Credits A", **_ORG_LOCATION)
                org_b = IamOrganization(name="Org Credits B", **_ORG_LOCATION)
                user = IamUser(email="credits-admin@example.com")
                session.add_all([org_a, org_b, user])
                session.flush()

                b1 = Building(organization_id=org_a.id, name="Bldg 1", **_BUILDING_LOCATION)
                b_other = Building(organization_id=org_b.id, name="Bldg Other", **_BUILDING_LOCATION)
                session.add_all([b1, b_other])
                session.flush()

                apt_1 = Apartment(organization_id=org_a.id, building_id=b1.id, name="Α1")
                apt_other = Apartment(organization_id=org_b.id, building_id=b_other.id, name="Ο1")
                session.add_all([apt_1, apt_other])
                session.flush()

                owner_1 = UnitOwner(organization_id=org_a.id, apartment_id=apt_1.id, owner_name="Ιδιοκτήτης 1")
                owner_other = UnitOwner(organization_id=org_b.id, apartment_id=apt_other.id, owner_name="Other Owner")
                lease_1 = Lease(
                    organization_id=org_a.id,
                    apartment_id=apt_1.id,
                    tenant_name="Μισθωτής 1",
                    start_date=date(2026, 1, 1),
                    monthly_rent=Decimal("500.00"),
                    currency="EUR",
                )
                lease_other = Lease(
                    organization_id=org_b.id,
                    apartment_id=apt_other.id,
                    tenant_name="Other Tenant",
                    start_date=date(2026, 1, 1),
                    monthly_rent=Decimal("400.00"),
                    currency="EUR",
                )
                session.add_all([owner_1, owner_other, lease_1, lease_other])
                session.flush()

                payer_1 = LeasePayer(organization_id=org_a.id, lease_id=lease_1.id, payer_name="Μισθωτής 1")
                payer_other = LeasePayer(organization_id=org_b.id, lease_id=lease_other.id, payer_name="Other Tenant")
                stmt_1 = CommonChargeStatement(
                    organization_id=org_a.id, building_id=b1.id, year=2026, month=4,
                    status="issued", total_amount=Decimal("50.00"),
                )
                stmt_other = CommonChargeStatement(
                    organization_id=org_b.id, building_id=b_other.id, year=2026, month=4,
                    status="issued", total_amount=Decimal("50.00"),
                )
                session.add_all([payer_1, payer_other, stmt_1, stmt_other])
                session.flush()

                assess_1 = CommonChargeAssessment(
                    organization_id=org_a.id, statement_id=stmt_1.id, apartment_id=apt_1.id,
                    lease_id=lease_1.id, lease_payer_id=payer_1.id, amount_due=Decimal("50.00"),
                )
                assess_other = CommonChargeAssessment(
                    organization_id=org_b.id, statement_id=stmt_other.id, apartment_id=apt_other.id,
                    lease_id=lease_other.id, lease_payer_id=payer_other.id, amount_due=Decimal("50.00"),
                )
                gas_bill = ExpenseBill(
                    organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                    title="Φυσικό Αέριο 04/2026", billing_year=2026, billing_month=4,
                    amount_base=Decimal("60.00"), collection_mode="standalone",
                    status="issued", silo="building", beneficiary_type="building",
                )
                bill_other = ExpenseBill(
                    organization_id=org_b.id, building_id=b_other.id, apartment_id=apt_other.id,
                    title="Other Bill", billing_year=2026, billing_month=4,
                    amount_base=Decimal("60.00"), collection_mode="standalone",
                )
                rent_charge = RentCharge(
                    organization_id=org_a.id, lease_id=lease_1.id,
                    period_start=date(2026, 4, 1), period_end=date(2026, 5, 1),
                    coverage_from=date(2026, 4, 1), coverage_to=date(2026, 5, 1),
                    contractual_amount=Decimal("500.00"), amount_due=Decimal("500.00"),
                    currency="EUR",
                )
                rent_charge_other = RentCharge(
                    organization_id=org_b.id, lease_id=lease_other.id,
                    period_start=date(2026, 4, 1), period_end=date(2026, 5, 1),
                    coverage_from=date(2026, 4, 1), coverage_to=date(2026, 5, 1),
                    contractual_amount=Decimal("400.00"), amount_due=Decimal("400.00"),
                    currency="EUR",
                )
                session.add_all([assess_1, assess_other, gas_bill, bill_other, rent_charge, rent_charge_other])
                session.flush()

                gas_alloc = ExpenseAllocation(
                    organization_id=org_a.id, building_id=b1.id, expense_bill_id=gas_bill.id,
                    apartment_id=apt_1.id, lease_id=lease_1.id, lease_payer_id=payer_1.id,
                    collection_mode="standalone", payer_responsibility="tenant",
                    payer_name="Μισθωτής 1", share_pct=Decimal("100"), amount_due=Decimal("60.00"),
                )
                alloc_other = ExpenseAllocation(
                    organization_id=org_b.id, building_id=b_other.id, expense_bill_id=bill_other.id,
                    apartment_id=apt_other.id, lease_id=lease_other.id, lease_payer_id=payer_other.id,
                    collection_mode="standalone", payer_responsibility="tenant",
                    payer_name="Other Tenant", share_pct=Decimal("100"), amount_due=Decimal("60.00"),
                )
                rent_payer = RentChargePayer(
                    organization_id=org_a.id, rent_charge_id=rent_charge.id, payer_id=payer_1.id,
                    amount_responsible=Decimal("500.00"),
                )
                rent_payer_other = RentChargePayer(
                    organization_id=org_b.id, rent_charge_id=rent_charge_other.id, payer_id=payer_other.id,
                    amount_responsible=Decimal("400.00"),
                )
                session.add_all([gas_alloc, alloc_other, rent_payer, rent_payer_other])
                session.flush()

                # 1. Single combined receipt identity allocating across all three domains
                combined_payment = Payment(
                    organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                    lease_id=lease_1.id, lease_payer_id=payer_1.id,
                    payment_domain="combined", payment_date=date(2026, 4, 5),
                    amount_base=Decimal("650.00"), base_currency="EUR",
                    actual_payer_name="Πατέρας Μισθωτή", actual_payer_kind="third_party",
                    recorded_by_user_id=user.id,
                    beneficiary_type="unit_owner", beneficiary_unit_owner_id=owner_1.id,
                    idempotency_operation="create", idempotency_key="pay-combined-1",
                )
                other_org_payment = Payment(
                    organization_id=org_b.id, building_id=b_other.id, apartment_id=apt_other.id,
                    lease_id=lease_other.id, lease_payer_id=payer_other.id,
                    payment_domain="common_charges", payment_date=date(2026, 4, 5),
                    amount_base=Decimal("50.00"), base_currency="EUR",
                )
                session.add_all([combined_payment, other_org_payment])
                session.flush()

                pa_cc = PaymentAllocation(
                    organization_id=org_a.id, payment_id=combined_payment.id,
                    payment_domain="common_charges", target_type="common_charge_assessment",
                    common_charge_assessment_id=assess_1.id, lease_payer_id=payer_1.id,
                    allocated_amount=Decimal("50.00"),
                )
                pa_bill = PaymentAllocation(
                    organization_id=org_a.id, payment_id=combined_payment.id,
                    payment_domain="private_bill", target_type="specific_bill",
                    expense_bill_id=gas_bill.id, expense_allocation_id=gas_alloc.id,
                    lease_payer_id=payer_1.id, allocated_amount=Decimal("60.00"),
                )
                pa_rent = PaymentAllocation(
                    organization_id=org_a.id, payment_id=combined_payment.id,
                    payment_domain="rent", target_type="rent",
                    rent_charge_payer_id=rent_payer.id, lease_payer_id=payer_1.id,
                    allocated_amount=Decimal("500.00"),
                )
                payment_rev = Payment(
                    organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                    lease_id=lease_1.id, lease_payer_id=payer_1.id,
                    payment_domain="combined", payment_date=date(2026, 4, 6),
                    amount_base=Decimal("650.00"), base_currency="EUR",
                    reverses_payment_id=combined_payment.id,
                    idempotency_operation="reverse", idempotency_key="pay-rev-1",
                )
                session.add_all([pa_cc, pa_bill, pa_rent, payment_rev])
                session.flush()

                # 2. Credit sources (ownership overpayment + building owner third-party expense)
                cs_rent = CreditSource(
                    organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                    payer_responsibility="tenant", payer_role="primary_tenant",
                    lease_id=lease_1.id, lease_payer_id=payer_1.id,
                    silo="ownership", beneficiary_type="unit_owner",
                    beneficiary_unit_owner_id=owner_1.id,
                    source_type="overpayment", original_amount=Decimal("40.00"),
                    currency="EUR", effective_date=date(2026, 4, 5),
                    payment_id=combined_payment.id, recorded_by_user_id=user.id,
                    idempotency_key="cs-rent-1",
                )
                cs_owner = CreditSource(
                    organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                    payer_responsibility="owner", payer_role="unit_owner",
                    unit_owner_id=owner_1.id,
                    silo="building", beneficiary_type="building",
                    source_type="third_party_expense", original_amount=Decimal("30.00"),
                    currency="EUR", effective_date=date(2026, 4, 7),
                    expense_bill_id=gas_bill.id, recorded_by_user_id=user.id,
                    idempotency_key="cs-owner-1",
                )
                session.add_all([cs_rent, cs_owner])
                session.flush()

                # 3. Credit entries: application (with inter-silo counterpart), refund, reversal
                group_uuid = str(uuid.uuid4())
                ce_app = CreditEntry(
                    organization_id=org_a.id, credit_source_id=cs_rent.id,
                    entry_type="application", amount=Decimal("25.00"), currency="EUR",
                    effective_date=date(2026, 4, 8),
                    target_type="common_charge_assessment",
                    common_charge_assessment_id=assess_1.id,
                    counterpart_group_uuid=group_uuid, recorded_by_user_id=user.id,
                    idempotency_key="ce-app-1",
                )
                ce_refund = CreditEntry(
                    organization_id=org_a.id, credit_source_id=cs_rent.id,
                    entry_type="refund", amount=Decimal("15.00"), currency="EUR",
                    effective_date=date(2026, 4, 9), recorded_by_user_id=user.id,
                    idempotency_key="ce-ref-1",
                )
                ce_standalone = CreditEntry(
                    organization_id=org_a.id, credit_source_id=cs_owner.id,
                    entry_type="application", amount=Decimal("20.00"), currency="EUR",
                    effective_date=date(2026, 4, 9),
                    target_type="expense_allocation", expense_allocation_id=gas_alloc.id,
                    idempotency_key="ce-app-2",
                )
                session.add_all([ce_app, ce_refund, ce_standalone])
                session.flush()

                ce_rev = CreditEntry(
                    organization_id=org_a.id, credit_source_id=cs_rent.id,
                    entry_type="reversal", amount=Decimal("15.00"), currency="EUR",
                    effective_date=date(2026, 4, 10), reverses_entry_id=ce_refund.id,
                    recorded_by_user_id=user.id, idempotency_key="ce-rev-1",
                )

                # 4. Paired inter-silo settlement (ownership -> building) with separate cash settlement
                settlement = InterSiloSettlement(
                    organization_id=org_a.id, counterpart_group_uuid=group_uuid,
                    building_id=b1.id, apartment_id=apt_1.id,
                    payer_responsibility="tenant", lease_id=lease_1.id, lease_payer_id=payer_1.id,
                    from_silo="ownership", to_silo="building",
                    from_beneficiary_type="unit_owner", from_beneficiary_unit_owner_id=owner_1.id,
                    to_beneficiary_type="building",
                    credit_entry_id=ce_app.id, amount=Decimal("25.00"), currency="EUR",
                    effective_date=date(2026, 4, 8), cash_status="pending",
                    recorded_by_user_id=user.id, idempotency_key="iss-1",
                    notes="Συμψηφισμός κατόπιν συνεννόησης",
                )

                # 5. Append-only reversal ledger entry
                reversal = LedgerReversal(
                    organization_id=org_a.id, original_entity_type="credit_entry",
                    original_entity_id=ce_refund.id, original_entity_uuid=ce_refund.public_uuid,
                    amount=Decimal("15.00"), currency="EUR",
                    reason="Διόρθωση επιστροφής",
                    effective_at=datetime(2026, 4, 10, 12, 0, tzinfo=timezone.utc),
                    building_id=b1.id, apartment_id=apt_1.id,
                    lease_id=lease_1.id, lease_payer_id=payer_1.id,
                    counterpart_group_uuid=group_uuid, recorded_by_user_id=user.id,
                    idempotency_key="rev-1",
                )
                session.add_all([ce_rev, settlement, reversal])
                session.commit()

                assert len(combined_payment.allocations) == 3
                assert {a.payment_domain for a in combined_payment.allocations} == {
                    "common_charges",
                    "private_bill",
                    "rent",
                }
                assert len(cs_rent.entries) == 3
                assert settlement.credit_entry is ce_app
                assert reversal.effective_at.tzinfo == timezone.utc

                # Transition inter-silo cash status to settled
                settlement.cash_status = "settled"
                settlement.cash_settled_at = datetime(2026, 4, 11, 9, 0, tzinfo=timezone.utc)
                settlement.cash_settlement_reference = "SEPA-2026-0411"
                settlement.cash_settled_by_user_id = user.id
                session.commit()

                invalid_ops = [
                    # PaymentAllocation cannot use 'combined'
                    (PaymentAllocation(
                        organization_id=org_a.id, payment_id=combined_payment.id,
                        payment_domain="combined", target_type="common_charge_assessment",
                        common_charge_assessment_id=assess_1.id, allocated_amount=Decimal("10"),
                    ), r"ck_payment_allocations_(payment_domain|domain_target)"),
                    # PaymentAllocation cross-org assessment
                    (PaymentAllocation(
                        organization_id=org_a.id, payment_id=combined_payment.id,
                        payment_domain="common_charges", target_type="common_charge_assessment",
                        common_charge_assessment_id=assess_other.id, allocated_amount=Decimal("10"),
                    ), "FOREIGN KEY constraint failed"),
                    # PaymentAllocation cross-org bill
                    (PaymentAllocation(
                        organization_id=org_a.id, payment_id=combined_payment.id,
                        payment_domain="private_bill", target_type="specific_bill",
                        expense_bill_id=bill_other.id, allocated_amount=Decimal("10"),
                    ), "FOREIGN KEY constraint failed"),
                    # Payment duplicate reversal
                    (Payment(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        payment_domain="combined", payment_date=date(2026, 4, 7),
                        amount_base=Decimal("650.00"), reverses_payment_id=combined_payment.id,
                    ), "UNIQUE constraint failed"),
                    # Payment cross-org reversal
                    (Payment(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        payment_domain="common_charges", payment_date=date(2026, 4, 7),
                        amount_base=Decimal("50.00"), reverses_payment_id=other_org_payment.id,
                    ), "FOREIGN KEY constraint failed"),
                    # Payment invalid actual_payer_kind
                    (Payment(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        payment_domain="common_charges", payment_date=date(2026, 4, 7),
                        amount_base=Decimal("10.00"), actual_payer_kind="unknown",
                    ), "ck_payments_actual_payer_kind"),
                    # CreditSource tenant missing lease_payer_id
                    (CreditSource(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        payer_responsibility="tenant", payer_role="primary_tenant",
                        lease_id=lease_1.id, lease_payer_id=None,
                        silo="building", beneficiary_type="building",
                        source_type="correction", original_amount=Decimal("10.00"),
                        currency="EUR", effective_date=date(2026, 4, 10),
                    ), "ck_credit_sources_relationship_payer_target"),
                    # CreditSource duplicate idempotency_key within org
                    (CreditSource(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        payer_responsibility="owner", payer_role="unit_owner",
                        unit_owner_id=owner_1.id, silo="building", beneficiary_type="building",
                        source_type="correction", original_amount=Decimal("10.00"),
                        currency="EUR", effective_date=date(2026, 4, 10),
                        idempotency_key="cs-rent-1",
                    ), "UNIQUE constraint failed"),
                    # CreditSource cross-org payment_id
                    (CreditSource(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        payer_responsibility="owner", payer_role="unit_owner",
                        unit_owner_id=owner_1.id, silo="building", beneficiary_type="building",
                        source_type="overpayment", original_amount=Decimal("10.00"),
                        currency="EUR", effective_date=date(2026, 4, 10),
                        payment_id=other_org_payment.id,
                    ), "FOREIGN KEY constraint failed"),
                    # CreditEntry currency mismatch vs parent CreditSource
                    (CreditEntry(
                        organization_id=org_a.id, credit_source_id=cs_rent.id,
                        entry_type="refund", amount=Decimal("5.00"), currency="USD",
                        effective_date=date(2026, 4, 10),
                    ), "FOREIGN KEY constraint failed"),
                    # CreditEntry application without target
                    (CreditEntry(
                        organization_id=org_a.id, credit_source_id=cs_rent.id,
                        entry_type="application", amount=Decimal("5.00"), currency="EUR",
                        effective_date=date(2026, 4, 10),
                    ), "ck_credit_entries_application_target"),
                    # CreditEntry refund with target
                    (CreditEntry(
                        organization_id=org_a.id, credit_source_id=cs_rent.id,
                        entry_type="refund", amount=Decimal("5.00"), currency="EUR",
                        effective_date=date(2026, 4, 10),
                        target_type="common_charge_assessment",
                        common_charge_assessment_id=assess_1.id,
                    ), "ck_credit_entries_application_target"),
                    # CreditEntry cross-org target
                    (CreditEntry(
                        organization_id=org_a.id, credit_source_id=cs_rent.id,
                        entry_type="application", amount=Decimal("5.00"), currency="EUR",
                        effective_date=date(2026, 4, 10),
                        target_type="rent_charge_payer", rent_charge_payer_id=rent_payer_other.id,
                    ), "FOREIGN KEY constraint failed"),
                    # CreditEntry duplicate reversal of same entry
                    (CreditEntry(
                        organization_id=org_a.id, credit_source_id=cs_rent.id,
                        entry_type="reversal", amount=Decimal("15.00"), currency="EUR",
                        effective_date=date(2026, 4, 10), reverses_entry_id=ce_refund.id,
                    ), "UNIQUE constraint failed"),
                    # CreditEntry cross-source reversal
                    (CreditEntry(
                        organization_id=org_a.id, credit_source_id=cs_owner.id,
                        entry_type="reversal", amount=Decimal("25.00"), currency="EUR",
                        effective_date=date(2026, 4, 10), reverses_entry_id=ce_app.id,
                    ), "FOREIGN KEY constraint failed"),
                    # CreditEntry duplicate idempotency_key within org
                    (CreditEntry(
                        organization_id=org_a.id, credit_source_id=cs_owner.id,
                        entry_type="refund", amount=Decimal("5.00"), currency="EUR",
                        effective_date=date(2026, 4, 10), idempotency_key="ce-app-1",
                    ), "UNIQUE constraint failed"),
                    # InterSiloSettlement same silo
                    (InterSiloSettlement(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        payer_responsibility="tenant", lease_id=lease_1.id, lease_payer_id=payer_1.id,
                        from_silo="building", to_silo="building",
                        from_beneficiary_type="building", to_beneficiary_type="building",
                        credit_entry_id=ce_standalone.id, amount=Decimal("20.00"), currency="EUR",
                        effective_date=date(2026, 4, 10),
                    ), "ck_inter_silo_settlements_distinct_silos"),
                    # InterSiloSettlement settled without timestamp
                    (InterSiloSettlement(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        payer_responsibility="owner", unit_owner_id=owner_1.id,
                        from_silo="building", to_silo="ownership",
                        from_beneficiary_type="building",
                        to_beneficiary_type="unit_owner", to_beneficiary_unit_owner_id=owner_1.id,
                        credit_entry_id=ce_standalone.id, amount=Decimal("20.00"), currency="EUR",
                        effective_date=date(2026, 4, 10), cash_status="settled",
                    ), "ck_inter_silo_settlements_cash_settlement_state"),
                    # InterSiloSettlement duplicate credit_entry_id
                    (InterSiloSettlement(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_1.id,
                        payer_responsibility="tenant", lease_id=lease_1.id, lease_payer_id=payer_1.id,
                        from_silo="ownership", to_silo="building",
                        from_beneficiary_type="unit_owner", from_beneficiary_unit_owner_id=owner_1.id,
                        to_beneficiary_type="building",
                        credit_entry_id=ce_app.id, amount=Decimal("25.00"), currency="EUR",
                        effective_date=date(2026, 4, 10),
                    ), "UNIQUE constraint failed"),
                    # LedgerReversal duplicate reversal of same entity
                    (LedgerReversal(
                        organization_id=org_a.id, original_entity_type="credit_entry",
                        original_entity_id=ce_refund.id, original_entity_uuid=ce_refund.public_uuid,
                        amount=Decimal("15.00"), currency="EUR",
                        reason="Duplicate", effective_at=datetime(2026, 4, 11, tzinfo=timezone.utc),
                    ), "UNIQUE constraint failed"),
                    # LedgerReversal duplicate idempotency_key within org
                    (LedgerReversal(
                        organization_id=org_a.id, original_entity_type="payment",
                        original_entity_id=combined_payment.id,
                        original_entity_uuid=combined_payment.public_uuid,
                        amount=Decimal("650.00"), currency="EUR",
                        reason="Replay key", effective_at=datetime(2026, 4, 11, tzinfo=timezone.utc),
                        idempotency_key="rev-1",
                    ), "UNIQUE constraint failed"),
                    # LedgerReversal empty reason
                    (LedgerReversal(
                        organization_id=org_a.id, original_entity_type="payment",
                        original_entity_id=combined_payment.id,
                        original_entity_uuid=combined_payment.public_uuid,
                        amount=Decimal("650.00"), currency="EUR",
                        reason="   ", effective_at=datetime(2026, 4, 11, tzinfo=timezone.utc),
                    ), "ck_ledger_reversals_required_reason"),
                ]
                for bad_row, pattern in invalid_ops:
                    with pytest.raises(IntegrityError, match=pattern), session.begin_nested():
                        session.add(bad_row)
                        session.flush()

                # ON DELETE RESTRICT checks
                for protected in (cs_rent, ce_app, combined_payment):
                    with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"), session.begin_nested():
                        session.delete(protected)
                        session.flush()
    finally:
        engine.dispose()


def test_0018_empty_db_upgrade_downgrade_and_guards(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import (
        CommonChargeAssessment,
        CommonChargeStatement,
        CreditSource,
        Lease,
        LeasePayer,
        Payment,
        PaymentAllocation,
    )

    url = f"sqlite:///{(tmp_path / 'credits_0018_cycle.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    previous, revision = "0017_expenses", "0018_credits"
    command.upgrade(cfg, previous)
    engine = db_module.create_db_engine(url)

    def snapshot_schema():
        insp = inspect(engine)
        return {
            table: (
                {c["name"] for c in insp.get_columns(table)},
                {idx["name"]: idx for idx in insp.get_indexes(table)},
                {ck["name"]: ck for ck in insp.get_check_constraints(table)},
                {
                    (
                        fk["name"],
                        tuple(fk["constrained_columns"]),
                        fk["referred_table"],
                        tuple(fk["referred_columns"]),
                        fk["options"].get("ondelete"),
                    )
                    for fk in insp.get_foreign_keys(table)
                },
            )
            for table in (
                "common_charge_assessments",
                "expense_allocations",
                "payments",
                "payment_allocations",
            )
        }

    try:
        # 1. Empty DB upgrade -> downgrade restores exact 0017 schema
        before = snapshot_schema()
        command.upgrade(cfg, revision)
        assert _CREDIT_TABLES <= set(inspect(engine).get_table_names())

        command.downgrade(cfg, previous)
        assert _CREDIT_TABLES.isdisjoint(inspect(engine).get_table_names())
        assert snapshot_schema() == before

        # 2. Pre-0018 payment rows upgrade cleanly and downgrade guards block 0018 data
        now = datetime(2026, 4, 1)
        metadata = MetaData()
        p_t = Table("payments", metadata, autoload_with=engine)
        ccs_t = Table("common_charge_statements", metadata, autoload_with=engine)
        with Session(engine) as session:
            scope = _payment_scope(session, "Pre-0018 Credits Org")
            lease = Lease(
                organization_id=scope["organization_id"],
                apartment_id=scope["apartment_id"],
                tenant_name="Tenant Pre-0018",
                start_date=date(2026, 1, 1),
            )
            session.add(lease)
            session.flush()
            payer = LeasePayer(
                organization_id=scope["organization_id"],
                lease_id=lease.id,
                payer_name="Tenant Pre-0018",
            )
            session.add(payer)
            session.flush()
            stmt_id = session.execute(ccs_t.insert().values(
                public_uuid=str(uuid.uuid4()),
                organization_id=scope["organization_id"],
                building_id=scope["building_id"],
                year=2026,
                month=4,
                status="issued",
                total_amount=Decimal("40.0000"),
                currency="EUR",
                created_at=now,
                updated_at=now,
            )).inserted_primary_key[0]
            assess = CommonChargeAssessment(
                organization_id=scope["organization_id"],
                statement_id=stmt_id,
                apartment_id=scope["apartment_id"],
                lease_id=lease.id,
                lease_payer_id=payer.id,
                amount_due=Decimal("40.00"),
            )
            session.add(assess)
            session.flush()
            lease_id, payer_id, assess_id = lease.id, payer.id, assess.id

            pay_id = session.execute(p_t.insert().values(
                public_uuid=str(uuid.uuid4()),
                organization_id=scope["organization_id"],
                building_id=scope["building_id"],
                apartment_id=scope["apartment_id"],
                lease_id=lease_id,
                lease_payer_id=payer_id,
                payer_type="tenant",
                payment_date=date(2026, 4, 5),
                payment_method="bank_transfer",
                currency_original="EUR",
                exchange_rate_to_base=Decimal("1.000000"),
                base_currency="EUR",
                amount_base=Decimal("40.00"),
                withholding_tax_amount=Decimal("0.00"),
                verification_status="verified",
                payment_domain="common_charges",
                idempotency_operation="create",
                created_at=now,
                updated_at=now,
            )).inserted_primary_key[0]
            session.commit()

        command.upgrade(cfg, revision)
        meta_0018 = MetaData()
        cs_0018 = Table("credit_sources", meta_0018, autoload_with=engine)
        pa_0018 = Table("payment_allocations", meta_0018, autoload_with=engine)
        with Session(engine) as session:
            pay_db = session.get(Payment, pay_id)
            assert pay_db is not None
            assert pay_db.actual_payer_kind == "obligor"
            assert pay_db.beneficiary_type == "building"

            # Guard 1: populated credit_sources blocks downgrade
            cs_id = session.execute(cs_0018.insert().values(
                public_uuid=str(uuid.uuid4()),
                organization_id=scope["organization_id"],
                building_id=scope["building_id"],
                apartment_id=scope["apartment_id"],
                payer_responsibility="tenant",
                payer_role="primary_tenant",
                lease_id=lease_id,
                lease_payer_id=payer_id,
                silo="building",
                beneficiary_type="building",
                source_type="overpayment",
                original_amount=Decimal("10.00"),
                currency="EUR",
                effective_date=date(2026, 4, 5),
                is_restricted=False,
                payment_id=pay_id,
                created_at=now,
            )).inserted_primary_key[0]
            session.commit()

        with pytest.raises(RuntimeError, match="empty credit_sources table"):
            command.downgrade(cfg, previous)

        # Guard 2: payment using 0018 fields ('combined') blocks downgrade
        with Session(engine) as session:
            session.execute(cs_0018.delete().where(cs_0018.c.id == cs_id))
            pay_db = session.get(Payment, pay_id)
            pay_db.payment_domain = "combined"
            session.commit()

        with pytest.raises(RuntimeError, match="payments using 0018 fields"):
            command.downgrade(cfg, previous)

        # Guard 3: cross-domain payment_allocation blocks downgrade
        with Session(engine) as session:
            pay_db = session.get(Payment, pay_id)
            pay_db.payment_domain = "private_bill"
            session.execute(pa_0018.insert().values(
                public_uuid=str(uuid.uuid4()),
                organization_id=scope["organization_id"],
                payment_id=pay_id,
                payment_domain="common_charges",
                target_type="common_charge_assessment",
                common_charge_assessment_id=assess_id,
                lease_payer_id=payer_id,
                allocated_amount=Decimal("40.00"),
                created_at=now,
            ))
            session.commit()

        with pytest.raises(RuntimeError, match="matching payment_domain"):
            command.downgrade(cfg, previous)
    finally:
        engine.dispose()


def test_0019_advances_lifecycle_settlement_uniqueness_and_constraints(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import (
        AdvanceCommitment,
        AdvanceRequest,
        AdvanceSettlement,
        AllocationProfile,
        Apartment,
        Building,
        CreditEntry,
        CreditSource,
        ExpenseAllocation,
        ExpenseBill,
        IamOrganization,
        IamUser,
        Lease,
        LeasePayer,
        OilPurchase,
        Payment,
        PaymentAllocation,
    )

    url = f"sqlite:///{(tmp_path / 'advances_0019.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
    engine = db_module.create_db_engine(url)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", SAWarning)
            with Session(engine) as session:
                org_a = IamOrganization(name="Org Advances A", **_ORG_LOCATION)
                org_b = IamOrganization(name="Org Advances B", **_ORG_LOCATION)
                user = IamUser(email="advances-admin@example.com")
                session.add_all([org_a, org_b, user])
                session.flush()

                b1 = Building(organization_id=org_a.id, name="Πολυκατοικία Α", **_BUILDING_LOCATION)
                b2 = Building(organization_id=org_a.id, name="Πολυκατοικία Β", **_BUILDING_LOCATION)
                b_other = Building(organization_id=org_b.id, name="Other Org Building", **_BUILDING_LOCATION)
                session.add_all([b1, b2, b_other])
                session.flush()

                prof_oil = AllocationProfile(
                    organization_id=org_a.id,
                    building_id=b1.id,
                    name="Θέρμανση",
                )
                apt_a = Apartment(organization_id=org_a.id, building_id=b1.id, name="A")
                apt_b = Apartment(organization_id=org_a.id, building_id=b1.id, name="B")
                apt_c = Apartment(organization_id=org_a.id, building_id=b1.id, name="C")
                apt_b2 = Apartment(organization_id=org_a.id, building_id=b2.id, name="B2-1")
                apt_other = Apartment(organization_id=org_b.id, building_id=b_other.id, name="O1")
                session.add_all([prof_oil, apt_a, apt_b, apt_c, apt_b2, apt_other])
                session.flush()

                lease_a = Lease(
                    organization_id=org_a.id, apartment_id=apt_a.id,
                    tenant_name="Μισθωτής Α", start_date=date(2026, 1, 1),
                )
                lease_b = Lease(
                    organization_id=org_a.id, apartment_id=apt_b.id,
                    tenant_name="Μισθωτής Β", start_date=date(2026, 1, 1),
                )
                lease_c = Lease(
                    organization_id=org_a.id, apartment_id=apt_c.id,
                    tenant_name="Μισθωτής Γ", start_date=date(2026, 1, 1),
                )
                lease_other = Lease(
                    organization_id=org_b.id, apartment_id=apt_other.id,
                    tenant_name="Other Tenant", start_date=date(2026, 1, 1),
                )
                session.add_all([lease_a, lease_b, lease_c, lease_other])
                session.flush()

                payer_a = LeasePayer(organization_id=org_a.id, lease_id=lease_a.id, payer_name="Μισθωτής Α")
                payer_b = LeasePayer(organization_id=org_a.id, lease_id=lease_b.id, payer_name="Μισθωτής Β")
                payer_c = LeasePayer(organization_id=org_a.id, lease_id=lease_c.id, payer_name="Μισθωτής Γ")
                payer_other = LeasePayer(organization_id=org_b.id, lease_id=lease_other.id, payer_name="Other")
                session.add_all([payer_a, payer_b, payer_c, payer_other])
                session.flush()

                # 1. Create and issue earmarked advance request (1.000 EUR: A=300, B=400, C=300)
                req = AdvanceRequest(
                    organization_id=org_a.id,
                    building_id=b1.id,
                    title="Προκαταβολή πετρελαίου",
                    purpose_type="oil_purchase",
                    payer_responsibility="tenant",
                    allocation_profile_id=prof_oil.id,
                    total_requested=Decimal("1000.00"),
                    currency="EUR",
                    status="issued",
                    issued_at=datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc),
                    due_date=date(2026, 11, 10),
                    created_by_user_id=user.id,
                    idempotency_key="adv-req-1",
                )
                req_second = AdvanceRequest(
                    organization_id=org_a.id,
                    building_id=b1.id,
                    title="Δεύτερο αίτημα",
                    purpose_type="repair",
                    payer_responsibility="tenant",
                    total_requested=Decimal("500.00"),
                    currency="EUR",
                    status="issued",
                    issued_at=datetime(2026, 11, 2, 10, 0, tzinfo=timezone.utc),
                )
                req_cancelled = AdvanceRequest(
                    organization_id=org_a.id,
                    building_id=b1.id,
                    title="Ακυρωμένο αίτημα",
                    purpose_type="equipment",
                    payer_responsibility="owner",
                    total_requested=Decimal("200.00"),
                    currency="EUR",
                    status="cancelled",
                    cancelled_at=datetime(2026, 11, 3, 10, 0, tzinfo=timezone.utc),
                )
                session.add_all([req, req_second, req_cancelled])
                session.flush()

                comm_a = AdvanceCommitment(
                    organization_id=org_a.id, advance_request_id=req.id, building_id=b1.id,
                    apartment_id=apt_a.id, payer_responsibility="tenant", payer_role="primary_tenant",
                    lease_id=lease_a.id, lease_payer_id=payer_a.id, silo="building",
                    beneficiary_type="building", currency="EUR",
                    requested_amount=Decimal("300.00"), collected_amount=Decimal("300.00"),
                )
                comm_b = AdvanceCommitment(
                    organization_id=org_a.id, advance_request_id=req.id, building_id=b1.id,
                    apartment_id=apt_b.id, payer_responsibility="tenant", payer_role="primary_tenant",
                    lease_id=lease_b.id, lease_payer_id=payer_b.id, silo="building",
                    beneficiary_type="building", currency="EUR",
                    requested_amount=Decimal("400.00"), collected_amount=Decimal("200.00"),
                )
                comm_c = AdvanceCommitment(
                    organization_id=org_a.id, advance_request_id=req.id, building_id=b1.id,
                    apartment_id=apt_c.id, payer_responsibility="tenant", payer_role="primary_tenant",
                    lease_id=lease_c.id, lease_payer_id=payer_c.id, silo="building",
                    beneficiary_type="building", currency="EUR",
                    requested_amount=Decimal("300.00"), collected_amount=Decimal("300.00"),
                )
                session.add_all([comm_a, comm_b, comm_c])
                session.flush()

                # 2. Earmarked collections via PaymentAllocation(target_type='advance_request_payer')
                pay_a = Payment(
                    organization_id=org_a.id, building_id=b1.id, apartment_id=apt_a.id,
                    lease_id=lease_a.id, lease_payer_id=payer_a.id,
                    payment_domain="common_charges", payment_date=date(2026, 11, 5),
                    amount_base=Decimal("300.00"), base_currency="EUR",
                )
                pay_b = Payment(
                    organization_id=org_a.id, building_id=b1.id, apartment_id=apt_b.id,
                    lease_id=lease_b.id, lease_payer_id=payer_b.id,
                    payment_domain="common_charges", payment_date=date(2026, 11, 6),
                    amount_base=Decimal("200.00"), base_currency="EUR",
                )
                pay_c = Payment(
                    organization_id=org_a.id, building_id=b1.id, apartment_id=apt_c.id,
                    lease_id=lease_c.id, lease_payer_id=payer_c.id,
                    payment_domain="common_charges", payment_date=date(2026, 11, 7),
                    amount_base=Decimal("300.00"), base_currency="EUR",
                )
                session.add_all([pay_a, pay_b, pay_c])
                session.flush()

                pa_a = PaymentAllocation(
                    organization_id=org_a.id, payment_id=pay_a.id,
                    payment_domain="common_charges", target_type="advance_request_payer",
                    advance_commitment_id=comm_a.id, lease_payer_id=payer_a.id,
                    allocated_amount=Decimal("300.00"),
                )
                pa_b = PaymentAllocation(
                    organization_id=org_a.id, payment_id=pay_b.id,
                    payment_domain="common_charges", target_type="advance_request_payer",
                    advance_commitment_id=comm_b.id, lease_payer_id=payer_b.id,
                    allocated_amount=Decimal("200.00"),
                )
                pa_c = PaymentAllocation(
                    organization_id=org_a.id, payment_id=pay_c.id,
                    payment_domain="common_charges", target_type="advance_request_payer",
                    advance_commitment_id=comm_c.id, lease_payer_id=payer_c.id,
                    allocated_amount=Decimal("300.00"),
                )
                session.add_all([pa_a, pa_b, pa_c])
                session.flush()

                # 3. Actual oil purchase (950 EUR) + settlement (A: -15 credit, B: +180 receivable, C: -15 credit)
                oil_purchase = OilPurchase(
                    organization_id=org_a.id, building_id=b1.id,
                    purchase_date=date(2026, 11, 15), liters=Decimal("760.00"),
                    price_per_liter=Decimal("1.2500"), total_cost=Decimal("950.00"),
                    billing_year=2026, billing_month=11,
                )
                oil_purchase_b2 = OilPurchase(
                    organization_id=org_a.id, building_id=b2.id,
                    purchase_date=date(2026, 11, 15), liters=Decimal("400.00"),
                    price_per_liter=Decimal("1.2500"), total_cost=Decimal("500.00"),
                )
                actual_bill = ExpenseBill(
                    organization_id=org_a.id, building_id=b1.id,
                    title="Αγορά πετρελαίου 950 €",
                    allocation_profile_id=prof_oil.id,
                    billing_year=2026, billing_month=11,
                    amount_base=Decimal("950.00"), base_currency="EUR",
                    collection_mode="standalone", status="issued",
                    origin_type="advance_settlement",
                    issued_at=datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc),
                )
                actual_bill_b2 = ExpenseBill(
                    organization_id=org_a.id, building_id=b2.id,
                    title="Bill B2", billing_year=2026, billing_month=11,
                    amount_base=Decimal("500.00"), base_currency="EUR",
                    collection_mode="standalone", status="issued",
                )
                session.add_all([oil_purchase, oil_purchase_b2, actual_bill, actual_bill_b2])
                session.flush()

                settled_at = datetime(2026, 11, 15, 12, 5, tzinfo=timezone.utc)
                req.status = "settled"
                req.settled_at = settled_at
                req.expense_bill_id = actual_bill.id
                req.oil_purchase_id = oil_purchase.id

                settlement = AdvanceSettlement(
                    organization_id=org_a.id, building_id=b1.id,
                    advance_request_id=req.id,
                    expense_bill_id=actual_bill.id, oil_purchase_id=oil_purchase.id,
                    actual_total_amount=Decimal("950.00"),
                    collected_total_amount=Decimal("800.00"),
                    currency="EUR", settled_at=settled_at,
                    recorded_by_user_id=user.id, idempotency_key="adv-settle-1",
                )
                session.add(settlement)
                session.flush()

                cs_a = CreditSource(
                    organization_id=org_a.id, building_id=b1.id, apartment_id=apt_a.id,
                    payer_responsibility="tenant", payer_role="primary_tenant",
                    lease_id=lease_a.id, lease_payer_id=payer_a.id,
                    silo="building", beneficiary_type="building",
                    source_type="advance_settlement", original_amount=Decimal("15.00"),
                    currency="EUR", effective_date=date(2026, 11, 15),
                    advance_settlement_id=settlement.id, recorded_by_user_id=user.id,
                )
                cs_c = CreditSource(
                    organization_id=org_a.id, building_id=b1.id, apartment_id=apt_c.id,
                    payer_responsibility="tenant", payer_role="primary_tenant",
                    lease_id=lease_c.id, lease_payer_id=payer_c.id,
                    silo="building", beneficiary_type="building",
                    source_type="advance_settlement", original_amount=Decimal("15.00"),
                    currency="EUR", effective_date=date(2026, 11, 15),
                    advance_settlement_id=settlement.id, recorded_by_user_id=user.id,
                )
                alloc_b = ExpenseAllocation(
                    organization_id=org_a.id, building_id=b1.id, expense_bill_id=actual_bill.id,
                    apartment_id=apt_b.id, lease_id=lease_b.id, lease_payer_id=payer_b.id,
                    collection_mode="standalone", payer_responsibility="tenant",
                    payer_name="Μισθωτής Β", share_pct=Decimal("40"), amount_due=Decimal("180.00"),
                )
                session.add_all([cs_a, cs_c, alloc_b])
                session.flush()

                comm_a.actual_share_amount = Decimal("285.00")
                comm_a.settled_credit_source_id = cs_a.id
                comm_b.actual_share_amount = Decimal("380.00")
                comm_b.settled_expense_allocation_id = alloc_b.id
                comm_c.actual_share_amount = Decimal("285.00")
                comm_c.settled_credit_source_id = cs_c.id

                # CreditEntry can also target an advance commitment
                comm_second_a = AdvanceCommitment(
                    organization_id=org_a.id, advance_request_id=req_second.id, building_id=b1.id,
                    apartment_id=apt_a.id, payer_responsibility="tenant", payer_role="primary_tenant",
                    lease_id=lease_a.id, lease_payer_id=payer_a.id, silo="building",
                    beneficiary_type="building", currency="EUR",
                    requested_amount=Decimal("150.00"), collected_amount=Decimal("0.00"),
                )
                session.add(comm_second_a)
                session.flush()

                ce_adv = CreditEntry(
                    organization_id=org_a.id, credit_source_id=cs_a.id,
                    entry_type="application", amount=Decimal("15.00"), currency="EUR",
                    effective_date=date(2026, 11, 16),
                    target_type="advance_request_payer", advance_commitment_id=comm_second_a.id,
                )
                session.add(ce_adv)
                session.commit()

                assert len(req.commitments) == 3
                assert req.settlement is settlement
                assert comm_a.settled_credit_source is cs_a
                assert comm_b.settled_expense_allocation is alloc_b
                assert len(comm_a.payment_allocations) == 1
                assert cs_a.advance_settlement is settlement
                assert ce_adv.advance_commitment is comm_second_a

                invalid_ops = [
                    # Double-linking same expense_bill_id to a second AdvanceRequest
                    (AdvanceRequest(
                        organization_id=org_a.id, building_id=b1.id, title="Dup bill",
                        total_requested=Decimal("100.00"), expense_bill_id=actual_bill.id,
                    ), "UNIQUE constraint failed"),
                    # Double-linking same oil_purchase_id to a second AdvanceRequest
                    (AdvanceRequest(
                        organization_id=org_a.id, building_id=b1.id, title="Dup oil",
                        total_requested=Decimal("100.00"), oil_purchase_id=oil_purchase.id,
                    ), "UNIQUE constraint failed"),
                    # Cross-building expense_bill_id on AdvanceRequest
                    (AdvanceRequest(
                        organization_id=org_a.id, building_id=b1.id, title="Cross-bldg bill",
                        total_requested=Decimal("100.00"), expense_bill_id=actual_bill_b2.id,
                    ), "FOREIGN KEY constraint failed"),
                    # Cross-building oil_purchase_id on AdvanceRequest
                    (AdvanceRequest(
                        organization_id=org_a.id, building_id=b1.id, title="Cross-bldg oil",
                        total_requested=Decimal("100.00"), oil_purchase_id=oil_purchase_b2.id,
                    ), "FOREIGN KEY constraint failed"),
                    # Settled AdvanceRequest missing purchase link
                    (AdvanceRequest(
                        organization_id=org_a.id, building_id=b1.id, title="No purchase",
                        total_requested=Decimal("100.00"), status="settled",
                        settled_at=settled_at,
                    ), "ck_advance_requests_settled_state"),
                    # Cancelled AdvanceRequest with purchase link
                    (AdvanceRequest(
                        organization_id=org_a.id, building_id=b1.id, title="Cancelled w/ bill",
                        total_requested=Decimal("100.00"), status="cancelled",
                        cancelled_at=settled_at, expense_bill_id=actual_bill.id,
                    ), r"(ck_advance_requests_cancelled_no_purchase|UNIQUE constraint failed)"),
                    # Double settlement of the same AdvanceRequest
                    (AdvanceSettlement(
                        organization_id=org_a.id, building_id=b1.id,
                        advance_request_id=req.id, expense_bill_id=actual_bill.id,
                        actual_total_amount=Decimal("950.00"), collected_total_amount=Decimal("800.00"),
                        currency="EUR", settled_at=settled_at,
                    ), "UNIQUE constraint failed"),
                    # Second request attempting to settle against already-linked expense_bill_id
                    (AdvanceSettlement(
                        organization_id=org_a.id, building_id=b1.id,
                        advance_request_id=req_second.id, expense_bill_id=actual_bill.id,
                        actual_total_amount=Decimal("500.00"), collected_total_amount=Decimal("0.00"),
                        currency="EUR", settled_at=settled_at,
                    ), "UNIQUE constraint failed"),
                    # Second request attempting to settle against already-linked oil_purchase_id
                    (AdvanceSettlement(
                        organization_id=org_a.id, building_id=b1.id,
                        advance_request_id=req_second.id, oil_purchase_id=oil_purchase.id,
                        actual_total_amount=Decimal("500.00"), collected_total_amount=Decimal("0.00"),
                        currency="EUR", settled_at=settled_at,
                    ), "UNIQUE constraint failed"),
                    # Settlement missing both expense_bill_id and oil_purchase_id
                    (AdvanceSettlement(
                        organization_id=org_a.id, building_id=b1.id,
                        advance_request_id=req_second.id,
                        actual_total_amount=Decimal("500.00"), collected_total_amount=Decimal("0.00"),
                        currency="EUR", settled_at=settled_at,
                    ), "ck_advance_settlements_required_actual_purchase"),
                    # Settlement currency mismatch vs parent AdvanceRequest
                    (AdvanceSettlement(
                        organization_id=org_a.id, building_id=b1.id,
                        advance_request_id=req_second.id, expense_bill_id=actual_bill_b2.id,
                        actual_total_amount=Decimal("500.00"), collected_total_amount=Decimal("0.00"),
                        currency="USD", settled_at=settled_at,
                    ), "FOREIGN KEY constraint failed"),
                    # Duplicate commitment for same (advance_request_id, lease_payer_id)
                    (AdvanceCommitment(
                        organization_id=org_a.id, advance_request_id=req.id, building_id=b1.id,
                        apartment_id=apt_a.id, payer_responsibility="tenant", payer_role="primary_tenant",
                        lease_id=lease_a.id, lease_payer_id=payer_a.id, silo="building",
                        beneficiary_type="building", currency="EUR",
                        requested_amount=Decimal("50.00"), collected_amount=Decimal("0.00"),
                    ), "UNIQUE constraint failed"),
                    # Commitment currency mismatch vs parent AdvanceRequest
                    (AdvanceCommitment(
                        organization_id=org_a.id, advance_request_id=req_second.id, building_id=b1.id,
                        apartment_id=apt_b.id, payer_responsibility="tenant", payer_role="primary_tenant",
                        lease_id=lease_b.id, lease_payer_id=payer_b.id, silo="building",
                        beneficiary_type="building", currency="USD",
                        requested_amount=Decimal("50.00"), collected_amount=Decimal("0.00"),
                    ), "FOREIGN KEY constraint failed"),
                    # Commitment cross-building apartment
                    (AdvanceCommitment(
                        organization_id=org_a.id, advance_request_id=req_second.id, building_id=b1.id,
                        apartment_id=apt_b2.id, payer_responsibility="tenant", payer_role="primary_tenant",
                        lease_id=lease_b.id, lease_payer_id=payer_b.id, silo="building",
                        beneficiary_type="building", currency="EUR",
                        requested_amount=Decimal("50.00"), collected_amount=Decimal("0.00"),
                    ), "FOREIGN KEY constraint failed"),
                    # Commitment cross-org lease_payer
                    (AdvanceCommitment(
                        organization_id=org_a.id, advance_request_id=req_second.id, building_id=b1.id,
                        apartment_id=apt_b.id, payer_responsibility="tenant", payer_role="primary_tenant",
                        lease_id=lease_b.id, lease_payer_id=payer_other.id, silo="building",
                        beneficiary_type="building", currency="EUR",
                        requested_amount=Decimal("50.00"), collected_amount=Decimal("0.00"),
                    ), "FOREIGN KEY constraint failed"),
                    # Commitment with both credit and expense allocation outcomes
                    (AdvanceCommitment(
                        organization_id=org_a.id, advance_request_id=req_second.id, building_id=b1.id,
                        apartment_id=apt_b.id, payer_responsibility="tenant", payer_role="primary_tenant",
                        lease_id=lease_b.id, lease_payer_id=payer_b.id, silo="building",
                        beneficiary_type="building", currency="EUR",
                        requested_amount=Decimal("50.00"), collected_amount=Decimal("50.00"),
                        actual_share_amount=Decimal("50.00"),
                        settled_credit_source_id=cs_a.id, settled_expense_allocation_id=alloc_b.id,
                    ), r"(ck_advance_commitments_exclusive_settlement_outcome|UNIQUE constraint failed)"),
                    # Commitment reusing settled_credit_source_id
                    (AdvanceCommitment(
                        organization_id=org_a.id, advance_request_id=req_second.id, building_id=b1.id,
                        apartment_id=apt_b.id, payer_responsibility="tenant", payer_role="primary_tenant",
                        lease_id=lease_b.id, lease_payer_id=payer_b.id, silo="building",
                        beneficiary_type="building", currency="EUR",
                        requested_amount=Decimal("50.00"), collected_amount=Decimal("50.00"),
                        actual_share_amount=Decimal("35.00"),
                        settled_credit_source_id=cs_a.id,
                    ), "UNIQUE constraint failed"),
                    # CreditSource linking advance_settlement_id with wrong source_type
                    (CreditSource(
                        organization_id=org_a.id, building_id=b1.id, apartment_id=apt_a.id,
                        payer_responsibility="tenant", payer_role="primary_tenant",
                        lease_id=lease_a.id, lease_payer_id=payer_a.id,
                        silo="building", beneficiary_type="building",
                        source_type="overpayment", original_amount=Decimal("10.00"),
                        currency="EUR", effective_date=date(2026, 11, 15),
                        advance_settlement_id=settlement.id,
                    ), "ck_credit_sources_advance_settlement_source"),
                    # PaymentAllocation advance target missing advance_commitment_id
                    (PaymentAllocation(
                        organization_id=org_a.id, payment_id=pay_a.id,
                        payment_domain="common_charges", target_type="advance_request_payer",
                        allocated_amount=Decimal("10.00"),
                    ), "ck_payment_allocations_single_allocation_target"),
                    # PaymentAllocation advance target also setting expense_bill_id
                    (PaymentAllocation(
                        organization_id=org_a.id, payment_id=pay_a.id,
                        payment_domain="common_charges", target_type="advance_request_payer",
                        advance_commitment_id=comm_a.id, expense_bill_id=actual_bill.id,
                        allocated_amount=Decimal("10.00"),
                    ), "ck_payment_allocations_single_allocation_target"),
                    # CreditEntry advance target missing advance_commitment_id
                    (CreditEntry(
                        organization_id=org_a.id, credit_source_id=cs_c.id,
                        entry_type="application", amount=Decimal("5.00"), currency="EUR",
                        effective_date=date(2026, 11, 16),
                        target_type="advance_request_payer",
                    ), "ck_credit_entries_application_target"),
                ]
                for bad_row, pattern in invalid_ops:
                    with pytest.raises(IntegrityError, match=pattern), session.begin_nested():
                        session.add(bad_row)
                        session.flush()

                # ON DELETE RESTRICT checks
                for protected in (req, settlement, comm_a, actual_bill, oil_purchase):
                    with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"), session.begin_nested():
                        session.delete(protected)
                        session.flush()
    finally:
        engine.dispose()


def test_0019_empty_db_upgrade_downgrade_and_guards(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import (
        AdvanceCommitment,
        AdvanceRequest,
        AdvanceSettlement,
        CreditEntry,
        CreditSource,
        ExpenseBill,
        Lease,
        LeasePayer,
        Payment,
        PaymentAllocation,
    )

    url = f"sqlite:///{(tmp_path / 'advances_0019_cycle.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    previous, revision = "0018_credits", "0019_advances"
    command.upgrade(cfg, previous)
    engine = db_module.create_db_engine(url)

    def snapshot_schema():
        insp = inspect(engine)
        return {
            table: (
                {c["name"] for c in insp.get_columns(table)},
                {idx["name"]: idx for idx in insp.get_indexes(table)},
                {ck["name"]: ck for ck in insp.get_check_constraints(table)},
                {
                    (
                        fk["name"],
                        tuple(fk["constrained_columns"]),
                        fk["referred_table"],
                        tuple(fk["referred_columns"]),
                        fk["options"].get("ondelete"),
                    )
                    for fk in insp.get_foreign_keys(table)
                },
            )
            for table in (
                "oil_purchases",
                "credit_sources",
                "credit_entries",
                "payment_allocations",
            )
        }

    try:
        # 1. Empty DB upgrade -> downgrade restores exact 0018 schema
        before = snapshot_schema()
        command.upgrade(cfg, revision)
        assert _ADVANCE_TABLES <= set(inspect(engine).get_table_names())

        command.downgrade(cfg, previous)
        assert _ADVANCE_TABLES.isdisjoint(inspect(engine).get_table_names())
        assert snapshot_schema() == before

        # 2. Pre-0019 credit/payment rows upgrade cleanly and downgrade guards block 0019 data
        with Session(engine) as session:
            scope = _payment_scope(session, "Pre-0019 Advances Org")
            lease = Lease(
                organization_id=scope["organization_id"],
                apartment_id=scope["apartment_id"],
                tenant_name="Tenant Pre-0019",
                start_date=date(2026, 1, 1),
            )
            session.add(lease)
            session.flush()
            payer = LeasePayer(
                organization_id=scope["organization_id"],
                lease_id=lease.id,
                payer_name="Tenant Pre-0019",
            )
            bill = ExpenseBill(
                organization_id=scope["organization_id"],
                building_id=scope["building_id"],
                title="Oil Bill Pre-0019",
                billing_year=2026,
                billing_month=11,
                amount_base=Decimal("300.00"),
                collection_mode="standalone",
                status="issued",
            )
            session.add_all([payer, bill])
            session.flush()
            pay = Payment(
                organization_id=scope["organization_id"],
                building_id=scope["building_id"],
                apartment_id=scope["apartment_id"],
                lease_id=lease.id,
                lease_payer_id=payer.id,
                payment_domain="common_charges",
                payment_date=date(2026, 11, 5),
                amount_base=Decimal("100.00"),
                base_currency="EUR",
            )
            session.add(pay)
            session.flush()
            org_id, bldg_id, apt_id = scope["organization_id"], scope["building_id"], scope["apartment_id"]
            lease_id, payer_id, bill_id, pay_id = lease.id, payer.id, bill.id, pay.id
            session.commit()

        command.upgrade(cfg, revision)
        with Session(engine) as session:
            req = AdvanceRequest(
                organization_id=org_id, building_id=bldg_id,
                title="Guard Request", total_requested=Decimal("300.00"),
                status="issued",
            )
            session.add(req)
            session.flush()
            req_id = req.id
            session.commit()

        with pytest.raises(RuntimeError, match="empty advance_requests table"):
            command.downgrade(cfg, previous)

        with Session(engine) as session:
            settlement = AdvanceSettlement(
                organization_id=org_id, building_id=bldg_id,
                advance_request_id=req_id, expense_bill_id=bill_id,
                actual_total_amount=Decimal("300.00"), collected_total_amount=Decimal("100.00"),
                currency="EUR", settled_at=datetime(2026, 11, 15, tzinfo=timezone.utc),
            )
            comm = AdvanceCommitment(
                organization_id=org_id, advance_request_id=req_id, building_id=bldg_id,
                apartment_id=apt_id, payer_responsibility="tenant", payer_role="primary_tenant",
                lease_id=lease_id, lease_payer_id=payer_id, silo="building",
                beneficiary_type="building", currency="EUR",
                requested_amount=Decimal("300.00"), collected_amount=Decimal("100.00"),
            )
            session.add_all([settlement, comm])
            session.flush()
            cs = CreditSource(
                organization_id=org_id, building_id=bldg_id, apartment_id=apt_id,
                payer_responsibility="tenant", payer_role="primary_tenant",
                lease_id=lease_id, lease_payer_id=payer_id,
                silo="building", beneficiary_type="building",
                source_type="advance_settlement", original_amount=Decimal("10.00"),
                currency="EUR", effective_date=date(2026, 11, 15),
                advance_settlement_id=settlement.id,
            )
            pa = PaymentAllocation(
                organization_id=org_id, payment_id=pay_id,
                payment_domain="common_charges", target_type="advance_request_payer",
                advance_commitment_id=comm.id, lease_payer_id=payer_id,
                allocated_amount=Decimal("100.00"),
            )
            session.add_all([cs, pa])
            session.flush()
            ce = CreditEntry(
                organization_id=org_id, credit_source_id=cs.id,
                entry_type="application", amount=Decimal("10.00"), currency="EUR",
                effective_date=date(2026, 11, 16),
                target_type="advance_request_payer", advance_commitment_id=comm.id,
            )
            session.add(ce)
            session.commit()

        with pytest.raises(RuntimeError, match="empty advance_commitments table"):
            command.downgrade(cfg, previous)
    finally:
        engine.dispose()


def test_0020_oil_purchase_levels_constraints_and_cascade_delete(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import Building, IamOrganization, OilPurchase, OilTankBalance

    url = f"sqlite:///{(tmp_path / 'oil_purchase_levels_0020.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")

    engine = db_module.create_db_engine(url)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", SAWarning)
            with Session(engine) as session:
                org_a = IamOrganization(name="Org Oil A", **_ORG_LOCATION)
                org_b = IamOrganization(name="Org Oil B", **_ORG_LOCATION)
                session.add_all([org_a, org_b])
                session.flush()

                bldg_a = Building(organization_id=org_a.id, name="Bldg A", **_BUILDING_LOCATION)
                bldg_b = Building(organization_id=org_b.id, name="Bldg B", **_BUILDING_LOCATION)
                session.add_all([bldg_a, bldg_b])
                session.flush()

                purchase_a = OilPurchase(
                    organization_id=org_a.id,
                    building_id=bldg_a.id,
                    purchase_date=date(2026, 11, 20),
                    liters=Decimal("1000.0000"),
                    price_per_liter=Decimal("1.2500"),
                    total_cost=Decimal("1250.0000"),
                )
                purchase_b = OilPurchase(
                    organization_id=org_b.id,
                    building_id=bldg_b.id,
                    purchase_date=date(2026, 11, 20),
                    liters=Decimal("500.0000"),
                    price_per_liter=Decimal("1.2000"),
                    total_cost=Decimal("600.0000"),
                )
                session.add_all([purchase_a, purchase_b])
                session.flush()

                before_bal = OilTankBalance(
                    organization_id=org_a.id,
                    building_id=bldg_a.id,
                    measured_at=datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc),
                    level_cm=Decimal("25.0000"),
                    liters=Decimal("250.0000"),
                    estimated_value=Decimal("300.0000"),
                    measurement_type="purchase_before",
                    source_purchase_id=purchase_a.id,
                )
                after_bal = OilTankBalance(
                    organization_id=org_a.id,
                    building_id=bldg_a.id,
                    measured_at=datetime(2026, 11, 20, 0, 1, tzinfo=timezone.utc),
                    level_cm=Decimal("125.0000"),
                    liters=Decimal("1250.0000"),
                    estimated_value=Decimal("1550.0000"),
                    measurement_type="purchase_after",
                    source_purchase_id=purchase_a.id,
                )
                # Multiple periodic rows with source_purchase_id=None must be allowed by the partial unique index
                periodic_1 = OilTankBalance(
                    organization_id=org_a.id,
                    building_id=bldg_a.id,
                    measured_at=datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc),
                    liters=Decimal("400.0000"),
                    estimated_value=Decimal("480.0000"),
                    measurement_type="periodic",
                )
                periodic_2 = OilTankBalance(
                    organization_id=org_a.id,
                    building_id=bldg_a.id,
                    measured_at=datetime(2026, 11, 10, 10, 0, tzinfo=timezone.utc),
                    liters=Decimal("320.0000"),
                    estimated_value=Decimal("384.0000"),
                    measurement_type="periodic",
                )
                session.add_all([before_bal, after_bal, periodic_1, periodic_2])
                session.commit()

                assert before_bal.source_purchase is purchase_a
                assert after_bal.source_purchase is purchase_a

                invalid_ops = [
                    # Duplicate purchase_before for same purchase
                    (
                        OilTankBalance(
                            organization_id=org_a.id,
                            building_id=bldg_a.id,
                            measured_at=datetime(2026, 11, 20, 0, 2, tzinfo=timezone.utc),
                            liters=Decimal("260.0000"),
                            estimated_value=Decimal("312.0000"),
                            measurement_type="purchase_before",
                            source_purchase_id=purchase_a.id,
                        ),
                        "UNIQUE constraint failed",
                    ),
                    # Duplicate purchase_after for same purchase
                    (
                        OilTankBalance(
                            organization_id=org_a.id,
                            building_id=bldg_a.id,
                            measured_at=datetime(2026, 11, 20, 0, 3, tzinfo=timezone.utc),
                            liters=Decimal("1260.0000"),
                            estimated_value=Decimal("1562.0000"),
                            measurement_type="purchase_after",
                            source_purchase_id=purchase_a.id,
                        ),
                        "UNIQUE constraint failed",
                    ),
                    # purchase_before without source_purchase_id
                    (
                        OilTankBalance(
                            organization_id=org_a.id,
                            building_id=bldg_a.id,
                            measured_at=datetime(2026, 11, 21, 0, 0, tzinfo=timezone.utc),
                            liters=Decimal("200.0000"),
                            estimated_value=Decimal("240.0000"),
                            measurement_type="purchase_before",
                            source_purchase_id=None,
                        ),
                        "ck_oil_tank_balances_source_purchase_measurement_type",
                    ),
                    # purchase_after without source_purchase_id
                    (
                        OilTankBalance(
                            organization_id=org_a.id,
                            building_id=bldg_a.id,
                            measured_at=datetime(2026, 11, 21, 0, 1, tzinfo=timezone.utc),
                            liters=Decimal("800.0000"),
                            estimated_value=Decimal("960.0000"),
                            measurement_type="purchase_after",
                            source_purchase_id=None,
                        ),
                        "ck_oil_tank_balances_source_purchase_measurement_type",
                    ),
                    # periodic with source_purchase_id set
                    (
                        OilTankBalance(
                            organization_id=org_a.id,
                            building_id=bldg_a.id,
                            measured_at=datetime(2026, 11, 21, 0, 2, tzinfo=timezone.utc),
                            liters=Decimal("800.0000"),
                            estimated_value=Decimal("960.0000"),
                            measurement_type="periodic",
                            source_purchase_id=purchase_a.id,
                        ),
                        "ck_oil_tank_balances_source_purchase_measurement_type",
                    ),
                    # Cross-org source_purchase_id
                    (
                        OilTankBalance(
                            organization_id=org_a.id,
                            building_id=bldg_a.id,
                            measured_at=datetime(2026, 11, 21, 0, 3, tzinfo=timezone.utc),
                            liters=Decimal("100.0000"),
                            estimated_value=Decimal("120.0000"),
                            measurement_type="purchase_before",
                            source_purchase_id=purchase_b.id,
                        ),
                        "FOREIGN KEY constraint failed",
                    ),
                    # Invalid measurement_type
                    (
                        OilTankBalance(
                            organization_id=org_a.id,
                            building_id=bldg_a.id,
                            measured_at=datetime(2026, 11, 21, 0, 4, tzinfo=timezone.utc),
                            liters=Decimal("100.0000"),
                            estimated_value=Decimal("120.0000"),
                            measurement_type="unknown_type",
                        ),
                        "ck_oil_tank_balances_measurement_type",
                    ),
                ]
                for bad_row, pattern in invalid_ops:
                    with pytest.raises(IntegrityError, match=pattern), session.begin_nested():
                        session.add(bad_row)
                        session.flush()

                # ON DELETE CASCADE removes purchase-linked measurements while keeping periodic ones
                session.delete(purchase_a)
                session.commit()

                remaining_ids = set(
                    session.scalars(
                        select(OilTankBalance.id).where(OilTankBalance.organization_id == org_a.id)
                    ).all()
                )
                assert remaining_ids == {periodic_1.id, periodic_2.id}
    finally:
        engine.dispose()


def test_0020_empty_db_upgrade_downgrade_and_guards(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import Lease, OilPurchase, OilTankBalance, OilTankSettlement

    url = f"sqlite:///{(tmp_path / 'oil_purchase_levels_0020_cycle.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    previous, revision = "0019_advances", "0020_oil_purchase_levels"
    command.upgrade(cfg, previous)
    engine = db_module.create_db_engine(url)

    def snapshot_schema():
        insp = inspect(engine)
        return (
            {c["name"] for c in insp.get_columns("oil_tank_balances")},
            {idx["name"]: idx for idx in insp.get_indexes("oil_tank_balances")},
            {ck["name"]: ck for ck in insp.get_check_constraints("oil_tank_balances")},
            {
                (
                    fk["name"],
                    tuple(fk["constrained_columns"]),
                    fk["referred_table"],
                    tuple(fk["referred_columns"]),
                    fk["options"].get("ondelete"),
                )
                for fk in insp.get_foreign_keys("oil_tank_balances")
            },
        )

    try:
        # 1. Empty DB upgrade -> downgrade restores exact 0019 schema
        before = snapshot_schema()
        command.upgrade(cfg, revision)
        cols, idxs, cks, fks = snapshot_schema()
        assert "source_purchase_id" in cols
        assert "ix_oil_tank_balances_source_purchase_id" in idxs
        assert "ux_oil_tank_balances_source_purchase_type" in idxs
        assert idxs["ux_oil_tank_balances_source_purchase_type"]["unique"] == 1
        assert "ck_oil_tank_balances_source_purchase_measurement_type" in cks
        assert (
            "fk_oil_tank_balances_source_purchase_scope",
            ("source_purchase_id", "organization_id"),
            "oil_purchases",
            ("id", "organization_id"),
            "CASCADE",
        ) in fks

        command.downgrade(cfg, previous)
        assert snapshot_schema() == before

        # 2. Pre-0020 referenced oil_tank_balances rows upgrade cleanly; downgrade guard blocks linked rows
        otb_0019 = Table("oil_tank_balances", MetaData(), autoload_with=engine)
        with Session(engine) as session:
            scope = _payment_scope(session, "Pre-0020 Oil Org")
            lease = Lease(
                organization_id=scope["organization_id"],
                apartment_id=scope["apartment_id"],
                tenant_name="Tenant Pre-0020",
                start_date=date(2026, 1, 1),
            )
            session.add(lease)
            session.flush()
            existing_bal_id = session.execute(otb_0019.insert().values(
                public_uuid=str(uuid.uuid4()),
                organization_id=scope["organization_id"],
                building_id=scope["building_id"],
                measured_at=datetime(2026, 11, 1, 12, 0),
                liters=Decimal("300.0000"),
                estimated_value=Decimal("360.0000"),
                measurement_type="move_in",
                created_at=datetime(2026, 11, 1, 12, 0),
            )).inserted_primary_key[0]
            settlement = OilTankSettlement(
                organization_id=scope["organization_id"],
                building_id=scope["building_id"],
                apartment_id=scope["apartment_id"],
                lease_id=lease.id,
                oil_tank_balance_id=existing_bal_id,
                settlement_type="move_in",
                settlement_date=date(2026, 11, 1),
                currency="EUR",
                remaining_liters=Decimal("300.0000"),
                effective_unit_price=Decimal("1.2000"),
                tank_total_value=Decimal("360.0000"),
                share_pct=Decimal("50.0000"),
                gross_amount=Decimal("180.0000"),
                offset_amount=Decimal("0.0000"),
                net_amount=Decimal("180.0000"),
            )
            session.add(settlement)
            org_id, bldg_id = scope["organization_id"], scope["building_id"]
            session.commit()

        command.upgrade(cfg, revision)
        op_0020 = Table("oil_purchases", MetaData(), autoload_with=engine)
        with Session(engine) as session:
            purchase_id = session.execute(op_0020.insert().values(
                public_uuid=str(uuid.uuid4()),
                organization_id=org_id,
                building_id=bldg_id,
                purchase_date=date(2026, 11, 15),
                liters=Decimal("500.0000"),
                price_per_liter=Decimal("1.2500"),
                total_cost=Decimal("625.0000"),
                created_at=datetime(2026, 11, 15, 0, 0),
                updated_at=datetime(2026, 11, 15, 0, 0),
            )).inserted_primary_key[0]
            linked_bal = OilTankBalance(
                organization_id=org_id,
                building_id=bldg_id,
                measured_at=datetime(2026, 11, 15, 0, 0, tzinfo=timezone.utc),
                liters=Decimal("200.0000"),
                estimated_value=Decimal("240.0000"),
                measurement_type="purchase_before",
                source_purchase_id=purchase_id,
            )
            session.add(linked_bal)
            session.commit()

        with pytest.raises(RuntimeError, match="oil_tank_balances linked to oil_purchases"):
            command.downgrade(cfg, previous)

        # Removing the purchase cascades the linked balance and allows a clean downgrade
        with Session(engine) as session:
            session.execute(op_0020.delete().where(op_0020.c.id == purchase_id))
            session.commit()

        command.downgrade(cfg, previous)
        otb_back_0019 = Table("oil_tank_balances", MetaData(), autoload_with=engine)
        with Session(engine) as session:
            remaining = session.scalars(
                select(otb_back_0019.c.id).where(otb_back_0019.c.organization_id == org_id)
            ).all()
            assert remaining == [existing_bal_id]
    finally:
        engine.dispose()


def test_0021_oil_purchase_single_bill_constraints_and_restrict_delete(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import Building, ExpenseBill, IamOrganization, OilPurchase

    url = f"sqlite:///{(tmp_path / 'oil_purchase_single_bill_0021.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")

    engine = db_module.create_db_engine(url)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", SAWarning)
            with Session(engine) as session:
                org_a = IamOrganization(name="Org Single Bill A", **_ORG_LOCATION)
                org_b = IamOrganization(name="Org Single Bill B", **_ORG_LOCATION)
                session.add_all([org_a, org_b])
                session.flush()

                bldg_a = Building(organization_id=org_a.id, name="Bldg Single A", **_BUILDING_LOCATION)
                bldg_b = Building(organization_id=org_b.id, name="Bldg Single B", **_BUILDING_LOCATION)
                session.add_all([bldg_a, bldg_b])
                session.flush()

                bill_a = ExpenseBill(
                    organization_id=org_a.id,
                    building_id=bldg_a.id,
                    title="Oil Purchase #1",
                    billing_year=2026,
                    billing_month=11,
                    amount_base=Decimal("1250.0000"),
                    collection_mode="standalone",
                    status="issued",
                    silo="building",
                    beneficiary_type="building",
                    origin_type="oil_purchase",
                )
                bill_b = ExpenseBill(
                    organization_id=org_b.id,
                    building_id=bldg_b.id,
                    title="Oil Purchase Org B",
                    billing_year=2026,
                    billing_month=11,
                    amount_base=Decimal("600.0000"),
                    collection_mode="standalone",
                    status="issued",
                    silo="building",
                    beneficiary_type="building",
                    origin_type="oil_purchase",
                )
                session.add_all([bill_a, bill_b])
                session.flush()

                purchase_linked = OilPurchase(
                    organization_id=org_a.id,
                    building_id=bldg_a.id,
                    expense_bill_id=bill_a.id,
                    purchase_date=date(2026, 11, 20),
                    liters=Decimal("1000.0000"),
                    price_per_liter=Decimal("1.2500"),
                    total_cost=Decimal("1250.0000"),
                )
                # Multiple unlinked purchases (expense_bill_id=None) must be allowed by partial unique index
                purchase_unlinked_1 = OilPurchase(
                    organization_id=org_a.id,
                    building_id=bldg_a.id,
                    expense_bill_id=None,
                    purchase_date=date(2026, 11, 21),
                    liters=Decimal("400.0000"),
                    price_per_liter=Decimal("1.2000"),
                    total_cost=Decimal("480.0000"),
                )
                purchase_unlinked_2 = OilPurchase(
                    organization_id=org_a.id,
                    building_id=bldg_a.id,
                    expense_bill_id=None,
                    purchase_date=date(2026, 11, 22),
                    liters=Decimal("300.0000"),
                    price_per_liter=Decimal("1.2000"),
                    total_cost=Decimal("360.0000"),
                )
                session.add_all([purchase_linked, purchase_unlinked_1, purchase_unlinked_2])
                session.commit()

                assert purchase_linked.expense_bill is bill_a

                # Partial unique index blocks second OilPurchase pointing to the same expense_bill_id
                with pytest.raises(IntegrityError, match="UNIQUE constraint failed"), session.begin_nested():
                    session.add(
                        OilPurchase(
                            organization_id=org_a.id,
                            building_id=bldg_a.id,
                            expense_bill_id=bill_a.id,
                            purchase_date=date(2026, 11, 23),
                            liters=Decimal("200.0000"),
                            price_per_liter=Decimal("1.2500"),
                            total_cost=Decimal("250.0000"),
                        )
                    )
                    session.flush()

                # Org-scoped composite FK blocks cross-org expense_bill_id
                with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"), session.begin_nested():
                    session.add(
                        OilPurchase(
                            organization_id=org_a.id,
                            building_id=bldg_a.id,
                            expense_bill_id=bill_b.id,
                            purchase_date=date(2026, 11, 24),
                            liters=Decimal("200.0000"),
                            price_per_liter=Decimal("1.2500"),
                            total_cost=Decimal("250.0000"),
                        )
                    )
                    session.flush()

                # ON DELETE RESTRICT blocks deleting an ExpenseBill while referenced by an OilPurchase
                with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"), session.begin_nested():
                    session.delete(bill_a)
                    session.flush()

                # Deleting the OilPurchase first allows deleting the ExpenseBill cleanly
                session.delete(purchase_linked)
                session.flush()
                session.delete(bill_a)
                session.commit()
    finally:
        engine.dispose()


def test_0021_empty_db_upgrade_downgrade_and_guards(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import ExpenseBill, OilPurchase, OilTankBalance

    url = f"sqlite:///{(tmp_path / 'oil_purchase_single_bill_0021_cycle.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    previous, revision = "0020_oil_purchase_levels", "0021_oil_purchase_single_bill"
    command.upgrade(cfg, previous)
    engine = db_module.create_db_engine(url)

    def snapshot_schema():
        insp = inspect(engine)
        return (
            {c["name"] for c in insp.get_columns("oil_purchases")},
            {idx["name"]: idx for idx in insp.get_indexes("oil_purchases")},
            {
                (
                    fk["name"],
                    tuple(fk["constrained_columns"]),
                    fk["referred_table"],
                    tuple(fk["referred_columns"]),
                    fk["options"].get("ondelete"),
                )
                for fk in insp.get_foreign_keys("oil_purchases")
            },
        )

    try:
        # 1. Empty DB upgrade -> downgrade restores exact 0020 schema
        before = snapshot_schema()
        command.upgrade(cfg, revision)
        cols, idxs, fks = snapshot_schema()
        assert "expense_bill_id" in cols
        assert "ix_oil_purchases_expense_bill_id" in idxs
        assert "ux_oil_purchases_expense_bill" in idxs
        assert idxs["ux_oil_purchases_expense_bill"]["unique"] == 1
        assert (
            "fk_oil_purchases_expense_bill_scope",
            ("expense_bill_id", "organization_id"),
            "expense_bills",
            ("id", "organization_id"),
            "RESTRICT",
        ) in fks

        command.downgrade(cfg, previous)
        assert snapshot_schema() == before

        # 2. Pre-0021 referenced oil_purchases rows upgrade cleanly; downgrade guard blocks linked rows
        op_0020 = Table("oil_purchases", MetaData(), autoload_with=engine)
        with Session(engine) as session:
            scope = _payment_scope(session, "Pre-0021 Oil Org")
            existing_purchase_id = session.execute(
                op_0020.insert().values(
                    public_uuid=str(uuid.uuid4()),
                    organization_id=scope["organization_id"],
                    building_id=scope["building_id"],
                    purchase_date=date(2026, 11, 1),
                    liters=Decimal("500.0000"),
                    price_per_liter=Decimal("1.2000"),
                    total_cost=Decimal("600.0000"),
                    created_at=datetime(2026, 11, 1, 12, 0),
                    updated_at=datetime(2026, 11, 1, 12, 0),
                )
            ).inserted_primary_key[0]
            linked_bal = OilTankBalance(
                organization_id=scope["organization_id"],
                building_id=scope["building_id"],
                measured_at=datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc),
                liters=Decimal("200.0000"),
                estimated_value=Decimal("240.0000"),
                measurement_type="purchase_before",
                source_purchase_id=existing_purchase_id,
            )
            session.add(linked_bal)
            org_id, bldg_id = scope["organization_id"], scope["building_id"]
            session.commit()

        command.upgrade(cfg, revision)
        with Session(engine) as session:
            bill = ExpenseBill(
                organization_id=org_id,
                building_id=bldg_id,
                title="Oil Purchase Bill",
                billing_year=2026,
                billing_month=11,
                amount_base=Decimal("600.0000"),
                collection_mode="standalone",
                status="issued",
                silo="building",
                beneficiary_type="building",
                origin_type="oil_purchase",
            )
            session.add(bill)
            session.flush()
            purchase_row = session.get(OilPurchase, existing_purchase_id)
            assert purchase_row is not None
            purchase_row.expense_bill_id = bill.id
            session.commit()

        with pytest.raises(RuntimeError, match="oil_purchases linked to expense_bills"):
            command.downgrade(cfg, previous)

        # Unlinking expense_bill_id allows a clean downgrade while preserving existing oil_purchases
        with Session(engine) as session:
            purchase_row = session.get(OilPurchase, existing_purchase_id)
            assert purchase_row is not None
            purchase_row.expense_bill_id = None
            session.commit()

        command.downgrade(cfg, previous)
        op_back_0020 = Table("oil_purchases", MetaData(), autoload_with=engine)
        with Session(engine) as session:
            remaining = session.scalars(
                select(op_back_0020.c.id).where(op_back_0020.c.organization_id == org_id)
            ).all()
            assert remaining == [existing_purchase_id]
    finally:
        engine.dispose()


def test_0022_occupancy_multirole_linking_constraints_and_fks(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import (
        Apartment,
        ApartmentOccupancyPeriod,
        Building,
        BuildingLinkRequest,
        CommonChargeStatement,
        IamOrganization,
        IamSession,
        IamUser,
        UnitJoinCode,
        UnitOwner,
    )

    url = f"sqlite:///{(tmp_path / 'occupancy_multirole_0022.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")

    engine = db_module.create_db_engine(url)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", SAWarning)
            with Session(engine) as session:
                org_a = IamOrganization(name="Org 0022 A", allow_address_discovery=True, **_ORG_LOCATION)
                org_b = IamOrganization(name="Org 0022 B", **_ORG_LOCATION)
                user_admin = IamUser(email="admin0022@example.com")
                user_owner = IamUser(email="owner0022@example.com")
                session.add_all([org_a, org_b, user_admin, user_owner])
                session.flush()

                bldg_a = Building(
                    organization_id=org_a.id,
                    name="Bldg 0022 A",
                    post_issue_correction_mode="carryover_adjustment",
                    normalized_address_key="gr:athens:11472:evdoxou 12",
                    **_BUILDING_LOCATION,
                )
                bldg_b = Building(organization_id=org_b.id, name="Bldg 0022 B", **_BUILDING_LOCATION)
                session.add_all([bldg_a, bldg_b])
                session.flush()

                apt_a = Apartment(organization_id=org_a.id, building_id=bldg_a.id, name="A1")
                apt_b = Apartment(organization_id=org_b.id, building_id=bldg_b.id, name="B1")
                session.add_all([apt_a, apt_b])
                session.flush()

                owner_a = UnitOwner(
                    organization_id=org_a.id,
                    apartment_id=apt_a.id,
                    owner_name="Owner A",
                    contact_email="owner-a@example.com",
                    contact_phone="+302101234567",
                    postal_address="Evdoxou 12, Athens",
                    preferred_delivery="email",
                )
                occ_a = ApartmentOccupancyPeriod(
                    organization_id=org_a.id,
                    building_id=bldg_a.id,
                    apartment_id=apt_a.id,
                    status="vacant",
                    valid_from=date(2026, 1, 1),
                    valid_to=date(2026, 6, 30),
                    occupant_display_name="Vacant Unit",
                    contact_email="tenant@example.com",
                    contact_phone="+306901234567",
                    postal_address="Evdoxou 12",
                    preferred_delivery="messaging",
                )
                join_code = UnitJoinCode(
                    code_hash="a" * 64,
                    organization_id=org_a.id,
                    building_id=bldg_a.id,
                    apartment_id=apt_a.id,
                    expires_at=datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc),
                    created_by_user_id=user_admin.id,
                )
                link_req = BuildingLinkRequest(
                    organization_id=org_a.id,
                    building_id=bldg_a.id,
                    apartment_label="A1",
                    requester_user_id=user_owner.id,
                    status="pending",
                )
                stmt = CommonChargeStatement(
                    organization_id=org_a.id,
                    building_id=bldg_a.id,
                    year=2026,
                    month=12,
                    revision_number=2,
                )
                iam_sess = IamSession(
                    token_hash="f" * 64,
                    organization_id=org_a.id,
                    user_id=user_admin.id,
                    active_role="building_admin",
                    active_roles_json=["building_admin", "unit_owner"],
                    expires_at=datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc),
                )
                session.add_all([owner_a, occ_a, join_code, link_req, stmt, iam_sess])
                session.commit()

                assert org_a.allow_address_discovery is True
                assert org_b.allow_address_discovery is False
                assert bldg_a.post_issue_correction_mode == "carryover_adjustment"
                assert bldg_b.post_issue_correction_mode == "reissue"
                assert stmt.revision_number == 2
                assert iam_sess.active_roles_json == ["building_admin", "unit_owner"]

                # Check constraints on ApartmentOccupancyPeriod
                with pytest.raises(IntegrityError, match="CHECK constraint failed"), session.begin_nested():
                    session.add(
                        ApartmentOccupancyPeriod(
                            organization_id=org_a.id,
                            building_id=bldg_a.id,
                            apartment_id=apt_a.id,
                            status="invalid_status",
                            valid_from=date(2026, 7, 1),
                        )
                    )
                    session.flush()

                with pytest.raises(IntegrityError, match="CHECK constraint failed"), session.begin_nested():
                    session.add(
                        ApartmentOccupancyPeriod(
                            organization_id=org_a.id,
                            building_id=bldg_a.id,
                            apartment_id=apt_a.id,
                            status="occupied",
                            valid_from=date(2026, 7, 10),
                            valid_to=date(2026, 7, 1),
                        )
                    )
                    session.flush()

                # Cross-org composite FK rejected on ApartmentOccupancyPeriod
                with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"), session.begin_nested():
                    session.add(
                        ApartmentOccupancyPeriod(
                            organization_id=org_a.id,
                            building_id=bldg_b.id,
                            apartment_id=apt_b.id,
                            status="occupied",
                            valid_from=date(2026, 7, 1),
                        )
                    )
                    session.flush()

                # Check constraints on UnitJoinCode
                with pytest.raises(IntegrityError, match="CHECK constraint failed"), session.begin_nested():
                    session.add(
                        UnitJoinCode(
                            code_hash="short",
                            organization_id=org_a.id,
                            building_id=bldg_a.id,
                            apartment_id=apt_a.id,
                            expires_at=datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc),
                        )
                    )
                    session.flush()

                with pytest.raises(IntegrityError, match="CHECK constraint failed"), session.begin_nested():
                    now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
                    session.add(
                        UnitJoinCode(
                            code_hash="b" * 64,
                            organization_id=org_a.id,
                            building_id=bldg_a.id,
                            apartment_id=apt_a.id,
                            expires_at=datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc),
                            used_at=now,
                            revoked_at=now,
                        )
                    )
                    session.flush()

                # Check constraints on BuildingLinkRequest
                with pytest.raises(IntegrityError, match="CHECK constraint failed"), session.begin_nested():
                    session.add(
                        BuildingLinkRequest(
                            organization_id=org_a.id,
                            building_id=bldg_a.id,
                            apartment_label="A2",
                            requester_user_id=user_owner.id,
                            status="approved",
                            decided_at=None,
                        )
                    )
                    session.flush()

                # Check constraint on CommonChargeStatement.revision_number
                with pytest.raises(IntegrityError, match="CHECK constraint failed"), session.begin_nested():
                    session.add(
                        CommonChargeStatement(
                            organization_id=org_a.id,
                            building_id=bldg_a.id,
                            year=2026,
                            month=11,
                            revision_number=0,
                        )
                    )
                    session.flush()
    finally:
        engine.dispose()


def test_0024_preserves_unclassified_lines_and_guards_snapshots(db_engine):
    from alembic import command
    from alembic.config import Config
    from app.db.models import ExpenseAllocation, ExpenseBill

    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", str(db_engine.url))
    previous = "0023_apartment_credits"
    command.downgrade(cfg, previous)
    with Session(db_engine) as session:
        scope = _payment_scope(session, "Existing cost breakdown")
        bill = ExpenseBill(
            **scope, title="Heating", billing_year=2026, billing_month=12,
            collection_mode="common_charges", amount_base=Decimal("25"),
        )
        session.add(bill)
        session.flush()
        line_id = session.execute(ExpenseAllocation.__table__.insert().values(
            **scope, expense_bill_id=bill.id, amount_due=Decimal("25"), collection_mode="common_charges",
        )).inserted_primary_key[0]
        session.commit()

    command.upgrade(cfg, "0024_charge_line_categories")
    with Session(db_engine) as session:
        line = session.get(ExpenseAllocation, line_id)
        assert (line.amount_due, line.category_key, line.statement_revision) == (Decimal("25"), None, None)
        line.category_key, line.statement_revision = "elevator", 1
        session.commit()
    with pytest.raises(RuntimeError, match="category snapshots"):
        command.downgrade(cfg, previous)


def test_0023_preserves_existing_credit_entries_and_guards_downgrade(db_engine, db_session, default_org):
    from dataclasses import replace

    from alembic import command
    from alembic.config import Config

    from app.domain.building import ApartmentRecord, BuildingRecord, UnitOwnerRecord
    from app.domain.ledger import CreditEntryRecord, CreditSourceRecord, FinancialRelationshipKey
    from app.repositories import SQLAlchemyBuildingRepository
    from app.repositories.finance_repo import SQLAlchemyFinanceRepository

    config = Config(str(db_module.BASE_DIR / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", str(db_engine.url))
    previous = "0022_occupancy_multirole_linking"
    command.downgrade(config, previous)

    buildings = SQLAlchemyBuildingRepository(db_session)
    finance = SQLAlchemyFinanceRepository(db_session)
    building = buildings.create_building(BuildingRecord(organization_id=default_org.id, name="Credit migration"))
    apartment = buildings.create_apartment(ApartmentRecord(
        organization_id=default_org.id, building_id=building.id, name="A1",
    ))
    owner = buildings.create_unit_owner(UnitOwnerRecord(
        organization_id=default_org.id, apartment_id=apartment.id,
        owner_name="Owner", ownership_share_pct=Decimal("100"),
    ))
    owner_relationship = FinancialRelationshipKey(
        organization_id=default_org.id, building_id=building.id, apartment_id=apartment.id,
        payer_responsibility="owner", payer_role="owner", unit_owner_id=owner.id,
        silo="building", beneficiary_type="building", beneficiary_id=building.id,
    )
    existing = finance.create_credit_source(CreditSourceRecord(
        organization_id=default_org.id, relationship=owner_relationship, source_type="opening_balance",
        original_amount=Decimal("50"), effective_date=date(2026, 1, 1),
    ))
    refund = finance.create_credit_entry(CreditEntryRecord(
        organization_id=default_org.id, credit_source_id=existing.id, entry_type="refund",
        amount=Decimal("10"), effective_date=date(2026, 1, 2),
    ))
    org_id = default_org.id
    db_session.commit()
    command.upgrade(config, "0023_apartment_credits")
    with db_engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").first() is None
        assert connection.scalar(text("SELECT credit_source_id FROM credit_entries WHERE id = :id"), {
            "id": refund.id,
        }) == existing.id
    apartment_relationship = replace(
        owner_relationship, unit_owner_id=None, payer_responsibility="tenant", payer_role="tenant",
    )
    finance.create_credit_source(CreditSourceRecord(
        organization_id=org_id, relationship=apartment_relationship, source_type="overpayment",
        original_amount=Decimal("20"), effective_date=date(2026, 1, 3),
    ))
    db_session.commit()
    with pytest.raises(RuntimeError, match="apartment-level credit sources exist"):
        command.downgrade(config, previous)


def test_0022_upgrade_downgrade_cycle_backfill_and_guards(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import (
        ApartmentOccupancyPeriod,
        Building,
        CommonChargeStatement,
        IamOrganization,
        IamSession,
        UnitOwner,
    )

    url = f"sqlite:///{(tmp_path / 'occupancy_multirole_0022_cycle.db').as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    previous, revision = "0021_oil_purchase_single_bill", "0022_occupancy_multirole_linking"
    command.upgrade(cfg, previous)
    engine = db_module.create_db_engine(url)

    def snapshot_tables():
        insp = inspect(engine)
        return (
            set(insp.get_table_names()),
            {c["name"] for c in insp.get_columns("buildings")},
            {c["name"] for c in insp.get_columns("unit_owners")},
            {c["name"] for c in insp.get_columns("common_charge_statements")},
            {c["name"] for c in insp.get_columns("iam_organizations")},
            {c["name"] for c in insp.get_columns("iam_sessions")},
        )

    try:
        # 1. Empty DB 0021 -> 0022 -> 0021 exact restoration
        before = snapshot_tables()
        command.upgrade(cfg, revision)
        tables_after, b_cols, o_cols, s_cols, org_cols, sess_cols = snapshot_tables()
        assert _OCCUPANCY_LINKING_TABLES.issubset(tables_after)
        assert {"post_issue_correction_mode", "normalized_address_key"}.issubset(b_cols)
        assert {"contact_email", "contact_phone", "postal_address", "preferred_delivery"}.issubset(o_cols)
        assert "revision_number" in s_cols
        assert "allow_address_discovery" in org_cols
        assert "active_roles_json" in sess_cols

        command.downgrade(cfg, previous)
        assert snapshot_tables() == before

        # 2. Pre-0022 populated rows upgrade cleanly & backfill iam_sessions.active_roles_json
        meta_0021 = MetaData()
        orgs_0021 = Table("iam_organizations", meta_0021, autoload_with=engine)
        users_0021 = Table("iam_users", meta_0021, autoload_with=engine)
        sessions_0021 = Table("iam_sessions", meta_0021, autoload_with=engine)
        bldgs_0021 = Table("buildings", meta_0021, autoload_with=engine)
        apts_0021 = Table("apartments", meta_0021, autoload_with=engine)
        owners_0021 = Table("unit_owners", meta_0021, autoload_with=engine)
        stmts_0021 = Table("common_charge_statements", meta_0021, autoload_with=engine)

        now = datetime(2026, 12, 1, 12, 0)
        with Session(engine) as session:
            org_id = session.execute(
                orgs_0021.insert().values(
                    public_uuid=str(uuid.uuid4()),
                    name="Pre-0022 Org",
                    subscription_tier="free",
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                    subscription_status="active",
                    property_country_code="GR",
                    property_time_zone="Europe/Athens",
                    allow_multi_country=False,
                )
            ).inserted_primary_key[0]
            user_id = session.execute(
                users_0021.insert().values(
                    public_uuid=str(uuid.uuid4()),
                    email="pre0022@example.com",
                    webauthn_json={},
                    locale_country_code="GR",
                    ui_language="el",
                    reporting_currency="EUR",
                    tax_residence_country="GR",
                    preferred_messaging="email",
                    font_scale_pct=100,
                    theme_mode="light",
                    ui_preferences_json={},
                    emergency_inactivity_days=90,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                    is_platform_admin=False,
                )
            ).inserted_primary_key[0]
            sess_id = session.execute(
                sessions_0021.insert().values(
                    public_uuid=str(uuid.uuid4()),
                    token_hash="e" * 64,
                    organization_id=org_id,
                    user_id=user_id,
                    active_role="building_admin",
                    expires_at=datetime(2027, 1, 1, 12, 0),
                    created_at=now,
                )
            ).inserted_primary_key[0]
            bldg_id = session.execute(
                bldgs_0021.insert().values(
                    public_uuid=str(uuid.uuid4()),
                    organization_id=org_id,
                    name="Pre-0022 Bldg",
                    city="Athens",
                    address="Test 1",
                    country_code="GR",
                    base_currency="EUR",
                    billing_model="monthly_actual",
                    rent_period_type="calendar_month",
                    includes_utilities=True,
                    module_overrides_json={},
                    initial_reserve_fund=Decimal("0.0000"),
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                    time_zone="Europe/Athens",
                    jurisdiction_source="organization",
                    jurisdiction_effective_from=date(2026, 1, 1),
                    policy_version="gr-2026-v1",
                )
            ).inserted_primary_key[0]
            apt_id = session.execute(
                apts_0021.insert().values(
                    public_uuid=str(uuid.uuid4()),
                    organization_id=org_id,
                    building_id=bldg_id,
                    name="A1",
                    unit_mode="long_term",
                    occupant_count=1,
                    property_identifiers_json={},
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                )
            ).inserted_primary_key[0]
            owner_id = session.execute(
                owners_0021.insert().values(
                    public_uuid=str(uuid.uuid4()),
                    organization_id=org_id,
                    apartment_id=apt_id,
                    owner_name="Pre-0022 Owner",
                    ownership_share_pct=Decimal("100.0000"),
                    ownership_type="full_ownership",
                    acquisition_reason="initial",
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                )
            ).inserted_primary_key[0]
            stmt_id = session.execute(
                stmts_0021.insert().values(
                    public_uuid=str(uuid.uuid4()),
                    organization_id=org_id,
                    building_id=bldg_id,
                    year=2026,
                    month=12,
                    status="draft",
                    total_amount=Decimal("0.0000"),
                    currency="EUR",
                    created_at=now,
                    updated_at=now,
                )
            ).inserted_primary_key[0]
            session.commit()

        command.upgrade(cfg, revision)

        with Session(engine) as session:
            sess_row = session.get(IamSession, sess_id)
            assert sess_row is not None
            assert sess_row.active_roles_json == ["building_admin"]

            # Populate new table -> downgrade blocked
            occ = ApartmentOccupancyPeriod(
                organization_id=org_id,
                building_id=bldg_id,
                apartment_id=apt_id,
                status="occupied",
                valid_from=date(2026, 1, 1),
            )
            session.add(occ)
            session.commit()

        with pytest.raises(RuntimeError, match="empty apartment_occupancy_periods"):
            command.downgrade(cfg, previous)

        # Clean up occupancy, test multi-role session guard
        with Session(engine) as session:
            session.query(ApartmentOccupancyPeriod).delete()
            sess_row = session.get(IamSession, sess_id)
            assert sess_row is not None
            sess_row.active_roles_json = ["building_admin", "unit_owner"]
            session.commit()

        with pytest.raises(RuntimeError, match="multi-role iam_sessions.active_roles_json"):
            command.downgrade(cfg, previous)

        # Revert multi-role session, test statement revision guard
        with Session(engine) as session:
            sess_row = session.get(IamSession, sess_id)
            assert sess_row is not None
            sess_row.active_roles_json = ["building_admin"]
            stmt_row = session.get(CommonChargeStatement, stmt_id)
            assert stmt_row is not None
            stmt_row.revision_number = 2
            session.commit()

        with pytest.raises(RuntimeError, match="revision_number = 1"):
            command.downgrade(cfg, previous)

        # Revert statement revision, test building/owner/org defaults -> clean downgrade
        with Session(engine) as session:
            stmt_row = session.get(CommonChargeStatement, stmt_id)
            assert stmt_row is not None
            stmt_row.revision_number = 1
            bldg_row = session.get(Building, bldg_id)
            assert bldg_row is not None
            bldg_row.post_issue_correction_mode = "reissue"
            owner_row = session.get(UnitOwner, owner_id)
            assert owner_row is not None
            owner_row.contact_email = None
            org_row = session.get(IamOrganization, org_id)
            assert org_row is not None
            org_row.allow_address_discovery = False
            session.commit()

        command.downgrade(cfg, previous)
        assert snapshot_tables() == before
    finally:
        engine.dispose()

def test_0025_preserves_payer_terms_and_scopes_issued_shares(db_engine):
    from alembic import command
    from alembic.config import Config
    from app.db.models.building import Lease, LeaseChargeRule, LeaseChargeRuleMember, LeasePayer
    from app.db.models.ledger import CommonChargeLineShare, ExpenseAllocation, ExpenseBill
    from app.engines._split_ledger_payers import matches_charge_category

    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", str(db_engine.url))
    previous = "0024_charge_line_categories"
    command.downgrade(cfg, previous)
    start = date(2026, 1, 1)
    with Session(db_engine) as session:
        scope = _payment_scope(session, "Lease splits")
        org, apt = scope["organization_id"], scope["apartment_id"]
        lease = Lease(organization_id=org, apartment_id=apt, tenant_name="A", start_date=start)
        other = Lease(organization_id=org, apartment_id=apt, tenant_name="B", start_date=start)
        session.add_all([lease, other])
        session.flush()
        lease_id = lease.id
        terms = [
            ("rent", "fixed_amount", 120), ("all", "percentage", 100),
            ("utilities", "percentage", 50), ("common_charges", "percentage", 50),
        ]
        for category, kind, value in terms:
            session.add(LeasePayer(
                organization_id=org, lease_id=lease_id, payer_name=category,
                charge_category=category, split_type=kind, split_value=value, valid_from=start,
            ))
        outsider = LeasePayer(organization_id=org, lease_id=other.id, payer_name="Other")
        session.add(outsider)
        session.flush()
        outsider_id = outsider.id
        session.commit()

    command.upgrade(cfg, "0025_lease_charge_rules")
    with Session(db_engine) as session:
        payers = session.scalars(select(LeasePayer).where(LeasePayer.lease_id == lease_id)
                                 .order_by(LeasePayer.id)).all()
        assert [(p.charge_category, p.split_type, p.split_value) for p in payers] == terms
        assert all(p.valid_from == start and p.valid_to is None for p in payers)
        assert [p.charge_category for p in payers if matches_charge_category(p.charge_category, "rent")] == ["rent", "all"]
        assert [p.charge_category for p in payers if matches_charge_category(p.charge_category, "oil")] == [
            "all", "utilities", "common_charges",
        ]
        assert session.scalar(select(LeaseChargeRule.id)) is None
        rule = LeaseChargeRule(organization_id=org, lease_id=lease_id, category_key="heating",
                               split_type="percentage", valid_from=start)
        session.add(rule)
        session.flush()
        membership = dict(organization_id=org, lease_id=lease_id, rule_id=rule.id)
        with pytest.raises(IntegrityError), session.begin_nested():
            session.add(LeaseChargeRuleMember(**membership, lease_payer_id=outsider_id, split_value=100))
            session.flush()
        member = dict(**membership, lease_payer_id=payers[0].id)
        session.add(LeaseChargeRuleMember(**member, split_value=100))
        bill = ExpenseBill(**scope, title="Heating", billing_year=2026, billing_month=1,
                           collection_mode="common_charges", amount_base=25)
        session.add(bill)
        session.flush()
        line = ExpenseAllocation(**scope, expense_bill_id=bill.id, amount_due=25,
                                 collection_mode="common_charges", category_key="heating", statement_revision=1)
        session.add(line)
        session.flush()
        share = dict(**member, apartment_id=apt, expense_allocation_id=line.id, amount=25)
        with pytest.raises(IntegrityError), session.begin_nested():
            session.add(CommonChargeLineShare(**share, statement_revision=2))
            session.flush()
        session.add(CommonChargeLineShare(**share, statement_revision=1))
        session.flush()
        with pytest.raises(IntegrityError), session.begin_nested():
            session.add(CommonChargeLineShare(**share, statement_revision=1))
            session.flush()
        session.commit()

    with pytest.raises(RuntimeError, match="lease charge rules"):
        command.downgrade(cfg, previous)
