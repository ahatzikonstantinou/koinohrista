from __future__ import annotations

import struct
import zoneinfo
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from threading import Event

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from app.countries.registry import CountryRegistry
from app.db.models.building import Apartment, Building, Lease, LeasePayer, UnitOwner
from app.db.models.rent import RentCharge, RentChargeBeneficiary, RentChargePayer
from app.domain.rent import LeaseRentTermRecord
from app.engines._common import EngineValidationError
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository
from app.services.rent_billing_service import RentBillingNotFoundError, RentBillingService, SkippedRentCycle

JAN = date(2026, 1, 1)
FEB = date(2026, 2, 1)
MAR = date(2026, 3, 1)
APR = date(2026, 4, 1)
NOW = datetime(2026, 3, 15, tzinfo=timezone.utc)
LOCAL_ZONE = "Test/RentBilling"


@pytest.fixture(autouse=True, scope="module")
def local_zone(tmp_path_factory):
    root = tmp_path_factory.mktemp("rent_zones")
    path = root.joinpath(*LOCAL_ZONE.split("/"))
    path.parent.mkdir()
    path.write_bytes(
        struct.pack(">4sc15x6I", b"TZif", b"\0", 0, 0, 0, 0, 1, 4)
        + struct.pack(">iBB", 7200, 0, 0) + b"TST\0"
    )
    previous = zoneinfo.TZPATH
    zoneinfo.reset_tzpath([str(root), *previous])
    try:
        yield
    finally:
        zoneinfo.ZoneInfo.clear_cache(only_keys=[LOCAL_ZONE])
        zoneinfo.reset_tzpath(previous)


def _config(**overrides):
    return CountryRegistry.resolve(
        "GR", contract_category="residential", reference_date=JAN,
        lease_overrides={"rental_overrides": overrides},
    )


def _service(session, rent_repo=None):
    return RentBillingService(rent_repo or SQLAlchemyRentRepository(session), SQLAlchemyBuildingRepository(session))


def _run(session, lease, *, rent_repo=None, config=None, now=NOW, **options):
    return _service(session, rent_repo).generate_missing(
        lease.organization_id, lease.public_uuid, config=config or _config(), now=now, **options,
    )


def _term(repo, lease, start=JAN, end=None, *, amount="800", confirmed=True, coverage_end=None):
    return repo.create_rent_term(LeaseRentTermRecord(
        organization_id=lease.organization_id, lease_id=lease.id,
        monthly_amount=Decimal(amount), valid_from=start, valid_to=end, due_day=15,
        coverage_from=start if confirmed else None, coverage_to=coverage_end,
    ))


def _assert_empty(session, org_id):
    for model in (RentCharge, RentChargePayer, RentChargeBeneficiary):
        assert session.scalar(select(func.count()).select_from(model)) == 0
    assert SQLAlchemyIAMRepository(session).list_audit_logs(org_id, entity_type="rent_charge") == []


@pytest.fixture
def rental(db_session, default_org):
    org_id = default_org.id
    building = Building(
        name="Building", organization_id=org_id, country_code="GR", time_zone=LOCAL_ZONE,
        jurisdiction_source="organization", jurisdiction_effective_from=JAN, policy_version="gr-residential-v1",
    )
    unit = Apartment(name="Unit", organization_id=org_id, building=building)
    lease = Lease(organization_id=org_id, apartment=unit, tenant_name="Tenant", start_date=JAN)
    payer = LeasePayer(organization_id=org_id, lease=lease, payer_name="Tenant")
    db_session.add(payer)
    db_session.flush()
    owner = UnitOwner(organization_id=org_id, apartment_id=unit.id, owner_name="Owner")
    db_session.add(owner)
    db_session.commit()
    return lease, payer, owner, SQLAlchemyRentRepository(db_session)


