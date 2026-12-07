"""Μηχανή αντιστοίχισης πληρωμών σε δαπάνες: χρεώσεις κτηρίου, Pins, Advances, FIFO & Lock/Unlock."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.calculator.common import (
    ZERO,
    _bill_period,
    _decimal,
    _money,
    build_leases_by_apartment,
    resolve_active_lease_from_list,
)
from app.calculator.supplies import (
    calculate_bill_distribution,
    calculate_shared_supply_distribution,
)
from app.models.models import (
    AllocationProfile,
    AllocationProfileApartment,
    Apartment,
    Lease,
    PaymentBillAllocation,
    SharedSupply,
    SharedSupplyApartment,
    SharedSupplyBill,
    SharedSupplyBillAllocation,
    SharedSupplyReading,
    TenantPayment,
)


def _bill_title(bill: SharedSupplyBill) -> str:
    """Επιστρέφει ανθρώπινο τίτλο δαπάνης από περιγραφή, παροχή ή τύπο."""
    if bill.description and bill.description.strip():
        return bill.description.strip()
    if bill.shared_supply is not None and bill.shared_supply.name:
        return bill.shared_supply.name
    return bill.bill_type or f"Δαπάνη #{bill.id}"


def _bill_sort_key(bill: SharedSupplyBill) -> tuple:
    b_year, b_month = _bill_period(bill)
    return (b_year, b_month, bill.bill_date, bill.sort_order or 0, bill.id)


def _payment_sort_key(payment: TenantPayment) -> tuple:
    eff_date = payment.utilities_payment_date or date(payment.billing_year, payment.billing_month, 1)
    return (payment.billing_year, payment.billing_month, eff_date, payment.id)


def _bill_load_options() -> list:
    """Nested eager loading για όλες τις σχέσεις που χρειάζονται οι μηχανές κατανομής δαπανών."""
    supply_opt = selectinload(SharedSupplyBill.shared_supply)
    profile_opt = selectinload(SharedSupplyBill.allocation_profile)
    return [
        selectinload(SharedSupplyBill.allocations).selectinload(SharedSupplyBillAllocation.apartment),
        selectinload(SharedSupplyBill.readings).selectinload(SharedSupplyReading.apartment),
        supply_opt.selectinload(SharedSupply.members).selectinload(SharedSupplyApartment.apartment),
        supply_opt.selectinload(SharedSupply.meter_type),
        supply_opt.selectinload(SharedSupply.allocation_profile)
        .selectinload(AllocationProfile.members)
        .selectinload(AllocationProfileApartment.apartment),
        profile_opt.selectinload(AllocationProfile.members).selectinload(AllocationProfileApartment.apartment),
    ]


def _load_bills(db, building_ids: list[int]) -> list[SharedSupplyBill]:
    """Φορτώνει με 1 query (+selectinload) όλες τις δαπάνες των δοθέντων κτηρίων."""
    if not building_ids:
        return []
    return list(
        db.scalars(
            select(SharedSupplyBill)
            .where(SharedSupplyBill.building_id.in_(building_ids))
            .options(*_bill_load_options())
            .order_by(SharedSupplyBill.bill_date.asc(), SharedSupplyBill.id.asc())
        )
    )


def _load_building_context(db, building_id: int) -> tuple[dict[int, list[Lease]], dict[int, str]]:
    """Επιστρέφει (leases_by_apt, apt_names) για όλα τα διαμερίσματα ενός κτηρίου (2 queries)."""
    rows = db.execute(select(Apartment.id, Apartment.name).where(Apartment.building_id == building_id)).all()
    apt_names = {row[0]: row[1] for row in rows}
    leases_by_apt = build_leases_by_apartment(db, list(apt_names))
    return leases_by_apt, apt_names


def _active_lease(leases_by_apt: dict[int, list[Lease]], apartment_id: int, year: int, month: int):
    """O(1)-ανά-διαμέρισμα επίλυση ενεργού μισθωτηρίου in-memory: (status, is_first_month, lease)."""
    return resolve_active_lease_from_list(leases_by_apt.get(apartment_id, ()), year, month)


def _extract_apt_charges(dist: dict) -> dict[int, dict[str, Decimal]]:
    return {
        item["apartment_id"]: {
            "tenant_charge": _money(item.get("tenant_charge", ZERO)),
            "owner_charge": _money(item.get("owner_charge", ZERO)),
        }
        for item in dist.get("breakdown", [])
    }


def _compute_building_bill_charges(
    db,
    building_id: int,
    leases_by_apt: dict[int, list[Lease]] | None = None,
    bills: list[SharedSupplyBill] | None = None,
    apt_names: dict[int, str] | None = None,
) -> dict[int, dict[int, dict[str, Decimal]]]:
    """Επιστρέφει {bill_id: {apartment_id: {'tenant_charge': Decimal, 'owner_charge': Decimal}}}.

    Προαιρετικά δέχεται προ-φορτωμένα `leases_by_apt`, `bills` (του ίδιου κτηρίου) και `apt_names`
    ώστε να μην εκτελούνται επιπλέον queries.
    """
    if bills is None:
        bills = _load_bills(db, [building_id])
    else:
        bills = [b for b in bills if b.building_id == building_id]
    if not bills:
        return {}

    if leases_by_apt is None or apt_names is None:
        ctx_leases, ctx_names = _load_building_context(db, building_id)
        if leases_by_apt is None:
            leases_by_apt = ctx_leases
        if apt_names is None:
            apt_names = ctx_names

    result: dict[int, dict[int, dict[str, Decimal]]] = {}
    by_supply: dict[int, list[SharedSupplyBill]] = defaultdict(list)
    standalone: list[SharedSupplyBill] = []

    for bill in bills:
        if bill.shared_supply_id is not None:
            by_supply[bill.shared_supply_id].append(bill)
        else:
            standalone.append(bill)

    for sup_id, sup_bills in by_supply.items():
        supply = sup_bills[0].shared_supply or db.get(SharedSupply, sup_id)
        if supply is not None:
            dist_list = calculate_shared_supply_distribution(
                supply, sup_bills, db=db, leases_by_apt=leases_by_apt, apt_names_cache=apt_names
            )
            for bill, dist in zip(sup_bills, dist_list):
                result[bill.id] = _extract_apt_charges(dist)
        else:
            standalone.extend(sup_bills)

    for bill in standalone:
        dist = calculate_bill_distribution(
            bill, db=db, leases_by_apt=leases_by_apt, apt_names_cache=apt_names
        )
        result[bill.id] = _extract_apt_charges(dist)

    return result


def _resolve_payment_lease_id(
    db,
    payment: TenantPayment,
    bill_lease_map: dict[int, int | None],
    existing_allocs: list[PaymentBillAllocation],
    leases_by_apt: dict[int, list[Lease]] | None = None,
) -> int | None:
    """Εντοπίζει το lease_id στο οποίο ανήκει μια πληρωμή (in-memory όταν δίνεται `leases_by_apt`)."""
    # 1. Αν είναι εξόφληση αποχωρήσαντα (deposit_offset / write_off) με pin, προηγείται το lease του pin
    pin_lease_ids = [
        bill_lease_map[a.bill_id]
        for a in existing_allocs
        if a.allocation_type == "pin" and a.bill_id in bill_lease_map and bill_lease_map[a.bill_id] is not None
    ]
    if payment.settlement_source in ("deposit_offset", "write_off") and pin_lease_ids:
        return pin_lease_ids[0]

    # 2. Ενεργό μισθωτήριο στην περίοδο (billing_year, billing_month) της πληρωμής
    if leases_by_apt is None:
        leases_by_apt = build_leases_by_apartment(db, [payment.apartment_id])
    _, _, active_lease = _active_lease(leases_by_apt, payment.apartment_id, payment.billing_year, payment.billing_month)
    if active_lease is not None:
        return active_lease.id

    # 3. Αν το διαμέρισμα ήταν κενό την περίοδο της πληρωμής, έλεγχος pin
    if pin_lease_ids:
        return pin_lease_ids[0]

    # 4. Αλλιώς το πιο πρόσφατο μισθωτήριο που ξεκίνησε πριν ή την περίοδο της πληρωμής
    period_start = date(payment.billing_year, payment.billing_month, 1)
    prior_candidates = [
        l_obj for l_obj in leases_by_apt.get(payment.apartment_id, ()) if l_obj.start_date <= period_start
    ]
    if not prior_candidates:
        return None
    return max(prior_candidates, key=lambda l_obj: (l_obj.start_date, l_obj.id or 0)).id


def _allocate_payment_bills(
    db,
    payments: list[TenantPayment],
    bills_by_lease: dict[int, list[SharedSupplyBill]],
    payment_lease_map: dict[int, int | None],
    payment_remaining: dict[int, Decimal],
    bill_remaining: dict[int, Decimal],
    *,
    allocation_type: str,
) -> None:
    """Κατανέμει υπόλοιπα πληρωμών σε χρεώσεις του ίδιου lease ('advance' ή 'fifo')."""
    is_advance = allocation_type == "advance"
    for p in payments:
        if is_advance and p.reserved_supply_id is None:
            continue
        if not is_advance and p.reserved_supply_id is not None:
            continue
        rem = payment_remaining.get(p.id, ZERO)
        if rem <= ZERO:
            continue
        lease_id = payment_lease_map.get(p.id)
        if lease_id is None:
            continue
        for bill in bills_by_lease.get(lease_id, []):
            if rem <= ZERO:
                break
            if is_advance and bill.shared_supply_id != p.reserved_supply_id:
                continue
            b_rem = bill_remaining.get(bill.id, ZERO)
            if b_rem <= ZERO:
                continue
            take = _money(min(rem, b_rem))
            if take <= ZERO:
                continue
            db.add(
                PaymentBillAllocation(
                    tenant_payment_id=p.id,
                    bill_id=bill.id,
                    amount=take,
                    allocation_type=allocation_type,
                    is_locked=False,
                )
            )
            rem = _money(rem - take)
            bill_remaining[bill.id] = _money(b_rem - take)
        payment_remaining[p.id] = rem


def recalculate_apartment_allocations(db, apartment_id: int) -> list[PaymentBillAllocation]:
    """Επανυπολογίζει τις μη κλειδωμένες αντιστοιχίσεις πληρωμών για ένα διαμέρισμα.

    Σειρά προτεραιότητας αυστηρά ανά lease scope:
    0. Κλειδωμένες εγγραφές (is_locked=True) — μένουν ανέγγιχτες.
    1. Μη κλειδωμένα Pins (allocation_type='pin') — διατηρούνται πρώτα.
    2. Δεσμευμένες προκαταβολές (reserved_supply_id IS NOT NULL) -> 'advance' σε δαπάνες της ίδιας παροχής.
    3. Ελεύθερες πληρωμές (reserved_supply_id IS NULL) -> χρονολογικό 'fifo' από παλαιότερη οφειλή σε νεότερη.
    """
    apartment = db.get(Apartment, apartment_id)
    if apartment is None:
        return []

    payments = list(
        db.scalars(
            select(TenantPayment)
            .where(TenantPayment.apartment_id == apartment_id)
            .options(selectinload(TenantPayment.bill_allocations))
        )
    )
    payments.sort(key=_payment_sort_key)
    payment_ids = [p.id for p in payments]
    if not payment_ids:
        return []

    # Φόρτωση όλων των δαπανών του κτηρίου (1 φορά) και των μισθωτηρίων/ονομάτων του κτηρίου
    bills = _load_bills(db, [apartment.building_id])
    bills.sort(key=_bill_sort_key)
    leases_by_apt, apt_names = _load_building_context(db, apartment.building_id)
    charges_map = _compute_building_bill_charges(
        db, apartment.building_id, leases_by_apt=leases_by_apt, bills=bills, apt_names=apt_names
    )

    bill_charge: dict[int, Decimal] = {}
    bill_lease_map: dict[int, int | None] = {}
    bills_by_lease: dict[int, list[SharedSupplyBill]] = defaultdict(list)

    for bill in bills:
        if bill.allocation_target == "owner_only":
            continue
        t_charge = charges_map.get(bill.id, {}).get(apartment_id, {}).get("tenant_charge", ZERO)
        if t_charge <= ZERO:
            continue
        b_year, b_month = _bill_period(bill)
        _, _, lease = _active_lease(leases_by_apt, apartment_id, b_year, b_month)
        if lease is None:
            continue
        bill_charge[bill.id] = _money(t_charge)
        bill_lease_map[bill.id] = lease.id
        bills_by_lease[lease.id].append(bill)

    payment_remaining: dict[int, Decimal] = {
        p.id: _money(max(ZERO, _decimal(p.utilities_amount_paid))) for p in payments
    }
    bill_remaining: dict[int, Decimal] = dict(bill_charge)
    payment_lease_map: dict[int, int | None] = {}

    existing_by_payment: dict[int, list[PaymentBillAllocation]] = defaultdict(list)
    for alloc in db.scalars(
        select(PaymentBillAllocation)
        .where(PaymentBillAllocation.tenant_payment_id.in_(payment_ids))
        .order_by(PaymentBillAllocation.id.asc())
    ):
        existing_by_payment[alloc.tenant_payment_id].append(alloc)

    unlocked_pins: list[PaymentBillAllocation] = []
    for p in payments:
        allocs = existing_by_payment.get(p.id, [])
        payment_lease_map[p.id] = _resolve_payment_lease_id(
            db, p, bill_lease_map, allocs, leases_by_apt=leases_by_apt
        )
        for alloc in allocs:
            if alloc.is_locked:
                amt = _money(alloc.amount)
                payment_remaining[p.id] = _money(max(ZERO, payment_remaining[p.id] - amt))
                if alloc.bill_id in bill_remaining:
                    bill_remaining[alloc.bill_id] = _money(max(ZERO, bill_remaining[alloc.bill_id] - amt))
            elif alloc.allocation_type == "pin":
                unlocked_pins.append(alloc)
            else:
                db.delete(alloc)

    db.flush()

    # Φάση 1: Εφαρμογή μη κλειδωμένων Pins (διατηρούνται με clamp στα διαθέσιμα υπόλοιπα)
    for pin in unlocked_pins:
        pid = pin.tenant_payment_id
        bid = pin.bill_id
        if bid not in bill_remaining:
            db.delete(pin)
            continue
        available = min(payment_remaining.get(pid, ZERO), bill_remaining[bid])
        desired = _money(pin.amount)
        effective = _money(min(desired, available))
        if effective <= ZERO:
            db.delete(pin)
            continue
        if effective != desired:
            pin.amount = effective
        payment_remaining[pid] = _money(payment_remaining[pid] - effective)
        bill_remaining[bid] = _money(bill_remaining[bid] - effective)

    db.flush()

    # Φάση 2: Απορρόφηση Δεσμευμένων Προκαταβολών (reserved_supply_id IS NOT NULL) -> 'advance'
    _allocate_payment_bills(
        db, payments, bills_by_lease, payment_lease_map, payment_remaining, bill_remaining, allocation_type="advance"
    )
    # Φάση 3: Χρονολογικό FIFO για ελεύθερες πληρωμές (reserved_supply_id IS NULL)
    _allocate_payment_bills(
        db, payments, bills_by_lease, payment_lease_map, payment_remaining, bill_remaining, allocation_type="fifo"
    )

    db.flush()
    for p in payments:
        db.expire(p, ["bill_allocations"])
    for b in bills:
        db.expire(b, ["payment_allocations"])

    return list(
        db.scalars(
            select(PaymentBillAllocation)
            .where(PaymentBillAllocation.tenant_payment_id.in_(payment_ids))
            .order_by(PaymentBillAllocation.id.asc())
        )
    )


def lock_payment_allocations(db, payment_id: int) -> int:
    """Κλειδώνει (is_locked=True) όλες τις αντιστοιχίσεις μιας πληρωμής κατά την έκδοση απόδειξης."""
    payment = db.get(TenantPayment, payment_id)
    if payment is None:
        return 0
    recalculate_apartment_allocations(db, payment.apartment_id)
    allocs = list(
        db.scalars(select(PaymentBillAllocation).where(PaymentBillAllocation.tenant_payment_id == payment_id))
    )
    count = 0
    for alloc in allocs:
        if not alloc.is_locked:
            alloc.is_locked = True
            count += 1
    db.flush()
    return count


def unlock_payment_allocations(db, payment_id: int, recalculate: bool = True) -> int:
    """Ξεκλειδώνει (is_locked=False) τις αντιστοιχίσεις μιας πληρωμής (π.χ. ακύρωση απόδειξης) & επανυπολογίζει."""
    payment = db.get(TenantPayment, payment_id)
    if payment is None:
        return 0
    allocs = list(
        db.scalars(select(PaymentBillAllocation).where(PaymentBillAllocation.tenant_payment_id == payment_id))
    )
    count = 0
    for alloc in allocs:
        if alloc.is_locked:
            alloc.is_locked = False
            count += 1
    db.flush()
    if recalculate:
        recalculate_apartment_allocations(db, payment.apartment_id)
    return count
