"""Υπολογισμός μηνιαίου πίνακα κοινοχρήστων ανά κτήριο και διαμέρισμα."""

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
    build_leases_by_apartment,
    resolve_active_lease_from_list,
)
from app.calculator.settlement import (
    _compute_building_bill_charges,
    _load_bills,
    get_tenant_ledger_summary,
    preload_oil_maps,
)
from app.calculator.supplies import (
    calculate_bill_distribution,
    calculate_shared_supply_distribution,
)
from app.models.models import (
    Apartment,
    AllocationProfile,
    AllocationProfileApartment,
    MonthlySetting,
    OilPurchase,
    SharedSupply,
    SharedSupplyApartment,
    TenantPayment,
)


def build_shared_context(db, building_ids: list[int] | None = None) -> dict:
    """Φορτώνει εφάπαξ (request-scoped) όλα τα δεδομένα που χρειάζονται οι υπολογισμοί κοινοχρήστων/dashboard.

    `building_ids=None` → όλα τα κτήρια. Επιστρέφει dict με κλειδιά:
    `building_ids`, `apartments` (ταξινομημένα), `apartments_by_building`, `apt_names`, `leases_by_apt` (όλα τα
    διαμερίσματα), `bills`, `bills_by_building`, `bills_by_supply`, `charges_by_building`, `supplies_by_building`,
    `supply_names`, `payments_by_apt`, `monthly_settings` {(building_id, year, month): MonthlySetting},
    `oil_settings_by_building`, `oil_allocs`, `oil_payments`, `purchases_by_id`.
    Το σύνολο των queries είναι σταθερό (ανεξάρτητο του πλήθους διαμερισμάτων/δαπανών).
    """
    apt_stmt = select(Apartment).order_by(Apartment.building_id, Apartment.sort_order, Apartment.id)
    if building_ids is not None:
        apt_stmt = apt_stmt.where(Apartment.building_id.in_(list(building_ids)))
    apartments = list(db.scalars(apt_stmt))
    apartments_by_building: dict[int, list[Apartment]] = defaultdict(list)
    for apt in apartments:
        apartments_by_building[apt.building_id].append(apt)
    bids = sorted(apartments_by_building) if building_ids is None else sorted(set(building_ids))
    apt_ids = [a.id for a in apartments]

    apt_names = {row[0]: row[1] for row in db.execute(select(Apartment.id, Apartment.name)).all()}
    leases_by_apt = build_leases_by_apartment(db)

    bills = _load_bills(db, bids)
    bills_by_building: dict[int, list] = defaultdict(list)
    bills_by_supply: dict[int, list] = defaultdict(list)
    for b in bills:
        bills_by_building[b.building_id].append(b)
        if b.shared_supply_id is not None:
            bills_by_supply[b.shared_supply_id].append(b)

    charges_by_building = {
        bid: _compute_building_bill_charges(
            db,
            bid,
            leases_by_apt=leases_by_apt,
            bills=bills_by_building.get(bid, []),
            apt_names=apt_names,
        )
        for bid in bids
    }

    supplies_by_building: dict[int, list[SharedSupply]] = defaultdict(list)
    supply_names: dict[int, str] = {}
    if bids:
        supply_stmt = (
            select(SharedSupply)
            .where(SharedSupply.building_id.in_(bids), SharedSupply.is_active.is_(True))
            .options(
                selectinload(SharedSupply.members).selectinload(SharedSupplyApartment.apartment),
                selectinload(SharedSupply.meter_type),
                selectinload(SharedSupply.allocation_profile)
                .selectinload(AllocationProfile.members)
                .selectinload(AllocationProfileApartment.apartment),
            )
            .order_by(SharedSupply.sort_order, SharedSupply.id)
        )
        for sup in db.scalars(supply_stmt):
            supplies_by_building[sup.building_id].append(sup)
            supply_names[sup.id] = sup.name

    payments_by_apt: dict[int, list[TenantPayment]] = defaultdict(list)
    if apt_ids:
        pay_stmt = (
            select(TenantPayment)
            .where(TenantPayment.apartment_id.in_(apt_ids))
            .options(
                selectinload(TenantPayment.bill_allocations),
                selectinload(TenantPayment.reserved_supply),
            )
            .order_by(TenantPayment.id)
        )
        for p in db.scalars(pay_stmt):
            payments_by_apt[p.apartment_id].append(p)

    monthly_settings: dict[tuple[int, int, int], MonthlySetting] = {}
    oil_settings_by_building: dict[int, list[MonthlySetting]] = defaultdict(list)
    all_oil_settings: list[MonthlySetting] = []
    if bids:
        for ms in db.scalars(
            select(MonthlySetting).where(MonthlySetting.building_id.in_(bids)).order_by(MonthlySetting.id)
        ):
            monthly_settings.setdefault((ms.building_id, ms.billing_year, ms.billing_month), ms)
            if ms.included_oil_purchase_id:
                oil_settings_by_building[ms.building_id].append(ms)
                all_oil_settings.append(ms)

    oil_allocs, oil_payments = preload_oil_maps(db, all_oil_settings, apt_ids)
    purchase_ids = sorted({ms.included_oil_purchase_id for ms in all_oil_settings})
    purchases_by_id = (
        {p.id: p for p in db.scalars(select(OilPurchase).where(OilPurchase.id.in_(purchase_ids)))}
        if purchase_ids
        else {}
    )

    return {
        "building_ids": set(bids),
        "apartments": apartments,
        "apartments_by_building": apartments_by_building,
        "apt_names": apt_names,
        "leases_by_apt": leases_by_apt,
        "bills": bills,
        "bills_by_building": bills_by_building,
        "bills_by_supply": bills_by_supply,
        "charges_by_building": charges_by_building,
        "supplies_by_building": supplies_by_building,
        "supply_names": supply_names,
        "payments_by_apt": payments_by_apt,
        "monthly_settings": monthly_settings,
        "oil_settings_by_building": oil_settings_by_building,
        "oil_allocs": oil_allocs,
        "oil_payments": oil_payments,
        "purchases_by_id": purchases_by_id,
    }


