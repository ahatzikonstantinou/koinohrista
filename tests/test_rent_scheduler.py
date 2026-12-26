from __future__ import annotations

import asyncio
import struct
import zoneinfo
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from threading import Event

import pytest
from fastapi import FastAPI
from sqlalchemy import event, select
from sqlalchemy.orm import Session, sessionmaker

import app.main as main_mod
from app.countries.registry import CountryRegistry
from app.db.models.building import Apartment, Building, Lease, LeasePayer, UnitOwner
from app.db.models.rent import RentCharge, RentChargeBeneficiary, RentChargePayer, RentReviewProposal, RentSettlement
from app.domain.rent import LeaseRentTermRecord
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository
from app.scheduler import run_scheduled_rent_billing, run_scheduled_rent_reminders
from app.services.indicator_service import IndicatorRefreshResult, IndicatorService
from app.services.rent_billing_service import RentBillingService, SkippedRentCycle

JAN = date(2026, 1, 1)
FEB = date(2026, 2, 1)
MAR = date(2026, 3, 1)
NOW = datetime(2026, 3, 2, tzinfo=timezone.utc)


@pytest.fixture(autouse=True, scope="module")
def local_zones(tmp_path_factory):
    """Provide deterministic local zone data for Windows and Linux test hosts."""
    root = tmp_path_factory.mktemp("scheduler_tzif")
    (root / "UTC").write_bytes(
        struct.pack(">4sc15x6I", b"TZif", b"\0", 0, 0, 0, 0, 1, 4)
        + struct.pack(">iBB", 0, 0, 0) + b"UTC\0"
    )
    athens = root / "Europe" / "Athens"
    athens.parent.mkdir()
    transitions = (datetime(2026, 3, 29, 1, tzinfo=timezone.utc), datetime(2026, 10, 25, 1, tzinfo=timezone.utc))
    athens.write_bytes(
        struct.pack(">4sc15x6I", b"TZif", b"\0", 0, 0, 0, 2, 2, 9)
        + struct.pack(">2i2B", *(int(instant.timestamp()) for instant in transitions), 1, 0)
        + struct.pack(">iBBiBB", 7200, 0, 0, 10800, 1, 4) + b"EET\0EEST\0"
    )
    original = zoneinfo.TZPATH
    zoneinfo.reset_tzpath([str(root), *original])
    zoneinfo.ZoneInfo.clear_cache(only_keys=["UTC", "Europe/Athens"])
    try:
        yield
    finally:
        zoneinfo.ZoneInfo.clear_cache(only_keys=["UTC", "Europe/Athens"])
        zoneinfo.reset_tzpath(original)


def _lease(session, organization, *, start=JAN, end=None, zone="UTC", owner_occupied=False):
    org_id = organization.id
    building = Building(
        name="Building", organization_id=org_id, country_code="GR", time_zone=zone,
        jurisdiction_source="organization", jurisdiction_effective_from=JAN, policy_version="gr-residential-v1",
    )
    apartment = Apartment(name="Unit", organization_id=org_id, building=building)
    lease = Lease(
        apartment=apartment, organization_id=org_id, start_date=start, end_date=end,
        tenant_name="Tenant", monthly_rent=Decimal("800"), is_active=end is None,
        is_owner_occupied=owner_occupied,
    )
    session.add(LeasePayer(lease=lease, organization_id=org_id, payer_name="Tenant"))
    session.flush()
    session.add(UnitOwner(apartment_id=apartment.id, organization_id=org_id, owner_name="Owner"))
    SQLAlchemyRentRepository(session).create_rent_term(LeaseRentTermRecord(
        organization_id=org_id, lease_id=lease.id, monthly_amount=Decimal("800"),
        valid_from=start, coverage_from=start, due_day=15,
        snapshot={"contract_category": "residential"},
    ))
    session.commit()
    return lease


def _manual_generation(session, lease, *, start=None, end=None):
    config = CountryRegistry.resolve("GR", contract_category="residential", reference_date=NOW.date())
    return RentBillingService(
        SQLAlchemyRentRepository(session), SQLAlchemyBuildingRepository(session),
    ).generate_missing(
        lease.organization_id, lease.public_uuid, config=config, now=NOW, window_start=start, window_end=end,
    )


def _periods(session, lease):
    return session.scalars(
        select(RentCharge.period_start).where(RentCharge.lease_id == lease.id).order_by(RentCharge.period_start)
    ).all()


