"""Pure calculation, valuation, and error types for ``OilService`` (zero framework imports)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Any

from app.domain.building import (
    AllocationProfileRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilPurchaseAllocationRecord,
    OilPurchaseRecord,
    OilTankBalanceRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import ExpenseAllocationRecord, ExpenseBillRecord
from app.engines._common import (
    EngineValidationError,
    allocate_with_largest_remainder,
    quantize_money,
    to_decimal,
)
from app.engines.allocation_engine import (
    ApartmentAllocationLine,
    ApartmentOccupancy,
    allocate_expense,
    resolve_apartment_occupancy,
)
from app.engines.inventory_settlement_engine import (
    calculate_oil_purchase_fields,
    convert_tank_cm_to_liters,
    valuate_oil_inventory,
)
from app.engines.split_ledger_engine import build_expense_allocations
from app.repositories.interfaces import LedgerRepositoryPort
from app.services._property_helpers import UNSET

ZERO_MONEY = Decimal("0.00")


class OilError(Exception):
    """Base application error for heating-oil purchases and tank balances."""

    http_status: int = 400
    error_key: str = "errors.oil_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class OilValidationError(OilError):
    """Raised when oil purchase or tank balance inputs violate domain rules (HTTP 422)."""

    http_status: int = 422
    error_key: str = "errors.oil_validation_failed"


class OilConflictError(OilError):
    """Raised when an oil purchase cannot be modified/deleted due to verified payments (HTTP 409)."""

    http_status: int = 409
    error_key: str = "errors.oil_conflict"


@dataclass(frozen=True, slots=True)
class OilPurchaseView:
    """OilPurchase projection with parent building public UUID and historical allocations."""

    purchase: OilPurchaseRecord
    building_uuid: str
    allocations: tuple[OilPurchaseAllocationRecord, ...] = ()
    before_balance: OilTankBalanceRecord | None = None
    after_balance: OilTankBalanceRecord | None = None


@dataclass(frozen=True, slots=True)
class OilTankBalanceView:
    """OilTankBalance projection with parent building public UUID."""

    balance: OilTankBalanceRecord
    building_uuid: str
    source_purchase_uuid: str | None = None


def purchase_level_measured_at(purchase_date: date, measurement_type: str) -> datetime:
    """Return canonical UTC timestamp for purchase-linked tank measurements."""
    t = time(0, 0) if measurement_type == "purchase_before" else time(0, 1)
    return datetime.combine(purchase_date, t, tzinfo=timezone.utc)


def resolve_purchase_level_action(
    cm_arg: Any,
    liters_arg: Any,
    *,
    is_create: bool,
) -> tuple[str, Any, Any]:
    """Classify a level pair into ``'keep' | 'delete' | 'upsert'``."""
    if is_create:
        cm_val = None if cm_arg is UNSET else cm_arg
        lit_val = None if liters_arg is UNSET else liters_arg
        if cm_val is None and lit_val is None:
            return "keep", None, None
        return "upsert", cm_val, lit_val

    if cm_arg is UNSET and liters_arg is UNSET:
        return "keep", None, None
    cm_has_val = cm_arg is not UNSET and cm_arg is not None
    lit_has_val = liters_arg is not UNSET and liters_arg is not None
    if cm_has_val or lit_has_val:
        return (
            "upsert",
            None if cm_arg is UNSET else cm_arg,
            None if liters_arg is UNSET else liters_arg,
        )
    return "delete", None, None


def _building_explicit_liters_per_cm(bld: BuildingRecord) -> Decimal | None:
    if bld.oil_cm_to_liters is not None and bld.oil_cm_to_liters > 0:
        return to_decimal(bld.oil_cm_to_liters, field_name="oil_cm_to_liters")
    if (
        bld.oil_tank_length_cm is not None
        and bld.oil_tank_width_cm is not None
        and bld.oil_tank_length_cm > 0
        and bld.oil_tank_width_cm > 0
    ):
        length = to_decimal(bld.oil_tank_length_cm, field_name="oil_tank_length_cm")
        width = to_decimal(bld.oil_tank_width_cm, field_name="oil_tank_width_cm")
        return (length * width) / Decimal("1000")
    return None


def clean_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def resolve_updated_purchase_amounts(
    existing: OilPurchaseRecord,
    *,
    liters: Any,
    price_per_liter: Any,
    total_cost: Any,
) -> tuple[Decimal, Decimal, Decimal]:
    """Recalculate purchase (liters, price_per_liter, total_cost) on partial update."""
    provided_numeric = [
        name
        for name, val in (("liters", liters), ("price_per_liter", price_per_liter), ("total_cost", total_cost))
        if val is not UNSET and val is not None
    ]
    if not provided_numeric:
        return existing.liters, existing.price_per_liter, existing.total_cost

    l_arg = liters if liters is not UNSET else None
    p_arg = price_per_liter if price_per_liter is not UNSET else None
    t_arg = total_cost if total_cost is not UNSET else None
    if len(provided_numeric) == 1:
        if "liters" in provided_numeric:
            p_arg = existing.price_per_liter
        else:
            l_arg = existing.liters
    calc = calculate_oil_purchase_fields(liters=l_arg, price_per_liter=p_arg, total_cost=t_arg)
    return calc.liters, calc.price_per_liter, calc.total_cost


def compute_tank_balance_metrics(
    *,
    bld: BuildingRecord,
    config: Any,
    purchases: list[OilPurchaseRecord],
    height_cm: Decimal | int | str | float | None,
    liters: Decimal | int | str | float | None,
    allow_reverse_cm: bool = False,
) -> tuple[Decimal | None, Decimal, Decimal | None, Decimal, int | None]:
    """Convert tank ``cm <-> liters`` (if configured) and compute FIFO inventory valuation."""
    if height_cm is None and liters is None:
        raise EngineValidationError("Either 'height_cm' or 'liters' must be provided.")

    level_cm_val: Decimal | None = None
    if height_cm is not None:
        conv = convert_tank_cm_to_liters(height_cm, building=bld, config=config)
        level_cm_val = conv.level_cm
        effective_liters = conv.liters
    else:
        effective_liters = ZERO_MONEY

    if liters is not None:
        liters_dec = quantize_money(to_decimal(liters, field_name="liters"), decimals=2)
        if liters_dec < 0:
            raise EngineValidationError("liters must be non-negative.")
        effective_liters = liters_dec
        if allow_reverse_cm and level_cm_val is None:
            factor = _building_explicit_liters_per_cm(bld)
            if factor is not None and factor > 0:
                level_cm_val = quantize_money(effective_liters / factor, decimals=2)

    unit_price: Decimal | None = None
    estimated_value = ZERO_MONEY
    ref_purchase_id: int | None = None
    if effective_liters > 0 and purchases:
        total_purchased = sum((p.liters for p in purchases), Decimal("0"))
        if effective_liters <= total_purchased:
            val_res = valuate_oil_inventory(
                effective_liters, purchases, method="fifo", building=bld, config=config
            )
            unit_price = val_res.effective_unit_price
            estimated_value = val_res.estimated_value
            ref_purchase_id = val_res.reference_purchase_id
    return level_cm_val, effective_liters, unit_price, estimated_value, ref_purchase_id


def purchase_audit_snapshot(rec: OilPurchaseRecord, *, building_uuid: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "purchase_date": rec.purchase_date.isoformat(),
        "liters": str(rec.liters),
        "price_per_liter": str(rec.price_per_liter),
        "total_cost": str(rec.total_cost),
    }
    if building_uuid is not None:
        data["building_uuid"] = building_uuid
    return data


def balance_audit_snapshot(
    rec: OilTankBalanceRecord,
    *,
    building_uuid: str | None = None,
    source_purchase_uuid: str | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "measurement_date": rec.measured_at.date().isoformat(),
        "measurement_type": rec.measurement_type,
        "level_cm": str(rec.level_cm) if rec.level_cm is not None else None,
        "liters": str(rec.liters),
        "estimated_value": str(rec.estimated_value),
    }
    if building_uuid is not None:
        data["building_uuid"] = building_uuid
    if source_purchase_uuid is not None:
        data["source_purchase_uuid"] = source_purchase_uuid
    return data


@dataclass(frozen=True, slots=True)
class OilDistributionLine:
    """Computed per-apartment allocation line for a heating-oil purchase."""

    apartment: ApartmentRecord
    allocation_line: ApartmentAllocationLine
    occupancy: ApartmentOccupancy
    allocated_liters: Decimal


def select_default_oil_profile(
    profiles: Sequence[AllocationProfileRecord],
) -> AllocationProfileRecord | None:
    """Select the active heating profile, falling back to default or first profile."""
    heating = [p for p in profiles if p.code == "heating"]
    if heating:
        for p in heating:
            if p.is_default:
                return p
        return heating[0]
    for p in profiles:
        if p.is_default:
            return p
    return profiles[0] if profiles else None


def compute_oil_purchase_distribution(
    *,
    apartments: Sequence[ApartmentRecord],
    leases: Sequence[LeaseRecord],
    purchase_date: date,
    liters: Decimal,
    total_cost: Decimal,
    profile: AllocationProfileRecord | None,
    custom_weights: Mapping[str, Decimal | int | str | float] | None,
) -> list[OilDistributionLine]:
    """Compute per-apartment cost and liter shares for an oil purchase."""
    if not apartments:
        return []
    apt_by_id = {apt.id: apt for apt in apartments if apt.id is not None}
    apt_by_uuid = {apt.public_uuid: apt for apt in apartments if apt.id is not None}

    weights_by_id: dict[int, Decimal] | None = None
    if custom_weights is not None:
        weights_by_id = {}
        for apt_uuid, raw_weight in custom_weights.items():
            apt = apt_by_uuid.get(str(apt_uuid).strip().lower())
            if apt is None or apt.id is None:
                raise OilValidationError(f"Unknown apartment_uuid in custom_weights: {apt_uuid!r}")
            w = to_decimal(raw_weight, field_name=f"custom_weights[{apt_uuid}]")
            if w < 0:
                raise OilValidationError("Custom weights must be non-negative.")
            weights_by_id[apt.id] = w

    occupancies = resolve_apartment_occupancy(apartments, leases, purchase_date.year, purchase_date.month)
    if weights_by_id is not None:
        alloc_res = allocate_expense(
            total_cost, apartments, occupancies, allocation_method="per_mill", custom_weights=weights_by_id
        )
    elif profile is not None:
        alloc_res = allocate_expense(total_cost, apartments, occupancies, profile=profile)
    else:
        alloc_res = allocate_expense(total_cost, apartments, occupancies, allocation_method="equal")

    liter_shares = allocate_with_largest_remainder(
        quantize_money(liters, decimals=2),
        [line.effective_share_pct for line in alloc_res.lines],
        decimals=2,
    )
    return [
        OilDistributionLine(
            apartment=apt_by_id[line.apartment_id],
            allocation_line=line,
            occupancy=occupancies[line.apartment_id],
            allocated_liters=apt_liters,
        )
        for line, apt_liters in zip(alloc_res.lines, liter_shares)
    ]


def build_oil_bill_record(
    *,
    org_id: int,
    bld: BuildingRecord,
    dist: OilDistributionLine,
    purchase_date: date,
    existing_bill: ExpenseBillRecord | None = None,
) -> ExpenseBillRecord:
    """Build or update an ``ExpenseBillRecord`` (``origin_type='oil_purchase'``) for an apartment."""
    assert bld.id is not None and dist.apartment.id is not None
    occ = dist.occupancy
    is_tenant = occ.is_open and occ.active_lease is not None
    lease_id = occ.active_lease.id if is_tenant and occ.active_lease is not None else None
    resp = "tenant" if is_tenant else "owner"
    amount = dist.allocation_line.total_charge
    title = f"Heating oil ({purchase_date.isoformat()})"

    if existing_bill is not None:
        return ExpenseBillRecord(
            id=existing_bill.id,
            public_uuid=existing_bill.public_uuid,
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=dist.apartment.id,
            lease_id=lease_id,
            common_charge_statement_id=None,
            allocation_profile_id=None,
            title=title,
            payer_responsibility=resp,
            collection_mode="standalone",
            status="issued",
            issued_at=existing_bill.issued_at,
            silo="building",
            beneficiary_type="building",
            beneficiary_unit_owner_id=None,
            billing_year=purchase_date.year,
            billing_month=purchase_date.month,
            bill_date=purchase_date,
            due_date=existing_bill.due_date,
            reminder_start_date=existing_bill.reminder_start_date,
            provider_name=existing_bill.provider_name,
            provider_paid_date=existing_bill.provider_paid_date,
            receipt_document_path=existing_bill.receipt_document_path,
            currency_original=bld.base_currency,
            amount_original=amount,
            exchange_rate_to_base=Decimal("1.0000"),
            base_currency=bld.base_currency,
            amount_base=amount,
            notes=existing_bill.notes,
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
        apartment_id=dist.apartment.id,
        lease_id=lease_id,
        title=title,
        payer_responsibility=resp,
        collection_mode="standalone",
        status="issued",
        silo="building",
        beneficiary_type="building",
        beneficiary_unit_owner_id=None,
        billing_year=purchase_date.year,
        billing_month=purchase_date.month,
        bill_date=purchase_date,
        currency_original=bld.base_currency,
        amount_original=amount,
        exchange_rate_to_base=Decimal("1.0000"),
        base_currency=bld.base_currency,
        amount_base=amount,
        verification_status="verified",
        entry_direction="charge",
        origin_type="oil_purchase",
        manual_override=False,
    )


def build_oil_expense_allocations(
    *,
    bill: ExpenseBillRecord,
    dist: OilDistributionLine,
    lease_payers: Sequence[LeasePayerRecord],
    unit_owners: Sequence[UnitOwnerRecord],
    purchase_date: date,
) -> tuple[ExpenseAllocationRecord, ...]:
    """Build per-payer ``ExpenseAllocationRecord`` rows for an oil purchase bill."""
    assert bill.id is not None and dist.apartment.id is not None
    occ = dist.occupancy
    if occ.is_open and occ.active_lease is not None:
        return build_expense_allocations(
            bill,
            lease=occ.active_lease,
            lease_payers=lease_payers,
            apartment_id=dist.apartment.id,
            on_date=purchase_date,
            charge_category="oil",
        )
    try:
        return build_expense_allocations(
            bill,
            unit_owners=unit_owners,
            apartment_id=dist.apartment.id,
            on_date=purchase_date,
            charge_category="oil",
        )
    except EngineValidationError:
        return (
            ExpenseAllocationRecord(
                organization_id=bill.organization_id,
                building_id=bill.building_id,
                expense_bill_id=bill.id,
                apartment_id=dist.apartment.id,
                lease_id=None,
                lease_payer_id=None,
                unit_owner_id=None,
                payer_responsibility="owner",
                payer_name=dist.apartment.name,
                share_pct=Decimal("100.0000"),
                currency=bill.base_currency,
                amount_due=bill.amount_base,
                amount_paid=ZERO_MONEY,
                status="paid" if bill.amount_base == ZERO_MONEY else "unpaid",
                due_date=bill.due_date,
                collection_mode="standalone",
                beneficiary_type="building",
                beneficiary_unit_owner_id=None,
                common_charge_assessment_id=None,
            ),
        )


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

