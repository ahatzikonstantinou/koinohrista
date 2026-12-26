from __future__ import annotations

import inspect
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import Engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models.building import Apartment, Building, Lease, LeasePayer, UnitOwner
from app.db.models.iam import IamUser
from app.domain.rent import (
    DepositMovementRecord,
    IndicatorObservationRecord,
    LeaseRentTermRecord,
    PaymentProfileRecord,
    RentChargeBeneficiaryRecord,
    RentChargePayerRecord,
    RentChargeRecord,
    RentReviewProposalRecord,
    RentSettlementRecord,
)
from app.repositories import RentRepositoryPort, SQLAlchemyRentRepository
from app.repositories.rent_interfaces import IndicatorRepositoryPort, RentReviewRepositoryPort
from app.repositories.rent_repo import SQLAlchemyIndicatorRepository

JAN = date(2026, 1, 1)
MID_JAN = date(2026, 1, 15)
FEB = date(2026, 2, 1)
MAR = date(2026, 3, 1)
NOW = datetime(2026, 2, 1, tzinfo=timezone.utc)


def _property(session: Session, organization_id: int) -> tuple[Lease, LeasePayer, UnitOwner]:
    building = Building(
        name="Building", organization_id=organization_id, country_code="GR",
        time_zone="Europe/Athens", jurisdiction_source="organization",
        jurisdiction_effective_from=JAN, policy_version="gr-residential-v1",
    )
    apartment = Apartment(name="Unit", organization_id=organization_id, building=building)
    lease = Lease(
        organization_id=organization_id, apartment=apartment, tenant_name="Tenant", start_date=JAN
    )
    payer = LeasePayer(organization_id=organization_id, lease=lease, payer_name="Tenant")
    session.add(payer)
    session.flush()
    owner = UnitOwner(
        organization_id=organization_id, apartment_id=apartment.id, owner_name="Owner"
    )
    session.add(owner)
    session.flush()
    return lease, payer, owner


@pytest.fixture
def primary(db_session, default_org):
    property_records = _property(db_session, default_org.id)
    db_session.commit()
    return property_records


@pytest.fixture
def foreign(db_session, second_org):
    property_records = _property(db_session, second_org.id)
    db_session.commit()
    return property_records


@pytest.fixture
def repo(db_session):
    return SQLAlchemyRentRepository(db_session)


@pytest.fixture
def settlement_actor(db_session):
    actor = IamUser(email="settlement@example.test")
    db_session.add(actor)
    db_session.commit()
    return actor


def _term(lease: Lease, *, start: date = JAN, end: date | None = None) -> LeaseRentTermRecord:
    return LeaseRentTermRecord(
        organization_id=lease.organization_id, lease_id=lease.id,
        monthly_amount=Decimal("600.1250"), valid_from=start, valid_to=end,
    )


def _charge(
    lease: Lease, *, start: date = JAN, end: date = FEB, term_id: int | None = None
) -> RentChargeRecord:
    return RentChargeRecord(
        organization_id=lease.organization_id, lease_id=lease.id, rent_term_id=term_id,
        period_start=start, period_end=end, contractual_amount=Decimal("600.1250"),
        amount_due=Decimal("300.0625"), due_date=MID_JAN,
    )


def _payer(charge: RentChargeRecord, payer: LeasePayer) -> RentChargePayerRecord:
    return RentChargePayerRecord(
        organization_id=charge.organization_id, rent_charge_id=charge.id, payer_id=payer.id,
        amount_responsible=charge.amount_due, grace_days=5, due_date=charge.due_date,
        allocation_snapshot={"sources": ["contract"]},
    )


def _beneficiary(charge: RentChargeRecord, owner: UnitOwner) -> RentChargeBeneficiaryRecord:
    return RentChargeBeneficiaryRecord(
        organization_id=charge.organization_id, rent_charge_id=charge.id, beneficiary_id=owner.id,
        amount_expected=charge.amount_due, ownership_right="full_ownership",
        beneficiary_snapshot={"sources": ["ownership"]},
    )


