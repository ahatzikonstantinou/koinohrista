"""Ανεξόφλητες δαπάνες ειδικής παρακολούθησης & οφειλές αποχωρησάντων ενοίκων."""

from __future__ import annotations

from collections import defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.calculator.common import (
    CENT,
    ZERO,
    _bill_period,
    _decimal,
    _money,
)
from app.calculator.settlement_allocations import (
    _active_lease,
    _bill_sort_key,
    _bill_title,
    _compute_building_bill_charges,
    _load_bills,
    _payment_sort_key,
    _resolve_payment_lease_id,
)
from app.models.models import (
    Apartment,
    Building,
    Lease,
    SharedSupplyBill,
    TenantPayment,
)


def _is_lease_departed(lease: Lease, all_apt_leases: list[Lease], ref_date: date) -> bool:
    """Ελέγχει αν ένα μισθωτήριο θεωρείται ληγμένο/αποχωρήσαντος ενοίκου."""
    if lease.end_date is None:
        return False
    if lease.end_date < ref_date:
        return True
    return any(
        other.id != lease.id and other.start_date > lease.end_date and other.start_date <= ref_date
        for other in all_apt_leases
    )


def _build_departed_debts(
    db,
    departed_lease_ids: set[int],
    lease_by_id: dict[int, Lease],
    apt_by_id: dict[int, Apartment],
    bld_names: dict[int, str],
    departed_items_by_lease: dict[int, list[dict]],
    departed_bill_lease_map: dict[int, dict[int, int | None]],
    payments_by_apt: dict[int, list[TenantPayment]],
    leases_by_apt: dict[int, list[Lease]],
    include_settled: bool,
) -> list[dict]:
    """Συγκροτεί τις οφειλές αποχωρησάντων ενοίκων ανά ληγμένο μισθωτήριο."""
    departed_debts: list[dict] = []
    for lease_id in sorted(departed_lease_ids):
        lease = lease_by_id[lease_id]
        apt_obj = apt_by_id.get(lease.apartment_id)
        if apt_obj is None:
            continue
        items = departed_items_by_lease.get(lease_id, [])
        total_charged = _money(_decimal(lease.opening_balance) + sum((it["charge_amount"] for it in items), ZERO))
        lease_paid = ZERO
        for p in payments_by_apt.get(lease.apartment_id, []):
            p_lease_id = _resolve_payment_lease_id(
                db,
                p,
                departed_bill_lease_map.get(lease.apartment_id, {}),
                list(p.bill_allocations),
                leases_by_apt=leases_by_apt,
            )
            if p_lease_id == lease_id:
                lease_paid = _money(lease_paid + _decimal(p.utilities_amount_paid))

        remaining_debt = _money(max(ZERO, total_charged - lease_paid))
        if not include_settled and remaining_debt <= CENT:
            continue

        departed_debts.append({
            "lease_id": lease.id,
            "building_id": apt_obj.building_id,
            "building_name": bld_names.get(apt_obj.building_id, ""),
            "apartment_id": apt_obj.id,
            "apartment_name": apt_obj.name,
            "tenant_name": lease.tenant_name,
            "start_date": lease.start_date,
            "end_date": lease.end_date,
            "deposit_amount": _money(lease.deposit_amount),
            "deposit_deducted_amount": _money(lease.deposit_deducted_amount),
            "deposit_returned_amount": _money(lease.deposit_returned_amount),
            "deposit_status": lease.deposit_status,
            "total_charged": total_charged,
            "total_paid": lease_paid,
            "remaining_debt": remaining_debt,
            "items": [it for it in items if include_settled or it["remaining"] > CENT],
        })
    return departed_debts


