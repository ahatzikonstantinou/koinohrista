"""Resolve rent receipts from issued payer shares and verified cash allocations."""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal

from app.domain.building import ApartmentRecord, BuildingRecord, LeasePayerRecord, LeaseRecord
from app.domain.ledger import PaymentAllocationRecord, PaymentRecord
from app.domain.rent import RentChargePayerRecord, RentChargeRecord
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.pdf_generator import ReceiptDocumentData, RentReceiptAllocation
from app.presenters._portal_payments import resolve_tenant_payer_ids
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort
from app.services.template_service import resolve_effective_document_template


@dataclass(frozen=True, slots=True)
class _RentReceiptLine:
    payment: PaymentRecord
    allocation: PaymentAllocationRecord
    charge: RentChargeRecord
    share: RentChargePayerRecord


def load_rent_receipt_document(
    *,
    lease: LeaseRecord,
    apartment: ApartmentRecord,
    building: BuildingRecord,
    actor: ActorContext,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    rent_repo: RentRepositoryPort,
    policy_engine: SiloPolicyEngine,
    lang: str,
    period: tuple[int, int] | None = None,
    payment: PaymentRecord | None = None,
    allocations: list[PaymentAllocationRecord] | None = None,
) -> ReceiptDocumentData:
    """Use the same charge and payer checks for both existing receipt routes."""
    assert lease.id is not None and apartment.id is not None and building.id is not None
    payers = _authorized_payers(actor, lease, apartment, building, iam_repo, building_repo, policy_engine)
    lines = _verified_lines(lease, apartment, building, payers, rent_repo, period)
    if payment is None:
        selected = lines
    else:
        selected = [line for line in lines if line.payment.id == payment.id]
        if {line.allocation.id for line in selected} != {allocation.id for allocation in allocations or ()}:
            raise SiloAccessDeniedError("Target not found.")

    recipients = {line.share.payer_id for line in selected}
    currencies = {line.charge.currency for line in selected}
    if len(recipients) != 1 or len(currencies) != 1:
        raise SiloAccessDeniedError("Target not found.")
    payer = payers[recipients.pop()]
    currency = currencies.pop()
    latest = max(line.payment.payment_date for line in selected)
    first_cycle = min(line.charge.period_start for line in selected)

    org_id = lease.organization_id
    receipt_allocations = _receipt_allocations(selected, lines, ledger_repo, org_id)
    owners = building_repo.list_unit_owners_for_apartment(
        apartment.id, organization_id=org_id, active_only=False, on_date=latest
    )
    owner = next((item for item in owners if item.ownership_type != "bare_ownership"), None)
    template = resolve_effective_document_template(
        iam_repo, organization_id=org_id, template_key="receipt", lang=lang, building_id=building.id,
        owner_user_id=owner.user_id if owner is not None else None,
    )
    return ReceiptDocumentData(
        building=building, apartment=apartment,
        year=first_cycle.year, month=first_cycle.month, lease=lease, lease_payer=payer, unit_owner=owner,
        rent_allocations=receipt_allocations, issue_date=latest, currency=currency, lang=lang,
        custom_title=template.custom_title if template is not None else None,
        custom_body=template.custom_body if template is not None else None,
        custom_css=template.custom_css if template is not None else None,
    )