def ledger_preloaded(ctx: dict, apartment: Apartment) -> dict:
    """Συνθέτει το `preloaded` dict του `get_tenant_ledger_summary` από το κοινό context."""
    bid = apartment.building_id
    return {
        "apartment": apartment,
        "leases_by_apt": ctx["leases_by_apt"],
        "charges_map": ctx["charges_by_building"].get(bid, {}),
        "building_bills": ctx["bills_by_building"].get(bid, []),
        "apt_payments": ctx["payments_by_apt"].get(apartment.id, []),
        "oil_settings": ctx["oil_settings_by_building"].get(bid, []),
        "oil_allocs": ctx["oil_allocs"],
        "oil_payments": ctx["oil_payments"],
        "supply_names": ctx["supply_names"],
    }


def calculate_monthly_utilities(db, building_id, year, month, *, shared_ctx=None):
    """Υπολογίζει μηνιαία κοινόχρηστα ανά διαμέρισμα από το ενιαίο μοντέλο δαπανών (SharedSupplyBill).

    Το προαιρετικό `shared_ctx` (αποτέλεσμα `build_shared_context`) επαναχρησιμοποιείται από τον καλούντα
    (π.χ. `calculate_dashboard`) ώστε να μην επαναλαμβάνονται τα batch queries ανά κτήριο.
    """
    ctx = shared_ctx
    if ctx is None or building_id not in ctx["building_ids"]:
        ctx = build_shared_context(db, [building_id])

    period_start = date(year, month, 1)
    leases_by_apt = ctx["leases_by_apt"]
    apt_names = ctx["apt_names"]
    apartments = ctx["apartments_by_building"].get(building_id, [])

    statuses = []
    for apartment in apartments:
        status, is_first_month, lease = resolve_active_lease_from_list(
            leases_by_apt.get(apartment.id, ()), year, month
        )
        statuses.append({"apartment": apartment, "status": status, "lease": lease, "is_first_month": is_first_month})

    sup_general_tenant = {a.id: ZERO for a in apartments}
    sup_general_owner = {a.id: ZERO for a in apartments}
    sup_heating_tenant = {a.id: ZERO for a in apartments}
    sup_heating_owner = {a.id: ZERO for a in apartments}
    sup_general_total = ZERO
    sup_heating_total = ZERO
    supply_breakdown = []
    apt_supply_charges = {a.id: [] for a in apartments}

    # 1. Δαπάνες συνδεδεμένες με ενεργές παροχές (με include_in_monthly_sheet=True σε επίπεδο δαπάνης)
    for sup in ctx["supplies_by_building"].get(building_id, []):
        bills_sup = ctx["bills_by_supply"].get(sup.id, [])
        if not bills_sup:
            continue
        dist_list = calculate_shared_supply_distribution(
            sup, bills_sup, db=db, leases_by_apt=leases_by_apt, apt_names_cache=apt_names
        )
        sup_total = ZERO
        sup_apt_t = {a.id: ZERO for a in apartments}
        sup_apt_o = {a.id: ZERO for a in apartments}
        has_period_bills = False

        for b, d in zip(bills_sup, dist_list):
            if _bill_period(b) != (year, month):
                continue
            if not b.include_in_monthly_sheet or b.allocation_target == "owner_only":
                continue
            has_period_bills = True
            b_amt = _decimal(b.amount)
            sup_total += b_amt
            for item in d["breakdown"]:
                aid = item["apartment_id"]
                t_chg = _decimal(item.get("tenant_charge", item["amount"]))
                o_chg = _decimal(item.get("owner_charge", ZERO))
                sup_apt_t[aid] = sup_apt_t.get(aid, ZERO) + t_chg
                sup_apt_o[aid] = sup_apt_o.get(aid, ZERO) + o_chg

        if has_period_bills:
            is_oil_sup = bool(getattr(sup, "is_oil", False))
            if is_oil_sup:
                sup_heating_total += sup_total
                for aid in sup_apt_t:
                    sup_heating_tenant[aid] = sup_heating_tenant.get(aid, ZERO) + sup_apt_t[aid]
                    sup_heating_owner[aid] = sup_heating_owner.get(aid, ZERO) + sup_apt_o[aid]
            else:
                sup_general_total += sup_total
                for aid in sup_apt_t:
                    sup_general_tenant[aid] = sup_general_tenant.get(aid, ZERO) + sup_apt_t[aid]
                    sup_general_owner[aid] = sup_general_owner.get(aid, ZERO) + sup_apt_o[aid]

            supply_breakdown.append({
                "supply_id": sup.id,
                "supply_name": sup.name,
                "is_oil": is_oil_sup,
                "total_amount": _money(sup_total),
                "apartments": {
                    aid: {
                        "tenant_charge": _money(sup_apt_t[aid]),
                        "owner_charge": _money(sup_apt_o[aid]),
                    }
                    for aid in sup_apt_t
                },
            })
            for aid in sup_apt_t:
                if aid in apt_supply_charges:
                    apt_supply_charges[aid].append({
                        "supply_id": sup.id,
                        "supply_name": sup.name,
                        "is_oil": is_oil_sup,
                        "tenant_charge": _money(sup_apt_t[aid]),
                        "owner_charge": _money(sup_apt_o[aid]),
                    })

    # 2. Αυτόνομες (έκτακτες) δαπάνες χωρίς παροχή με include_in_monthly_sheet=True
    standalone_bills = [
        b
        for b in ctx["bills_by_building"].get(building_id, [])
        if b.shared_supply_id is None and b.include_in_monthly_sheet
    ]

    for b in standalone_bills:
        if _bill_period(b) != (year, month) or b.allocation_target == "owner_only":
            continue
        dist = calculate_bill_distribution(b, db=db, leases_by_apt=leases_by_apt, apt_names_cache=apt_names)
        b_amt = _decimal(b.amount)
        sup_general_total += b_amt
        b_apt_t = {a.id: ZERO for a in apartments}
        b_apt_o = {a.id: ZERO for a in apartments}
        for item in dist["breakdown"]:
            aid = item["apartment_id"]
            t_chg = _decimal(item.get("tenant_charge", item["amount"]))
            o_chg = _decimal(item.get("owner_charge", ZERO))
            b_apt_t[aid] = b_apt_t.get(aid, ZERO) + t_chg
            b_apt_o[aid] = b_apt_o.get(aid, ZERO) + o_chg
            sup_general_tenant[aid] = sup_general_tenant.get(aid, ZERO) + t_chg
            sup_general_owner[aid] = sup_general_owner.get(aid, ZERO) + o_chg

        label = (b.description or "").strip() or b.bill_type or f"Δαπάνη #{b.id}"
        supply_breakdown.append({
            "supply_id": None,
            "bill_id": b.id,
            "supply_name": label,
            "is_oil": False,
            "total_amount": _money(b_amt),
            "apartments": {
                aid: {
                    "tenant_charge": _money(b_apt_t[aid]),
                    "owner_charge": _money(b_apt_o[aid]),
                }
                for aid in b_apt_t
            },
        })
        for aid in b_apt_t:
            if aid in apt_supply_charges:
                apt_supply_charges[aid].append({
                    "supply_id": None,
                    "bill_id": b.id,
                    "supply_name": label,
                    "is_oil": False,
                    "tenant_charge": _money(b_apt_t[aid]),
                    "owner_charge": _money(b_apt_o[aid]),
                })

    general_total = sup_general_total
    heating_total = sup_heating_total

    monthly_setting = ctx["monthly_settings"].get((building_id, year, month))
    included_purchase = None
    if monthly_setting and monthly_setting.included_oil_purchase_id:
        included_purchase = ctx["purchases_by_id"].get(monthly_setting.included_oil_purchase_id)

    oil_allocs = ctx["oil_allocs"]
    oil_payments = ctx["oil_payments"]

    rows = []
    for item in statuses:
        apartment = item["apartment"]
        status = item["status"]
        lease = item["lease"]
        tenant_name = lease.tenant_name if lease else apartment.owner_name

        general_owner_charge = _money(sup_general_owner.get(apartment.id, ZERO))
        heating_owner_charge = _money(sup_heating_owner.get(apartment.id, ZERO))
        general_tenant_charge = _money(sup_general_tenant.get(apartment.id, ZERO))
        heating_tenant_charge = _money(sup_heating_tenant.get(apartment.id, ZERO))

        oil_purchase_charge = ZERO
        oil_purchase_payments = ZERO
        if included_purchase:
            oil_key = (included_purchase.id, apartment.id)
            oil_purchase_charge = oil_allocs.get(oil_key, ZERO)
            oil_purchase_payments = oil_payments.get(oil_key, ZERO)

        oil_purchase_balance = _money(oil_purchase_charge - oil_purchase_payments)

        ledger = get_tenant_ledger_summary(
            db, apartment.id, year, month, preloaded=ledger_preloaded(ctx, apartment)
        )
        previous_balance = ledger["previous_balance"]
        paid_amount = ledger["paid_amount"]

        apt_payments = ctx["payments_by_apt"].get(apartment.id, [])
        tenant_month_payments = [
            p for p in apt_payments if p.billing_year == year and p.billing_month == month
        ]
        payment_dates = sorted({
            payment.utilities_payment_date
            for payment in tenant_month_payments
            if payment.utilities_payment_date
        })

        monthly_charge = _money(
            general_tenant_charge
            + heating_tenant_charge
            + oil_purchase_balance
        )
        diff = _money(previous_balance + monthly_charge - paid_amount)
        next_balance = ZERO if abs(diff) <= CENT else diff

        later_payments = sorted(
            (
                p
                for p in apt_payments
                if p.utilities_payment_date is not None
                and p.utilities_payment_date >= period_start
                and _decimal(p.utilities_amount_paid) > ZERO
                and p.reserved_supply_id is None
            ),
            key=lambda p: (p.utilities_payment_date, p.id),
        )

        cumulative = ZERO
        later_payment_date = None
        for payment in later_payments:
            cumulative += _decimal(payment.utilities_amount_paid)
            if cumulative >= monthly_charge:
                later_payment_date = payment.utilities_payment_date
                break

        rows.append({
            "apartment_id": apartment.id,
            "apartment_name": apartment.name,
            "status": status,
            "lease": lease,
            "tenant_name": tenant_name,
            "is_first_month": item["is_first_month"],
            "general_tenant_charge": general_tenant_charge,
            "general_owner_charge": general_owner_charge,
            "heating_tenant_charge": heating_tenant_charge,
            "heating_owner_charge": heating_owner_charge,
            "supply_charges": apt_supply_charges.get(apartment.id, []),
            "oil_purchase_charge": _money(oil_purchase_charge),
            "oil_purchase_payments": _money(oil_purchase_payments),
            "oil_purchase_balance": oil_purchase_balance,
            "previous_balance": previous_balance,
            "monthly_charge": monthly_charge,
            "paid_amount": paid_amount,
            "payment_dates": payment_dates,
            "next_month_balance": next_balance,
            "special_tracking": ledger["special_tracking"],
            "find_later_utilities_payment_date": later_payment_date,
        })

    return {
        "year": year,
        "month": month,
        "building_id": building_id,
        "included_oil_purchase": included_purchase,
        "general_total": _money(general_total),
        "heating_total": _money(heating_total),
        "supply_breakdown": supply_breakdown,
        "apartments": rows,
    }
