"""Integration tests of rent review decisions with the real ledger and ownership policy."""

import struct
import zoneinfo
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.countries import CountryRegistry
from app.countries.rental_policy import IndicatorMetric
from app.db.models import IamAuditLog
from app.domain.building import ApartmentRecord, BuildingRecord, UnitOwnerRecord
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.rent import IndicatorObservationRecord
from app.engines.rent_review_engine import RentReviewClause
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository
from app.repositories.rent_repo import SQLAlchemyIndicatorRepository, SQLAlchemyRentRepository
from app.services import LeaseConflictError, LeaseService, LeaseValidationError
from app.services.rent_billing_service import RentBillingService
from app.services.rent_review_service import RentReviewEvidence, RentReviewRule, RentReviewService

START = date(2026, 12, 1)
TODAY = date(2026, 12, 14)
NEXT = date(2027, 1, 1)
NOW = datetime(2026, 12, 13, 23, tzinfo=timezone.utc)
RULE = RentReviewRule(
    "v1", {"mode": "proposal", "approval": "explicit", "input": "fixed_pct"},
    RentReviewClause("annual", "fixed_percentage", percentage=Decimal("5")),
)


@pytest.fixture(scope="module", autouse=True)
def local_zone(tmp_path_factory):
    root = tmp_path_factory.mktemp("zones")
    path = root / "Test" / "Review"
    path.parent.mkdir()
    path.write_bytes(
        struct.pack(">4sc15x6I", b"TZif", b"\0", 0, 0, 0, 0, 1, 4)
        + struct.pack(">lBB4s", 7200, 0, 0, b"EET\0")
    )
    previous = zoneinfo.TZPATH
    zoneinfo.reset_tzpath([str(root), *previous])
    try:
        yield
    finally:
        zoneinfo.ZoneInfo.clear_cache(only_keys=["Test/Review"])
        zoneinfo.reset_tzpath(previous)


def _service(session, **options):
    return RentReviewService(
        rent_repo=SQLAlchemyRentRepository(session), indicator_repo=SQLAlchemyIndicatorRepository(session),
        iam_repo=SQLAlchemyIAMRepository(session), building_repo=SQLAlchemyBuildingRepository(session),
        now_fn=lambda: NOW, **options,
    )


@pytest.fixture
def contract(db_session, default_org):
    org = default_org.id
    buildings = SQLAlchemyBuildingRepository(db_session)
    iam = SQLAlchemyIAMRepository(db_session)
    rent = SQLAlchemyRentRepository(db_session)
    building = buildings.create_building(BuildingRecord(
        organization_id=org, name="Review", country_code="GR", time_zone="Test/Review",
    ))
    unit = buildings.create_apartment(ApartmentRecord(
        organization_id=org, building_id=building.id, name="Unit", floor="1", sqm=Decimal(80),
    ))
    user = iam.create_user(IamUserRecord(email="owner@review.test"))
    iam.grant_user_role(IamUserRoleRecord(
        organization_id=org, user_id=user.id, role="unit_owner", scope_type="unit", scope_id=unit.id,
    ))
    buildings.create_unit_owner(UnitOwnerRecord(
        organization_id=org, apartment_id=unit.id, user_id=user.id, owner_name="Owner",
    ))
    actor = ActorContext(user_uuid=user.public_uuid, organization_uuid=default_org.public_uuid,
                         active_role="unit_owner")
    lease = LeaseService(
        building_repo=buildings, iam_repo=iam, rent_repo=rent, now_fn=lambda: NOW,
    ).create_lease(
        actor, apartment_uuid=unit.public_uuid, start_date=START, coverage_from=START,
        monthly_rent=600, clause_code="annual", payers=[{"full_name": "A"}],
    ).lease
    return actor, lease, rent


@pytest.fixture
def service(db_session):
    return _service(db_session, resolve_rule=lambda *_: RULE)


def _propose(service, lease, day=TODAY):
    return service.propose(lease.organization_id, lease.public_uuid, review_date=day, effective_from=day)


def _approve(service, actor, lease, proposal, **options):
    return service.decide(
        actor, lease.public_uuid, proposal.public_uuid, decision="approved",
        confirmed_version=proposal.data_version, effective_from=proposal.effective_from, **options,
    )


def _terms(rent, lease):
    return rent.list_rent_terms(lease.organization_id, lease_id=lease.id)


def _audits(session):
    return session.scalars(select(IamAuditLog).where(
        IamAuditLog.entity_type == "rent_review",
    ).order_by(IamAuditLog.id)).all()