def test_preview_and_catch_up_ended_lease_use_historical_splits_and_terms(db_session, db_engine, rental):
    lease, payer, owner, repo = rental
    lease.end_date = date(2026, 2, 14)
    lease.is_active = False
    lease.monthly_rent = Decimal("0")
    payer.split_value = Decimal("60")
    payer.grace_days = 4
    owner.ownership_share_pct = Decimal("50")
    second_payer = LeasePayer(
        organization_id=lease.organization_id, lease=lease, payer_name="Co-payer", payer_role="roommate",
        charge_category="rent", split_value=Decimal("40"), is_active=False, valid_to=date(2026, 2, 15),
    )
    second_owner = UnitOwner(
        organization_id=lease.organization_id, apartment_id=lease.apartment_id, owner_name="Co-owner",
        ownership_share_pct=Decimal("50"), ownership_type="usufruct", is_active=False, valid_to=lease.end_date,
    )
    db_session.add_all([second_payer, second_owner])
    term1 = _term(repo, lease, end=FEB)
    term2 = _term(repo, lease, FEB, amount="600")
    db_session.commit()
    base = _config()
    config = replace(base, rental_settings={
        **base.rental_settings,
        "calendar": {"working_weekdays": (1, 2, 3, 4, 5), "holidays": (date(2026, 1, 15),), "adjustment": "following"},
    })

    writes = []

    def observe_writes(conn, cursor, statement, params, context, executemany):
        if statement.startswith(("INSERT", "UPDATE", "DELETE")):
            writes.append(statement)

    event.listen(db_engine, "before_cursor_execute", observe_writes)
    try:
        preview = _run(db_session, lease, config=config, dry_run=True, approved_collector_uuid=owner.public_uuid)
    finally:
        event.remove(db_engine, "before_cursor_execute", observe_writes)
    assert writes == []
    assert preview.created == ()
    assert [row.calculation.amount_due for row in preview.drafts] == [Decimal("800"), Decimal("300")]
    _assert_empty(db_session, lease.organization_id)

    issued = _run(db_session, lease, config=config, approved_collector_uuid=owner.public_uuid)
    db_session.commit()
    assert issued.drafts == preview.drafts
    january, february = issued.created
    assert (january.period_start, february.period_start) == (JAN, FEB)
    assert february.coverage_to == date(2026, 2, 15)
    assert (january.rent_term_id, february.rent_term_id) == (term1.id, term2.id)
    assert january.issued_at == NOW
    assert january.calculation_snapshot["issue_date"] == JAN.isoformat()
    assert january.calculation_snapshot["policy_version"] == "gr-residential-v1"
    assert january.calculation_snapshot["calendar"]["holidays"] == ["2026-01-15"]
    assert january.calculation_snapshot["terms"][0]["uuid"] == term1.public_uuid
    assert january.calculation_snapshot["collector_uuid"] == owner.public_uuid
    assert january.due_date == date(2026, 1, 16)
    for charge, expected_payers, expected_owners in (
        (january, [480, 320], [400, 400]), (february, [180, 120], [150, 150]),
    ):
        payers = repo.list_charge_payers(charge.id, organization_id=lease.organization_id)
        owners = repo.list_charge_beneficiaries(charge.id, organization_id=lease.organization_id)
        assert [row.amount_responsible for row in payers] == expected_payers
        assert [row.payer_id for row in payers] == [payer.id, second_payer.id]
        assert payers[0].grace_days == 4
        assert payers[0].due_date == charge.due_date
        assert [row.amount_expected for row in owners] == expected_owners
        assert [row.beneficiary_id for row in owners] == [owner.id, second_owner.id]
    audits = SQLAlchemyIAMRepository(db_session).list_audit_logs(lease.organization_id, entity_type="rent_charge")
    assert {row.entity_uuid for row in audits} == {january.public_uuid, february.public_uuid}
    assert {row.action for row in audits} == {"rent_charge.generated"}

    replay = _run(db_session, lease)
    assert replay.created == ()
    assert replay.skipped == (SkippedRentCycle(JAN, "already_issued"), SkippedRentCycle(FEB, "already_issued"))


