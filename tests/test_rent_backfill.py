from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from threading import Event

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.countries.registry import CountryRegistry
from app.db.models.building import Apartment, Building, Lease, LeasePayer, UnitOwner
from app.db.models.iam import IamAuditLog
from app.db.models.ledger import Payment, PaymentAllocation
from app.db.models.rent import RentCharge, RentChargeBeneficiary, RentChargePayer, RentSettlement
from app.domain.ledger import PaymentAllocationRecord, PaymentRecord
from app.domain.rent import LeaseRentTermRecord, RentSettlementRecord
from app.engines._common import EngineValidationError
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository
from app.services._lease_helpers import LeaseConflictError
from app.services.rent_backfill_service import RentBackfillService, RentBackfillTarget
from app.services.rent_billing_service import RentBillingNotFoundError, RentBillingService

JAN = date(2024, 1, 1)
FEB = date(2024, 2, 1)
MAR = date(2024, 3, 1)
APR = date(2024, 4, 1)
NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)


@pytest.fixture
def rental(db_session, default_org):
    org_id = default_org.id
    building = Building(
        name="Building", organization_id=org_id, country_code="GR", time_zone="UTC",
        jurisdiction_source="organization", jurisdiction_effective_from=JAN, policy_version="gr-residential-v1",
    )
    apartment = Apartment(name="Unit", organization_id=org_id, building=building)
    lease = Lease(
        organization_id=org_id, apartment=apartment, tenant_name="Tenant",
        start_date=JAN, monthly_rent=Decimal("999"),
    )
    payer = LeasePayer(organization_id=org_id, lease=lease, payer_name="Tenant")
    db_session.add(payer)
    db_session.flush()
    db_session.add(UnitOwner(organization_id=org_id, apartment_id=apartment.id, owner_name="Owner"))
    db_session.commit()
    return lease, payer, SQLAlchemyRentRepository(db_session)


def _config():
    return CountryRegistry.resolve("GR", contract_category="residential", reference_date=NOW.date())


def _term(repo, lease, start=JAN, end=None, *, amount="500", currency="EUR", coverage_from=None, cycle=None):
    return repo.create_rent_term(LeaseRentTermRecord(
        organization_id=lease.organization_id, lease_id=lease.id,
        valid_from=start, valid_to=end, monthly_amount=Decimal(amount), currency=currency,
        coverage_from=coverage_from, billing_cycle="weekly" if cycle else "monthly",
        snapshot={"cycle": cycle} if cycle else {},
    ))


def _preview(session, rental, window_end, **kwargs):
    lease, _, repo = rental
    return RentBackfillService(repo, SQLAlchemyBuildingRepository(session)).preview(
        lease.organization_id, lease.public_uuid, config=_config(), window_end=window_end, now=NOW, **kwargs,
    )


def _commit(session, rental, preview, *, key="backfill-1", config=None, **kwargs):
    lease, _, repo = rental
    return RentBackfillService(repo, SQLAlchemyBuildingRepository(session)).commit(
        lease.organization_id, lease.public_uuid, config=config or _config(), now=NOW,
        window_start=preview.window_start, window_end=preview.window_end,
        preview_fingerprint=preview.fingerprint, idempotency_key=key, **kwargs,
    )


def test_preview_36_cycles_is_read_only_even_with_unconfirmed_coverage(db_session, db_engine, rental):
    lease, _, repo = rental
    term = _term(repo, lease, coverage_from=date(2027, 1, 1))
    db_session.commit()
    writes = []

    def observe_writes(conn, cursor, statement, params, context, executemany):
        if statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
            writes.append(statement)

    event.listen(db_engine, "before_cursor_execute", observe_writes)
    try:
        preview = _preview(db_session, rental, date(2027, 1, 1), settled_through_period=date(2026, 10, 1))
    finally:
        event.remove(db_engine, "before_cursor_execute", observe_writes)

    assert writes == []
    assert preview.window_start == JAN
    assert preview.terms == (term,)
    assert len(preview.cycles) == 36
    assert all(cycle.draft and cycle.issued is None and cycle.issue is None for cycle in preview.cycles)
    assert preview.cycles[-3].period.period_start == date(2026, 10, 1)
    assert preview.cycles[-3].payers[0].balance_after == 0
    assert preview.cycles[-2].payers[0].balance_after == 500
    total, = preview.totals
    assert total.charges == 18000
    assert total.proposed_settlement == 17000
    assert total.outstanding == 1000
    assert total.verified_paid == total.existing_settled == total.new_cash_received == 0
    assert repo.list_rent_charges(lease.organization_id, lease_id=lease.id) == []
    assert repo.list_rent_terms(lease.organization_id, lease_id=lease.id) == [term]


