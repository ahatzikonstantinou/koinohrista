"""Tests for DB-agnostic SQLAlchemy custom types (and later Alembic migrations)."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
import warnings
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import Integer, create_engine, inspect, select, text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError, SAWarning, StatementError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.schema import CreateTable

import app.database as db_module
from app.db.types import MoneyDecimal, UTCDateTime, UUIDString

_INGESTION_TABLES = ("utility_supply_accounts", "ocr_monthly_quotas", "bill_ingestion_jobs")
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
        assert tables - {"alembic_version"} == set(Base.metadata.tables.keys())
        assert len(tables - {"alembic_version"}) == 26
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

    assert len(Base.metadata.tables) == 26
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
                org = IamOrganization(name="Οργανισμός Τύπων v2")
                user = IamUser(email="admin@example.com")
                session.add_all([org, user])
                session.flush()

                b = Building(
                    organization_id=org.id,
                    name="Κτήριο Τύπων v2",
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


def test_migration_0006_backfills_profile_shares_and_removes_mill_columns(tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.db.models import (
        AllocationProfile,
        AllocationProfileShare,
        Apartment,
        Building,
        IamOrganization,
    )

    db_file = tmp_path / "migration_0006.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = Config(str(db_module.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", (db_module.BASE_DIR / "alembic").as_posix())
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "0005")

    eng = db_module.create_db_engine(db_url)
    try:
        with Session(eng) as session:
            org = IamOrganization(name="Mill Migration Org")
            session.add(org)
            session.flush()

            building = Building(
                organization_id=org.id,
                name="Mill Migration Building",
                city="Athens",
                address="Test 1",
            )
            session.add(building)
            session.flush()

            now_iso = datetime.now(timezone.utc).isoformat()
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
                        "org_id": org.id,
                        "bld_id": building.id,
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

            existing_general = AllocationProfile(
                organization_id=org.id,
                building_id=building.id,
                name="Existing General",
                code="general",
                allocation_method="per_mill",
            )
            session.add(existing_general)
            session.flush()
            for apt_id, val in ((apartment_a.id, "111.0000"), (apartment_b.id, "222.0000")):
                session.execute(
                    text(
                        "INSERT INTO allocation_profile_shares (profile_id, apartment_id, share_value) "
                        "VALUES (:pid, :aid, :val)"
                    ),
                    {"pid": existing_general.id, "aid": apt_id, "val": val},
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
                profile.code: profile
                for profile in session.scalars(select(AllocationProfile)).all()
            }
            assert set(profiles) >= {"general", "heating", "elevator"}

            general_shares = sorted(
                Decimal(str(val))
                for val in session.execute(
                    text("SELECT share_value FROM allocation_profile_shares WHERE profile_id = :pid"),
                    {"pid": profiles["general"].id},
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
                        {"pid": profiles[code].id},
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
            org = IamOrganization(name="Οργανισμός Περιορισμών")
            session.add(org)
            session.flush()

            b = Building(organization_id=org.id, name="Κτήριο Ελέγχου Περιορισμών")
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


def test_alembic_upgrade_downgrade_cycle_and_metadata_parity(tmp_path):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import UniqueConstraint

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
        assert len(migrated_tables) == 26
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
                    fk.column.table.name,
                    (fk.parent.name,),
                    (fk.column.name,),
                )
                for fk in orm_table.foreign_keys
            }
            assert db_fks == orm_fks, f"FK mismatch in {table_name}: {db_fks} != {orm_fks}"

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
        assert len(tables - {"alembic_version"}) == 26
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
            session.add(Building(organization_id=999999, name="Invalid Org Building"))
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # 2. Setup org, user, building, apartment, unit_owner, lease, lease_payer
        with Session(eng) as session:
            org = IamOrganization(name="Test Org")
            user = IamUser(email="owner@example.com")
            session.add_all([org, user])
            session.flush()

            b = Building(organization_id=org.id, name="Building A")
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
            org = IamOrganization(name="Audit Org")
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
            org = IamOrganization(name="Ingestion Org")
            user = IamUser(email="uploader@example.com")
            session.add_all([org, user])
            session.flush()
            building = Building(organization_id=org.id, name="Ingestion Building")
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
            org = IamOrganization(name="Default Sub Org")
            saas_org = IamOrganization(
                name="SaaS Trial Org",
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
            IamOrganization(name="Bad Status Org", subscription_status="cancelled"),
            IamOrganization(name="Zero Buildings Org", max_buildings=0),
            IamOrganization(name="Negative Units Org", max_units=-5),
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