@pytest.mark.parametrize("offset,relative_to,at_midnight,expected", [
    (0, "period_start", False, (JAN,)),
    (0, "period_start", True, (JAN, FEB)),
    (0, "period_end", False, ()),
    (0, "period_end", True, (JAN,)),
    (-3, "period_start", True, (JAN, FEB, MAR)),
])
def test_eligibility_uses_issue_rule_and_property_local_day(rental, db_session, offset, relative_to, at_midnight, expected):
    lease, _, _, repo = rental
    _term(repo, lease)
    utc_day = 26 if offset < 0 else 31
    now = datetime(2026, 2 if offset < 0 else 1, utc_day, 22 if at_midnight else 21, 0, tzinfo=timezone.utc)
    policy = _config(issue={"relative_to": relative_to, "offset_days": offset})
    result = _run(db_session, lease, now=now, config=policy, dry_run=True)
    assert tuple(row.calculation.period_start for row in result.drafts) == expected


def test_unconfirmed_partial_and_zero_cycles_are_skipped(rental, db_session):
    lease, _, _, repo = rental
    _term(repo, lease, end=FEB, confirmed=False)
    _term(repo, lease, FEB, MAR, amount="0")
    _term(repo, lease, MAR, coverage_end=date(2026, 3, 20))
    result = _run(db_session, lease)
    assert result.created == ()
    assert result.skipped == (
        SkippedRentCycle(JAN, "unconfirmed_coverage"), SkippedRentCycle(FEB, "zero_rent"),
        SkippedRentCycle(MAR, "unconfirmed_coverage"),
    )
    _assert_empty(db_session, lease.organization_id)


def test_owner_occupancy_and_foreign_lease_cannot_generate_rent(rental, db_session, second_org):
    lease, _, _, repo = rental
    lease.is_owner_occupied = True
    _term(repo, lease)
    assert _run(db_session, lease).created == ()
    for dry_run in [True, False]:
        with pytest.raises(RentBillingNotFoundError):
            _service(db_session).generate_missing(
                second_org.id, lease.public_uuid, config=_config(), now=NOW, dry_run=dry_run,
            )
    _assert_empty(db_session, lease.organization_id)


@pytest.mark.parametrize("matches", [0, 1, 2])
def test_contractual_tenant_requires_unique_local_payer(rental, db_session, matches):
    lease, payer, _, repo = rental
    payer.charge_category = "common_charges"
    payer.payer_name = "Different person" if matches == 0 else "  tenant  "
    if matches == 2:
        db_session.add(LeasePayer(
            organization_id=lease.organization_id, lease=lease, payer_name="Tenant", charge_category="utilities",
        ))
    _term(repo, lease)
    if matches != 1:
        with pytest.raises(EngineValidationError, match="exactly one"):
            _run(db_session, lease)
        _assert_empty(db_session, lease.organization_id)
        return

    result = _run(db_session, lease, window_end=FEB)
    charge, = result.created
    allocation, = repo.list_charge_payers(charge.id, organization_id=lease.organization_id)
    assert allocation.payer_id == payer.id
    assert allocation.amount_responsible == charge.amount_due
    assert allocation.allocation_snapshot["contractual_tenant"] is True


def test_mid_cycle_historical_terms_covered_by_adjacent_confirmations(rental, db_session):
    lease, _, _, repo = rental
    mid_month = date(2026, 1, 16)
    first = _term(repo, lease, end=mid_month, amount="310")
    second = _term(repo, lease, mid_month, amount="620")
    result = _run(db_session, lease, window_start=mid_month, window_end=FEB)
    charge, = result.created
    assert charge.coverage_from == JAN
    assert charge.coverage_to == FEB
    assert charge.amount_due == Decimal("470")
    assert [row["uuid"] for row in charge.calculation_snapshot["terms"]] == [first.public_uuid, second.public_uuid]


def test_generation_uses_the_contractual_cycle(rental, db_session):
    lease, _, _, repo = rental
    cycle = {"unit": "month", "interval": 1, "anchor_day": 15}
    repo.create_rent_term(LeaseRentTermRecord(
        organization_id=lease.organization_id, lease_id=lease.id,
        monthly_amount=Decimal("620"), valid_from=JAN, coverage_from=date(2026, 1, 15),
        snapshot={"cycle": cycle},
    ))
    db_session.commit()

    issued = _run(db_session, lease, now=datetime(2026, 1, 16, tzinfo=timezone.utc))
    charge, = issued.created
    assert charge.period_start == date(2026, 1, 15)
    assert charge.period_end == date(2026, 2, 15)
    assert charge.calculation_snapshot["cycle"] == cycle
    assert issued.skipped[0].reason == "unconfirmed_coverage"


