"""Υπολογισμός KPIs, Ταμείου, Υπενθυμίσεων & συγκεντρωτικών γραμμών Επισκόπησης (Dashboard)."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import selectinload

from app.calculator.common import (
    ZERO,
    _bill_period,
    _decimal,
    _money,
    resolve_active_lease_from_list,
)
from app.calculator.settlement import get_tenant_ledger_summary, get_unsettled_expenses
from app.calculator.supplies import calculate_shared_supply_distribution
from app.calculator.utilities import build_shared_context, calculate_monthly_utilities, ledger_preloaded
from app.models.models import (
    Apartment,
    Building,
    Lease,
    MaintenanceTask,
    OilPayment,
    OilTankBalance,
    RecurringExpenseRule,
    RecurringOccurrenceLog,
    SharedSupplyBill,
    TenantPayment,
)

_PRIORITY_ORDER = {"high": 0, "normal": 1, "low": 2}


def _window_cycle_year(start_month: int, end_month: int, year: int, month: int) -> int | None:
    """Επιστρέφει το cycle_year αν ο μήνας είναι εντός [start_month, end_month], αλλιώς None."""
    if start_month <= end_month:
        if start_month <= month <= end_month:
            return year
        return None
    # Wrap-around (π.χ. Νοέμβριος–Φεβρουάριος: start=11, end=2)
    if month >= start_month:
        return year
    if month <= end_month:
        return year - 1
    return None


def _is_fixed_cycle_due(rule: RecurringExpenseRule, year: int, month: int) -> bool:
    interval = int(rule.interval_months or 1)
    if interval <= 0:
        interval = 1
    anchor = int(rule.anchor_month or 1)
    if interval <= 12 and (12 % interval == 0):
        return ((month - anchor) % interval) == 0
    anchor_year = rule.created_at.year if rule.created_at else year
    diff = (year - anchor_year) * 12 + (month - anchor)
    return diff >= 0 and (diff % interval) == 0


def get_active_reminders(
    db,
    year: int,
    month: int,
    building_id: int | None = None,
) -> list[dict]:
    """Επιστρέφει ενεργές υπενθυμίσεις επαναλαμβανόμενων δαπανών για (year, month).

    - Παράθυρα (`windowed`): ενεργά όσο `month` είναι εντός `[start_month, end_month]`
      και δεν υπάρχει `completed`/`skipped` log για τον κύκλο. Λήγουν αυτόματα μετά το `end_month`.
    - Σταθερού κύκλου (`fixed_cycle`): ενεργά στον μήνα κύκλου εφόσον δεν έχουν ολοκληρωθεί/παραλειφθεί.
    """
    stmt = (
        select(RecurringExpenseRule)
        .where(RecurringExpenseRule.is_active.is_(True))
        .options(
            selectinload(RecurringExpenseRule.windows),
            selectinload(RecurringExpenseRule.occurrence_logs),
            selectinload(RecurringExpenseRule.building),
        )
        .order_by(RecurringExpenseRule.building_id.asc(), RecurringExpenseRule.id.asc())
    )
    if building_id is not None:
        stmt = stmt.where(RecurringExpenseRule.building_id == building_id)

    rules = list(db.scalars(stmt))
    reminders: list[dict] = []

    for rule in rules:
        bld_name = rule.building.name if rule.building else ""
        logs: list[RecurringOccurrenceLog] = list(rule.occurrence_logs)

        if rule.schedule_type == "windowed":
            for win in rule.windows:
                cycle_year = _window_cycle_year(win.start_month, win.end_month, year, month)
                if cycle_year is None:
                    continue
                valid_years = {cycle_year, year} if win.start_month > win.end_month else {cycle_year}
                already_handled = any(
                    log.window_id == win.id
                    and log.occurrence_year in valid_years
                    and log.status in ("completed", "skipped")
                    for log in logs
                )
                if already_handled:
                    continue
                est_amt = win.estimated_amount if win.estimated_amount is not None else rule.estimated_amount
                reminders.append({
                    "rule_id": rule.id,
                    "window_id": win.id,
                    "building_id": rule.building_id,
                    "building_name": bld_name,
                    "shared_supply_id": rule.shared_supply_id,
                    "title": rule.title,
                    "window_label": win.label,
                    "schedule_type": rule.schedule_type,
                    "start_month": win.start_month,
                    "end_month": win.end_month,
                    "occurrence_year": cycle_year,
                    "occurrence_month": month,
                    "estimated_amount": _money(est_amt) if est_amt is not None else None,
                    "is_prepaid_or_free": bool(win.is_prepaid_or_free),
                    "allocation_target": rule.allocation_target,
                    "allocation_profile_id": rule.allocation_profile_id,
                    "track_settlement": bool(rule.track_settlement),
                    "notes": rule.notes,
                })
        else:
            if not _is_fixed_cycle_due(rule, year, month):
                continue
            already_handled = any(
                log.window_id is None
                and log.occurrence_year == year
                and log.occurrence_month == month
                and log.status in ("completed", "skipped")
                for log in logs
            )
            if already_handled:
                continue
            reminders.append({
                "rule_id": rule.id,
                "window_id": None,
                "building_id": rule.building_id,
                "building_name": bld_name,
                "shared_supply_id": rule.shared_supply_id,
                "title": rule.title,
                "window_label": None,
                "schedule_type": rule.schedule_type,
                "start_month": month,
                "end_month": month,
                "occurrence_year": year,
                "occurrence_month": month,
                "estimated_amount": _money(rule.estimated_amount) if rule.estimated_amount is not None else None,
                "is_prepaid_or_free": False,
                "allocation_target": rule.allocation_target,
                "allocation_profile_id": rule.allocation_profile_id,
                "track_settlement": bool(rule.track_settlement),
                "notes": rule.notes,
            })

    return reminders


def get_pending_tasks(db, building_id: int | None = None) -> list[dict]:
    """Επιστρέφει τις εκκρεμείς (pending / in_progress) εργασίες συντήρησης To-Do."""
    stmt = (
        select(MaintenanceTask)
        .where(MaintenanceTask.status.in_(("pending", "in_progress")))
        .options(
            selectinload(MaintenanceTask.building),
            selectinload(MaintenanceTask.apartment),
        )
    )
    if building_id is not None:
        stmt = stmt.where(MaintenanceTask.building_id == building_id)

    tasks = list(db.scalars(stmt))
    tasks.sort(
        key=lambda t: (
            _PRIORITY_ORDER.get(t.priority, 1),
            t.due_date is None,
            t.due_date or t.created_at.date(),
            t.id,
        )
    )

    return [
        {
            "id": t.id,
            "building_id": t.building_id,
            "building_name": t.building.name if t.building else "",
            "apartment_id": t.apartment_id,
            "apartment_name": t.apartment.name if t.apartment else None,
            "title": t.title,
            "description": t.description,
            "priority": t.priority,
            "status": t.status,
            "due_date": t.due_date,
            "estimated_cost": _money(t.estimated_cost) if t.estimated_cost is not None else None,
            "linked_bill_id": t.linked_bill_id,
        }
        for t in tasks
    ]


def calculate_reserve_fund(db, year: int, month: int, buildings: dict[int, Building]) -> list[dict]:
    """Υπολογίζει το Ταμείο / Αποθεματικό ανά κτήριο έως και την περίοδο (year, month).

    Τύπος: `initial_reserve_fund + utilities_collected - paid_building_expenses - oil_refunds`.
    Εμφανίζεται (`visible=True`) όταν `initial_reserve_fund > 0` ή υπάρχουν κινήσεις.
    """
    target_period = (year, month)
    apt_to_bld = {
        a.id: a.building_id
        for a in db.scalars(select(Apartment))
    }

    collected_by_bld: dict[int, Decimal] = {bid: ZERO for bid in buildings}
    payments = list(
        db.scalars(
            select(TenantPayment).where(
                or_(
                    TenantPayment.billing_year < year,
                    and_(
                        TenantPayment.billing_year == year,
                        TenantPayment.billing_month <= month,
                    ),
                )
            )
        )
    )
    for p in payments:
        if p.settlement_source == "write_off":
            continue
        bid = apt_to_bld.get(p.apartment_id)
        if bid in collected_by_bld:
            collected_by_bld[bid] = _money(collected_by_bld[bid] + _decimal(p.utilities_amount_paid))

    paid_expenses_by_bld: dict[int, Decimal] = {bid: ZERO for bid in buildings}
    bills = list(
        db.scalars(
            select(SharedSupplyBill).where(
                SharedSupplyBill.allocation_target != "owner_only",
                SharedSupplyBill.payment_date.is_not(None),
            )
        )
    )
    for b in bills:
        if b.building_id not in paid_expenses_by_bld:
            continue
        if _bill_period(b) <= target_period:
            paid_expenses_by_bld[b.building_id] = _money(
                paid_expenses_by_bld[b.building_id] + _decimal(b.amount)
            )

    oil_refunds_by_bld: dict[int, Decimal] = {bid: ZERO for bid in buildings}
    refund_leases = list(
        db.scalars(
            select(Lease).where(Lease.oil_refund_amount > ZERO)
        )
    )
    for l_obj in refund_leases:
        bid = apt_to_bld.get(l_obj.apartment_id)
        if bid not in oil_refunds_by_bld:
            continue
        if l_obj.oil_refund_date is not None:
            if (l_obj.oil_refund_date.year, l_obj.oil_refund_date.month) > target_period:
                continue
        oil_refunds_by_bld[bid] = _money(oil_refunds_by_bld[bid] + _decimal(l_obj.oil_refund_amount))

    result: list[dict] = []
    for bid, bld in buildings.items():
        initial = _money(bld.initial_reserve_fund)
        collected = _money(collected_by_bld.get(bid, ZERO))
        paid_exp = _money(paid_expenses_by_bld.get(bid, ZERO))
        refunds = _money(oil_refunds_by_bld.get(bid, ZERO))
        balance = _money(initial + collected - paid_exp - refunds)
        visible = bool(initial > ZERO or collected > ZERO or paid_exp > ZERO or refunds > ZERO)
        result.append({
            "building_id": bid,
            "building_name": bld.name,
            "initial_reserve_fund": initial,
            "utilities_collected": collected,
            "paid_building_expenses": paid_exp,
            "oil_refunds": refunds,
            "balance": balance,
            "visible": visible,
        })
    return result


def calculate_dashboard(db, year, month):
    """KPIs συνολικά & ανά κτήριο, αναλυτικές γραμμές (Ενοίκια, Τακτικά, Ειδική Παρακολούθηση),
    ανεξόφλητες δαπάνες, αποθεματικό κτηρίου και υπενθυμίσεις/εκκρεμότητες."""
    buildings = {b.id: b for b in db.scalars(select(Building).order_by(Building.id))}

    # Εφάπαξ preloading σε επίπεδο αιτήματος (leases, δαπάνες, χρεώσεις, πληρωμές, πετρέλαιο, παροχές)
    ctx = build_shared_context(db, list(buildings))
    apartments = ctx["apartments"]
    leases_by_apt = ctx["leases_by_apt"]
    payments_by_apt = ctx["payments_by_apt"]

    utilities_by_apt = {}
    purchase_by_building = {}
    for b_id in buildings:
        res = calculate_monthly_utilities(db, b_id, year, month, shared_ctx=ctx)
        purchase_by_building[b_id] = res.get("included_oil_purchase")
        for r in res["apartments"]:
            utilities_by_apt[r["apartment_id"]] = r

    tank_pending_by_apt = {}
    for r in db.scalars(select(OilTankBalance).where(OilTankBalance.paid_date.is_(None))):
        tank_pending_by_apt[r.apartment_id] = tank_pending_by_apt.get(r.apartment_id, ZERO) + _decimal(r.charge_amount)

    # Υπολογισμός αυτόνομων Κοινών Παροχών ανά διαμέρισμα (legacy backward compatibility)
    ss_charge_by_apt = {}
    ss_paid_by_apt = {}
    ss_unpaid_by_apt = {}
    off_sheet_supplies = [
        sup
        for sups in ctx["supplies_by_building"].values()
        for sup in sups
        if not sup.include_in_monthly_sheet
    ]
    for sup in off_sheet_supplies:
        bills_sup = ctx["bills_by_supply"].get(sup.id, [])
        dist_list = calculate_shared_supply_distribution(
            sup, bills_sup, db=db, leases_by_apt=leases_by_apt, apt_names_cache=ctx["apt_names"]
        )
        for b, d in zip(bills_sup, dist_list):
            if _bill_period(b) > (year, month):
                continue
            for item in d["breakdown"]:
                aid = item["apartment_id"]
                amt = _money(item["amount"])
                if amt <= ZERO:
                    continue
                ss_charge_by_apt[aid] = ss_charge_by_apt.get(aid, ZERO) + amt
                if item.get("paid_date"):
                    ss_paid_by_apt[aid] = ss_paid_by_apt.get(aid, ZERO) + amt
                else:
                    ss_unpaid_by_apt[aid] = ss_unpaid_by_apt.get(aid, ZERO) + amt

    # Αδιάθετες προκαταβολές πετρελαίου ανά διαμέρισμα (1 query αντί ενός ανά διαμέρισμα)
    unused_advances_by_apt: dict[int, Decimal] = {}
    for op in db.scalars(
        select(OilPayment).where(
            OilPayment.payment_type == "Προκαταβολή",
            OilPayment.oil_purchase_id.is_(None),
        )
    ):
        unused_advances_by_apt[op.apartment_id] = unused_advances_by_apt.get(op.apartment_id, ZERO) + _decimal(op.amount)

    reserve_fund_list = calculate_reserve_fund(db, year, month, buildings)
    reserve_by_bld = {rf["building_id"]: rf for rf in reserve_fund_list}

    unpaid_rent_total = ZERO
    unpaid_utilities_total = ZERO
    shared_supplies_unpaid_total = ZERO
    oil_pending_total = ZERO
    special_tracking_unpaid_total = ZERO
    special_tracking_advances_total = ZERO

    building_totals = {
        b.id: {
            "building_id": b.id,
            "building_name": b.name,
            "unpaid_rent": ZERO,
            "unpaid_utilities": ZERO,
            "shared_supplies_unpaid": ZERO,
            "oil_pending": ZERO,
            "special_tracking_unpaid": ZERO,
            "special_tracking_advances": ZERO,
        }
        for b in buildings.values()
    }

    special_columns_map: dict[int, dict] = {}
    rows = []

    for apt in apartments:
        building = buildings.get(apt.building_id)
        building_name = building.name if building else "—"
        status, is_first_month, lease = resolve_active_lease_from_list(leases_by_apt.get(apt.id, ()), year, month)

        tenant_name = lease.tenant_name if lease else (apt.owner_name or "—")
        is_owner_occupied = bool(
            (lease and lease.is_owner_occupied)
            or (apt.owner_name and tenant_name and apt.owner_name.strip() == tenant_name.strip())
        )
        is_closed = status == "Κ"
        is_muted = is_closed or is_owner_occupied

        start_date_str = lease.start_date.strftime("%d/%m/%Y") if (lease and lease.start_date and not is_closed) else ""
        end_date_str = lease.end_date.strftime("%d/%m/%Y") if (lease and lease.end_date and not is_closed) else ""
        monthly_rent = _money(lease.monthly_rent) if (status == "Α" and lease and not is_owner_occupied) else ZERO

        apt_payments = payments_by_apt.get(apt.id, [])
        curr_payments = [p for p in apt_payments if p.billing_year == year and p.billing_month == month]
        rent_paid = _money(sum((_decimal(p.rent_amount_paid) for p in curr_payments), ZERO))

        rent_unpaid = ZERO
        if status == "Α" and lease and not is_owner_occupied and monthly_rent > ZERO:
            lease_from = (lease.start_date.year, lease.start_date.month)
            recorded_payments = [
                p
                for p in apt_payments
                if lease_from <= (p.billing_year, p.billing_month) <= (year, month)
            ]
            distinct_months = {(p.billing_year, p.billing_month) for p in recorded_payments}
            distinct_months.add((year, month))
            expected_rent = monthly_rent * Decimal(len(distinct_months))
            total_paid = sum((_decimal(p.rent_amount_paid) for p in recorded_payments), ZERO)
            rent_unpaid = max(ZERO, _money(expected_rent - total_paid))
        unpaid_rent_total += rent_unpaid

        u_row = utilities_by_apt.get(apt.id, {})
        apt_includes_utils = bool(apt.includes_utilities) and (bool(building.includes_utilities) if building else True)
        util_prev_balance = _money(u_row.get("previous_balance", ZERO)) if (not is_closed and apt_includes_utils) else ZERO
        util_monthly_charge = _money(u_row.get("monthly_charge", ZERO)) if (not is_closed and apt_includes_utils) else ZERO
        util_paid = _money(u_row.get("paid_amount", ZERO)) if (not is_closed and apt_includes_utils) else ZERO
        util_balance = _money(u_row.get("next_month_balance", ZERO)) if (not is_closed and apt_includes_utils) else ZERO
        util_unpaid = util_balance if (util_balance > ZERO and not is_muted) else ZERO
        unpaid_utilities_total += util_unpaid

        # Δαπάνες Ειδικής Παρακολούθησης & Δεσμευμένες Προκαταβολές: επαναχρήση του ledger που υπολογίστηκε ήδη
        special_tracking = u_row.get("special_tracking")
        if special_tracking is None:
            special_tracking = get_tenant_ledger_summary(
                db, apt.id, year, month, preloaded=ledger_preloaded(ctx, apt)
            )["special_tracking"]
        for sp_item in special_tracking["items"]:
            bid_key = sp_item["bill_id"]
            if bid_key not in special_columns_map:
                special_columns_map[bid_key] = {
                    "bill_id": bid_key,
                    "title": sp_item["title"],
                    "period": sp_item["period"],
                    "year": sp_item["year"],
                    "month": sp_item["month"],
                }

        apt_special_unpaid = special_tracking["balance"] if not is_muted else ZERO
        apt_special_advances = special_tracking["advances"] if not is_closed else ZERO
        special_tracking_unpaid_total = _money(special_tracking_unpaid_total + apt_special_unpaid)
        special_tracking_advances_total = _money(special_tracking_advances_total + apt_special_advances)

        ss_charge = _money(ss_charge_by_apt.get(apt.id, ZERO))
        ss_paid = _money(ss_paid_by_apt.get(apt.id, ZERO))
        ss_unpaid = _money(ss_unpaid_by_apt.get(apt.id, ZERO)) if not is_muted else ZERO
        shared_supplies_unpaid_total += ss_unpaid

        inc_purchase = purchase_by_building.get(apt.building_id)
        oil_purchase_label = ""
        oil_charge = ZERO
        oil_paid = ZERO
        oil_unpaid = ZERO

        if inc_purchase and apt_includes_utils:
            oil_purchase_label = f"{inc_purchase.purchase_date.strftime('%d/%m/%Y')} ({inc_purchase.liters:g} λ)"
            oil_charge = _money(u_row.get("oil_purchase_charge", ZERO))
            if not is_closed:
                oil_paid = _money(u_row.get("oil_purchase_payments", ZERO))
            oil_unpaid = max(ZERO, _money(oil_charge - oil_paid)) if not is_muted else ZERO

        unused_advances = ZERO
        if not is_closed and apt_includes_utils:
            unused_advances = _money(unused_advances_by_apt.get(apt.id, ZERO))

        tank_share = _money(tank_pending_by_apt.get(apt.id, ZERO)) if not is_closed else ZERO
        apt_oil_pending = oil_unpaid + tank_share
        oil_pending_total += apt_oil_pending

        if apt.building_id in building_totals:
            bt = building_totals[apt.building_id]
            bt["unpaid_rent"] += rent_unpaid
            bt["unpaid_utilities"] += util_unpaid
            bt["shared_supplies_unpaid"] += ss_unpaid
            bt["oil_pending"] += apt_oil_pending
            bt["special_tracking_unpaid"] += apt_special_unpaid
            bt["special_tracking_advances"] += apt_special_advances

        rows.append({
            "building_id": apt.building_id,
            "building_name": building_name,
            "apartment_id": apt.id,
            "apartment_name": apt.name,
            "status": status,
            "is_owner_occupied": is_owner_occupied,
            "includes_utilities": apt_includes_utils,
            "tenant_name": tenant_name,
            "start_date": start_date_str,
            "end_date": end_date_str,
            "monthly_rent": monthly_rent,
            "rent_paid": rent_paid,
            "rent_unpaid": rent_unpaid,
            "utilities_previous_balance": util_prev_balance,
            "utilities_monthly_charge": util_monthly_charge,
            "utilities_paid": util_paid,
            "utilities_balance": util_balance,
            "utilities_unpaid": util_unpaid,
            "special_tracking": special_tracking,
            "shared_supplies_charge": ss_charge,
            "shared_supplies_paid": ss_paid,
            "shared_supplies_unpaid": ss_unpaid,
            "oil_purchase": oil_purchase_label,
            "oil_charge": oil_charge,
            "oil_paid": oil_paid,
            "oil_unpaid": oil_unpaid,
            "oil_unused_advances": unused_advances,
            "oil_tank_share": tank_share,
        })

    by_building = [
        {
            "building_id": bt["building_id"],
            "building_name": bt["building_name"],
            "unpaid_rent": _money(bt["unpaid_rent"]),
            "unpaid_utilities": _money(bt["unpaid_utilities"]),
            "shared_supplies_unpaid": _money(bt["shared_supplies_unpaid"]),
            "oil_pending": _money(bt["oil_pending"]),
            "special_tracking_unpaid": _money(bt["special_tracking_unpaid"]),
            "special_tracking_advances": _money(bt["special_tracking_advances"]),
            "reserve_fund": reserve_by_bld.get(bt["building_id"]),
        }
        for bt in building_totals.values()
    ]

    unsettled_data = get_unsettled_expenses(
        db,
        include_settled=False,
        preloaded={
            "leases_by_apt": leases_by_apt,
            "charges_by_building": ctx["charges_by_building"],
            "all_bills": ctx["bills"],
            "all_payments": [p for plist in payments_by_apt.values() for p in plist],
        },
    )
    unsettled_summary = [
        {
            "bill_id": exp["bill_id"],
            "building_id": exp["building_id"],
            "building_name": exp["building_name"],
            "title": exp["title"],
            "period": exp["period"],
            "year": exp["year"],
            "month": exp["month"],
            "total_cost": exp["total_cost"],
            "tenants_charge_total": exp["tenants_charge_total"],
            "tenants_paid_total": exp["tenants_paid_total"],
            "remaining": exp["remaining"],
        }
        for exp in unsettled_data["expenses"]
    ]

    special_tracking_columns = sorted(
        special_columns_map.values(),
        key=lambda c: (c["year"], c["month"], c["bill_id"]),
    )

    active_reminders = get_active_reminders(db, year, month)
    pending_tasks = get_pending_tasks(db)

    return {
        "year": year,
        "month": month,
        "unpaid_rent": _money(unpaid_rent_total),
        "unpaid_utilities": _money(unpaid_utilities_total),
        "shared_supplies_unpaid": _money(shared_supplies_unpaid_total),
        "oil_pending": _money(oil_pending_total),
        "special_tracking_unpaid": _money(special_tracking_unpaid_total),
        "special_tracking_advances": _money(special_tracking_advances_total),
        "special_tracking_columns": special_tracking_columns,
        "by_building": by_building,
        "apartments": rows,
        "unsettled_summary": unsettled_summary,
        "unsettled_count": unsettled_data["unsettled_count"],
        "departed_debts_count": unsettled_data["departed_debts_count"],
        "reserve_fund": reserve_fund_list,
        "active_reminders": active_reminders,
        "pending_tasks": pending_tasks,
    }
