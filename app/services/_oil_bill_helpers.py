"""Oil purchase bills, payer allocations, and linked payment checks."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal

from app.domain.building import (
    AllocationProfileRecord, BuildingRecord, LeasePayerRecord, LeaseRecord,
    OilPurchaseAllocationRecord, OilPurchaseRecord, UnitOwnerRecord,
)
from app.domain.ledger import ExpenseAllocationRecord, ExpenseBillRecord
from app.engines._common import EngineValidationError, currency_minor_units, quantize_money
from app.engines._split_ledger_payers import split_owner_liability, split_tenant_liability
from app.repositories.interfaces import LedgerRepositoryPort
from app.services._oil_helpers import ZERO_MONEY, OilDistributionLine


def _oil_share_pct(amount: Decimal, bill_total: Decimal, zero: Decimal) -> Decimal:
    if bill_total <= zero:
        return Decimal("0.0000")
    raw = quantize_money((amount / bill_total) * Decimal("100"), decimals=4)
    return max(Decimal("0.0000"), min(Decimal("100.0000"), raw))


def collect_linked_oil_bill_ids(
    purchase: OilPurchaseRecord,
    allocs: Sequence[OilPurchaseAllocationRecord] = (),
) -> list[int]:
    """Return deduplicated expense_bill_ids linked to an oil purchase or its allocations."""
    return sorted(
        {
            bid
            for bid in (purchase.expense_bill_id, *(a.expense_bill_id for a in allocs))
            if bid is not None
        }
    )


def build_oil_bill_record(
    *,
    org_id: int,
    bld: BuildingRecord,
    purchase: OilPurchaseRecord,
    profile: AllocationProfileRecord | None = None,
    issued_at: datetime | None = None,
    existing_bill: ExpenseBillRecord | None = None,
) -> ExpenseBillRecord:
    """Build or update the single standalone ``ExpenseBillRecord`` for an oil purchase."""
    assert bld.id is not None
    title = f"Heating oil ({purchase.purchase_date.isoformat()})"
    profile_id = profile.id if profile is not None else None
    amount = purchase.total_cost

    if existing_bill is not None:
        return ExpenseBillRecord(
            id=existing_bill.id,
            public_uuid=existing_bill.public_uuid,
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=None,
            lease_id=None,
            common_charge_statement_id=None,
            allocation_profile_id=profile_id,
            title=title,
            payer_responsibility="tenant",
            collection_mode="standalone",
            status="issued",
            issued_at=existing_bill.issued_at or issued_at,
            silo="building",
            beneficiary_type="building",
            beneficiary_unit_owner_id=None,
            billing_year=purchase.purchase_date.year,
            billing_month=purchase.purchase_date.month,
            bill_date=purchase.purchase_date,
            due_date=existing_bill.due_date,
            reminder_start_date=existing_bill.reminder_start_date,
            provider_name=purchase.supplier_name,
            provider_paid_date=existing_bill.provider_paid_date,
            receipt_document_path=existing_bill.receipt_document_path,
            currency_original=bld.base_currency,
            amount_original=amount,
            exchange_rate_to_base=Decimal("1.0000"),
            base_currency=bld.base_currency,
            amount_base=amount,
            notes=purchase.notes if purchase.notes is not None else existing_bill.notes,
            contract_number=existing_bill.contract_number,
            payment_reference_code=existing_bill.payment_reference_code,
            ingestion_source=existing_bill.ingestion_source,
            verification_status="verified",
            entry_direction="charge",
            origin_type="oil_purchase",
            manual_override=existing_bill.manual_override,
            created_at=existing_bill.created_at,
            updated_at=existing_bill.updated_at,
        )

    return ExpenseBillRecord(
        organization_id=org_id,
        building_id=bld.id,
        apartment_id=None,
        lease_id=None,
        allocation_profile_id=profile_id,
        title=title,
        payer_responsibility="tenant",
        collection_mode="standalone",
        status="issued",
        issued_at=issued_at,
        silo="building",
        beneficiary_type="building",
        beneficiary_unit_owner_id=None,
        billing_year=purchase.purchase_date.year,
        billing_month=purchase.purchase_date.month,
        bill_date=purchase.purchase_date,
        provider_name=purchase.supplier_name,
        currency_original=bld.base_currency,
        amount_original=amount,
        exchange_rate_to_base=Decimal("1.0000"),
        base_currency=bld.base_currency,
        amount_base=amount,
        notes=purchase.notes,
        verification_status="verified",
        entry_direction="charge",
        origin_type="oil_purchase",
        manual_override=False,
    )


def build_oil_expense_allocations(
    *,
    bill: ExpenseBillRecord,
    dist_lines: Sequence[OilDistributionLine],
    tenant_leases_by_apartment: Mapping[int, LeaseRecord],
    lease_payers_by_lease: Mapping[int, Sequence[LeasePayerRecord]],
    unit_owners_by_apartment: Mapping[int, Sequence[UnitOwnerRecord]],
    purchase_date: date,
) -> tuple[ExpenseAllocationRecord, ...]:
    """Build per-apartment & per-obligor ``ExpenseAllocationRecord`` rows under one oil purchase bill."""
    assert bill.id is not None
    currency = bill.base_currency.strip().upper()
    decimals = currency_minor_units(currency)
    zero = quantize_money(0, decimals=decimals)
    bill_total = quantize_money(bill.amount_base, decimals=decimals)
    allocations: list[ExpenseAllocationRecord] = []

    for dist in dist_lines:
        assert dist.apartment.id is not None
        apt_id = dist.apartment.id
        apt_charge = quantize_money(dist.allocation_line.total_charge, decimals=decimals)
        if apt_charge <= zero:
            continue

        lease = tenant_leases_by_apartment.get(apt_id)
        if lease is not None:
            lease_payers = lease_payers_by_lease.get(lease.id, ()) if lease.id is not None else ()
            shares = split_tenant_liability(
                apt_charge,
                lease,
                lease_payers,
                charge_category="oil",
                currency=currency,
                base_due_date=bill.due_date,
                on_date=purchase_date,
            )
            for share in shares:
                allocations.append(
                    ExpenseAllocationRecord(
                        organization_id=bill.organization_id,
                        building_id=bill.building_id,
                        expense_bill_id=bill.id,
                        apartment_id=apt_id,
                        lease_id=share.lease_id,
                        lease_payer_id=share.lease_payer_id,
                        unit_owner_id=None,
                        payer_responsibility=share.payer_responsibility,
                        payer_name=share.payer_name,
                        share_pct=_oil_share_pct(share.amount_due, bill_total, zero),
                        currency=currency,
                        amount_due=share.amount_due,
                        amount_paid=zero,
                        status="paid" if share.amount_due == zero else "unpaid",
                        due_date=share.due_date,
                        collection_mode="standalone",
                        beneficiary_type="building",
                        beneficiary_unit_owner_id=None,
                        common_charge_assessment_id=None,
                    )
                )
            continue

        unit_owners = unit_owners_by_apartment.get(apt_id, ())
        try:
            owner_shares = split_owner_liability(
                apt_charge,
                unit_owners,
                apt_id,
                purchase_date,
                currency=currency,
                base_due_date=bill.due_date,
            )
        except EngineValidationError:
            allocations.append(
                ExpenseAllocationRecord(
                    organization_id=bill.organization_id,
                    building_id=bill.building_id,
                    expense_bill_id=bill.id,
                    apartment_id=apt_id,
                    lease_id=None,
                    lease_payer_id=None,
                    unit_owner_id=None,
                    payer_responsibility="owner",
                    payer_name=dist.apartment.name,
                    share_pct=_oil_share_pct(apt_charge, bill_total, zero),
                    currency=currency,
                    amount_due=apt_charge,
                    amount_paid=zero,
                    status="paid" if apt_charge == zero else "unpaid",
                    due_date=bill.due_date,
                    collection_mode="standalone",
                    beneficiary_type="building",
                    beneficiary_unit_owner_id=None,
                    common_charge_assessment_id=None,
                )
            )
        else:
            for share in owner_shares:
                allocations.append(
                    ExpenseAllocationRecord(
                        organization_id=bill.organization_id,
                        building_id=bill.building_id,
                        expense_bill_id=bill.id,
                        apartment_id=apt_id,
                        lease_id=None,
                        lease_payer_id=None,
                        unit_owner_id=share.unit_owner_id,
                        payer_responsibility=share.payer_responsibility,
                        payer_name=share.payer_name,
                        share_pct=_oil_share_pct(share.amount_due, bill_total, zero),
                        currency=currency,
                        amount_due=share.amount_due,
                        amount_paid=zero,
                        status="paid" if share.amount_due == zero else "unpaid",
                        due_date=share.due_date,
                        collection_mode="standalone",
                        beneficiary_type="building",
                        beneficiary_unit_owner_id=None,
                        common_charge_assessment_id=None,
                    )
                )

    return tuple(allocations)


def inspect_linked_oil_payments(
    *,
    ledger_repo: LedgerRepositoryPort,
    org_id: int,
    bill_ids: Sequence[int],
) -> tuple[Decimal, bool]:
    """Return ``(total_verified_paid, has_any_payment_allocations)`` for linked oil bills."""
    if not bill_ids:
        return ZERO_MONEY, False
    exp_allocs = ledger_repo.list_expense_allocations(
        organization_id=org_id,
        expense_bill_ids=bill_ids,
    )
    verified_total = ZERO_MONEY
    has_any_payment_allocs = False

    for ea in exp_allocs:
        assert ea.id is not None
        ea_verified = ZERO_MONEY
        payment_allocs = ledger_repo.list_allocations_for_target(
            expense_allocation_id=ea.id,
            organization_id=org_id,
        )
        if payment_allocs:
            has_any_payment_allocs = True
        for pa in payment_allocs:
            payment = ledger_repo.get_payment_by_id(pa.payment_id, organization_id=org_id)
            if payment is not None and payment.verification_status == "verified":
                ea_verified += pa.allocated_amount
        verified_total += max(ea.amount_paid, ea_verified)

    for bill_id in bill_ids:
        bill_allocs = ledger_repo.list_allocations_for_target(
            expense_bill_id=bill_id,
            organization_id=org_id,
        )
        if bill_allocs:
            has_any_payment_allocs = True
            for pa in bill_allocs:
                if pa.expense_allocation_id is None:
                    payment = ledger_repo.get_payment_by_id(pa.payment_id, organization_id=org_id)
                    if payment is not None and payment.verification_status == "verified":
                        verified_total += pa.allocated_amount

    return verified_total, has_any_payment_allocs