def test_changed_anchor_cannot_issue_overlapping_coverage(rental, db_session):
    lease, _, _, repo = rental
    _term(repo, lease)
    original, = _run(db_session, lease, window_end=FEB).created
    policy = _config(cycle={"unit": "month", "interval": 1, "anchor_day": 15})
    with pytest.raises(EngineValidationError, match="overlaps an issued charge"):
        _run(db_session, lease, config=policy, window_start=FEB, window_end=MAR)
    assert repo.list_rent_charges(lease.organization_id, lease_id=lease.id) == [original]


def test_changed_interval_cannot_reuse_same_start_with_different_end(rental, db_session):
    lease, _, _, repo = rental
    _term(repo, lease)
    original, = _run(db_session, lease, window_end=FEB).created
    original_policy = _config()
    policy = replace(original_policy, rental_settings={
        **original_policy.rental_settings, "cycle": {"unit": "month", "interval": 2, "anchor_day": 1},
    })
    with pytest.raises(EngineValidationError, match="cycle end differs"):
        _run(db_session, lease, config=policy)
    assert repo.list_rent_charges(lease.organization_id, lease_id=lease.id) == [original]


def test_unavailable_property_zone_stops_issuance(rental, db_session):
    lease, _, _, repo = rental
    lease.apartment.building.time_zone = "Test/Unavailable"
    _term(repo, lease)
    with pytest.raises(EngineValidationError, match="IANA time zone .* is unavailable"):
        _run(db_session, lease)
    _assert_empty(db_session, lease.organization_id)


def test_issuance_rolls_back_whole_batch_when_later_audit_fails(rental, db_session, db_engine, monkeypatch):
    lease, _, _, repo = rental
    org_id = lease.organization_id
    _term(repo, lease)
    db_session.commit()
    original = repo.append_generation_audit

    def fail_second(record):
        original(record)
        if record.new_value_json["period_start"] == FEB.isoformat():
            raise RuntimeError("audit failed")

    with monkeypatch.context() as patch:
        patch.setattr(repo, "append_generation_audit", fail_second)
        with pytest.raises(RuntimeError, match="audit failed"):
            _run(db_session, lease, rent_repo=repo)
        db_session.commit()
    with Session(db_engine) as observer:
        _assert_empty(observer, org_id)

    assert len(_run(db_session, lease).created) == 3
    db_session.rollback()
    with Session(db_engine) as observer:
        _assert_empty(observer, org_id)


def test_parallel_issuers_serialize_and_observe_existing_cycles(rental, db_session, db_engine):
    lease, _, _, repo = rental
    org_id, lease_uuid = lease.organization_id, lease.public_uuid
    _term(repo, lease)
    db_session.commit()
    config = _config()
    first = _run(db_session, lease, config=config, window_end=APR)
    attempted_lock = Event()

    def observe_lock(conn, cursor, statement, params, context, executemany):
        if statement.startswith("UPDATE leases"):
            attempted_lock.set()

    def competing_issuance():
        with Session(db_engine) as session:
            result = _service(session).generate_missing(org_id, lease_uuid, config=config, now=NOW)
            session.commit()
            return result

    event.listen(db_engine, "before_cursor_execute", observe_lock)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            second = pool.submit(competing_issuance)
            try:
                assert attempted_lock.wait(timeout=5)
            finally:
                db_session.commit()
            result = second.result(timeout=5)
    finally:
        event.remove(db_engine, "before_cursor_execute", observe_lock)
    assert len(first.created) == 3
    assert result.created == ()
    assert [row.reason for row in result.skipped] == ["already_issued"] * 3
    assert db_session.scalar(select(func.count()).select_from(RentCharge)) == 3
    assert len(SQLAlchemyIAMRepository(db_session).list_audit_logs(org_id, entity_type="rent_charge")) == 3
