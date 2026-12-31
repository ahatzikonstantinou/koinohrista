from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.db.models.building import Apartment, Building, Lease, LeasePayer
from app.domain.ledger import PaymentAllocationRecord, PaymentRecord
from app.domain.rent import LeaseRentTermRecord, RentChargePayerRecord, RentChargeRecord, RentSettlementRecord
from app.engines.rent_billing_engine import RentChargeAllocations, RentChargeCalculation, RentPeriod
from app.presenters.rent_presenter import RentPresenter, present_rent_backfill, present_rent_generation
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository
from app.scheduler import RentLeaseRunReport, RentOrganizationRunReport
from app.schemas.rent import (
    RentBackfillCommitOut,
    RentBackfillCommitRequest,
    RentBackfillPreviewRequest,
    RentBillingRunOut,
    RentBillingRunRequest,
    RentBillingStatusOut,
    RentBillingStatusQuery,
    RentGenerateRequest,
    RentWindow,
)
from app.services.rent_backfill_service import RentBackfillCycle, RentBackfillPayer, RentBackfillPreview, RentBackfillResult
from app.services.rent_billing_service import RentBillingResult, RentChargeDraft, SkippedRentCycle

JAN = date(2026, 1, 1)
FEB = date(2026, 2, 1)
MAR = date(2026, 3, 1)
APR = date(2026, 4, 1)
NOW = datetime(2026, 2, 20, tzinfo=timezone.utc)


@pytest.fixture
def history(db_session, default_org):
    org = default_org.id
    building = Building(
        name="Building", organization_id=org, country_code="GR", time_zone="UTC",
        jurisdiction_source="organization", jurisdiction_effective_from=JAN, policy_version="gr-residential-v1",
    )
    apartment = Apartment(name="Unit", organization_id=org, building=building)
    lease = Lease(organization_id=org, apartment=apartment, tenant_name="Tenant", start_date=JAN)
    first = LeasePayer(organization_id=org, lease=lease, payer_name="Tenant", is_active=False, valid_to=MAR)
    hidden = LeasePayer(organization_id=org, lease=lease, payer_name="Other", payer_role="roommate")
    db_session.add_all([first, hidden])
    db_session.flush()
    repo = SQLAlchemyRentRepository(db_session)
    buildings = SQLAlchemyBuildingRepository(db_session)
    ledger = SQLAlchemyLedgerRepository(db_session)

    def charge(start, end, amount, *, currency="EUR", due=FEB):
        return repo.create_rent_charge(RentChargeRecord(
            organization_id=org, lease_id=lease.id, period_start=start, period_end=end,
            contractual_amount=Decimal(amount), amount_due=Decimal(amount), currency=currency, due_date=due,
        ))

    def share(charge_record, payer, amount, *, grace=0):
        return repo.create_charge_payer(RentChargePayerRecord(
            organization_id=org, rent_charge_id=charge_record.id, payer_id=payer.id,
            amount_responsible=Decimal(amount), grace_days=grace,
        ))

    jan_share = share(charge(JAN, FEB, "100"), first, "100")
    feb_charge = charge(FEB, MAR, "300", due=date(2026, 2, 15))
    feb_share = share(feb_charge, first, "100", grace=4)
    other_share = share(feb_charge, hidden, "200")
    share(charge(MAR, APR, "500", currency="JPY", due=MAR), hidden, "500")

    for status, splits in (
        ("verified", [(jan_share, "40"), (feb_share, "60")]),
        ("pending_review", [(feb_share, "15")]),
        ("rejected", [(feb_share, "80")]),
    ):
        payment = ledger.create_payment(PaymentRecord(
            organization_id=org, building_id=building.id, apartment_id=apartment.id,
            lease_id=lease.id, lease_payer_id=first.id, payment_date=NOW.date(),
            amount_base=sum(Decimal(amount) for _, amount in splits),
            payment_domain="rent", verification_status=status,
        ))
        for target, amount in splits:
            ledger.create_payment_allocation(PaymentAllocationRecord(
                organization_id=org, payment_id=payment.id, allocated_amount=Decimal(amount),
                payment_domain="rent", target_type="rent", rent_charge_payer_id=target.id,
            ))
    for target, amount, kind in (
        (feb_share, "30", "historical"), (feb_share, "-10", "correction"), (other_share, "210", "correction"),
    ):
        repo.create_settlement(RentSettlementRecord(
            organization_id=org, rent_charge_payer_id=target.id, amount=Decimal(amount),
            settlement_type=kind, reason="Review", effective_at=NOW,
        ))
    lease_record = buildings.get_lease_by_uuid(lease.public_uuid, organization_id=org)
    return RentPresenter(repo, buildings), lease_record, first, hidden


