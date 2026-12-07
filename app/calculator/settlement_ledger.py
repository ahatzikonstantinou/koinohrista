"""Καρτέλα ενοίκου (ledger summary), τελικό υπόλοιπο μισθωτηρίου & oil map preload."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.calculator.common import (
    CENT,
    ZERO,
    _bill_period,
    _decimal,
    _money,
    build_leases_by_apartment,
)
from app.calculator.settlement_allocations import (
    _active_lease,
    _bill_sort_key,
    _bill_title,
    _compute_building_bill_charges,
    _load_building_context,
    _payment_sort_key,
    _resolve_payment_lease_id,
)
from app.models.models import (
    Apartment,
    Lease,
    MonthlySetting,
    OilPayment,
    OilPurchaseAllocation,
    SharedSupply,
    SharedSupplyBill,
    TenantPayment,
)


def preload_oil_maps(
    db, oil_settings: list[MonthlySetting], apartment_ids: list[int] | None = None
) -> tuple[dict[tuple[int, int], Decimal], dict[tuple[int, int], Decimal]]:
    """Batch preload (2 queries) των χρεώσεων/πληρωμών πετρελαίου για τις αγορές των `oil_settings`.

    Επιστρέφει (oil_allocs, oil_payments) με κλειδιά `(oil_purchase_id, apartment_id)` → Decimal.
    """
    purchase_ids = sorted({ms.included_oil_purchase_id for ms in oil_settings if ms.included_oil_purchase_id})
    oil_allocs: dict[tuple[int, int], Decimal] = {}
    oil_payments: dict[tuple[int, int], Decimal] = {}
    if not purchase_ids:
        return oil_allocs, oil_payments
    alloc_stmt = select(OilPurchaseAllocation).where(OilPurchaseAllocation.oil_purchase_id.in_(purchase_ids))
    pay_stmt = select(OilPayment).where(OilPayment.oil_purchase_id.in_(purchase_ids))
    if apartment_ids is not None:
        apt_id_list = list(apartment_ids)
        alloc_stmt = alloc_stmt.where(OilPurchaseAllocation.apartment_id.in_(apt_id_list))
        pay_stmt = pay_stmt.where(OilPayment.apartment_id.in_(apt_id_list))
    for alloc in db.scalars(alloc_stmt.order_by(OilPurchaseAllocation.id.asc())):
        # Διατηρείται η πρώτη εγγραφή (όπως το παλιό `.first()`)
        oil_allocs.setdefault((alloc.oil_purchase_id, alloc.apartment_id), _decimal(alloc.amount))
    for pay in db.scalars(pay_stmt):
        key = (pay.oil_purchase_id, pay.apartment_id)
        oil_payments[key] = oil_payments.get(key, ZERO) + _decimal(pay.amount)
    return oil_allocs, oil_payments


def _empty_ledger_summary(apartment_id: int, year: int, month: int, status: str = "Κ", tenant_name: str = "") -> dict:
    return {
        "apartment_id": apartment_id,
        "year": year,
        "month": month,
        "status": status,
        "lease_id": None,
        "tenant_name": tenant_name,
        "opening_balance": ZERO,
        "previous_balance": ZERO,
        "monthly_charge": ZERO,
        "paid_amount": ZERO,
        "next_month_balance": ZERO,
        "special_tracking": {
            "charged": ZERO,
            "collected": ZERO,
            "balance": ZERO,
            "advances": ZERO,
            "items": [],
            "advance_items": [],
        },
    }


def _collect_lease_bills(
    bills: list[SharedSupplyBill],
    charges_map: dict[int, dict[int, dict[str, Decimal]]],
    leases_by_apt: dict[int, list[Lease]],
    apartment_id: int,
    lease_id: int,
) -> tuple[list[tuple[SharedSupplyBill, tuple[int, int], Decimal]], dict[int, int | None], dict[int, SharedSupplyBill]]:
    """Επιλύει τα bills ενός διαμερίσματος στο αντίστοιχο lease_id και φιλτράρει όσα ανήκουν στο `lease_id`."""
    lease_bills: list[tuple[SharedSupplyBill, tuple[int, int], Decimal]] = []
    bill_lease_map: dict[int, int | None] = {}
    bill_by_id: dict[int, SharedSupplyBill] = {}
    for bill in bills:
        if bill.allocation_target == "owner_only":
            continue
        t_charge = charges_map.get(bill.id, {}).get(apartment_id, {}).get("tenant_charge", ZERO)
        if t_charge <= ZERO:
            continue
        b_period = _bill_period(bill)
        _, _, b_lease = _active_lease(leases_by_apt, apartment_id, b_period[0], b_period[1])
        b_lease_id = b_lease.id if b_lease is not None else None
        bill_lease_map[bill.id] = b_lease_id
        bill_by_id[bill.id] = bill
        if b_lease_id == lease_id:
            lease_bills.append((bill, b_period, _money(t_charge)))
    return lease_bills, bill_lease_map, bill_by_id


def _filter_lease_payments(
    db,
    payments: list[TenantPayment],
    bill_lease_map: dict[int, int | None],
    leases_by_apt: dict[int, list[Lease]],
    lease_id: int,
) -> list[TenantPayment]:
    return [
        p for p in payments
        if _resolve_payment_lease_id(db, p, bill_lease_map, list(p.bill_allocations), leases_by_apt=leases_by_apt) == lease_id
    ]


def get_tenant_ledger_summary(
    db, apartment_id: int, year: int, month: int, *, preloaded: dict | None = None
) -> dict:
    """Υπολογίζει το πλήρες καρτελάκι (ledger) ενός διαμερίσματος για (year, month).

    Επιστρέφει previous_balance, monthly_charge, paid_amount, next_month_balance & special_tracking.
    Το προαιρετικό `preloaded` dict αποφεύγει επαναλαμβανόμενα queries σε batch υπολογισμούς.
    """
    pre = preloaded or {}
    apartment = pre.get("apartment") or db.get(Apartment, apartment_id)
    if apartment is None:
        return _empty_ledger_summary(apartment_id, year, month)

    leases_by_apt = pre.get("leases_by_apt")
    if leases_by_apt is None:
        leases_by_apt = build_leases_by_apartment(db, [apartment_id])
    status, _, lease = _active_lease(leases_by_apt, apartment_id, year, month)
    if lease is None:
        return _empty_ledger_summary(apartment_id, year, month, status=status, tenant_name=apartment.owner_name)

    target_period = (year, month)
    charges_map = pre.get("charges_map")
    if charges_map is None:
        charges_map = _compute_building_bill_charges(db, apartment.building_id)

    bills = pre.get("building_bills")
    if bills is None:
        bills = list(
            db.scalars(
                select(SharedSupplyBill)
                .where(SharedSupplyBill.building_id == apartment.building_id)
                .options(selectinload(SharedSupplyBill.shared_supply))
            )
        )
    bills = sorted(bills, key=_bill_sort_key)
    lease_bills, bill_lease_map, bill_by_id = _collect_lease_bills(
        bills, charges_map, leases_by_apt, apartment_id, lease.id
    )

    payments = pre.get("apt_payments")
    if payments is None:
        payments = list(
            db.scalars(
                select(TenantPayment)
                .where(TenantPayment.apartment_id == apartment_id)
                .options(selectinload(TenantPayment.bill_allocations), selectinload(TenantPayment.reserved_supply))
            )
        )
    lease_payments = _filter_lease_payments(
        db, sorted(payments, key=_payment_sort_key), bill_lease_map, leases_by_apt, lease.id
    )

    # 1. Υπολογισμός Carryover (previous_balance), monthly_charge, paid_amount & next_month_balance
    prior_sheet_charges = _money(lease.opening_balance)
    current_sheet_charges = ZERO
    for bill, b_period, t_charge in lease_bills:
        if not bill.include_in_monthly_sheet:
            continue
        if b_period < target_period:
            prior_sheet_charges = _money(prior_sheet_charges + t_charge)
        elif b_period == target_period:
            current_sheet_charges = _money(current_sheet_charges + t_charge)

    # Τυχόν legacy MonthlySetting.included_oil_purchase_id σε προηγούμενες & τρέχουσα περίοδο
    oil_settings = pre.get("oil_settings")
    if oil_settings is None:
        oil_settings = list(
            db.scalars(
                select(MonthlySetting).where(
                    MonthlySetting.building_id == apartment.building_id,
                    MonthlySetting.included_oil_purchase_id.is_not(None),
                )
            )
        )
    oil_allocs, oil_payments = pre.get("oil_allocs"), pre.get("oil_payments")
    if oil_allocs is None or oil_payments is None:
        relevant = [ms for ms in oil_settings if (ms.billing_year, ms.billing_month) <= target_period]
        oil_allocs, oil_payments = preload_oil_maps(db, relevant, [apartment_id])
    for ms in oil_settings:
        ms_period = (ms.billing_year, ms.billing_month)
        if ms_period > target_period:
            continue
        _, _, ms_lease = _active_lease(leases_by_apt, apartment_id, ms.billing_year, ms.billing_month)
        if ms_lease is None or ms_lease.id != lease.id:
            continue
        if not ms.included_oil_purchase_id:
            oil_bal = ZERO
        else:
            oil_key = (ms.included_oil_purchase_id, apartment_id)
            oil_bal = _money(oil_allocs.get(oil_key, ZERO) - oil_payments.get(oil_key, ZERO))
        if ms_period < target_period:
            prior_sheet_charges = _money(prior_sheet_charges + oil_bal)
        elif ms_period == target_period:
            current_sheet_charges = _money(current_sheet_charges + oil_bal)

    prior_sheet_paid = ZERO
    current_sheet_paid = ZERO
    paid_by_bill_up_to_period: dict[int, Decimal] = defaultdict(lambda: ZERO)
    adv_paid_by_supply: dict[int, Decimal] = defaultdict(lambda: ZERO)
    adv_absorbed_by_supply: dict[int, Decimal] = defaultdict(lambda: ZERO)
    adv_supply_names: dict[int, str] = {}

    for p in lease_payments:
        p_period = (p.billing_year, p.billing_month)
        if p_period > target_period:
            continue
        p_util = _money(p.utilities_amount_paid)
        off_sheet_alloc = ZERO
        for alloc in p.bill_allocations:
            a_amt = _money(alloc.amount)
            paid_by_bill_up_to_period[alloc.bill_id] = _money(paid_by_bill_up_to_period[alloc.bill_id] + a_amt)
            b_obj = bill_by_id.get(alloc.bill_id)
            if b_obj is not None and not b_obj.include_in_monthly_sheet:
                off_sheet_alloc = _money(off_sheet_alloc + a_amt)
            if p.reserved_supply_id is not None:
                adv_absorbed_by_supply[p.reserved_supply_id] = _money(
                    adv_absorbed_by_supply[p.reserved_supply_id] + a_amt
                )

        if p.reserved_supply_id is not None:
            adv_paid_by_supply[p.reserved_supply_id] = _money(adv_paid_by_supply[p.reserved_supply_id] + p_util)
            if p.reserved_supply is not None:
                adv_supply_names[p.reserved_supply_id] = p.reserved_supply.name
        else:
            sheet_portion = _money(max(ZERO, p_util - off_sheet_alloc))
            if p_period < target_period:
                prior_sheet_paid = _money(prior_sheet_paid + sheet_portion)
            elif p_period == target_period:
                current_sheet_paid = _money(current_sheet_paid + sheet_portion)

    previous_balance = _money(prior_sheet_charges - prior_sheet_paid)
    diff = _money(previous_balance + current_sheet_charges - current_sheet_paid)
    next_month_balance = ZERO if abs(diff) <= CENT else diff

    # 2. Ειδική Παρακολούθηση (track_settlement=True) & Προκαταβολές
    special_items = []
    special_charged = ZERO
    special_collected = ZERO
    special_balance = ZERO
    for bill, b_period, t_charge in lease_bills:
        if not bill.track_settlement or b_period > target_period:
            continue
        collected = _money(min(t_charge, paid_by_bill_up_to_period.get(bill.id, ZERO)))
        bal = _money(max(ZERO, t_charge - collected))
        item_status = "settled" if bal <= CENT else ("partial" if collected > ZERO else "unpaid")
        special_items.append({
            "bill_id": bill.id,
            "title": _bill_title(bill),
            "shared_supply_id": bill.shared_supply_id,
            "supply_name": bill.shared_supply.name if bill.shared_supply else None,
            "year": b_period[0],
            "month": b_period[1],
            "period": f"{b_period[0]}-{b_period[1]:02d}",
            "charged": t_charge,
            "collected": collected,
            "balance": bal,
            "status": item_status,
        })
        special_charged = _money(special_charged + t_charge)
        special_collected = _money(special_collected + collected)
        special_balance = _money(special_balance + bal)

    advance_items = []
    advances_total = ZERO
    for sup_id, total_paid in sorted(adv_paid_by_supply.items()):
        absorbed = _money(adv_absorbed_by_supply.get(sup_id, ZERO))
        available = _money(max(ZERO, total_paid - absorbed))
        if available > ZERO:
            sup_name = adv_supply_names.get(sup_id) or (pre.get("supply_names") or {}).get(sup_id)
            if not sup_name:
                sup_obj = db.get(SharedSupply, sup_id)
                sup_name = sup_obj.name if sup_obj else f"Παροχή #{sup_id}"
            advance_items.append({
                "supply_id": sup_id,
                "supply_name": sup_name,
                "total_paid": total_paid,
                "absorbed": absorbed,
                "available": available,
            })
            advances_total = _money(advances_total + available)

    return {
        "apartment_id": apartment_id,
        "year": year,
        "month": month,
        "status": status,
        "lease_id": lease.id,
        "tenant_name": lease.tenant_name,
        "opening_balance": _money(lease.opening_balance),
        "previous_balance": previous_balance,
        "monthly_charge": current_sheet_charges,
        "paid_amount": current_sheet_paid,
        "next_month_balance": next_month_balance,
        "special_tracking": {
            "charged": special_charged,
            "collected": special_collected,
            "balance": special_balance,
            "advances": advances_total,
            "items": special_items,
            "advance_items": advance_items,
        },
    }


def get_lease_final_balance(db, lease_id: int) -> Decimal:
    """Επιστρέφει το τελικό οικονομικό υπόλοιπο (χρεώσεις - πληρωμές) ενός μισθωτηρίου."""
    lease = db.get(Lease, lease_id)
    if lease is None:
        return ZERO
    apartment = db.get(Apartment, lease.apartment_id)
    if apartment is None:
        return ZERO

    leases_by_apt, apt_names = _load_building_context(db, apartment.building_id)
    charges_map = _compute_building_bill_charges(
        db, apartment.building_id, leases_by_apt=leases_by_apt, apt_names=apt_names
    )
    bills = list(db.scalars(select(SharedSupplyBill).where(SharedSupplyBill.building_id == apartment.building_id)))
    lease_bills, bill_lease_map, _ = _collect_lease_bills(
        bills, charges_map, leases_by_apt, apartment.id, lease.id
    )
    total_charged = _money(lease.opening_balance)
    for _, _, t_charge in lease_bills:
        total_charged = _money(total_charged + t_charge)

    payments = list(
        db.scalars(
            select(TenantPayment)
            .where(TenantPayment.apartment_id == apartment.id)
            .options(selectinload(TenantPayment.bill_allocations))
        )
    )
    total_paid = ZERO
    for p in _filter_lease_payments(db, payments, bill_lease_map, leases_by_apt, lease.id):
        total_paid = _money(total_paid + _decimal(p.utilities_amount_paid))

    diff = _money(total_charged - total_paid)
    return ZERO if abs(diff) <= CENT else diff