def get_unsettled_expenses(
    db,
    building_id: int | None = None,
    include_settled: bool = False,
    reference_date: date | None = None,
    *,
    preloaded: dict | None = None,
) -> dict:
    """Επιστρέφει ανεξόφλητες δαπάνες ειδικής παρακολούθησης (ενεργών ενοίκων) + οφειλές αποχωρησάντων.

    Το προαιρετικό `preloaded` dict (κάθε κλειδί προαιρετικό): `leases_by_apt`, `charges_by_building`,
    `all_bills`, `all_payments`. Αν λείπουν, φορτώνονται με batch queries.
    """
    pre = preloaded or {}
    ref_date = reference_date or date.today()

    bld_stmt = select(Building).order_by(Building.id.asc())
    if building_id is not None:
        bld_stmt = bld_stmt.where(Building.id == building_id)
    buildings = list(db.scalars(bld_stmt))
    if not buildings:
        return {"expenses": [], "departed_debts": [], "unsettled_count": 0, "departed_debts_count": 0}

    bld_ids = [b.id for b in buildings]
    bld_names = {b.id: b.name for b in buildings}
    apartments = list(
        db.scalars(
            select(Apartment)
            .where(Apartment.building_id.in_(bld_ids))
            .order_by(Apartment.building_id, Apartment.sort_order, Apartment.id)
        )
    )
    apt_by_id = {a.id: a for a in apartments}
    apt_ids = [a.id for a in apartments]

    pre_leases = pre.get("leases_by_apt")
    if pre_leases is not None:
        all_leases = sorted(
            (l_obj for aid in apt_ids for l_obj in pre_leases.get(aid, ())),
            key=lambda l_obj: (l_obj.start_date, l_obj.id),
        )
    else:
        all_leases = list(
            db.scalars(select(Lease).where(Lease.apartment_id.in_(apt_ids)).order_by(Lease.start_date.asc(), Lease.id.asc()))
        ) if apt_ids else []

    leases_by_apt: dict[int, list[Lease]] = defaultdict(list)
    lease_by_id: dict[int, Lease] = {}
    for l_obj in all_leases:
        leases_by_apt[l_obj.apartment_id].append(l_obj)
        lease_by_id[l_obj.id] = l_obj
    departed_lease_ids = {
        l_obj.id for l_obj in all_leases if _is_lease_departed(l_obj, leases_by_apt[l_obj.apartment_id], ref_date)
    }

    pre_payments = pre.get("all_payments")
    if pre_payments is not None:
        apt_id_set = set(apt_ids)
        all_payments = [p for p in pre_payments if p.apartment_id in apt_id_set]
    else:
        all_payments = list(
            db.scalars(
                select(TenantPayment)
                .where(TenantPayment.apartment_id.in_(apt_ids))
                .options(selectinload(TenantPayment.bill_allocations))
            )
        ) if apt_ids else []

    payments_by_apt: dict[int, list[TenantPayment]] = defaultdict(list)
    allocs_by_bill_apt: dict[tuple[int, int], list[dict]] = defaultdict(list)
    for p in sorted(all_payments, key=_payment_sort_key):
        payments_by_apt[p.apartment_id].append(p)
        for alloc in p.bill_allocations:
            allocs_by_bill_apt[(alloc.bill_id, p.apartment_id)].append({
                "allocation_id": alloc.id,
                "payment_id": p.id,
                "billing_year": p.billing_year,
                "billing_month": p.billing_month,
                "payment_date": p.utilities_payment_date,
                "amount": _money(alloc.amount),
                "allocation_type": alloc.allocation_type,
                "settlement_source": p.settlement_source,
                "is_locked": bool(alloc.is_locked),
            })

    pre_bills = pre.get("all_bills")
    if pre_bills is not None:
        bld_id_set = set(bld_ids)
        all_bills = [b for b in pre_bills if b.building_id in bld_id_set]
    else:
        all_bills = _load_bills(db, bld_ids)
    bills_by_building: dict[int, list[SharedSupplyBill]] = defaultdict(list)
    for b_obj in all_bills:
        bills_by_building[b_obj.building_id].append(b_obj)
    apt_names_all = {a.id: a.name for a in apartments}
    charges_by_building = pre.get("charges_by_building") or {}

    expenses_list: list[dict] = []
    departed_items_by_lease: dict[int, list[dict]] = defaultdict(list)
    departed_bill_lease_map: dict[int, dict[int, int | None]] = defaultdict(dict)

    for bld in buildings:
        charges_map = charges_by_building.get(bld.id)
        if charges_map is None:
            charges_map = _compute_building_bill_charges(
                db, bld.id, leases_by_apt=leases_by_apt, bills=bills_by_building.get(bld.id, []), apt_names=apt_names_all
            )
        for bill in sorted(bills_by_building.get(bld.id, []), key=_bill_sort_key, reverse=True):
            if bill.allocation_target == "owner_only":
                continue
            b_year, b_month = _bill_period(bill)
            period_str = f"{b_year}-{b_month:02d}"
            title = _bill_title(bill)
            active_apt_rows, tenants_charge_total, tenants_paid_total, owner_charge_total = [], ZERO, ZERO, ZERO

            for aid, chg_info in charges_map.get(bill.id, {}).items():
                t_chg = _money(chg_info.get("tenant_charge", ZERO))
                owner_charge_total = _money(owner_charge_total + _money(chg_info.get("owner_charge", ZERO)))
                if t_chg <= ZERO:
                    continue
                _, _, lease = _active_lease(leases_by_apt, aid, b_year, b_month)
                if lease is None:
                    continue
                departed_bill_lease_map[aid][bill.id] = lease.id
                p_list = allocs_by_bill_apt.get((bill.id, aid), [])
                paid_amt = _money(sum((item["amount"] for item in p_list), ZERO))
                rem_amt = _money(max(ZERO, t_chg - paid_amt))
                row_status = "settled" if rem_amt <= CENT else ("partial" if paid_amt > ZERO else "unpaid")

                if lease.id in departed_lease_ids:
                    departed_items_by_lease[lease.id].append({
                        "bill_id": bill.id,
                        "title": title,
                        "year": b_year,
                        "month": b_month,
                        "period": period_str,
                        "track_settlement": bool(bill.track_settlement),
                        "charge_amount": t_chg,
                        "paid_amount": paid_amt,
                        "remaining": rem_amt,
                        "status": row_status,
                        "payments": p_list,
                    })
                elif bill.track_settlement:
                    apt_obj = apt_by_id.get(aid)
                    active_apt_rows.append({
                        "apartment_id": aid,
                        "apartment_name": apt_obj.name if apt_obj else f"#{aid}",
                        "lease_id": lease.id,
                        "tenant_name": lease.tenant_name,
                        "charge_amount": t_chg,
                        "paid_amount": paid_amt,
                        "remaining": rem_amt,
                        "status": row_status,
                        "payments": p_list,
                    })
                    tenants_charge_total = _money(tenants_charge_total + t_chg)
                    tenants_paid_total = _money(tenants_paid_total + min(t_chg, paid_amt))

            if bill.track_settlement and active_apt_rows:
                bill_remaining = _money(max(ZERO, tenants_charge_total - tenants_paid_total))
                is_settled = bill_remaining <= CENT
                if include_settled or not is_settled:
                    expenses_list.append({
                        "bill_id": bill.id,
                        "building_id": bld.id,
                        "building_name": bld_names[bld.id],
                        "shared_supply_id": bill.shared_supply_id,
                        "supply_name": bill.shared_supply.name if bill.shared_supply else None,
                        "title": title,
                        "bill_type": bill.bill_type,
                        "bill_date": bill.bill_date,
                        "year": b_year,
                        "month": b_month,
                        "period": period_str,
                        "total_cost": _money(bill.amount),
                        "tenants_charge_total": tenants_charge_total,
                        "tenants_paid_total": tenants_paid_total,
                        "owner_charge_total": owner_charge_total,
                        "remaining": bill_remaining,
                        "is_settled": is_settled,
                        "apartments": active_apt_rows,
                    })

    departed_debts = _build_departed_debts(
        db,
        departed_lease_ids,
        lease_by_id,
        apt_by_id,
        bld_names,
        departed_items_by_lease,
        departed_bill_lease_map,
        payments_by_apt,
        leases_by_apt,
        include_settled,
    )
    return {
        "expenses": expenses_list,
        "departed_debts": departed_debts,
        "unsettled_count": sum(1 for e in expenses_list if not e["is_settled"]),
        "departed_debts_count": sum(1 for d in departed_debts if d["remaining_debt"] > CENT),
    }