def test_two_month_catchup_uses_small_batches_and_covers_ended_leases(db_session, db_engine, default_org):
    ended = _lease(db_session, default_org, end=date(2026, 2, 14))
    active = _lease(db_session, default_org)
    excluded = _lease(db_session, default_org, owner_occupied=True)
    opened, closed = [], []

    class TrackedSession(Session):
        def __init__(self, **options):
            super().__init__(**options)
            assert opened == closed
            opened.append(self)

        def close(self):
            super().close()
            closed.append(self)

    sessions = sessionmaker(db_engine, class_=TrackedSession)
    first, = run_scheduled_rent_billing(sessions, batch_size=1, now=datetime(2026, 1, 2, tzinfo=timezone.utc))
    assert [row.created_periods for row in first.leases] == [(JAN,), (JAN,)]
    initial_sessions = len(opened)

    resumed, = run_scheduled_rent_billing(sessions, batch_size=1, now=NOW)
    assert resumed.organization_uuid == default_org.public_uuid
    assert [row.lease_uuid for row in resumed.leases] == [ended.public_uuid, active.public_uuid]
    assert [row.created_periods for row in resumed.leases] == [(FEB,), (FEB, MAR)]
    assert all(row.skipped == (SkippedRentCycle(JAN, "already_issued"),) for row in resumed.leases)
    assert _periods(db_session, ended) == [JAN, FEB]
    assert _periods(db_session, active) == [JAN, FEB, MAR]
    assert _periods(db_session, excluded) == []
    final_charge = db_session.scalar(select(RentCharge).where(
        RentCharge.lease_id == ended.id, RentCharge.period_start == FEB,
    ))
    assert (final_charge.coverage_to, final_charge.amount_due) == (date(2026, 2, 15), Decimal("400"))
    assert len(opened) - initial_sessions == 6  # organization scan, three lease pages, two writes
    assert opened == closed
    assert len(set(opened)) == len(opened)
    assert len(SQLAlchemyIAMRepository(db_session).list_audit_logs(default_org.id, entity_type="rent_charge")) == 5

    repeated, = run_scheduled_rent_billing(sessions, now=NOW)
    assert all(not row.created_periods for row in repeated.leases)
    assert [len(row.skipped) for row in repeated.leases] == [2, 3]


@pytest.mark.parametrize(
    ("issue_day", "local_midnight_in_utc"),
    [(date(2026, 4, 1), datetime(2026, 3, 31, 21, tzinfo=timezone.utc)),
     (date(2026, 11, 1), datetime(2026, 10, 31, 22, tzinfo=timezone.utc))],
)
def test_dst_controls_each_buildings_issue_day(db_session, db_engine, default_org, issue_day, local_midnight_in_utc):
    athens = _lease(db_session, default_org, start=issue_day, zone="Europe/Athens")
    utc = _lease(db_session, default_org, start=issue_day)
    sessions = sessionmaker(db_engine)
    early, = run_scheduled_rent_billing(sessions, now=local_midnight_in_utc - timedelta(seconds=1))
    assert all(not row.created_periods and row.error is None for row in early.leases)

    due, = run_scheduled_rent_billing(sessions, now=local_midnight_in_utc)
    assert [row.created_periods for row in due.leases] == [(issue_day,), ()]
    assert _periods(db_session, athens) == [issue_day]
    assert _periods(db_session, utc) == []
    charge = db_session.scalar(select(RentCharge).where(RentCharge.lease_id == athens.id))
    assert charge.issued_at == local_midnight_in_utc


def test_unavailable_zone_isolated_and_inactive_organization_excluded(
    db_session, db_engine, default_org, second_org, monkeypatch,
):
    broken = _lease(db_session, default_org, zone="Test/Unavailable")
    healthy = _lease(db_session, default_org)
    other = _lease(db_session, second_org)
    errors = []
    monkeypatch.setattr("app.scheduler.logger.error", lambda msg, *args: errors.append(msg % args))
    sessions = sessionmaker(db_engine)

    primary, = run_scheduled_rent_billing(sessions, now=NOW, organization_id=default_org.id)
    assert _periods(db_session, broken) == []
    assert _periods(db_session, healthy) == [JAN, FEB, MAR]
    assert _periods(db_session, other) == []
    assert [row.error for row in primary.leases] == ["EngineValidationError", None]
    assert "Test/Unavailable" in errors[0] and broken.public_uuid in errors[0]

    default_org.is_active = False
    db_session.commit()
    second, = run_scheduled_rent_billing(sessions, now=NOW)
    assert second.organization_uuid == second_org.public_uuid
    assert _periods(db_session, other) == [JAN, FEB, MAR]
    assert len(errors) == 1