def test_defer_then_reject_is_final_and_never_changes_rent(contract, service, db_session):
    actor, lease, rent = contract
    proposal = _propose(service, lease)
    assert proposal.proposed_amount == 630
    assert proposal.decision == "pending"
    args = actor, lease.public_uuid, proposal.public_uuid
    deferred = service.decide(*args, decision="deferred", reason="Waiting")
    assert deferred.decided_at == NOW and deferred.decision_reason == "Waiting"
    assert _propose(service, lease) == deferred
    rejected = service.decide(*args, decision="rejected", reason="Declined")
    assert _propose(service, lease) == rejected
    assert service.decide(*args, decision="rejected") == rejected
    with pytest.raises(LeaseConflictError):
        _approve(service, actor, lease, proposal)
    assert [t.monthly_amount for t in _terms(rent, lease)] == [600]
    assert [a.action for a in _audits(db_session)] == ["rent_review.deferred", "rent_review.rejected"]


def test_default_country_reminder_cannot_be_approved(contract, db_session):
    actor, lease, rent = contract
    service = _service(db_session)
    proposal = _propose(service, lease)
    assert proposal.proposed_amount is None
    assert proposal.calculation_snapshot["calculation"]["reminder_reason"] == "policy_reminder"
    with pytest.raises(LeaseValidationError):
        _approve(service, actor, lease, proposal)
    assert _propose(service, lease) == proposal
    assert len(_terms(rent, lease)) == 1


def test_requirements_local_date_and_atomic_approval(contract, db_session):
    actor, lease, rent = contract
    rule = replace(RULE, notice_days=10, consent_required=True, required_documents=("agreement",))
    service = _service(db_session, resolve_rule=lambda *_: rule)
    proposal = _propose(service, lease)
    service.decide(actor, lease.public_uuid, proposal.public_uuid, decision="deferred")
    evidence = RentReviewEvidence(date(2026, 12, 4), TODAY, {"agreement": "ref-1"})
    for bad in (None, replace(evidence, notified_on=None), replace(evidence, notified_on=date(2026, 12, 5)),
                replace(evidence, consent_on=None), replace(evidence, consent_on=NEXT),
                replace(evidence, documents={"agreement": "  "})):
        with pytest.raises(LeaseValidationError):
            _approve(service, actor, lease, proposal, evidence=bad)
    assert len(_terms(rent, lease)) == 1
    approved = _approve(service, actor, lease, proposal, evidence=evidence)
    assert approved.decision == "approved" and approved.decided_at == NOW
    assert _approve(service, actor, lease, proposal, evidence=evidence) == approved
    assert _propose(service, lease) == approved
    old, new = _terms(rent, lease)
    assert old.valid_to == old.coverage_to == new.valid_from == new.coverage_from == TODAY
    assert new.id == approved.new_term_id and new.monthly_amount == 630
    assert new.snapshot["review_uuid"] == proposal.public_uuid
    assert old.monthly_amount == 600 and old.clause_code == new.clause_code == "annual"
    saved = SQLAlchemyBuildingRepository(db_session).get_lease_by_uuid(
        lease.public_uuid, organization_id=lease.organization_id,
    )
    assert saved.monthly_rent == 630
    deferred, audit = _audits(db_session)
    assert deferred.action == "rent_review.deferred"
    assert audit.actor_user_id == approved.decided_by_user_id
    assert audit.new_value_json["evidence"]["documents"] == {"agreement": "ref-1"}


def test_effective_date_confirmation_and_future_coverage(service, contract, db_session):
    actor, lease, rent = contract
    term, = _terms(rent, lease)
    rent.revise_rent_term(replace(term, coverage_from=None))
    with pytest.raises(LeaseValidationError):
        _propose(service, lease, START)
    proposal = _propose(service, lease, NEXT)
    for day, version in ((None, None), (TODAY, proposal.data_version), (NEXT, "wrong")):
        with pytest.raises(LeaseConflictError):
            service.decide(actor, lease.public_uuid, proposal.public_uuid, decision="approved",
                           effective_from=day, confirmed_version=version)
    _approve(service, actor, lease, proposal)
    old, new = _terms(rent, lease)
    assert old.coverage_from is new.coverage_from is None
    assert new.valid_from == NEXT
    assert SQLAlchemyBuildingRepository(db_session).get_lease_by_uuid(
        lease.public_uuid, organization_id=lease.organization_id,
    ).monthly_rent == 600