def test_history_counts_each_allocation_once_and_keeps_currencies_separate(history):
    presenter, lease, _, _ = history
    view = presenter.history(
        lease, as_of=NOW.date(), visible_payer_ids=None, can_pay=True, window=RentWindow(window_start=FEB),
    )
    eur, jpy = view.totals
    assert (eur.currency, jpy.currency) == ("EUR", "JPY")
    assert (eur.amount_due, eur.verified_paid, eur.pending_payment, eur.settled) == (300, 60, 15, 230)
    assert (eur.outstanding, eur.credit, eur.overdue) == (20, 10, 20)
    assert (eur.earlier_outstanding, eur.earlier_overdue) == (60, 60)
    assert (jpy.amount_due, jpy.outstanding, jpy.overdue) == (500, 500, 0)
    feb, _ = view.charges
    target, _ = view.targets
    assert target.target_uuid == feb.public_uuid
    assert target.charge_payer_uuid == feb.payers[0].public_uuid
    assert target.outstanding == 20
    assert [row.verification_status for row in feb.payers[0].payments] == ["verified", "pending_review", "rejected"]

    full = presenter.history(lease, as_of=NOW.date(), visible_payer_ids=None, can_pay=False)
    assert full.totals[0].verified_paid == 100
    assert full.charges[0].payers[0].payments[0].payment_uuid == feb.payers[0].payments[0].payment_uuid
    assert full.targets == ()


def test_payer_scope_limits_history_payment_targets_and_totals(history):
    presenter, lease, first, hidden = history
    view = presenter.history(
        lease, as_of=date(2026, 2, 19), visible_payer_ids={first.id}, can_pay=True,
        window=RentWindow(window_start=FEB, window_end=MAR),
    )
    charge, = view.charges
    payer, = charge.payers
    assert str(payer.payer_uuid) == first.public_uuid
    assert payer.overdue_from == NOW.date()
    assert (charge.amount_due, charge.outstanding, charge.overdue) == (100, 20, 0)
    assert view.totals[0].settled == 20
    target, = view.targets
    assert target.payer_uuid == payer.payer_uuid
    assert hidden.public_uuid not in view.model_dump_json()
    assert '"organization_id"' not in view.model_dump_json()
    empty = presenter.history(lease, as_of=NOW.date(), visible_payer_ids=set(), can_pay=True)
    assert empty.charges == empty.targets == empty.totals == ()


def test_rent_tab_projects_current_and_earlier_open_charges(history, db_session):
    presenter, lease, _, _ = history
    apartment = SQLAlchemyBuildingRepository(db_session).get_apartment_by_id(
        lease.apartment_id, organization_id=lease.organization_id,
    )
    view = presenter.overview(
        organization_id=lease.organization_id, leases=[lease], apartments={apartment.id: apartment},
        reviews_by_lease={}, can_decide_by_lease={lease.id: True}, as_of=NOW.date(),
        can_pay=True, window=RentWindow(window_start=FEB, window_end=MAR),
    )
    item, = view.items
    earlier, = item.earlier_charges
    current, = item.charges
    total, = item.totals
    assert str(item.apartment_uuid) == apartment.public_uuid
    assert (earlier.coverage_from, earlier.outstanding) == (JAN, 60)
    assert (current.coverage_from, current.verified_paid, current.pending_payment, current.outstanding) == (FEB, 60, 15, 20)
    assert (total.earlier_outstanding, total.outstanding) == (60, 20)
    assert {target.target_uuid for target in item.targets} == {earlier.public_uuid, current.public_uuid}
    assert "payers" not in current.model_dump()


