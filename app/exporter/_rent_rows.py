"""Project and scope the canonical rent ledger using its public UUID relationships."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING

from app.domain.building import LeasePayerRecord, LeaseRecord, UnitOwnerRecord
from app.domain.ledger import PaymentAllocationRecord, PaymentRecord
from app.importer import schema
from app.repositories.rent_interfaces import RentRepositoryPort

if TYPE_CHECKING:
    from app.exporter._scope import ExportScope


def lease_payer_rows(leases, payers, *, include_contacts=False):
    return tuple(
        schema.LeasePayerRow(
            payer.public_uuid, leases[payer.lease_id].public_uuid, payer.payer_name,
            payer.payer_role, payer.charge_category, payer.split_type, payer.split_value,
            payer.grace_days, payer.preferred_currency, payer.is_active, payer.valid_from, payer.valid_to,
            contact_email=payer.contact_email if include_contacts else None,
            contact_phone=payer.contact_phone if include_contacts else None,
        )
        for payer in payers.values()
    )


def load_rent_rows(
    repo: RentRepositoryPort,
    organization_id: int,
    *,
    leases: dict[int, LeaseRecord],
    payers: dict[int, LeasePayerRecord],
    owners: dict[int, UnitOwnerRecord],
    payments: list[tuple[PaymentRecord, list[PaymentAllocationRecord]]],
    ownership_details: bool,
) -> dict[str, tuple]:
    """Translate persisted foreign keys into the UUIDs used throughout the workbook."""
    if not leases:
        return {}
    terms = repo.list_rent_terms(organization_id, lease_ids=tuple(leases))
    charges = repo.list_rent_charges(organization_id, lease_ids=tuple(leases))
    term_uuids = {term.id: term.public_uuid for term in terms}
    charge_by_id = {charge.id: charge for charge in charges}
    charge_ids = tuple(charge_by_id)
    shares = repo.list_charge_payers_by_charge_ids(charge_ids, organization_id=organization_id)
    share_by_id = {share.id: share for share in shares if share.payer_id in payers}
    settlements = repo.list_settlements_by_charge_ids(
        charge_ids, organization_id=organization_id,
    ) if ownership_details else ()
    settlement_uuids = {entry.id: entry.public_uuid for entry in settlements}

    def matches_payment(payment: PaymentRecord, allocation: PaymentAllocationRecord) -> bool:
        share = share_by_id.get(allocation.rent_charge_payer_id)
        return (
            share is not None
            and charge_by_id[share.rent_charge_id].lease_id == payment.lease_id
            and charge_by_id[share.rent_charge_id].currency == payment.base_currency
            and share.payer_id == payment.lease_payer_id
        )

    payments = [(payment, lines) for payment, lines in payments if all(matches_payment(payment, line) for line in lines)]
    return {
        "lease_rent_terms": tuple(
            schema.LeaseRentTermRow(
                term.public_uuid, leases[term.lease_id].public_uuid, term.monthly_amount,
                term.valid_from, term.valid_to, term.coverage_from, term.coverage_to, term.currency,
                term.billing_cycle, term.due_day, term.proration_strategy, term.clause_code,
                term.source, term.snapshot,
            )
            for term in terms
        ),
        "lease_payers": lease_payer_rows(leases, payers, include_contacts=ownership_details),
        "rent_charges": tuple(
            schema.RentChargeRow(
                charge.public_uuid, leases[charge.lease_id].public_uuid, term_uuids.get(charge.rent_term_id),
                charge.period_start, charge.period_end, charge.coverage_from, charge.coverage_to,
                charge.issued_at, charge.due_date, charge.contractual_amount, charge.amount_due,
                charge.currency, charge.source, charge.calculation_snapshot,
            )
            for charge in charges
        ),
        "rent_charge_payers": tuple(
            schema.RentChargePayerRow(
                share.public_uuid, charge_by_id[share.rent_charge_id].public_uuid,
                payers[share.payer_id].public_uuid, share.amount_responsible, share.allocation_type,
                share.allocation_value, share.due_date, share.grace_days, share.valid_from, share.valid_to,
                charge_by_id[share.rent_charge_id].currency, share.allocation_snapshot,
            )
            for share in share_by_id.values()
        ),
        "rent_charge_beneficiaries": tuple(
            schema.RentChargeBeneficiaryRow(
                right.public_uuid, charge.public_uuid, owners[right.beneficiary_id].public_uuid,
                right.amount_expected, right.ownership_right, right.share_percentage,
                charge.currency, right.beneficiary_snapshot,
            )
            for charge in charges if ownership_details
            for right in repo.list_charge_beneficiaries(charge.id, organization_id=organization_id)
            if right.beneficiary_id in owners
        ),
        "rent_payments": tuple(
            schema.RentPaymentRow(
                payment.public_uuid, leases[payment.lease_id].public_uuid,
                payers[payment.lease_payer_id].public_uuid if payment.lease_payer_id in payers else None,
                payment.payment_date, payment.payer_type, payment.payment_method, payment.currency_original,
                payment.amount_original, payment.exchange_rate_to_base, payment.base_currency,
                payment.amount_base, payment.withholding_tax_amount, payment.verification_status,
                payment.reference_code, payment.receipt_file_metadata_flag == "printed", payment.notes,
            )
            for payment, _ in payments
        ),
        "rent_payment_allocations": tuple(
            schema.RentPaymentAllocationRow(
                allocation.public_uuid, payment.public_uuid, share_by_id[allocation.rent_charge_payer_id].public_uuid,
                allocation.allocated_amount, payment.base_currency, allocation.notes,
            )
            for payment, allocations in payments
            for allocation in allocations
            if allocation.rent_charge_payer_id in share_by_id
        ),
        "rent_settlements": tuple(
            schema.RentSettlementRow(
                entry.public_uuid, share_by_id[entry.rent_charge_payer_id].public_uuid, entry.amount,
                charge_by_id[share_by_id[entry.rent_charge_payer_id].rent_charge_id].currency,
                entry.settlement_type, entry.reason, entry.effective_at, entry.target_uuid, entry.source, entry.snapshot,
            )
            for entry in settlements
            if entry.rent_charge_payer_id in share_by_id
        ),
        "deposit_movements": tuple(
            schema.DepositMovementRow(
                movement.public_uuid, lease.public_uuid, movement.movement_type, movement.amount,
                movement.currency, movement.reason, movement.effective_at,
                charge_by_id[movement.rent_charge_id].public_uuid if movement.rent_charge_id is not None else None,
                share_by_id[movement.rent_charge_payer_id].public_uuid
                if movement.rent_charge_payer_id is not None else None,
                settlement_uuids.get(movement.rent_settlement_id),
            )
            for lease in leases.values() if ownership_details
            for movement in repo.list_deposit_movements(organization_id=organization_id, lease_id=lease.id)
            if movement.rent_charge_payer_id is None or movement.rent_charge_payer_id in share_by_id
        ),
    }


def scoped_rent_rows(
    bundle: schema.WorkbookBundle,
    scope: ExportScope,
    sheets: frozenset[str],
    leases: tuple[schema.LeaseRow, ...],
    owners: tuple[schema.OwnerRow, ...],
) -> dict[str, tuple]:
    """Select the rent graph independently of which parent worksheets will be rendered."""
    if not sheets.intersection(schema.RENT_LEDGER_SHEETS):
        return {field: () for field, _ in schema.RENT_LEDGER_SHEETS.values()}

    tenancy = scope.silo == "TENANCY_SILO"
    restricted = tenancy or not scope.include_inactive or any(
        values is not None for values in (scope.building_uuids, scope.apartment_uuids, scope.lease_uuids)
    )
    lease_uuids = {lease.public_uuid for lease in leases}
    owner_uuids = {owner.public_uuid for owner in owners}

    def in_scope(lease_uuid: str) -> bool:
        return not restricted or lease_uuid in lease_uuids

    def in_period(day: date) -> bool:
        return (scope.year is None or day.year == scope.year) and (scope.month is None or day.month == scope.month)

    terms = tuple(term for term in bundle.lease_rent_terms if in_scope(term.lease_uuid))
    charges = tuple(
        charge for charge in bundle.rent_charges
        if in_scope(charge.lease_uuid) and in_period(charge.period_start)
    )
    charge_uuids = {charge.public_uuid for charge in charges}
    payers = tuple(
        payer for payer in bundle.lease_payers if in_scope(payer.lease_uuid)
        and (not tenancy or payer.public_uuid in (scope.lease_payer_uuids or ()))
    )
    payer_uuids = {payer.public_uuid for payer in payers}
    own_shares = {
        share.public_uuid for share in bundle.rent_charge_payers if share.lease_payer_uuid in payer_uuids
    }
    shares = tuple(
        share for share in bundle.rent_charge_payers
        if share.rent_charge_uuid in charge_uuids and share.lease_payer_uuid in payer_uuids
    )
    share_uuids = {share.public_uuid for share in shares}
    allocations_by_payment: dict[str, list[schema.RentPaymentAllocationRow]] = defaultdict(list)
    for allocation in bundle.rent_payment_allocations:
        allocations_by_payment[allocation.payment_uuid].append(allocation)
    payments = []
    allocations = []
    for payment in bundle.rent_payments:
        if not in_scope(payment.lease_uuid):
            continue
        if tenancy and (
            payment.lease_payer_uuid not in payer_uuids or payment.verification_status != "verified"
        ):
            continue
        payment_allocations = allocations_by_payment.get(payment.public_uuid, ())
        if tenancy and any(line.rent_charge_payer_uuid not in own_shares for line in payment_allocations):
            continue
        visible = [line for line in payment_allocations if line.rent_charge_payer_uuid in share_uuids]
        if visible or (not payment_allocations and in_period(payment.payment_date)):
            payments.append(payment)
            allocations.extend(visible)

    selected = {
        "lease_rent_terms": terms,
        "lease_payers": payers,
        "rent_charges": charges,
        "rent_charge_payers": shares,
        "rent_charge_beneficiaries": (
            right for right in bundle.rent_charge_beneficiaries
            if right.rent_charge_uuid in charge_uuids and right.beneficiary_uuid in owner_uuids
        ),
        "rent_payments": payments,
        "rent_payment_allocations": allocations,
        "rent_settlements": (
            entry for entry in bundle.rent_settlements if entry.rent_charge_payer_uuid in share_uuids
        ),
        "deposit_movements": (
            move for move in bundle.deposit_movements if in_scope(move.lease_uuid) and (
                move.rent_charge_payer_uuid in share_uuids if move.rent_charge_uuid
                else in_period(move.effective_at.date())
            )
        ),
    }
    return {
        field: tuple(
            replace(row, snapshot={} if tenancy else schema.exchange_rent_snapshot(row.snapshot))
            if hasattr(row, "snapshot") else row
            for row in selected[field]
        ) if sheet in sheets else ()
        for sheet, (field, _) in schema.RENT_LEDGER_SHEETS.items()
    }