def test_organization_scan_failure_does_not_block_next_organization(db_session, db_engine, default_org, second_org):
    lease = _lease(db_session, second_org)
    class FailingSession(Session):
        pass

    @event.listens_for(FailingSession, "do_orm_execute")
    def fail_first_org(state):
        statement = state.statement
        if "leases.id >" in str(statement) and statement.compile().params["organization_id_1"] == default_org.id:
            raise RuntimeError("lease scan failed")

    failed, healthy = run_scheduled_rent_billing(sessionmaker(db_engine, class_=FailingSession), now=NOW)
    assert failed.organization_uuid == default_org.public_uuid and failed.scan_failed
    assert healthy.organization_uuid == second_org.public_uuid and not healthy.scan_failed
    assert _periods(db_session, lease) == [JAN, FEB, MAR]


def test_parallel_manual_generation_and_scheduler_issue_each_cycle_once(db_session, db_engine, default_org, second_org):
    lease = _lease(db_session, default_org)
    other_lease = _lease(db_session, second_org)
    attempted_lock = Event()
    manual = _manual_generation(db_session, lease, end=MAR)

    def observe_lock(conn, cursor, statement, params, context, executemany):
        if statement.startswith("UPDATE leases"):
            attempted_lock.set()

    event.listen(db_engine, "before_cursor_execute", observe_lock)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(run_scheduled_rent_billing, sessionmaker(db_engine), now=NOW)
            try:
                assert attempted_lock.wait(timeout=5)
            finally:
                db_session.commit()
            reports = {report.organization_uuid: report for report in worker.result(timeout=5)}
    finally:
        event.remove(db_engine, "before_cursor_execute", observe_lock)

    assert [row.period_start for row in manual.created] == [JAN, FEB]
    report = reports[default_org.public_uuid]
    assert report.leases[0].created_periods == (MAR,)
    assert report.leases[0].skipped == (
        SkippedRentCycle(JAN, "already_issued"), SkippedRentCycle(FEB, "already_issued"),
    )
    assert _periods(db_session, lease) == [JAN, FEB, MAR]
    assert reports[second_org.public_uuid].leases[0].created_periods == (JAN, FEB, MAR)
    assert _periods(db_session, other_lease) == [JAN, FEB, MAR]
    for model in (RentChargePayer, RentChargeBeneficiary):
        for organization in (default_org, second_org):
            rows = db_session.scalars(select(model).where(model.organization_id == organization.id)).all()
            assert len(rows) == 3
    iam = SQLAlchemyIAMRepository(db_session)
    for organization in (default_org, second_org):
        assert len(iam.list_audit_logs(organization.id, entity_type="rent_charge")) == 3


def test_exact_cycle_collision_rolls_back_and_reloads_in_fresh_session(
    db_session, db_engine, default_org, monkeypatch,
):
    lease = _lease(db_session, default_org)
    _manual_generation(db_session, lease, start=FEB, end=MAR)
    db_session.commit()
    original = SQLAlchemyRentRepository.list_rent_charges
    reads = []

    def first_read_misses_existing_cycle(repo, *args, **kwargs):
        reads.append(repo.session)
        return [] if len(reads) == 1 else original(repo, *args, **kwargs)

    monkeypatch.setattr(SQLAlchemyRentRepository, "list_rent_charges", first_read_misses_existing_cycle)
    report, = run_scheduled_rent_billing(sessionmaker(db_engine), now=NOW)
    row, = report.leases
    assert row.error is None
    assert row.created_periods == (JAN, MAR)
    assert row.skipped == (SkippedRentCycle(FEB, "already_issued"),)
    assert len(reads) == 2 and reads[0] is not reads[1]
    assert _periods(db_session, lease) == [JAN, FEB, MAR]
    assert len(SQLAlchemyIAMRepository(db_session).list_audit_logs(default_org.id, entity_type="rent_charge")) == 3