def test_preview_preserves_historical_terms_and_reports_gaps_by_cycle(db_session, rental):
    lease, _, repo = rental
    january = _term(repo, lease, end=FEB)
    march = _term(repo, lease, MAR, amount="601", currency="GBP")
    db_session.commit()
    preview = _preview(db_session, rental, APR, window_start=date(2024, 1, 18))

    first, gap, last = preview.cycles
    assert first.period.coverage_from == JAN
    assert first.draft.calculation.segments[0].term_uuid == january.public_uuid
    assert (gap.period.period_start, gap.issue.code, gap.draft) == (FEB, "invalid_historical_terms", None)
    assert last.draft.calculation.segments[0].term_uuid == march.public_uuid
    assert [(row.currency, row.outstanding) for row in preview.totals] == [("EUR", 500), ("GBP", 601)]


def test_preview_weekly_settlement_requires_exact_cycle_and_can_select_one_payer(db_session, rental):
    lease, payer, repo = rental
    payer.split_value = Decimal("60")
    roommate = LeasePayer(
        organization_id=lease.organization_id, lease=lease, payer_name="Roommate", payer_role="roommate",
        charge_category="rent", is_active=False, valid_from=JAN, valid_to=date(2024, 1, 29),
        split_value=Decimal("40"),
    )
    db_session.add(roommate)
    _term(repo, lease, cycle={"unit": "week", "interval": 1, "anchor_day": 1})
    db_session.commit()
    end = date(2024, 1, 27)
    january_8 = date(2024, 1, 8)

    through = _preview(db_session, rental, end, settled_through_period=january_8)
    assert [row.period.period_end.day for row in through.cycles] == [8, 15, 22, 29]
    assert through.totals[0].proposed_settlement == 1000
    target = RentBackfillTarget(january_8, roommate.public_uuid)
    explicit = _preview(db_session, rental, end, selected_payers=[target])
    assert explicit.totals[0].proposed_settlement == 200
    assert explicit.totals[0].outstanding == 1800
    assert {row.payer_uuid: row.proposed_settlement for row in explicit.cycles[1].payers} == {
        payer.public_uuid: 0, roommate.public_uuid: 200,
    }

    with pytest.raises(EngineValidationError, match="exact start"):
        _preview(db_session, rental, end, settled_through_period=date(2024, 1, 9))
    with pytest.raises(EngineValidationError, match="either settlement"):
        _preview(db_session, rental, end, settled_through_period=january_8, selected_payers=[target])
    with pytest.raises(EngineValidationError, match="Selected payer targets"):
        _preview(db_session, rental, end, selected_payers=[RentBackfillTarget(january_8, lease.public_uuid)])

    result = _commit(db_session, rental, explicit, selected_payers=[target])
    assert len(result.charge_uuids) == 4 and len(result.settlement_uuids) == 1
    saved = _preview(db_session, rental, end)
    assert saved.cycles[1].issued.calculation_snapshot["cycle"]["unit"] == "week"
    assert {row.payer_uuid: row.existing_settled for row in saved.cycles[1].payers} == {
        payer.public_uuid: 0, roommate.public_uuid: 200,
    }


