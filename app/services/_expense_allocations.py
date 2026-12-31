"""Per-payer ExpenseAllocation sync, oil-bill manual_override guards & view enrichment.

Zero SQLAlchemy, zero FastAPI, zero Starlette, and zero Pydantic imports.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

from app.services._expense_manual import resolve_manual_bill_amounts
from app.domain.building import (
    AllocationProfileRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import ExpenseAllocationRecord, ExpenseBillRecord
from app.engines._common import EngineValidationError, currency_minor_units, quantize_money
from app.engines._split_ledger_payers import (
    convert_currency_to_base,
    resolve_multi_unit_payer_shares,
    select_period_lease,
)
from app.engines.allocation_engine import allocate_expense, resolve_apartment_occupancy
from app.engines.split_ledger_engine import build_expense_allocations
from app.iam.interfaces import SiloAccessDeniedError
from app.iam.policy_engine import DataSilo
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.services._expense_files import (
    ExpenseConflictError,
    ExpenseValidationError,
    ExpenseView,
    clean_optional_str,
    clean_required_str,
    parse_positive_money,
)
from app.services._property_auth import normalize_uuid_or_404
from app.services._property_helpers import UNSET

_ZERO_MONEY = Decimal("0.00")
OIL_ORIGIN_TYPES: frozenset[str] = frozenset({"oil_purchase", "oil_move_in", "oil_move_out"})
DESYNC_WARNING = "manual_override_desynced"


def _derive_allocation_status(amount_due: Decimal, amount_paid: Decimal, currency: str) -> str:
    zero = quantize_money(0, currency=currency)
    due = quantize_money(amount_due, currency=currency)
    paid = quantize_money(amount_paid, currency=currency)
    if due == zero or paid >= due:
        return "paid"
    if paid > zero:
        return "partially_paid"
    return "unpaid"


def _allocation_key(rec: ExpenseAllocationRecord) -> tuple[Any, ...]:
    if rec.lease_payer_id is not None:
        return (rec.apartment_id, "lease_payer", rec.lease_payer_id)
    if rec.unit_owner_id is not None:
        return (rec.apartment_id, "unit_owner", rec.unit_owner_id)
    return (rec.apartment_id, "unassigned", rec.payer_responsibility, rec.lease_id)


def resolve_bill_lease(
    *,
    building_repo: BuildingRepositoryPort,
    org_id: int,
    apartment: ApartmentRecord,
    payer_responsibility: str,
    bill_date: date | None,
    billing_year: int,
    billing_month: int,
    lease_uuid: str | None = None,
) -> LeaseRecord | None:
    """Resolve explicit or active-on-bill-date lease for a tracked specific_bill."""
    assert apartment.id is not None
    if lease_uuid is not None:
        if payer_responsibility == "owner":
            raise ExpenseValidationError("Owner-responsibility bills cannot specify a lease_uuid.")
        lease = building_repo.get_lease_by_uuid(normalize_uuid_or_404(lease_uuid), organization_id=org_id)
        if lease is None or lease.id is None or lease.apartment_id != apartment.id:
            raise SiloAccessDeniedError("Target not found.")
        return lease

    if payer_responsibility not in ("tenant", "shared"):
        return None
    ref_date = bill_date or date(billing_year, billing_month, 1)
    leases = building_repo.list_leases_for_apartment(apartment.id, organization_id=org_id)
    try:
        return select_period_lease(leases, apartment.id, ref_date)
    except EngineValidationError as exc:
        raise ExpenseValidationError("Multiple leases cover the bill date; specify lease_uuid.") from exc


def guard_advance_link(ledger_repo: LedgerRepositoryPort, bill: ExpenseBillRecord) -> None:
    """Only advance settlement may issue the reserved expense or write its net shares."""
    assert bill.id is not None
    fresh = ledger_repo.lock_expense_bill(bill.id, organization_id=bill.organization_id)
    if fresh != bill:
        raise ExpenseConflictError("Expense changed. Reload before continuing.")
    if ledger_repo.expense_has_advance(bill.id, organization_id=bill.organization_id):
        raise ExpenseConflictError("Manage this expense through its linked advance.",
                                   error_key="finance_v2.advance_linked_expense")


def guard_oil_bill_immutable(bill: ExpenseBillRecord, *, action: str) -> None:
    """Prevent deleting or splitting linked oil expense bills directly."""
    if bill.origin_type in OIL_ORIGIN_TYPES:
        raise ExpenseConflictError(
            f"Cannot {action} a linked oil expense bill ({bill.origin_type}) directly; "
            "modify or void the oil purchase or tank settlement instead."
        )


def guard_and_propagate_oil_update(
    *,
    building_repo: BuildingRepositoryPort,
    org_id: int,
    bill: ExpenseBillRecord,
    manual_override_arg: bool | object,
    core_fields_changed: bool,
) -> bool:
    """Enforce ``manual_override=True`` on direct edits to linked oil bills and propagate desync flag."""
    if bill.origin_type not in OIL_ORIGIN_TYPES:
        return bill.manual_override if manual_override_arg is UNSET else bool(manual_override_arg)

    if manual_override_arg is not UNSET and not isinstance(manual_override_arg, bool):
        raise ExpenseValidationError("manual_override must be a boolean.")

    explicit_override = manual_override_arg is True
    if core_fields_changed and not explicit_override and not bill.manual_override:
        raise ExpenseConflictError(
            "Linked oil expense bill requires manual_override=True to edit directly; "
            "edit the oil purchase or oil tank settlement instead."
        )

    effective_override = bool(bill.manual_override or explicit_override)
    if effective_override and bill.id is not None:
        for settlement in building_repo.list_oil_tank_settlements(
            organization_id=org_id, expense_bill_ids=[bill.id]
        ):
            if not settlement.manual_override:
                building_repo.update_oil_tank_settlement(
                    replace(settlement, manual_override=True), organization_id=org_id
                )
    return effective_override


def _compute_share_pct(amount: Decimal, bill_total: Decimal, zero: Decimal) -> Decimal:
    if bill_total <= zero:
        return Decimal("0.0000")
    raw = quantize_money((amount / bill_total) * Decimal("100"), decimals=4)
    return max(Decimal("0.0000"), min(Decimal("100.0000"), raw))


def _resolve_multi_unit_standalone_allocations(
    *,
    building_repo: BuildingRepositoryPort,
    org_id: int,
    bill: ExpenseBillRecord,
    ref_date: date,
    amount_by_apartment: Mapping[int, Decimal] | None,
    owner_share_pct: Decimal | int | str,
    fallback_closed_to_owner: bool,
) -> tuple[ExpenseAllocationRecord, ...]:
    """Resolve standalone ``ExpenseAllocationRecord`` splits across multiple units (profile or snapshots)."""
    assert bill.id is not None
    currency = bill.base_currency.strip().upper()
    decimals = currency_minor_units(currency)
    zero = quantize_money(0, decimals=decimals)
    raw_base = quantize_money(bill.amount_base, decimals=decimals)
    if raw_base == zero and bill.amount_original is not None:
        bill_total = convert_currency_to_base(
            bill.amount_original, bill.exchange_rate_to_base, base_currency=currency
        )
    else:
        bill_total = raw_base
    category = "oil" if bill.origin_type in OIL_ORIGIN_TYPES else "specific_bill"

    apartments = building_repo.list_apartments_for_building(
        bill.building_id, organization_id=org_id, active_only=False
    )
    apt_by_id = {a.id: a for a in apartments if a.id is not None}
    snapshot_id_by_apt: dict[int, int | None] = {}
    leases_cache: dict[int, list[LeaseRecord]] = {}
    buckets: list[tuple[str, dict[int, Decimal]]] = []

    if amount_by_apartment is not None:
        invalid_ids = [aid for aid in amount_by_apartment if aid not in apt_by_id]
        if invalid_ids:
            raise ExpenseValidationError(
                f"Standalone allocation references apartments outside building {bill.building_id}: {invalid_ids}."
            )
        quantized_map = {
            aid: quantize_money(amt, decimals=decimals) for aid, amt in amount_by_apartment.items()
        }
        negative_ids = [aid for aid, amt in quantized_map.items() if amt < zero]
        if negative_ids:
            raise ExpenseValidationError(
                f"Standalone allocation amounts must not be negative for apartments {negative_ids}."
            )
        if sum(quantized_map.values(), zero) != bill_total:
            raise ExpenseValidationError(
                f"Standalone allocation total ({sum(quantized_map.values(), zero)}) must equal bill amount ({bill_total})."
            )
        buckets.append((bill.payer_responsibility, quantized_map))
    else:
        snapshots = building_repo.list_meter_readings_for_building(
            bill.building_id, organization_id=org_id, expense_bill_id=bill.id
        )
        if snapshots:
            snap_amounts: dict[int, Decimal] = {}
            for snap in sorted(snapshots, key=lambda s: (s.apartment_id, s.id or 0)):
                if snap.allocated_amount is None:
                    continue
                if snap.apartment_id not in apt_by_id:
                    raise ExpenseValidationError(
                        f"Meter snapshot references apartment {snap.apartment_id} outside building {bill.building_id}."
                    )
                snap_amt = quantize_money(snap.allocated_amount, decimals=decimals)
                if snap_amt < zero:
                    raise ExpenseValidationError(
                        f"Meter snapshot allocated_amount must not be negative for apartment {snap.apartment_id}."
                    )
                if snap.apartment_id in snap_amounts:
                    snap_amounts[snap.apartment_id] += snap_amt
                    snapshot_id_by_apt[snap.apartment_id] = None
                else:
                    snap_amounts[snap.apartment_id] = snap_amt
                    snapshot_id_by_apt[snap.apartment_id] = snap.id
            if not snap_amounts:
                return ()
            if sum(snap_amounts.values(), zero) != bill_total:
                raise ExpenseValidationError(
                    f"Meter snapshot allocation total ({sum(snap_amounts.values(), zero)}) must equal bill amount ({bill_total})."
                )
            buckets.append((bill.payer_responsibility, snap_amounts))
        elif bill.allocation_profile_id is not None:
            profiles = building_repo.list_allocation_profiles_for_building(
                bill.building_id, organization_id=org_id
            )
            profile = next((p for p in profiles if p.id == bill.allocation_profile_id), None)
            if profile is None:
                raise ExpenseValidationError(
                    f"Allocation profile {bill.allocation_profile_id} not found for building {bill.building_id}."
                )
            if profile.allocation_method == "submeter":
                raise ExpenseValidationError(
                    "Submeter standalone bill requires frozen meter reading snapshots before generating allocations."
                )
            active_apts = [a for a in apartments if a.is_active and a.id is not None]
            occupancy_periods = building_repo.list_occupancy_periods_for_building(
                bill.building_id, organization_id=org_id
            )
            occupancies = resolve_apartment_occupancy(
                active_apts, occupancy_periods, ref_date.year, ref_date.month
            )
            alloc_res = allocate_expense(
                bill_total,
                active_apts,
                occupancies,
                profile=profile,
                apply_closed_unit_rule=False if bill.payer_responsibility == "owner" else None,
            )
            if bill.payer_responsibility == "tenant":
                tenant_map = {ln.apartment_id: ln.tenant_charge for ln in alloc_res.lines if ln.tenant_charge > zero}
                owner_map = {ln.apartment_id: ln.owner_charge for ln in alloc_res.lines if ln.owner_charge > zero}
                if tenant_map:
                    buckets.append(("tenant", tenant_map))
                if owner_map:
                    buckets.append(("owner", owner_map))
            else:
                buckets.append(
                    (bill.payer_responsibility, {ln.apartment_id: ln.total_charge for ln in alloc_res.lines if ln.total_charge > zero})
                )
        else:
            return ()

    needed_apt_ids = sorted({aid for _, mapping in buckets for aid in mapping})
    if not needed_apt_ids:
        return ()

    owners: list[UnitOwnerRecord] = []
    leases_by_apt: dict[int, LeaseRecord] = {}
    payers_by_lease: dict[int, list[LeasePayerRecord]] = {}
    need_owners = any(
        resp in ("owner", "shared") or (resp == "tenant" and fallback_closed_to_owner)
        for resp, _ in buckets
    )
    need_leases = any(resp in ("tenant", "shared") for resp, _ in buckets)

    for apt_id in needed_apt_ids:
        if need_leases:
            apt_leases = leases_cache.get(apt_id)
            if apt_leases is None:
                apt_leases = list(building_repo.list_leases_for_apartment(apt_id, organization_id=org_id))
                leases_cache[apt_id] = apt_leases
            lease = select_period_lease(apt_leases, apt_id, ref_date)
            if lease is not None:
                leases_by_apt[apt_id] = lease
                if lease.id is not None:
                    payers_by_lease[lease.id] = building_repo.list_lease_payers(
                        lease.id, organization_id=org_id, active_only=False
                    )
        apt_needs_owner = any(
            (resp in ("owner", "shared") or (resp == "tenant" and fallback_closed_to_owner and apt_id not in leases_by_apt))
            and apt_id in mapping
            for resp, mapping in buckets
        )
        if need_owners and apt_needs_owner:
            owners.extend(
                building_repo.list_unit_owners_for_apartment(
                    apt_id, organization_id=org_id, active_only=False, on_date=ref_date
                )
            )

    records: list[ExpenseAllocationRecord] = []
    for resp, mapping in buckets:
        shares = resolve_multi_unit_payer_shares(
            mapping,
            payer_responsibility=resp,
            on_date=ref_date,
            currency=currency,
            unit_owners=owners,
            leases_by_apartment=leases_by_apt,
            lease_payers_by_lease=payers_by_lease,
            base_due_date=bill.due_date,
            owner_share_pct=owner_share_pct,
            fallback_closed_to_owner=fallback_closed_to_owner,
            charge_category=category,
        )
        for share in shares:
            records.append(
                ExpenseAllocationRecord(
                    organization_id=org_id,
                    building_id=bill.building_id,
                    expense_bill_id=bill.id,
                    apartment_id=share.apartment_id,
                    lease_id=share.lease_id,
                    lease_payer_id=share.lease_payer_id,
                    unit_owner_id=share.unit_owner_id,
                    payer_responsibility=share.payer_responsibility,
                    payer_name=share.payer_name,
                    share_pct=_compute_share_pct(share.amount_due, bill_total, zero),
                    currency=currency,
                    amount_due=share.amount_due,
                    amount_paid=zero,
                    status="paid" if share.amount_due == zero else "unpaid",
                    due_date=share.due_date,
                    collection_mode="standalone",
                    beneficiary_type=bill.beneficiary_type,
                    beneficiary_unit_owner_id=bill.beneficiary_unit_owner_id,
                    meter_reading_snapshot_id=snapshot_id_by_apt.get(share.apartment_id),
                )
            )
    return tuple(records)


def sync_bill_expense_allocations(
    *,
    ledger_repo: LedgerRepositoryPort,
    building_repo: BuildingRepositoryPort,
    org_id: int,
    bill: ExpenseBillRecord,
    explicit_lease_requested: bool = False,
    amount_by_apartment: Mapping[int, Decimal] | None = None,
    owner_share_pct: Decimal | int | str = Decimal("50"),
    fallback_closed_to_owner: bool = False,
) -> tuple[ExpenseAllocationRecord, ...]:
    """Create or synchronize ``ExpenseAllocationRecord`` splits for a standalone expense bill."""
    if bill.collection_mode != "standalone" or bill.status == "void" or bill.id is None:
        return ()

    ref_date = bill.bill_date or date(bill.billing_year, bill.billing_month, 1)
    existing = ledger_repo.list_expense_allocations(organization_id=org_id, expense_bill_id=bill.id)
    if bill.manual_amounts is not None:
        amount_by_apartment = resolve_manual_bill_amounts(bill, building_repo, org_id)
    try:
        if bill.apartment_id is None or amount_by_apartment is not None:
            new_allocs = _resolve_multi_unit_standalone_allocations(
                building_repo=building_repo,
                org_id=org_id,
                bill=bill,
                ref_date=ref_date,
                amount_by_apartment=amount_by_apartment,
                owner_share_pct=owner_share_pct,
                fallback_closed_to_owner=fallback_closed_to_owner,
            )
        else:
            lease = (
                building_repo.get_lease_by_id(bill.lease_id, organization_id=org_id)
                if bill.lease_id is not None
                else None
            )
            lease_payers = (
                building_repo.list_lease_payers(lease.id, organization_id=org_id, active_only=False)
                if lease is not None and lease.id is not None
                else ()
            )
            unit_owners = (
                building_repo.list_unit_owners_for_apartment(
                    bill.apartment_id, organization_id=org_id, active_only=False, on_date=ref_date
                )
                if bill.payer_responsibility in ("owner", "shared")
                else ()
            )
            raw_allocs = build_expense_allocations(
                bill,
                expense_bill_id=bill.id,
                unit_owners=unit_owners,
                lease=lease,
                lease_payers=lease_payers,
                apartment_id=bill.apartment_id,
                on_date=ref_date,
                owner_share_pct=owner_share_pct,
                fallback_closed_to_owner=fallback_closed_to_owner,
            )
            new_allocs = tuple(
                replace(
                    ea,
                    building_id=bill.building_id,
                    collection_mode="standalone",
                    beneficiary_type=bill.beneficiary_type,
                    beneficiary_unit_owner_id=bill.beneficiary_unit_owner_id,
                )
                for ea in raw_allocs
            )
    except EngineValidationError as exc:
        if explicit_lease_requested or bill.apartment_id is None or amount_by_apartment is not None:
            raise ExpenseValidationError(str(exc)) from exc
        if existing:
            raise ExpenseConflictError(str(exc)) from exc
        return ()

    existing_by_key = {_allocation_key(ea): ea for ea in existing}
    incoming_by_key = {_allocation_key(na): na for na in new_allocs}

    for key, old_ea in existing_by_key.items():
        if key not in incoming_by_key and old_ea.amount_paid > _ZERO_MONEY:
            raise ExpenseConflictError(
                "Cannot remove an expense allocation that already has paid or offset amounts."
            )
        if key in incoming_by_key and incoming_by_key[key].amount_due < old_ea.amount_paid:
            raise ExpenseConflictError(
                "Cannot reduce expense allocation amount_due below already-paid amount."
            )

    try:
        saved = ledger_repo.replace_expense_allocations_for_bill(
            bill.id, new_allocs, organization_id=org_id
        )
    except ValueError as exc:
        raise ExpenseConflictError(str(exc)) from exc

    final_rows: list[ExpenseAllocationRecord] = []
    for row in saved or ():
        old_ea = existing_by_key.get(_allocation_key(row))
        if old_ea is not None and old_ea.amount_paid > row.amount_paid:
            new_status = _derive_allocation_status(row.amount_due, old_ea.amount_paid, row.currency)
            updated = ledger_repo.update_expense_allocation_settlement(
                row.public_uuid,
                amount_paid=old_ea.amount_paid,
                status=new_status,
                organization_id=org_id,
            )
            final_rows.append(updated if updated is not None else row)
        else:
            final_rows.append(row)
    return tuple(final_rows)


def check_bill_delete_allowed(
    *,
    ledger_repo: LedgerRepositoryPort,
    org_id: int,
    bill: ExpenseBillRecord,
    building_repo: BuildingRepositoryPort | None = None,
) -> None:
    """Reject deleting a bill linked to an oil purchase, payment allocations, or settled allocations."""
    assert bill.id is not None
    if building_repo is not None and building_repo.get_oil_purchase_by_expense_bill_id(bill.id, organization_id=org_id) is not None:
        raise ExpenseConflictError(
            "Cannot delete an expense bill linked to an oil purchase; delete the oil purchase instead."
        )
    guard_oil_bill_immutable(bill, action="delete")
    if ledger_repo.list_allocations_for_target(expense_bill_id=bill.id, organization_id=org_id):
        raise ExpenseConflictError("Cannot delete an expense bill that has payment allocations.")
    for ea in ledger_repo.list_expense_allocations(organization_id=org_id, expense_bill_id=bill.id):
        if ea.amount_paid > _ZERO_MONEY:
            raise ExpenseConflictError("Cannot delete an expense bill that has settled allocations.")


def guard_linked_oil_purchase_update(
    *,
    building_repo: BuildingRepositoryPort,
    org_id: int,
    bld: BuildingRecord,
    bill: ExpenseBillRecord,
    collection_mode: str | object,
    amount_base: Decimal | int | str | float | object,
    apartment_uuid: str | None | object,
    allocation_profile_uuid: str | None | object,
    require_apartment_fn: Callable[[int, BuildingRecord, str], ApartmentRecord],
    require_profile_fn: Callable[[int, BuildingRecord, str], AllocationProfileRecord],
) -> bool:
    """Return True if bill is linked to an OilPurchase; reject structural/amount edits with 409."""
    if bill.id is None:
        return False
    if building_repo.get_oil_purchase_by_expense_bill_id(bill.id, organization_id=org_id) is None:
        return False
    if collection_mode is not UNSET and collection_mode != bill.collection_mode:
        raise ExpenseConflictError("Cannot change collection_mode of an oil-purchase expense bill; edit the oil purchase instead.")
    if amount_base is not UNSET and parse_positive_money(amount_base, field_name="amount_base") != bill.amount_base:
        raise ExpenseConflictError("Cannot change amount_base of an oil-purchase expense bill; edit the oil purchase instead.")
    if apartment_uuid is not UNSET:
        next_apt_id = None if apartment_uuid is None else require_apartment_fn(org_id, bld, str(apartment_uuid)).id
        if next_apt_id != bill.apartment_id:
            raise ExpenseConflictError("Cannot change apartment_uuid of an oil-purchase expense bill; edit the oil purchase instead.")
    if allocation_profile_uuid is not UNSET:
        next_prof_id = None if allocation_profile_uuid is None else require_profile_fn(org_id, bld, str(allocation_profile_uuid)).id
        if next_prof_id != bill.allocation_profile_id:
            raise ExpenseConflictError("Cannot change allocation_profile_uuid of an oil-purchase expense bill; edit the oil purchase instead.")
    return True


def enrich_expense_views(
    *,
    views: Sequence[ExpenseView],
    ledger_repo: LedgerRepositoryPort,
    building_repo: BuildingRepositoryPort,
    org_id: int,
) -> list[ExpenseView]:
    """Batch-attach ``allocations``, ``lease_uuid``, and ``desync_warning`` to ``ExpenseView`` rows."""
    if not views:
        return []
    bill_ids = [v.bill.id for v in views if v.bill.id is not None and v.bill.collection_mode == "standalone"]
    allocs_by_bill: dict[int, list[ExpenseAllocationRecord]] = {}
    if bill_ids:
        for ea in ledger_repo.list_expense_allocations(organization_id=org_id, expense_bill_ids=bill_ids):
            allocs_by_bill.setdefault(ea.expense_bill_id, []).append(ea)

    lease_uuid_by_id: dict[int, str | None] = {}
    for v in views:
        lid = v.bill.lease_id
        if lid is not None and lid not in lease_uuid_by_id:
            ls = building_repo.get_lease_by_id(lid, organization_id=org_id)
            lease_uuid_by_id[lid] = ls.public_uuid if ls is not None else None

    return [
        replace(
            v,
            lease_uuid=lease_uuid_by_id.get(v.bill.lease_id) if v.bill.lease_id is not None else None,
            allocations=tuple(allocs_by_bill.get(v.bill.id, ())) if v.bill.id is not None else (),
            desync_warning=DESYNC_WARNING if v.bill.manual_override else None,
        )
        for v in views
    ]


def resolve_updated_bill_targets(
    *,
    ledger_repo: LedgerRepositoryPort,
    org_id: int,
    bld: BuildingRecord,
    bill: ExpenseBillRecord,
    current_apt: ApartmentRecord | None,
    silo: DataSilo,
    apartment_uuid: str | None | object,
    allocation_profile_uuid: str | None | object,
    amount_base: Decimal | int | str | float | object,
    bill_type: str | object,
    include_in_monthly_sheet: bool | object,
    require_apartment_fn: Callable[[int, BuildingRecord, str], ApartmentRecord],
    require_profile_fn: Callable[[int, BuildingRecord, str], AllocationProfileRecord],
) -> tuple[ApartmentRecord | None, int | None, Decimal]:
    """Validate immutable mode flags, apartment/profile targets, and paid-floor on update."""
    assert bld.id is not None and bill.id is not None
    current_type = "common_charge" if bill.include_in_monthly_sheet else "specific_bill"
    if (bill_type is not UNSET and bill_type != current_type) or (
        include_in_monthly_sheet is not UNSET and include_in_monthly_sheet != bill.include_in_monthly_sheet
    ):
        raise ExpenseValidationError("Cannot change bill_type or include_in_monthly_sheet of an existing expense bill.")

    next_apt = current_apt
    if apartment_uuid is not UNSET:
        if apartment_uuid is None:
            if silo == DataSilo.OWNERSHIP_SILO:
                raise ExpenseValidationError("specific_bill requires an apartment_uuid.")
            next_apt = None
        else:
            next_apt = require_apartment_fn(org_id, bld, str(apartment_uuid))
            if silo == DataSilo.OWNERSHIP_SILO and next_apt.id != bill.apartment_id:
                raise ExpenseValidationError("Cannot reassign a specific_bill to a different apartment.")

    next_prof_id = bill.allocation_profile_id
    if allocation_profile_uuid is not UNSET:
        if allocation_profile_uuid is None:
            next_prof_id = None
        elif silo == DataSilo.OWNERSHIP_SILO:
            raise ExpenseValidationError("specific_bill cannot specify an allocation_profile_uuid.")
        else:
            next_prof_id = require_profile_fn(org_id, bld, str(allocation_profile_uuid)).id

    next_amount = bill.amount_base if amount_base is UNSET else parse_positive_money(amount_base)  # type: ignore[arg-type]
    if bill.track_settlement:
        allocated = sum(
            (a.allocated_amount for a in ledger_repo.list_allocations_for_target(expense_bill_id=bill.id, organization_id=org_id)),
            _ZERO_MONEY,
        )
        if next_amount < allocated:
            raise ExpenseConflictError("Cannot reduce amount_base below already-allocated payments.")
    return next_apt, next_prof_id, next_amount


def build_updated_bill_candidate(
    *,
    building_repo: BuildingRepositoryPort,
    org_id: int,
    bill: ExpenseBillRecord,
    next_apt: ApartmentRecord | None,
    next_mode: str,
    next_prof_id: int | None,
    next_amount: Decimal,
    lease_uuid: str | None | object,
    title: str | object,
    billing_year: int | object,
    billing_month: int | object,
    payer_responsibility: str | object,
    bill_date: date | None | object,
    due_date: date | None | object,
    reminder_start_date: date | None | object,
    provider_paid_date: date | None | object,
    notes: str | None | object,
    manual_override: bool | object,
    manual_amounts: dict[str, str] | None = None,
) -> ExpenseBillRecord:
    """Validate updated bill fields, enforce oil manual_override guard, and build candidate."""
    if next_apt is not None and next_prof_id is not None:
        raise ExpenseValidationError("Specify either allocation_profile_uuid or apartment_uuid, not both.")
    if next_mode == "standalone" and next_apt is None and next_prof_id is None and bill.origin_type == "manual" and manual_amounts is None:
        raise ExpenseValidationError("Standalone expenses require either apartment_uuid or allocation_profile_uuid.")
    next_title = bill.title if title is UNSET else clean_required_str(title, max_len=200, field_name="title")  # type: ignore[arg-type]
    next_year = bill.billing_year if billing_year is UNSET else billing_year  # type: ignore[arg-type]
    next_month = bill.billing_month if billing_month is UNSET else billing_month  # type: ignore[arg-type]
    next_resp = bill.payer_responsibility if payer_responsibility is UNSET else payer_responsibility  # type: ignore[arg-type]
    next_bill_date = bill.bill_date if bill_date is UNSET else bill_date  # type: ignore[arg-type]
    next_lease_id = bill.lease_id
    apt_id = next_apt.id if next_apt else None
    target_changed = (apt_id, next_mode, next_resp) != (bill.apartment_id, bill.collection_mode, bill.payer_responsibility)
    if lease_uuid is None or next_apt is None or next_mode != "standalone":
        if lease_uuid is not UNSET and lease_uuid is not None:
            raise ExpenseValidationError("Only a standalone apartment charge can specify a lease_uuid.")
        next_lease_id = None
    elif lease_uuid is not UNSET or target_changed or (bill.status == "draft" and next_bill_date != bill.bill_date):
        lease = resolve_bill_lease(
            building_repo=building_repo, org_id=org_id, apartment=next_apt,
            payer_responsibility=next_resp, bill_date=next_bill_date,
            billing_year=next_year, billing_month=next_month,
            lease_uuid=None if lease_uuid is UNSET else str(lease_uuid),
        )
        next_lease_id = lease.id if lease else None
    core_changed = (
        target_changed or next_amount != bill.amount_base or next_title != bill.title
        or (next_year, next_month) != (bill.billing_year, bill.billing_month)
        or next_bill_date != bill.bill_date or next_lease_id != bill.lease_id
    )
    next_override = guard_and_propagate_oil_update(
        building_repo=building_repo, org_id=org_id, bill=bill,
        manual_override_arg=manual_override, core_fields_changed=core_changed,
    )
    return replace(
        bill,
        apartment_id=apt_id,
        lease_id=next_lease_id,
        allocation_profile_id=next_prof_id,
        collection_mode=next_mode,
        include_in_monthly_sheet=next_mode == "common_charges",
        track_settlement=next_mode == "standalone",
        common_charge_statement_id=None if next_mode == "standalone" else bill.common_charge_statement_id,
        title=next_title,
        billing_year=next_year,
        billing_month=next_month,
        amount_base=next_amount,
        amount_original=next_amount if bill.currency_original == bill.base_currency else bill.amount_original,
        payer_responsibility=next_resp,
        bill_date=next_bill_date,
        due_date=bill.due_date if due_date is UNSET else due_date,  # type: ignore[arg-type]
        reminder_start_date=bill.reminder_start_date if reminder_start_date is UNSET else reminder_start_date,  # type: ignore[arg-type]
        provider_paid_date=bill.provider_paid_date if provider_paid_date is UNSET else provider_paid_date,  # type: ignore[arg-type]
        notes=bill.notes if notes is UNSET else clean_optional_str(notes, max_len=2000, field_name="notes"),  # type: ignore[arg-type]
        manual_override=next_override,
        manual_amounts=manual_amounts,
    )