def test_changed_rule_term_and_other_open_event_are_invalidated(contract, db_session):
    actor, lease, rent = contract
    rule = RULE
    service = _service(db_session, resolve_rule=lambda *_: rule)
    proposal = _propose(service, lease)
    rule = replace(rule, policy_version="v2")
    updated = _propose(service, lease)
    assert updated.data_version != proposal.data_version
    assert _approve(service, actor, lease, proposal).decision == "stale"
    term, = _terms(rent, lease)
    rent.revise_rent_term(replace(term, monthly_amount=Decimal("700")))
    assert _approve(service, actor, lease, updated).decision == "stale"
    current = _propose(service, lease)
    later = _propose(service, lease, NEXT)
    assert _approve(service, actor, lease, current).proposed_amount == 735
    assert _approve(service, actor, lease, later).decision == "stale"
    assert len(_terms(rent, lease)) == 2


@pytest.mark.parametrize("change", ["end_date", "terminated", "term_boundary"])
def test_review_no_longer_within_contract_is_cancelled(change, contract, db_session, service):
    actor, lease, rent = contract
    proposal = _propose(service, lease, NEXT)
    if change == "term_boundary":
        term, = _terms(rent, lease)
        rent.revise_rent_term(replace(term, valid_to=NEXT))
    else:
        updated = replace(lease, end_date=TODAY) if change == "end_date" else replace(lease, is_active=False)
        SQLAlchemyBuildingRepository(db_session).update_lease(updated, organization_id=lease.organization_id)
    stale = _propose(service, lease, NEXT)
    assert stale.decision == "stale" and stale.public_uuid == proposal.public_uuid
    db_session.commit()
    assert _approve(service, actor, lease, proposal) == stale
    assert len(_terms(rent, lease)) == 1


@pytest.mark.parametrize("pct, expected", [("-10", 540), ("0", 600)])
def test_explicit_approval_for_decrease_or_zero_change(contract, db_session, pct, expected):
    actor, lease, rent = contract
    rule = replace(RULE, clause=replace(RULE.clause, allow_decrease=True, percentage=Decimal(pct)))
    service = _service(db_session, resolve_rule=lambda *_: rule)
    proposal = _propose(service, lease)
    assert [t.monthly_amount for t in _terms(rent, lease)] == [600]
    assert _approve(service, actor, lease, proposal).decision == "approved"
    assert [t.monthly_amount for t in _terms(rent, lease)] == [600, expected]


def test_corrected_publication_invalidates_even_if_amount_is_unchanged(contract, db_session):
    actor, lease, rent = contract
    rule = RentReviewRule(
        "index", {**RULE.review_policy, "input": "published_rate", "source_series": "RATE"},
        RentReviewClause("annual", "published_rate", source_series="RATE"),
        IndicatorMetric("RATE", "published_rate", "percent", "rate"), date(2026, 11, 1),
    )
    service = _service(db_session, resolve_rule=lambda *_: rule)
    indicators = SQLAlchemyIndicatorRepository(db_session)
    reminder = _propose(service, lease)
    assert reminder.proposed_amount is None
    observation = IndicatorObservationRecord(
        series_code="RATE", reference_year=2026, reference_month=11, version=1, published_on=START,
        application_year=2026, application_month=12, source_url="https://example.test/series",
        document_hash="first", parser_version="1", value=Decimal("2.3"), unit="percent", validated_at=NOW,
    )
    first = indicators.store_observation(observation)
    proposal = _propose(service, lease)
    assert proposal.observation_id == first.id and proposal.proposed_amount == Decimal("613.80")
    assert _approve(service, actor, lease, reminder).decision == "stale"
    service.decide(actor, lease.public_uuid, proposal.public_uuid, decision="deferred")
    second = indicators.store_observation(replace(
        observation, public_uuid=str(uuid4()), version=2, document_hash="second",
    ))
    assert _approve(service, actor, lease, proposal).decision == "stale"
    assert len(_terms(rent, lease)) == 1
    updated = _propose(service, lease)
    assert updated.observation_id == second.id and updated.data_version != proposal.data_version
    assert _approve(service, actor, lease, updated).decision == "approved"


def test_index_ratio_rechecks_both_reference_months(contract, db_session):
    actor, lease, rent = contract
    rule = RentReviewRule(
        "index", {**RULE.review_policy, "input": "index_ratio", "source_series": "LEVEL"},
        RentReviewClause("annual", "index_ratio", source_series="LEVEL"),
        IndicatorMetric("LEVEL", "index_level", "index_points", "level"),
        date(2026, 11, 1), date(2025, 11, 1),
    )
    service = _service(db_session, resolve_rule=lambda *_: rule)
    indicators = SQLAlchemyIndicatorRepository(db_session)

    def publish(year, value, version=1):
        indicators.store_observation(IndicatorObservationRecord(
            series_code="LEVEL", reference_year=year, reference_month=11, version=version,
            published_on=date(year, 12, 1), application_year=year, application_month=12,
            source_url="https://example.test/series", document_hash=f"{year}-{version}",
            parser_version="1", value=Decimal(value), unit="index_points", validated_at=NOW,
        ))

    publish(2025, 100)
    publish(2026, 105)
    proposal = _propose(service, lease)
    assert proposal.proposed_amount == 630
    publish(2025, 101, version=2)
    assert _approve(service, actor, lease, proposal).decision == "stale"
    assert len(_terms(rent, lease)) == 1
    assert _propose(service, lease).proposed_amount == Decimal("623.76")