def _settlement(
    payer: RentChargePayerRecord, amount: str = "100.0100", *, kind: str = "historical"
) -> RentSettlementRecord:
    return RentSettlementRecord(
        organization_id=payer.organization_id, rent_charge_payer_id=payer.id,
        amount=Decimal(amount), settlement_type=kind, reason="Ledger entry",
        effective_at=NOW, snapshot={"sources": ["records"]},
    )


@pytest.mark.parametrize(
    ("adapter", "port"),
    [
        (SQLAlchemyRentRepository, RentRepositoryPort),
        (SQLAlchemyRentRepository, RentReviewRepositoryPort),
        (SQLAlchemyIndicatorRepository, IndicatorRepositoryPort),
    ],
)
def test_repository_conforms_to_port(db_session, adapter, port):
    assert isinstance(adapter(db_session), port)
    for name, method in vars(port).items():
        if not name.startswith("_") and inspect.isfunction(method):
            assert inspect.signature(getattr(adapter, name)) == inspect.signature(method)


def _observation() -> IndicatorObservationRecord:
    return IndicatorObservationRecord(
        series_code="TEST_RATE",
        reference_year=2026,
        reference_month=1,
        version=1,
        published_on=FEB,
        application_year=2026,
        application_month=3,
        source_url="https://example.test/series",
        document_hash="original-document",
        parser_version="1",
        value=Decimal("-1.23456789"),
        unit="percent",
        retrieved_at=NOW,
        validated_at=NOW,
    )


def test_observations_deduplicate_documents_and_pick_latest_validated_version(db_session):
    indicators = SQLAlchemyIndicatorRepository(db_session)
    original = _observation()
    v1 = indicators.store_observation(original)
    duplicate = replace(_observation(), version=2, parser_version="2")
    assert indicators.store_observation(duplicate) == v1
    assert replace(v1, id=None) == original

    pending = replace(duplicate, version=3, document_hash="pending-document", validated_at=None)
    indicators.store_observation(pending)
    correction = replace(_observation(), version=2, document_hash="correction", value=Decimal("3.1"))
    v2 = indicators.store_observation(correction)
    assert v2.id != v1.id
    assert indicators.store_observation(original) == v1

    february = indicators.store_observation(replace(_observation(), reference_month=2))
    indicators.store_observation(replace(_observation(), series_code="UNVALIDATED_RATE", validated_at=None))
    assert indicators.get_latest_validated_observation("TEST_RATE", 2026, 1) == v2
    assert indicators.get_latest_validated_observation("TEST_RATE", 2026, 2) == february
    assert indicators.get_latest_validated_observation("TEST_RATE", 2026, 3) is None
    assert indicators.get_latest_validated_observation("TEST_RATE", 2025, 1) is None
    assert indicators.get_latest_validated_observation("UNVALIDATED_RATE", 2026, 1) is None