def test_preview_issued_charge_deducts_verified_allocations_and_signed_settlements(db_session, rental, second_org):
    lease, payer, repo = rental
    org_id = lease.organization_id
    _term(repo, lease, coverage_from=JAN)
    billing = RentBillingService(repo, SQLAlchemyBuildingRepository(db_session))
    charge, = billing.generate_missing(
        org_id, lease.public_uuid, config=_config(), now=NOW, window_end=FEB,
    ).created
    share, = repo.list_charge_payers(charge.id, organization_id=org_id)
    ledger = SQLAlchemyLedgerRepository(db_session)
    for status, amount in (("verified", "120.11"), ("verified", "79.89"), ("pending_review", "75"), ("rejected", "30")):
        payment = ledger.create_payment(PaymentRecord(
            organization_id=org_id, building_id=lease.apartment.building_id, apartment_id=lease.apartment_id,
            lease_id=lease.id, lease_payer_id=payer.id, payment_date=date(2025, 1, 1),
            amount_base=Decimal(amount), payment_domain="rent", verification_status=status,
        ))
        ledger.create_payment_allocation(PaymentAllocationRecord(
            organization_id=org_id, payment_id=payment.id, allocated_amount=Decimal(amount),
            payment_domain="rent", target_type="rent", rent_charge_payer_id=share.id,
        ))
    for amount, kind in (("75", "historical"), ("-25", "correction")):
        repo.create_settlement(RentSettlementRecord(
            organization_id=org_id, rent_charge_payer_id=share.id, amount=Decimal(amount),
            settlement_type=kind, reason="Existing ledger entry", effective_at=NOW,
        ))
    db_session.commit()

    preview = _preview(db_session, rental, MAR, settled_through_period=JAN)
    existing, new = preview.cycles
    assert existing.issued == charge and existing.draft is None
    assert new.draft and new.issued is None
    target, = existing.payers
    assert target.charge_payer_uuid == share.public_uuid
    assert [p.verification_status for p in target.payments] == ["verified", "verified", "pending_review", "rejected"]
    assert len({p.allocation_uuid for p in target.payments}) == 4
    assert target.balance_before == target.proposed_settlement == 250
    assert target.balance_after == 0
    total, = preview.totals
    assert (total.charges, total.verified_paid, total.pending_payment, total.existing_settled) == (1000, 200, 75, 50)
    assert (total.proposed_settlement, total.outstanding, total.new_cash_received) == (250, 500, 0)
    assert repo.list_payments_by_charge_ids([charge.id], organization_id=second_org.id) == []
    with pytest.raises(RentBillingNotFoundError):
        RentBackfillService(repo, SQLAlchemyBuildingRepository(db_session)).preview(
            second_org.id, lease.public_uuid, config=_config(), window_end=MAR, now=NOW,
        )
    result = _commit(db_session, rental, preview, settled_through_period=JAN)
    assert len(result.charge_uuids) == len(result.settlement_uuids) == 1
    row = db_session.query(RentSettlement).filter_by(public_uuid=result.settlement_uuids[0]).one()
    assert (row.amount, row.rent_charge_payer_id, row.target_uuid) == (250, share.id, charge.public_uuid)
    assert db_session.query(Payment).count() == db_session.query(PaymentAllocation).count() == 4
    reviewed = _preview(db_session, rental, MAR, settled_through_period=JAN)
    assert reviewed.totals[0].proposed_settlement == 0
    assert _commit(db_session, rental, reviewed, key="review", settled_through_period=JAN).settlement_uuids == ()


def test_preview_reports_missing_beneficiary_and_future_cycle(db_session, rental):
    lease, _, repo = rental
    owner = db_session.query(UnitOwner).filter_by(apartment_id=lease.apartment_id).one()
    owner.valid_from = FEB
    _term(repo, lease)
    db_session.commit()
    incomplete = _preview(db_session, rental, FEB, settled_through_period=JAN)
    assert incomplete.cycles[0].issue.code == "invalid_historical_parties"
    assert incomplete.totals[0].unassigned == 500
    assert incomplete.totals[0].proposed_settlement == 0
    future = _preview(db_session, rental, date(2027, 2, 1), window_start=date(2027, 1, 1))
    assert future.cycles[0].issue.code == "not_yet_issuable"
    assert future.totals == ()