def test_unrelated_unique_violation_is_reported_without_retry(db_session, db_engine, default_org, monkeypatch):
    failed = _lease(db_session, default_org)
    healthy = _lease(db_session, default_org)
    original = SQLAlchemyRentRepository.create_rent_charge
    attempts = []

    def duplicate_uuid(repo, record):
        if record.lease_id == failed.id:
            attempts.append(record.period_start)
            record = replace(record, public_uuid=failed.public_uuid)
        return original(repo, record)

    monkeypatch.setattr(SQLAlchemyRentRepository, "create_rent_charge", duplicate_uuid)
    report, = run_scheduled_rent_billing(sessionmaker(db_engine), now=NOW)
    assert attempts == [JAN, FEB]
    assert [row.error for row in report.leases] == ["IntegrityError", None]
    assert _periods(db_session, failed) == []
    assert _periods(db_session, healthy) == [JAN, FEB, MAR]
    assert len(SQLAlchemyIAMRepository(db_session).list_audit_logs(default_org.id, entity_type="rent_charge")) == 3


def test_rent_job_starts_and_repeats_independently_of_bill_connector(db_session, db_engine, default_org, monkeypatch):
    lease = _lease(db_session, default_org)
    monkeypatch.setattr(main_mod, "init_database", lambda: None)
    monkeypatch.setattr(main_mod, "SessionLocal", sessionmaker(db_engine))
    monkeypatch.delenv("ENABLE_RENT_BILLING_SCHEDULER", raising=False)
    monkeypatch.setenv("ENABLE_BILL_CONNECTOR_SCHEDULER", "yes")
    monkeypatch.setenv("RENT_BILLING_SCHEDULER_INTERVAL_SECONDS", "0.01")
    monkeypatch.setenv("RENT_BILLING_SCHEDULER_BATCH_SIZE", "2")
    instance = FastAPI(lifespan=main_mod.lifespan)
    original = main_mod.run_scheduled_rent_billing
    calls = []

    async def scenario():
        loop = asyncio.get_running_loop()
        repeated = asyncio.Event()

        def observe_run(session_factory, *, batch_size):
            calls.append(batch_size)
            result = original(session_factory, batch_size=batch_size, now=NOW)
            if len(calls) == 2:
                loop.call_soon_threadsafe(repeated.set)
            return result

        monkeypatch.setattr(main_mod, "run_scheduled_rent_billing", observe_run)
        async with instance.router.lifespan_context(instance):
            assert instance.state.rent_billing_scheduler_task is None
            assert instance.state.bill_connector_scheduler_task is not None
        assert calls == []
        assert _periods(db_session, lease) == []

        monkeypatch.setenv("ENABLE_RENT_BILLING_SCHEDULER", "yes")
        monkeypatch.delenv("ENABLE_BILL_CONNECTOR_SCHEDULER")
        async with instance.router.lifespan_context(instance):
            assert instance.state.bill_connector_scheduler_task is None
            task = instance.state.rent_billing_scheduler_task
            await asyncio.wait_for(repeated.wait(), timeout=5)

        assert task.done() and not task.cancelled()
        assert instance.state.rent_billing_scheduler_task is None
        assert len(calls) >= 2 and set(calls) == {2}

    asyncio.run(scenario())
    assert _periods(db_session, lease) == [JAN, FEB, MAR]


