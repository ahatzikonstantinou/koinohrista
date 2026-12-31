"""Validate and resolve the target of an expense bill."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal, InvalidOperation

from app.domain.building import ApartmentRecord
from app.domain.ledger import ExpenseBillRecord
from app.engines._common import quantize_money
from app.iam.interfaces import SiloAccessDeniedError
from app.repositories.interfaces import BuildingRepositoryPort
from app.services._expense_files import ExpenseValidationError
from app.services._property_auth import normalize_uuid_or_404


def resolve_expense_beneficiary(
    building_repo: BuildingRepositoryPort, *, org_id: int, apartment: ApartmentRecord | None,
    resolved_silo: str, beneficiary_unit_owner_uuid: str | None = None,
) -> tuple[str, int | None]:
    if resolved_silo == "building":
        return "building", None
    if apartment is None or apartment.id is None:
        raise ExpenseValidationError("Ownership-silo expenses require an apartment_uuid.")
    owners = building_repo.list_unit_owners_for_apartment(apartment.id, organization_id=org_id, active_only=True)
    if beneficiary_unit_owner_uuid is not None:
        target_uuid = normalize_uuid_or_404(beneficiary_unit_owner_uuid)
        match = next((o for o in owners if o.public_uuid == target_uuid and o.id is not None), None)
        if match is None:
            raise SiloAccessDeniedError("Target not found.")
        return "unit_owner", match.id
    preferred = next((o for o in owners if o.id is not None and o.ownership_type in ("full_ownership", "usufruct")), None)
    chosen = preferred or next((o for o in owners if o.id is not None), None)
    if chosen is None:
        raise ExpenseValidationError("Ownership-silo expense requires an active unit owner on the apartment.")
    return "unit_owner", chosen.id


def validate_manual_amounts(
    amounts: Mapping[str, str | Decimal] | None, *, apartments: Iterable[ApartmentRecord],
    mode: str, silo: str, has_target: bool, total: Decimal, currency: str,
) -> dict[str, str] | None:
    if amounts is None:
        return None
    if mode != "standalone" or silo != "building" or has_target:
        raise ExpenseValidationError("Manual allocation requires a standalone building expense without another target.")
    if not 2 <= len(amounts) <= 50:
        raise ExpenseValidationError("Manual allocation requires 2 to 50 distinct apartments.")
    allowed = {apt.public_uuid for apt in apartments}
    if amounts.keys() - allowed:
        raise ExpenseValidationError("Manual allocation contains an apartment outside the building.")
    try:
        parsed = {uuid: Decimal(value) for uuid, value in amounts.items()}
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ExpenseValidationError("Invalid manual allocation amount.") from exc
    if any(not value.is_finite() or value <= 0 or value != quantize_money(value, currency=currency)
           for value in parsed.values()):
        raise ExpenseValidationError("Apartment amounts must be positive and match the currency precision.")
    if sum(parsed.values(), Decimal(0)) != total:
        raise ExpenseValidationError("Apartment amounts must add up to the expense total.")
    return {uuid: format(value, "f") for uuid, value in parsed.items()}


def resolve_manual_bill_amounts(
    bill: ExpenseBillRecord, building_repo: BuildingRepositoryPort, org_id: int,
) -> dict[int, Decimal]:
    apartments = building_repo.list_apartments_for_building(bill.building_id, organization_id=org_id, active_only=False)
    amounts = validate_manual_amounts(
        bill.manual_amounts, apartments=apartments, mode=bill.collection_mode, silo=bill.silo,
        has_target=bill.apartment_id is not None or bill.allocation_profile_id is not None,
        total=bill.amount_base, currency=bill.base_currency,
    )
    assert amounts is not None
    return {apt.id: Decimal(amounts[apt.public_uuid]) for apt in apartments
            if apt.id is not None and apt.public_uuid in amounts}