@pytest.mark.parametrize("model, payload", [
    (RentGenerateRequest, {"dry_run": "true"}),
    (RentGenerateRequest, {"window_start": "2026-03-01", "window_end": "2026-03-01"}),
    (RentGenerateRequest, {"lease_id": 1}),
    (RentBackfillPreviewRequest, {"window_end": "2026-03-01", "selected_payers": [
        {"period_start": "2026-01-01", "payer_uuid": "1"},
    ]}),
    (RentBackfillCommitRequest, {"window_end": "2026-03-01", "preview_fingerprint": "x" * 64}),
    (RentBillingRunRequest, {"organization_uuid": 1}),
    (RentBillingStatusQuery, {"organization_id": 1}),
])
def test_rent_actions_reject_invalid_contracts(model, payload):
    with pytest.raises(ValidationError):
        model.model_validate(payload)


def test_action_models_map_domain_results_using_public_uuids():
    org_uuid, lease_uuid, payer_uuid = (uuid4() for _ in range(3))
    charge = RentChargeRecord(1, 1, JAN, FEB, Decimal(100), Decimal(100), id=10)
    calculation = RentChargeCalculation(
        JAN, FEB, JAN, FEB, str(lease_uuid), JAN, 1, JAN, 0, date(2026, 1, 2), "EUR",
        Decimal(100), Decimal(100), "actual_days", (),
    )
    draft = RentChargeDraft(calculation, RentChargeAllocations(str(lease_uuid), (), (), None))
    result = RentBillingResult((draft,), (charge,), (SkippedRentCycle(FEB, "already_issued"),))
    generated = present_rent_generation(str(lease_uuid), result)
    assert str(generated.created_charge_uuids[0]) == charge.public_uuid
    assert generated.drafts[0].issue_date == JAN
    assert generated.skipped[0].period_start == FEB

    term = LeaseRentTermRecord(1, 1, Decimal(100), JAN, id=1)
    payer = RentBackfillPayer(str(payer_uuid), Decimal(100), proposed_settlement=Decimal(25))
    cycle = RentBackfillCycle(RentPeriod(JAN, FEB, JAN, FEB), "EUR", Decimal(100), (payer,), charge)
    preview = present_rent_backfill(RentBackfillPreview(
        str(lease_uuid), JAN, FEB, ("policy",), (term,), (cycle,), (), (term,), "a" * 64,
    ))
    assert preview.cycles[0].payers[0].balance_after == 75
    assert str(preview.cycles[0].issued_charge_uuid) == charge.public_uuid
    assert '"lease_id"' not in preview.model_dump_json()
    commit_request = RentBackfillCommitRequest.model_validate({
        "window_end": "2026-02-01", "preview_fingerprint": preview.fingerprint,
        "selected_payers": [{"period_start": "2026-01-01", "payer_uuid": str(payer_uuid)}],
    })
    assert commit_request.selected_payers[0].payer_uuid == payer_uuid
    commit = RentBackfillCommitOut.model_validate(RentBackfillResult(str(lease_uuid), (charge.public_uuid,), ()))
    assert commit.charge_uuids == generated.created_charge_uuids

    run = RentBillingRunOut.model_validate(RentOrganizationRunReport(
        str(org_uuid), (RentLeaseRunReport(str(lease_uuid), (JAN,), result.skipped),),
    ))
    assert run.organization_uuid == org_uuid
    assert run.leases[0].lease_uuid == lease_uuid
    query = RentBillingStatusQuery(organization_uuid=str(org_uuid))
    status = RentBillingStatusOut(
        organization_uuid=query.organization_uuid, enabled=True, interval_seconds=60, batch_size=10, last_run=run,
    )
    assert status.last_run == run
    with pytest.raises(ValidationError, match="requested organization"):
        RentBillingStatusOut(organization_uuid=uuid4(), enabled=True, interval_seconds=60, batch_size=10, last_run=run)