def test_commit_36_cycles_replays_after_restart_and_opens_next_cycle(db_session, db_engine, rental):
    lease, _, repo = rental
    org, uuid = lease.organization_id, lease.public_uuid
    _term(repo, lease)
    db_session.commit()
    through = date(2026, 10, 1)
    end = date(2027, 1, 1)
    plan = _preview(db_session, rental, end, settled_through_period=through)
    result = _commit(db_session, rental, plan, settled_through_period=through)
    db_session.commit()
    assert not result.replayed
    assert len(result.charge_uuids) == 36 and len(result.settlement_uuids) == 34
    with Session(db_engine) as session:
        repo = SQLAlchemyRentRepository(session)
        buildings = SQLAlchemyBuildingRepository(session)
        service = RentBackfillService(repo, buildings)
        replay = service.commit(
            org, uuid, window_start=JAN, window_end=end, config=_config(), now=NOW,
            settled_through_period=through, preview_fingerprint=plan.fingerprint, idempotency_key="backfill-1",
        )
        assert replay == replace(result, replayed=True)
        total, = service.preview(org, uuid, window_end=end, config=_config(), now=NOW).totals
        assert (total.charges, total.existing_settled, total.outstanding) == (18000, 17000, 1000)
        assert total.verified_paid == total.new_cash_received == 0
        assert session.query(Payment).count() == session.query(PaymentAllocation).count() == 0
        assert session.query(RentChargeBeneficiary).count() == session.query(RentChargePayer).count() == 36
        assert session.query(RentSettlement).filter_by(settlement_type="historical", source="backfill").count() == 34
        audit = session.query(IamAuditLog).filter_by(action="rent_backfill.committed").one()
        assert audit.entity_uuid == uuid and audit.new_value_json["fingerprint"] == plan.fingerprint
        assert Decimal(audit.new_value_json["historical_settlement"]["EUR"]) == 17000
        assert audit.new_value_json["settlement_uuids"] == list(result.settlement_uuids)
        term, = repo.list_rent_terms(org, lease_id=lease.id)
        assert (term.coverage_from, term.coverage_to) == (JAN, None)
        next_month = datetime(2027, 1, 19, tzinfo=timezone.utc)
        generated = RentBillingService(repo, buildings).generate_missing(org, uuid, config=_config(), now=next_month)
        assert [row.period_start for row in generated.created] == [end]


def test_commit_conflicts_on_policy_selection_changed_terms_and_key_reuse(db_session, rental, second_org):
    lease, _, repo = rental
    term = _term(repo, lease)
    db_session.commit()
    plan = _preview(db_session, rental, FEB)
    config = _config()
    policy = replace(config.applied_rental_policies[-1], policy_version="changed")
    with pytest.raises(LeaseConflictError, match="stale") as exc:
        _commit(db_session, rental, plan, config=replace(config, applied_rental_policies=(policy,)))
    assert exc.value.http_status == 409
    with pytest.raises(LeaseConflictError, match="stale"):
        _commit(db_session, rental, plan, settled_through_period=JAN)
    repo.revise_rent_term(replace(term, monthly_amount=Decimal("650")))
    with pytest.raises(LeaseConflictError, match="stale"):
        _commit(db_session, rental, plan)
    assert db_session.query(RentCharge).count() == db_session.query(IamAuditLog).count() == 0
    fresh = _preview(db_session, rental, FEB)
    _commit(db_session, rental, fresh)
    with pytest.raises(LeaseConflictError, match="key"):
        _commit(db_session, rental, fresh, settled_through_period=JAN)
    with pytest.raises(LeaseConflictError, match="stale"):
        _commit(db_session, rental, fresh, key="another")
    with pytest.raises(RentBillingNotFoundError):
        RentBackfillService(repo, SQLAlchemyBuildingRepository(db_session)).commit(
            second_org.id, lease.public_uuid, window_end=FEB, now=NOW, config=config,
            preview_fingerprint=fresh.fingerprint, idempotency_key="backfill-1",
        )
    assert db_session.query(RentSettlement).count() == 0


def test_commit_rejects_incomplete_history_and_rolls_back_even_after_audit(db_session, rental, monkeypatch):
    lease, _, repo = rental
    term = _term(repo, lease, end=MAR)
    db_session.commit()
    with pytest.raises(EngineValidationError, match="complete"):
        _commit(db_session, rental, _preview(db_session, rental, APR))
    plan = _preview(db_session, rental, MAR, settled_through_period=FEB)
    append = repo.append_generation_audit

    def fail_at_end(record):
        append(record)
        if record.action == "rent_backfill.committed":
            assert db_session.query(RentSettlement).count() == 2
            raise RuntimeError("audit failure")

    with monkeypatch.context() as patch:
        patch.setattr(repo, "append_generation_audit", fail_at_end)
        with pytest.raises(RuntimeError, match="audit failure"):
            _commit(db_session, rental, plan, settled_through_period=FEB)
    db_session.commit()
    for model in (RentCharge, RentChargePayer, RentChargeBeneficiary, RentSettlement, IamAuditLog):
        assert db_session.query(model).count() == 0
    assert repo.list_rent_terms(lease.organization_id, lease_id=lease.id) == [term]
    assert len(_commit(db_session, rental, plan, settled_through_period=FEB).settlement_uuids) == 2
    db_session.rollback()
    assert db_session.query(RentCharge).count() == db_session.query(IamAuditLog).count() == 0