@pytest.mark.parametrize("role", ["tenant", "building_admin", "unit_owner", "org_admin"])
def test_decision_requires_writable_ownership(role, service, contract, db_session):
    actor, lease, rent = contract
    proposal = _propose(service, lease)
    iam = SQLAlchemyIAMRepository(db_session)
    other = iam.create_user(IamUserRecord(email="other@review.test"))
    iam.grant_user_role(IamUserRoleRecord(
        user_id=other.id, organization_id=lease.organization_id,
        role="building_admin" if role == "org_admin" else role,
        scope_type="organization", is_read_only=role == "org_admin",
    ))
    outsider = actor.model_copy(update={"user_uuid": other.public_uuid, "active_role": role})
    with pytest.raises(SiloAccessDeniedError):
        _approve(service, outsider, lease, proposal)
    assert _propose(service, lease) == proposal
    assert len(_terms(rent, lease)) == 1


def test_lease_and_organization_scope(service, contract, second_org):
    actor, lease, _ = contract
    proposal = _propose(service, lease)
    with pytest.raises(SiloAccessDeniedError):
        service.propose(second_org.id, lease.public_uuid, review_date=TODAY, effective_from=TODAY)
    for wrong in (actor.model_copy(update={"organization_uuid": second_org.public_uuid}),
                  actor.model_copy(update={"is_magic_link": True})):
        with pytest.raises(SiloAccessDeniedError):
            _approve(service, wrong, lease, proposal)
    with pytest.raises(SiloAccessDeniedError):
        service.decide(actor, lease.public_uuid, str(uuid4()), decision="rejected")


def test_issued_charge_requires_fresh_preview_and_linked_correction(service, contract, db_session):
    actor, lease, rent = contract
    org = lease.organization_id
    original = _propose(service, lease)
    config = CountryRegistry.resolve("GR", contract_category="residential", reference_date=START)
    charge, = RentBillingService(rent, SQLAlchemyBuildingRepository(db_session)).generate_missing(
        org, lease.public_uuid, config=config, now=NOW,
    ).created
    assert _approve(service, actor, lease, original).decision == "stale"
    proposal = _propose(service, lease)
    correction, = proposal.calculation_snapshot["corrections"]
    assert correction["charge_uuid"] == charge.public_uuid
    _approve(service, actor, lease, proposal)
    _approve(service, actor, lease, proposal)
    assert rent.get_rent_charge_by_uuid(charge.public_uuid, organization_id=org) == charge
    settlement, = rent.list_settlements_by_charge_ids([charge.id], organization_id=org)
    assert settlement.amount == Decimal("-17.42")
    assert settlement.snapshot["review_uuid"] == proposal.public_uuid


def test_audit_failure_rolls_back_term_projection_and_decision(service, contract, db_session, monkeypatch):
    actor, lease, rent = contract
    proposal = _propose(service, lease)
    db_session.commit()

    def fail(self, record):
        raise RuntimeError("audit failure")

    monkeypatch.setattr(SQLAlchemyIAMRepository, "append_audit_log", fail)
    with pytest.raises(RuntimeError, match="audit failure"):
        _approve(service, actor, lease, proposal)
    db_session.commit()
    db_session.expire_all()
    assert _propose(service, lease) == proposal
    term, = _terms(rent, lease)
    assert term.valid_to is None
    assert SQLAlchemyBuildingRepository(db_session).get_lease_by_uuid(
        lease.public_uuid, organization_id=lease.organization_id,
    ).monthly_rent == 600


def test_parallel_approvals_create_one_term(service, contract, db_engine, db_session):
    actor, lease, rent = contract
    proposal = _propose(service, lease)
    db_session.commit()
    barrier = Barrier(2)

    def approve():
        with Session(db_engine) as session:
            worker = _service(session, resolve_rule=lambda *_: RULE)
            barrier.wait(timeout=10)
            result = _approve(worker, actor, lease, proposal)
            session.commit()
            return result

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(approve) for _ in range(2)]
        first, second = [future.result(timeout=20) for future in futures]
    db_session.expire_all()
    assert first == second and first.decision == "approved"
    assert [t.monthly_amount for t in _terms(rent, lease)] == [600, 630]
    assert len(_audits(db_session)) == 1