def _receipt_allocations(
    selected: list[_RentReceiptLine], verified: list[_RentReceiptLine],
    ledger_repo: LedgerRepositoryPort, org_id: int,
) -> tuple[RentReceiptAllocation, ...]:
    prior_amounts: dict[str, Decimal] = {}
    for payment_uuid in dict.fromkeys(line.payment.public_uuid for line in selected):
        snapshot = ledger_repo.payment_snapshot(payment_uuid, organization_id=org_id) or {}
        prior_amounts.update({
            item["public_uuid"]: Decimal(item["rent_previous_verified_paid"])
            for item in snapshot.get("allocations", ()) if "rent_previous_verified_paid" in item
        })

    allocations = []
    for line in sorted(selected, key=lambda row: (row.charge.period_start, row.allocation.payment_id)):
        previous_paid = prior_amounts.get(line.allocation.public_uuid)
        if previous_paid is None:
            # Payments recorded before the snapshot carry only the ledger's original ordering.
            previous_paid = sum((
                earlier.allocation.allocated_amount for earlier in verified
                if earlier.share.id == line.share.id and earlier.allocation.payment_id < line.allocation.payment_id
                and earlier.payment.payment_date <= line.payment.payment_date
            ), Decimal(0))
        allocations.append(RentReceiptAllocation(
            period_start=line.charge.period_start, period_end=line.charge.period_end,
            contractual_rent=line.charge.contractual_amount, amount_due=line.share.amount_responsible,
            previous_paid=previous_paid, current_payment=line.allocation.allocated_amount,
            currency=line.charge.currency, payer_share_uuid=line.share.public_uuid,
        ))
    return tuple(allocations)


def _authorized_payers(
    actor: ActorContext, lease: LeaseRecord, apartment: ApartmentRecord, building: BuildingRecord,
    iam_repo: IAMRepositoryPort, building_repo: BuildingRepositoryPort, policy_engine: SiloPolicyEngine,
) -> dict[int, LeasePayerRecord]:
    assert lease.id is not None
    history = building_repo.list_lease_payers(lease.id, organization_id=lease.organization_id, active_only=False)
    target = PolicyTarget(building.public_uuid, apartment.public_uuid, lease.public_uuid)
    try:
        policy_engine.evaluate(actor, DataSilo.OWNERSHIP_SILO, target, AccessMode.READ)
    except SiloAccessDeniedError:
        user = iam_repo.get_user_by_uuid(actor.user_uuid) if actor.user_uuid is not None else None
        user_id = user.id if user is not None else None
        payer_ids = resolve_tenant_payer_ids(actor, history, user_id=user_id)
        allowed = {}
        for payer in history:
            if payer.id is None or payer.id not in payer_ids:
                continue
            payer_target = (
                replace(target, lease_payer_id=payer.id)
                if not actor.is_magic_link and user_id is not None and payer.user_id == user_id else target
            )
            try:
                policy_engine.evaluate(actor, DataSilo.TENANCY_SILO, payer_target, AccessMode.READ)
            except SiloAccessDeniedError:
                continue
            allowed[payer.id] = payer
        return allowed
    return {payer.id: payer for payer in history if payer.id is not None}


def _verified_lines(
    lease: LeaseRecord, apartment: ApartmentRecord, building: BuildingRecord, payers: dict[int, LeasePayerRecord],
    rent_repo: RentRepositoryPort, period: tuple[int, int] | None,
) -> list[_RentReceiptLine]:
    org_id = lease.organization_id
    charges = {
        charge.id: charge for charge in rent_repo.list_rent_charges(org_id, lease_id=lease.id)
        if charge.id is not None and charge.lease_id == lease.id
        and (period is None or (charge.period_start.year, charge.period_start.month) == period)
    }
    charge_ids = tuple(charges)
    shares = {
        share.id: share for share in rent_repo.list_charge_payers_by_charge_ids(charge_ids, organization_id=org_id)
        if share.payer_id in payers
    }
    lines = []
    for payment, allocation in rent_repo.list_payments_by_charge_ids(charge_ids, organization_id=org_id):
        share = shares.get(allocation.rent_charge_payer_id)
        if share is None:
            continue
        charge = charges[share.rent_charge_id]
        if (
            payment.verification_status == "verified" and payment.lease_id == lease.id
            and payment.apartment_id == apartment.id and payment.building_id == building.id
            and payment.base_currency == charge.currency and payment.lease_payer_id == share.payer_id
            and allocation.target_type == "rent" and allocation.lease_payer_id == share.payer_id
            and allocation.allocated_amount > 0
        ):
            lines.append(_RentReceiptLine(payment, allocation, charge, share))
    return lines
