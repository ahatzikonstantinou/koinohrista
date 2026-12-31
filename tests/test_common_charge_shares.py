"""Regression coverage for retained historical common-charge share rows."""

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.db.models.building import LeaseChargeRule, LeaseChargeRuleMember
from app.db.models.ledger import CommonChargeLineShare, ExpenseAllocation, Payment
from app.domain.ledger import ExpenseBillRecord
from app.services.payment_service import PaymentService
from test_common_charges_service import FIXED_NOW, _create_actor, _make_services, _seed_two_unit_building


def test_reissue_preserves_historical_share_and_receipt(db_session, default_org, tmp_path):
    charges, _, ledger, buildings, iam, passwords = _make_services(db_session, data_dir=tmp_path)
    payments = PaymentService(ledger_repo=ledger, building_repo=buildings, iam_repo=iam)
    org_id = default_org.id
    building, apartment, _, profile, lease, payer, _ = _seed_two_unit_building(buildings, org_id=org_id)
    _, manager = _create_actor(
        iam, passwords, org=default_org, email="manager@example.org", role="building_admin",
        scope_type="building", scope_id=building.id,
    )
    first = date(2026, 12, 1)
    bill = ledger.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=building.id, allocation_profile_id=profile.id,
        title="Cleaning", billing_year=2026, billing_month=12, amount_base=Decimal(80),
        amount_original=Decimal(80), bill_date=first, collection_mode="common_charges",
        status="issued", issued_at=FIXED_NOW,
    ))
    period = {"year": 2026, "month": 12}
    draft = charges.calculate_statement(manager, building_uuid=building.public_uuid, **period)
    issued = charges.issue_statement(manager, statement_uuid=draft.statement.public_uuid)
    assessment, = (
        row for row in ledger.list_assessments_for_statement(issued.statement.id, organization_id=org_id)
        if row.apartment_id == apartment.id and row.payer_responsibility == "tenant"
    )
    source, = ledger.list_expense_allocations(
        organization_id=org_id, expense_bill_id=bill.id, common_charge_assessment_id=assessment.id,
    )

    rule = LeaseChargeRule(
        organization_id=org_id, lease_id=lease.id, category_key="general", split_type="percentage",
        valid_from=first,
    )
    db_session.add(rule)
    db_session.flush()
    db_session.add(LeaseChargeRuleMember(
        organization_id=org_id, rule_id=rule.id, lease_id=lease.id, lease_payer_id=payer.id,
        split_value=Decimal(100),
    ))
    db_session.flush()
    historical_share = CommonChargeLineShare(
        organization_id=org_id, apartment_id=apartment.id, lease_id=lease.id, expense_allocation_id=source.id,
        statement_revision=1, rule_id=rule.id, lease_payer_id=payer.id, amount=source.amount_due,
    )
    db_session.add(historical_share)
    db_session.flush()

    receipt = payments.record_payment(
        manager, apartment_uuid=apartment.public_uuid, amount=Decimal(20), payment_date=first,
        target_type="common_charge_assessment", target_uuid=assessment.public_uuid,
        idempotency_key="historical-share-receipt", **period,
    ).payment
    db_session.get(Payment, receipt.id).idempotency_operation = "share_collection"
    db_session.commit()

    reissued = charges.reissue_statement(manager, statement_uuid=issued.statement.public_uuid)

    assert reissued.statement.revision_number == 2
    assert reissued.statement.total_amount == issued.statement.total_amount
    assert ledger.get_assessment_by_uuid(assessment.public_uuid, organization_id=org_id).amount_paid == Decimal(20)
    historical_source = db_session.get(ExpenseAllocation, source.id)
    assert historical_source.statement_revision == 1
    assert historical_source.common_charge_assessment_id is None
    assert db_session.scalars(select(CommonChargeLineShare)).one().expense_allocation_id == source.id
    active_source, = ledger.list_expense_allocations(
        organization_id=org_id, expense_bill_id=bill.id, common_charge_assessment_id=assessment.id,
    )
    assert active_source.id != source.id
    assert active_source.statement_revision == 2
    recorded = ledger.get_payment_by_uuid(receipt.public_uuid, organization_id=org_id)
    assert recorded.verification_status == "verified"
    assert recorded.amount_base == Decimal(20)
    assert recorded.idempotency_operation == "share_collection"
