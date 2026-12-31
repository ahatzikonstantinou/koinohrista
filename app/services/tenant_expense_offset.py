"""Record an owner expense paid by a tenant and apply it against that payer's rent."""

from datetime import date
from decimal import Decimal

from app.domain.ledger import FinancialRelationshipKey
from app.engines import quantize_money
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, FinanceLedgerRepositoryPort, LedgerRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort
from app.services._expense_files import ExpenseConflictError, ExpenseValidationError, clean_required_str
from app.services._payment_allocations import verified_rent_paid
from app.services._property_auth import normalize_uuid_or_404, resolve_org_and_user
from app.services.credit_service import CreditService
from app.services.expense_service import ExpenseService


def record_tenant_expense_offset(
    actor: ActorContext, *, expense_service: ExpenseService, credit_service: CreditService,
    building_repo: BuildingRepositoryPort, ledger_repo: LedgerRepositoryPort,
    finance_repo: FinanceLedgerRepositoryPort, rent_repo: RentRepositoryPort,
    iam_repo: IAMRepositoryPort, policy_engine: SiloPolicyEngine,
    apartment_uuid: str, charge_uuid: str, lease_payer_uuid: str, title: str,
    amount: Decimal, payment_date: date, idempotency_key: str, ip_address: str | None,
) -> str:
    org, user, _ = resolve_org_and_user(actor=actor, iam_repo=iam_repo)
    assert org.id is not None and user.id is not None
    apartment_uuid = normalize_uuid_or_404(apartment_uuid)
    policy_engine.evaluate(
        actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apartment_uuid),
        AccessMode.WRITE, ip_address=ip_address,
    )
    apt = building_repo.get_apartment_by_uuid(apartment_uuid, organization_id=org.id)
    if apt is None or apt.id is None or not apt.is_active:
        raise SiloAccessDeniedError("Target not found.")
    building = building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
    if building is None or not building.is_active:
        raise SiloAccessDeniedError("Target not found.")

    with finance_repo.finance_transaction(org.id):
        charges = rent_repo.list_rent_charges_by_uuids(
            (normalize_uuid_or_404(charge_uuid),), organization_id=org.id,
        )
        payer = building_repo.get_lease_payer_by_uuid(
            normalize_uuid_or_404(lease_payer_uuid), organization_id=org.id,
        )
        charge = next(iter(charges), None)
        if charge is None or charge.id is None or payer is None or payer.id is None or charge.lease_id != payer.lease_id:
            raise SiloAccessDeniedError("Target not found.")
        lease = building_repo.get_lease_by_id(charge.lease_id, organization_id=org.id)
        if lease is None or lease.apartment_id != apt.id or lease.is_owner_occupied:
            raise SiloAccessDeniedError("Target not found.")
        share = next((row for row in rent_repo.list_charge_payers(charge.id, organization_id=org.id)
                      if row.payer_id == payer.id), None)
        if share is None or share.id is None:
            raise SiloAccessDeniedError("Target not found.")
        beneficiaries = rent_repo.list_charge_beneficiaries(charge.id, organization_id=org.id)
        owners = building_repo.list_unit_owners_for_apartment(apt.id, organization_id=org.id, active_only=True)
        my_owner_ids = {owner.id for owner in owners if owner.user_id == user.id}
        allowed = {owner.id: owner for owner in owners if owner.ownership_type in ("full_ownership", "usufruct")}
        if my_owner_ids and not my_owner_ids.intersection(allowed):
            raise SiloAccessDeniedError("Target not found.")
        eligible = {row.beneficiary_id for row in beneficiaries if row.beneficiary_id in allowed}
        beneficiary_id = min(eligible.intersection(my_owner_ids) or eligible, default=None)
        if beneficiary_id is None:
            raise ExpenseValidationError("The rent charge has no eligible owner beneficiary.")
        beneficiary = allowed[beneficiary_id]
        relationship = FinancialRelationshipKey(
            organization_id=org.id, building_id=apt.building_id, apartment_id=apt.id,
            payer_responsibility="tenant", payer_role="tenant", silo="ownership",
            beneficiary_type="unit_owner", beneficiary_id=beneficiary_id, currency=charge.currency,
            lease_id=lease.id, lease_payer_id=payer.id,
        )
        title = clean_required_str(title, max_len=200, field_name="title")
        amount = quantize_money(amount, currency=charge.currency)
        key = f"tenant-expense:{idempotency_key}"
        sources = finance_repo.list_credit_sources(organization_id=org.id, relationship=relationship)
        existing = next((row for row in sources if row.idempotency_key == f"{key}:credit"), None)
        if existing is not None:
            bill = ledger_repo.get_expense_bill_by_id(existing.expense_bill_id, organization_id=org.id)
            entries = finance_repo.list_credit_entries(organization_id=org.id, credit_source_id=existing.id)
            if (
                bill is not None and bill.title == title and existing.recorded_by_user_id == user.id
                and existing.original_amount == amount and existing.effective_date == payment_date
                and any(entry.target and entry.target.target_uuid == share.public_uuid for entry in entries)
            ):
                return bill.public_uuid
            raise ExpenseConflictError("Idempotency key already used for a different expense offset.")

        if not (lease.start_date <= payment_date and (lease.end_date is None or payment_date <= lease.end_date)):
            raise ExpenseValidationError("Payment date must be within the lease.")
        outstanding = rent_repo.list_open_payer_balances((charge.id,), organization_id=org.id).get(share.id, Decimal(0))
        verified_paid = verified_rent_paid(
            ledger_repo, org_id=org.id, building_id=apt.building_id, apartment_id=apt.id,
            lease_id=charge.lease_id, currency=charge.currency, share_ids={share.id},
        ).get(share.id, Decimal(0))
        credits_paid = rent_repo.list_applied_rent_credit((charge.id,), organization_id=org.id).get(share.id, Decimal(0))
        if not 0 < amount <= outstanding - verified_paid - credits_paid:
            raise ExpenseValidationError("Expense amount must be positive and within the payer's open rent balance.")

        expense = expense_service.create_expense(
            actor, building_uuid=building.public_uuid, apartment_uuid=apt.public_uuid, title=title,
            billing_year=payment_date.year, billing_month=payment_date.month, bill_date=payment_date,
            amount_base=amount, currency=charge.currency, payer_responsibility="owner",
            collection_mode="standalone", silo="ownership",
            beneficiary_unit_owner_uuid=beneficiary.public_uuid, ip_address=ip_address,
        )
        payment = expense_service.record_provider_payment(
            actor, expense.bill.public_uuid, payment_date=payment_date, amount=amount,
            funding_source="third_party", payer_name=payer.payer_name, payment_method="other",
            idempotency_key=key, credit_relationship=relationship, ip_address=ip_address,
        )
        assert payment.credit_source_uuid is not None
        credit_service.apply_credit(
            actor, credit_source_uuid=payment.credit_source_uuid, target_type="rent_charge_payer",
            target_uuid=share.public_uuid, amount=amount, effective_date=payment_date,
            idempotency_key=key, ip_address=ip_address,
        )
        return expense.bill.public_uuid