def test_concurrent_publication_returns_same_observation(db_session, db_engine):
    winner = SQLAlchemyIndicatorRepository(db_session).store_observation(_observation())
    checked = Event()

    def signal_lookup(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT") and "indicator_observations" in statement:
            checked.set()

    def store_again():
        with Session(db_engine) as session:
            repository = SQLAlchemyIndicatorRepository(session)
            saved = repository.store_observation(_observation())
            assert repository.get_latest_validated_observation("TEST_RATE", 2026, 1) == saved
            session.commit()
            return saved

    event.listen(db_engine, "after_cursor_execute", signal_lookup)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(store_again)
            try:
                assert checked.wait(timeout=5)
            finally:
                db_session.commit()
            assert future.result(timeout=5) == winner
    finally:
        event.remove(db_engine, "after_cursor_execute", signal_lookup)


def test_observation_version_cannot_be_replaced_by_a_different_document(db_session):
    indicators = SQLAlchemyIndicatorRepository(db_session)
    original = indicators.store_observation(_observation())
    with pytest.raises(IntegrityError):
        indicators.store_observation(replace(_observation(), document_hash="different-document"))

    assert indicators.get_latest_validated_observation("TEST_RATE", 2026, 1) == original
    db_session.rollback()
    assert indicators.get_latest_validated_observation("TEST_RATE", 2026, 1) is None


def test_private_proposals_share_public_observation_and_transaction(repo, primary, foreign, db_session):
    lease, other_lease = primary[0], foreign[0]
    same_org_lease, _, _ = _property(db_session, lease.organization_id)
    own = {"organization_id": lease.organization_id, "lease_id": lease.id}
    other = {"organization_id": other_lease.organization_id, "lease_id": other_lease.id}
    same_org = {**own, "lease_id": same_org_lease.id}
    terms = [repo.create_rent_term(_term(item)) for item in (lease, other_lease, same_org_lease)]
    indicators = SQLAlchemyIndicatorRepository(db_session)
    observation = indicators.store_observation(_observation())
    draft = RentReviewProposalRecord(
        **own,
        rent_term_id=terms[0].id,
        review_date=MAR,
        policy_version="gr-residential-v1",
        data_version="document-v1",
        observation_id=observation.id,
        calculation_snapshot={"inputs": ["public rate"]},
        proposed_amount=Decimal("601.2345"),
        effective_from=MAR,
    )
    saved = repo.create_review_proposal(draft)
    assert saved.created_at is not None
    assert repo.create_review_proposal(replace(draft, proposed_amount=Decimal("602"))) == saved
    correction = repo.create_review_proposal(
        replace(draft, public_uuid=str(uuid4()), data_version="document-v2")
    )
    reviewer = IamUser(email="reviewer@example.test")
    db_session.add(reviewer)
    db_session.flush()
    foreign_proposal = repo.create_review_proposal(
        replace(
            draft, **other, public_uuid=str(uuid4()), rent_term_id=terms[1].id,
            decision="rejected", decided_at=NOW, decided_by_user_id=reviewer.id,
            decision_reason="Contract review",
        )
    )
    assert foreign_proposal.observation_id == saved.observation_id == observation.id
    assert repo.list_review_proposals(**own) == [saved, correction]
    assert repo.list_review_proposals(**other) == [foreign_proposal]
    assert foreign_proposal.decision == "rejected"
    assert foreign_proposal.decided_at == NOW
    assert foreign_proposal.decided_by_user_id == reviewer.id
    assert foreign_proposal.decision_reason == "Contract review"
    assert repo.list_review_proposals(**same_org) == []
    assert repo.get_review_proposal_by_uuid(saved.public_uuid, **own) == saved
    assert repo.get_review_proposal_by_uuid(saved.public_uuid, **other) is None
    assert repo.get_review_proposal_by_uuid(saved.public_uuid, **same_org) is None
    assert repo.get_review_proposal_by_uuid(
        saved.public_uuid, organization_id=other_lease.organization_id, lease_id=lease.id
    ) is None

    with pytest.raises(ValueError, match="lease is outside"):
        repo.create_review_proposal(replace(draft, organization_id=other_lease.organization_id))
    for foreign_term in terms[1:]:
        with pytest.raises(ValueError, match="rent term is outside"):
            repo.create_review_proposal(replace(draft, rent_term_id=foreign_term.id))
        with pytest.raises(ValueError, match="new rent term is outside"):
            repo.create_review_proposal(
                replace(
                    draft, data_version="unexpected", new_term_id=foreign_term.id,
                    decision="approved", decided_at=NOW, decided_by_user_id=reviewer.id,
                )
            )

    saved.calculation_snapshot["inputs"].append("local edit")
    assert repo.get_review_proposal_by_uuid(saved.public_uuid, **own).calculation_snapshot == {
        "inputs": ["public rate"]
    }
    db_session.rollback()
    assert repo.list_review_proposals(**own) == []
    assert indicators.get_latest_validated_observation("TEST_RATE", 2026, 1) is None


def test_review_decision_requires_matching_audit_and_replacement_term():
    pending = RentReviewProposalRecord(
        organization_id=1, lease_id=2, rent_term_id=3, review_date=MAR,
        policy_version="rule-1", data_version="contract",
    )
    audit = dict(decided_at=NOW, decided_by_user_id=4)
    with pytest.raises(ValueError, match="pending"):
        replace(pending, **audit)
    with pytest.raises(ValueError, match="actor and time"):
        replace(pending, decision="deferred", decided_at=NOW)
    with pytest.raises(ValueError, match="actor and time"):
        replace(pending, decision="rejected")
    with pytest.raises(ValueError, match="Only approval"):
        replace(pending, new_term_id=5)
    with pytest.raises(ValueError, match="replacement term"):
        replace(pending, decision="approved", new_term_id=3, effective_from=MAR,
                proposed_amount=Decimal("620"), **audit)
    assert replace(pending, decision="stale").decided_at is None
    assert replace(pending, decision="stale", **audit).decided_at == NOW


def test_terms_are_half_open_and_scoped(repo, primary, foreign):
    lease = primary[0]
    other_lease = foreign[0]
    org_id = lease.organization_id
    future = repo.create_rent_term(_term(lease, start=FEB))
    january = repo.create_rent_term(_term(lease, end=FEB))
    repo.create_rent_term(_term(other_lease))

    assert repo.list_rent_terms(org_id, lease_id=lease.id) == [january, future]
    assert repo.list_rent_terms(org_id, lease_ids=[lease.id, other_lease.id], as_of=MID_JAN) == [january]
    assert repo.list_rent_terms(org_id, as_of=FEB) == [future]
    assert repo.list_rent_terms(org_id, as_of=date(2025, 12, 31)) == []
    assert repo.list_rent_terms(org_id, lease_ids=[]) == []
    assert repo.get_rent_term_by_uuid(january.public_uuid, organization_id=org_id) == january
    assert repo.get_rent_term_by_uuid(january.public_uuid, organization_id=other_lease.organization_id) is None

    for start, end in [(MID_JAN, FEB), (MID_JAN, MAR), (MAR, None), (date(2025, 12, 1), MAR)]:
        with pytest.raises(ValueError, match="overlaps"):
            repo.create_rent_term(_term(lease, start=start, end=end))
    assert repo.list_rent_terms(org_id) == [january, future]


def test_round_trip_keeps_actual_coverage_deadlines_and_snapshots(repo, primary, db_session):
    lease, payer, owner = primary
    org_id = lease.organization_id
    term = repo.create_rent_term(replace(_term(lease), coverage_from=MID_JAN, snapshot={"v": [1]}))
    charge = repo.create_rent_charge(
        replace(_charge(lease, term_id=term.id), coverage_from=MID_JAN, calculation_snapshot={"v": [1]})
    )
    charge_payer = repo.create_charge_payer(_payer(charge, payer))
    beneficiary = repo.create_charge_beneficiary(_beneficiary(charge, owner))
    settlement = repo.create_settlement(
        replace(_settlement(charge_payer), target_uuid=charge.public_uuid)
    )
    db_session.commit()
    db_session.expunge_all()

    assert charge.coverage_from == MID_JAN
    assert charge.coverage_to == FEB
    assert charge.issued_at.tzinfo == timezone.utc
    assert charge_payer.due_date == MID_JAN
    assert repo.get_rent_term_by_uuid(term.public_uuid, organization_id=org_id) == term
    assert repo.get_rent_charge_by_uuid(charge.public_uuid, organization_id=org_id) == charge
    assert repo.list_charge_payers(charge.id, organization_id=org_id) == [charge_payer]
    assert repo.list_charge_beneficiaries(charge.id, organization_id=org_id) == [beneficiary]
    assert repo.list_settlements(charge_payer.id, organization_id=org_id) == [settlement]
    assert repo.list_rent_charges(org_id, period_start=JAN, period_end=MID_JAN) == []
    assert repo.list_rent_charges(org_id, period_start=JAN, period_end=FEB) == [charge]
    assert repo.list_rent_charges(org_id, period_start=FEB) == []
    assert repo.list_rent_charges(org_id, period_start=MID_JAN, period_end=MID_JAN) == []

    charge.calculation_snapshot["v"].append(2)
    fresh = repo.get_rent_charge_by_uuid(charge.public_uuid, organization_id=org_id)
    assert fresh.calculation_snapshot == {"v": [1]}


def test_references_cannot_cross_organization_or_lease_scope(repo, primary, foreign, db_session):
    lease, payer, owner = primary
    foreign_lease, foreign_payer, foreign_owner = foreign
    other_lease, other_payer, other_owner = _property(db_session, lease.organization_id)
    org_id = lease.organization_id
    foreign_org_id = foreign_lease.organization_id
    for invalid in (
        replace(_term(foreign_lease), organization_id=org_id),
        replace(_charge(foreign_lease), organization_id=org_id),
    ):
        create = repo.create_rent_term if isinstance(invalid, LeaseRentTermRecord) else repo.create_rent_charge
        with pytest.raises(ValueError, match="outside the ledger scope"):
            create(invalid)

    for mismatched_lease in (foreign_lease, other_lease):
        mismatched_term = repo.create_rent_term(_term(mismatched_lease))
        with pytest.raises(ValueError, match="Rent term"):
            repo.create_rent_charge(_charge(lease, term_id=mismatched_term.id))

    charge = repo.create_rent_charge(_charge(lease))
    foreign_charge = repo.create_rent_charge(_charge(foreign_lease))
    for mismatched_payer in (foreign_payer, other_payer):
        with pytest.raises(ValueError, match="lease payer"):
            repo.create_charge_payer(_payer(charge, mismatched_payer))
    for mismatched_owner in (foreign_owner, other_owner):
        with pytest.raises(ValueError, match="beneficiary"):
            repo.create_charge_beneficiary(_beneficiary(charge, mismatched_owner))

    charge_payer = repo.create_charge_payer(_payer(charge, payer))
    repo.create_charge_beneficiary(_beneficiary(charge, owner))
    repo.create_settlement(_settlement(charge_payer))
    with pytest.raises(ValueError, match="Charge payer"):
        repo.create_settlement(replace(_settlement(charge_payer), organization_id=foreign_org_id))

    assert repo.get_rent_charge_by_uuid(charge.public_uuid, organization_id=foreign_org_id) is None
    assert repo.list_rent_charges(org_id, lease_id=foreign_lease.id) == []
    assert repo.list_rent_charges_by_uuids(
        [foreign_charge.public_uuid, charge.public_uuid, charge.public_uuid], organization_id=org_id
    ) == [charge]
    assert repo.list_charge_payers(charge.id, organization_id=foreign_org_id) == []
    assert repo.list_charge_beneficiaries(charge.id, organization_id=foreign_org_id) == []
    assert repo.list_settlements(charge_payer.id, organization_id=foreign_org_id) == []
    assert repo.list_settlements_by_charge_ids([charge.id], organization_id=foreign_org_id) == []
    assert repo.list_open_payer_balances([charge.id], organization_id=foreign_org_id) == {}


def test_shared_session_rolls_back_whole_ledger_after_failed_write(repo, primary, db_session, db_engine):
    lease, payer, owner = primary
    org_id = lease.organization_id
    term = repo.create_rent_term(_term(lease))
    charge = repo.create_rent_charge(_charge(lease, term_id=term.id))
    charge_payer = repo.create_charge_payer(_payer(charge, payer))
    repo.create_charge_beneficiary(_beneficiary(charge, owner))
    repo.create_settlement(_settlement(charge_payer))
    with Session(db_engine) as isolated:
        assert SQLAlchemyRentRepository(isolated).list_rent_charges(org_id) == []

    with pytest.raises(IntegrityError):
        repo.create_rent_charge(_charge(lease, term_id=term.id))
    db_session.rollback()

    assert repo.list_rent_terms(org_id) == []
    assert repo.list_rent_charges(org_id) == []
    assert repo.list_charge_payers(charge.id, organization_id=org_id) == []
    assert repo.list_charge_beneficiaries(charge.id, organization_id=org_id) == []
    assert repo.list_settlements(charge_payer.id, organization_id=org_id) == []
    assert repo.create_rent_term(_term(lease)).id is not None


def test_batch_reads_use_fixed_query_count_and_exact_balances(repo, primary, foreign, db_engine):
    lease, payer, _ = primary
    foreign_lease, foreign_payer, _ = foreign
    org_id = lease.organization_id
    periods = [date(2026, month, 1) for month in range(1, 9)]
    terms = [repo.create_rent_term(_term(lease, start=start, end=end))
             for start, end in zip(periods, periods[1:])]
    charges = [repo.create_rent_charge(_charge(lease, start=start, end=end, term_id=term.id))
               for start, end, term in zip(periods, periods[1:], terms)]
    payers = [repo.create_charge_payer(_payer(charge, payer)) for charge in charges]
    installments = [
        repo.create_settlement(_settlement(payers[0], "100.0100")),
        repo.create_settlement(_settlement(payers[0], "-10.0001", kind="correction")),
        repo.create_settlement(_settlement(payers[1], "300.0625")),
        repo.create_settlement(_settlement(payers[2], "301.0000")),
    ]
    foreign_charge = repo.create_rent_charge(_charge(foreign_lease))
    foreign_charge_payer = repo.create_charge_payer(_payer(foreign_charge, foreign_payer))
    repo.create_settlement(_settlement(foreign_charge_payer))
    ids = [charge.id for charge in charges] + [foreign_charge.id]
    uuids = [charge.public_uuid for charge in charges] + [foreign_charge.public_uuid]
    queries = []

    def record_query(conn, cursor, statement, parameters, context, executemany):
        queries.append(statement)

    event.listen(db_engine, "before_cursor_execute", record_query)
    try:
        assert repo.list_rent_charges_by_uuids([], organization_id=org_id) == []
        assert repo.list_settlements_by_charge_ids([], organization_id=org_id) == []
        assert repo.list_open_payer_balances([], organization_id=org_id) == {}
        assert queries == []
        assert repo.list_rent_terms(org_id, lease_ids=[lease.id, foreign_lease.id]) == terms
        assert len(queries) == 1
        assert repo.list_rent_charges_by_uuids(uuids, organization_id=org_id) == charges
        assert len(queries) == 2
        assert repo.list_settlements_by_charge_ids(ids, organization_id=org_id) == installments
        assert len(queries) == 3
        assert repo.list_open_payer_balances(ids, organization_id=org_id) == {
            payers[0].id: Decimal("210.0526"),
            **{item.id: Decimal("300.0625") for item in payers[3:]},
        }
        assert len(queries) == 4
    finally:
        event.remove(db_engine, "before_cursor_execute", record_query)


def test_confirmed_deposit_balance_is_scoped_and_exact(repo, primary, foreign, settlement_actor):
    lease, foreign_lease = primary[0], foreign[0]
    lease.deposit_amount = Decimal("700")
    scope = {"organization_id": lease.organization_id, "lease_id": lease.id}
    assert repo.get_confirmed_deposit_balance(**scope) == Decimal("0")
    receipt = DepositMovementRecord(
        **scope, movement_type="receipt", amount=Decimal("600.1257"), currency=lease.currency,
        reason="Received deposit", effective_at=NOW, actor_user_id=settlement_actor.id,
    )
    saved = repo.create_deposit_movement(receipt)
    movements = [saved]
    for kind, amount in (("interest", "0.0012"), ("deduction", "50.0011"), ("refund", "200.0002")):
        movements.append(repo.create_deposit_movement(replace(
            receipt, public_uuid=str(uuid4()), movement_type=kind, amount=Decimal(amount),
        )))
    assert repo.list_deposit_movements(**scope) == movements
    assert repo.get_confirmed_deposit_balance(**scope) == Decimal("350.1256")
    for wrong_scope in (
        {**scope, "organization_id": foreign_lease.organization_id},
        {**scope, "lease_id": foreign_lease.id},
    ):
        assert repo.list_deposit_movements(**wrong_scope) == []
        assert repo.get_confirmed_deposit_balance(**wrong_scope) == Decimal("0")
    with pytest.raises(ValueError, match="finite and positive"):
        replace(receipt, amount=Decimal("NaN"))


def test_deposit_offset_writes_both_sides_and_cannot_be_applied_twice(
    repo, primary, foreign, settlement_actor, db_session, db_engine
):
    lease, payer, _ = primary
    other_lease, other_payer, _ = _property(db_session, lease.organization_id)
    scope = {"organization_id": lease.organization_id, "lease_id": lease.id}
    charge = repo.create_rent_charge(_charge(lease))
    share = repo.create_charge_payer(_payer(charge, payer))
    other_share = repo.create_charge_payer(_payer(repo.create_rent_charge(_charge(other_lease)), other_payer))
    receipt = repo.create_deposit_movement(DepositMovementRecord(
        **scope, movement_type="receipt", amount=Decimal("600"), currency=lease.currency,
        reason="Received deposit", effective_at=NOW, actor_user_id=settlement_actor.id,
    ))
    db_session.commit()
    offset = replace(
        _settlement(share, "200", kind="deposit_offset"), actor_user_id=settlement_actor.id
    )
    with pytest.raises(ValueError, match="record both sides"):
        repo.create_settlement(offset)
    with pytest.raises(ValueError, match="Charge payer"):
        repo.create_deposit_offset(replace(offset, rent_charge_payer_id=other_share.id), lease_id=lease.id)
    with pytest.raises(ValueError, match="Charge payer"):
        repo.create_deposit_offset(replace(offset, target_uuid=str(uuid4())), lease_id=lease.id)
    with pytest.raises(ValueError, match="Lease"):
        repo.create_deposit_offset(offset, lease_id=foreign[0].id)

    saved, movement = repo.create_deposit_offset(offset, lease_id=lease.id)
    assert saved.target_uuid == charge.public_uuid
    assert movement.rent_charge_id == charge.id
    assert movement.rent_charge_payer_id == share.id
    assert movement.rent_settlement_id == saved.id
    assert movement.amount == saved.amount == Decimal("200")
    assert repo.list_deposit_movements(**scope) == [receipt, movement]
    assert repo.get_confirmed_deposit_balance(**scope) == Decimal("400")
    assert repo.list_open_payer_balances([charge.id], organization_id=lease.organization_id) == {
        share.id: Decimal("100.0625"),
    }

    # A new settlement UUID lets the first insert succeed before the duplicate movement fails.
    retry = replace(offset, public_uuid=str(uuid4()))
    with pytest.raises(IntegrityError):
        repo.create_deposit_offset(retry, lease_id=lease.id)
    assert repo.list_settlements(share.id, organization_id=lease.organization_id) == [saved]
    assert repo.list_deposit_movements(**scope) == [receipt, movement]
    with Session(db_engine) as isolated:
        reader = SQLAlchemyRentRepository(isolated)
        assert reader.list_deposit_movements(**scope) == [receipt]
        assert reader.list_settlements(share.id, organization_id=lease.organization_id) == []

    db_session.rollback()
    assert repo.list_deposit_movements(**scope) == [receipt]
    assert repo.list_settlements(share.id, organization_id=lease.organization_id) == []
    saved, movement = repo.create_deposit_offset(offset, lease_id=lease.id)
    db_session.commit()
    with Session(db_engine) as isolated:
        reader = SQLAlchemyRentRepository(isolated)
        assert reader.list_deposit_movements(**scope) == [receipt, movement]
        assert reader.list_settlements(share.id, organization_id=lease.organization_id) == [saved]


def test_approved_payment_profiles_require_exact_destination_domain_and_currency(
    repo, primary, foreign, settlement_actor, db_session
):
    lease, _, owner = primary
    building = lease.apartment.building
    building.iban_hmac = "a" * 64
    building.iban_encrypted = "encrypted-building"
    owner.payout_iban_hmac = "b" * 64
    owner.payout_iban_encrypted = "encrypted-owner"
    selection = {
        "organization_id": lease.organization_id, "payment_domain": "rent",
        "currency": "EUR", "unit_owner_id": owner.id,
    }
    rent = PaymentProfileRecord(
        **selection, beneficiary_name=owner.owner_name, destination_hmac=owner.payout_iban_hmac,
        method="bank_transfer", approved_by_user_id=settlement_actor.id, approved_at=NOW,
    )
    bank = repo.create_payment_profile(rent)
    iris = repo.create_payment_profile(replace(
        rent, public_uuid=str(uuid4()), method="iris_static", static_qr_encrypted="encrypted-qr",
    ))
    building_selection = {**selection, "payment_domain": "private_bill", "unit_owner_id": None,
                          "building_id": building.id}
    building_profile = repo.create_payment_profile(replace(
        rent, **building_selection, public_uuid=str(uuid4()), beneficiary_name="Manager",
        destination_hmac=building.iban_hmac,
    ))
    assert repo.list_approved_payment_profiles(**selection) == [bank, iris]
    assert repo.list_approved_payment_profiles(**building_selection) == [building_profile]
    for wrong_scope in (
        {**selection, "organization_id": foreign[0].organization_id},
        {**selection, "unit_owner_id": foreign[2].id},
        {**selection, "payment_domain": "deposit"},
        {**selection, "currency": "USD"},
        {**building_selection, "payment_domain": "rent"},
    ):
        assert repo.list_approved_payment_profiles(**wrong_scope) == []
    with pytest.raises(ValueError, match="exactly one"):
        repo.list_approved_payment_profiles(**selection, building_id=building.id)
    with pytest.raises(IntegrityError), db_session.begin_nested():
        repo.create_payment_profile(replace(
            rent, public_uuid=str(uuid4()), payment_domain="deposit", destination_hmac="c" * 64,
        ))
    assert iris.static_qr_encrypted == "encrypted-qr"
    assert "encrypted-qr" not in repr(iris)


def test_concurrent_term_writer_checks_overlap_after_first_commit(
    repo, primary, db_session, db_engine: Engine
):
    lease = primary[0]
    first = _term(lease)
    competing = _term(lease, start=FEB)
    original_timestamp = lease.updated_at
    repo.create_rent_term(first)
    competing_update = Event()

    def signal_update(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("UPDATE leases"):
            competing_update.set()

    def create_competing_term():
        with Session(db_engine) as session:
            SQLAlchemyRentRepository(session).create_rent_term(competing)
            session.commit()

    event.listen(db_engine, "before_cursor_execute", signal_update)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(create_competing_term)
            try:
                assert competing_update.wait(timeout=5)
            finally:
                db_session.commit()
            with pytest.raises(ValueError, match="overlaps"):
                future.result(timeout=5)
    finally:
        event.remove(db_engine, "before_cursor_execute", signal_update)

    assert len(repo.list_rent_terms(first.organization_id, lease_id=first.lease_id)) == 1
    db_session.refresh(lease)
    assert lease.updated_at == original_timestamp