def test_parallel_generation_waits_for_backfill_and_skips_unreviewed_gap(db_session, db_engine, rental):
    lease, _, repo = rental
    org, uuid = lease.organization_id, lease.public_uuid
    _term(repo, lease, coverage_from=APR)
    db_session.commit()
    plan = _preview(db_session, rental, FEB)
    _commit(db_session, rental, plan)
    locking = Event()
    config = _config()

    def observe_lock(conn, cursor, statement, params, context, executemany):
        if statement.upper().startswith("UPDATE LEASES"):
            locking.set()

    def generate():
        with Session(db_engine) as session:
            billing = RentBillingService(SQLAlchemyRentRepository(session), SQLAlchemyBuildingRepository(session))
            result = billing.generate_missing(org, uuid, window_end=date(2024, 5, 1), config=config, now=NOW)
            session.commit()
            return result

    event.listen(db_engine, "before_cursor_execute", observe_lock)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(generate)
            try:
                assert locking.wait(timeout=5)
            finally:
                db_session.commit()
            result = task.result(timeout=5)
    finally:
        event.remove(db_engine, "before_cursor_execute", observe_lock)
    assert [row.period_start for row in result.created] == [APR]
    assert [row.reason for row in result.skipped] == ["already_issued", "unconfirmed_coverage", "unconfirmed_coverage"]
    assert db_session.query(RentCharge).count() == 2


def test_payment_arriving_after_preview_requires_review_and_credit_is_preserved(db_session, rental):
    lease, payer, repo = rental
    org = lease.organization_id
    _term(repo, lease)
    db_session.commit()
    _commit(db_session, rental, _preview(db_session, rental, FEB))
    plan = _preview(db_session, rental, FEB, settled_through_period=JAN)
    share = db_session.query(RentChargePayer).one()
    ledger = SQLAlchemyLedgerRepository(db_session)
    payment = ledger.create_payment(PaymentRecord(
        organization_id=org, building_id=lease.apartment.building_id, apartment_id=lease.apartment_id,
        lease_id=lease.id, lease_payer_id=payer.id, payment_date=NOW.date(),
        amount_base=Decimal("550"), payment_domain="rent", verification_status="verified",
    ))
    ledger.create_payment_allocation(PaymentAllocationRecord(
        organization_id=org, payment_id=payment.id, allocated_amount=Decimal("550"),
        payment_domain="rent", target_type="rent", rent_charge_payer_id=share.id,
    ))
    db_session.commit()
    with pytest.raises(LeaseConflictError, match="stale"):
        _commit(db_session, rental, plan, key="settle", settled_through_period=JAN)
    fresh = _preview(db_session, rental, FEB, settled_through_period=JAN)
    assert fresh.totals[0].credit == 50
    result = _commit(db_session, rental, fresh, key="settle", settled_through_period=JAN)
    assert result.charge_uuids == result.settlement_uuids == ()
    assert db_session.query(RentSettlement).count() == 0


def test_period_end_issuance_continues_after_last_eligible_cycle(db_session, rental):
    lease, _, repo = rental
    november, december = date(2026, 11, 1), date(2026, 12, 1)
    _term(repo, lease)
    db_session.commit()
    config = _config()
    config = replace(config, rental_settings={
        **config.rental_settings, "issue": {"relative_to": "period_end", "offset_days": 0},
    })
    buildings = SQLAlchemyBuildingRepository(db_session)
    plan = RentBackfillService(repo, buildings).preview(
        lease.organization_id, lease.public_uuid, window_start=november, window_end=december, now=NOW, config=config,
    )
    _commit(db_session, rental, plan, config=config)
    term, = repo.list_rent_terms(lease.organization_id, lease_id=lease.id)
    assert (term.coverage_from, term.coverage_to) == (november, None)
    generated = RentBillingService(repo, buildings).generate_missing(
        lease.organization_id, lease.public_uuid, config=config, now=datetime(2027, 1, 1, tzinfo=timezone.utc),
    )
    assert [row.period_start for row in generated.created] == [december]


def test_commit_refreshes_cached_payer_after_external_edit(db_session, db_engine, rental):
    lease, payer, repo = rental
    _term(repo, lease)
    db_session.commit()
    plan = _preview(db_session, rental, FEB)
    with Session(db_engine) as other:
        other.get(LeasePayer, payer.id).grace_days = 7
        other.commit()
    assert payer.grace_days != 7
    with pytest.raises(LeaseConflictError, match="stale"):
        _commit(db_session, rental, plan)
    assert db_session.query(RentCharge).count() == 0