def test_reminders_follow_local_anniversary_expiry_and_settlement(
    db_session, db_engine, default_org, second_org,
):
    start = date(2024, 2, 29)
    review = date(2026, 2, 28)
    end = date(2026, 3, 5)
    athens = _lease(db_session, default_org, start=start, end=end, zone="Europe/Athens")
    utc = _lease(db_session, default_org, start=start, end=end)
    excluded = _lease(db_session, second_org, start=start, end=end)
    _lease(db_session, default_org, start=start, end=end, owner_occupied=True)
    # A scheduled end date can coexist with an active lease.
    athens.is_active = utc.is_active = True
    second_org.is_active = False
    db_session.commit()
    sessions = sessionmaker(db_engine)
    iam = SQLAlchemyIAMRepository(db_session)

    def actions(lease):
        return {
            entry.action: entry.new_value_json
            for entry in iam.list_audit_logs(lease.organization_id, entity_uuid=lease.public_uuid)
        }

    def reviews():
        return db_session.scalars(select(RentReviewProposal).order_by(RentReviewProposal.id)).all()

    local_review_window = datetime(2026, 1, 28, 22, tzinfo=timezone.utc)
    run_scheduled_rent_reminders(sessions, batch_size=1, now=local_review_window - timedelta(seconds=1))
    assert reviews() == []
    run_scheduled_rent_reminders(sessions, batch_size=1, now=local_review_window)
    first, = reviews()
    assert (first.lease_id, first.review_date, first.effective_from) == (athens.id, review, review)
    assert first.proposed_amount is None and first.decision == "pending"
    assert actions(athens) == {}

    local_expiry_window = datetime(2026, 2, 2, 22, tzinfo=timezone.utc)
    run_scheduled_rent_reminders(sessions, now=local_expiry_window)
    assert len(reviews()) == 2
    assert actions(athens) == {"rent.lease_expiry_due": {"end_date": end.isoformat()}}
    assert actions(utc) == {}
    local_closeout = datetime(2026, 3, 5, 22, tzinfo=timezone.utc)
    run_scheduled_rent_reminders(sessions, now=local_closeout)
    assert actions(athens)["rent.settlement_review_due"] == {"end_date": end.isoformat()}
    assert set(actions(utc)) == {"rent.lease_expiry_due"}
    assert actions(excluded) == {}

    # Two workers restarting after the end must record the same closeout once.
    db_session.rollback()
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(run_scheduled_rent_reminders, sessions, now=local_closeout + timedelta(days=1))
                for _ in range(2)]
        for job in jobs:
            job.result(timeout=5)
    assert len(reviews()) == 2
    for lease in (athens, utc):
        assert len(iam.list_audit_logs(lease.organization_id, entity_uuid=lease.public_uuid)) == 2
        terms = SQLAlchemyRentRepository(db_session).list_rent_terms(lease.organization_id, lease_id=lease.id)
        assert [term.monthly_amount for term in terms] == [Decimal("800")]
        assert lease.monthly_rent == Decimal("800")
    assert db_session.scalars(select(RentSettlement)).all() == []


def test_lifespan_runs_publications_online_and_retains_local_reminders_offline(
    db_session, db_engine, default_org, monkeypatch,
):
    lease = _lease(db_session, default_org, start=date(2025, 3, 1))
    monkeypatch.setattr(main_mod, "init_database", lambda: None)
    monkeypatch.setattr(main_mod, "SessionLocal", sessionmaker(db_engine))
    monkeypatch.delenv("ENABLE_BILL_CONNECTOR_SCHEDULER", raising=False)
    monkeypatch.delenv("ENABLE_RENT_BILLING_SCHEDULER", raising=False)
    monkeypatch.delenv("RENT_INDICATORS_OFFLINE", raising=False)
    monkeypatch.setenv("ENABLE_RENT_REVIEW_SCHEDULER", "yes")
    monkeypatch.setenv("RENT_INDICATOR_SERIES", "ELSTAT_DKT87, ELSTAT_DKT87_PUBLISHED_RATE")
    instance = FastAPI(lifespan=main_mod.lifespan)
    publications = []

    async def scenario():
        loop = asyncio.get_running_loop()
        checked = asyncio.Event()
        refreshed = asyncio.Event()

        def check_leases(sessions, *, batch_size):
            run_scheduled_rent_reminders(sessions, batch_size=batch_size, now=NOW)
            loop.call_soon_threadsafe(checked.set)

        def check_source(self, profile, period, *, series_codes, now):
            publications.append((profile.source_code, period, series_codes))
            if len(publications) == 3:
                loop.call_soon_threadsafe(refreshed.set)
            return IndicatorRefreshResult(period, "cached", (), ())

        monkeypatch.setattr(main_mod, "run_scheduled_rent_reminders", check_leases)
        monkeypatch.setattr(IndicatorService, "check_publication", check_source)
        async with instance.router.lifespan_context(instance):
            task = instance.state.rent_reminder_scheduler_task
            await asyncio.wait_for(asyncio.gather(checked.wait(), refreshed.wait()), timeout=5)
        assert task.done() and instance.state.rent_reminder_scheduler_task is None

        checked.clear()
        monkeypatch.setenv("RENT_INDICATORS_OFFLINE", "yes")
        async with instance.router.lifespan_context(instance):
            await asyncio.wait_for(checked.wait(), timeout=5)

    asyncio.run(scenario())
    assert len(publications) == len({row[1] for row in publications}) == 3
    assert {(source, codes) for source, _, codes in publications} == {
        ("ELSTAT", frozenset({"ELSTAT_DKT87", "ELSTAT_DKT87_PUBLISHED_RATE"})),
    }
    proposal, = db_session.scalars(select(RentReviewProposal)).all()
    assert (proposal.lease_id, proposal.review_date, proposal.proposed_amount) == (lease.id, MAR, None)
    assert _periods(db_session, lease) == []
