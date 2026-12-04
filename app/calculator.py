"""Κεντρικοί οικονομικοί υπολογισμοί με Decimal και λογική κοινοχρήστων."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import and_, or_, select

from app.models.models import (
    Apartment,
    Building,
    Lease,
    MonthlySetting,
    NaturalGasBill,
    OilPayment,
    OilPurchase,
    OilPurchaseAllocation,
    OilTankBalance,
    Receipt,
    SharedSupply,
    SharedSupplyBill,
    TenantPayment,
    UtilityBill,
)


ZERO = Decimal("0.00")
CENT = Decimal("0.01")
OWNER_SHARE = Decimal("0.30")
TENANT_SHARE = Decimal("0.70")


def _decimal(value) -> Decimal:
    if value is None:
        return ZERO
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _money(value) -> Decimal:
    value = _decimal(value)
    if abs(value) <= CENT:
        return ZERO
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _previous_month(year: int, month: int) -> tuple[int, int]:
    if month == 1:
        return year - 1, 12
    return year, month - 1


def get_active_lease(db, apartment_id, year, month):
    """Επιστρέφει (status, is_first_month, lease)."""
    period_start = date(year, month, 1)
    stmt = (
        select(Lease)
        .where(
            Lease.apartment_id == apartment_id,
            Lease.start_date <= period_start,
            or_(Lease.end_date.is_(None), Lease.end_date >= period_start),
        )
        .order_by(Lease.start_date.desc(), Lease.id.desc())
    )
    lease = db.scalars(stmt).first()
    if lease is None:
        return "Κ", False, None
    is_first_month = lease.start_date.year == year and lease.start_date.month == month
    return "Α", is_first_month, lease


def calculate_closed_redistribution(apartments_with_status, shares_attr):
    """Υπολογίζει ανακατανομή κοινοχρήστων 30%/70%."""
    items = list(apartments_with_status)

    def get_apartment(item):
        return item["apartment"] if isinstance(item, dict) else item.apartment

    def get_status(item):
        return item["status"] if isinstance(item, dict) else item.status

    nominal = {}
    closed = ZERO
    open_total = ZERO
    for item in items:
        apartment = get_apartment(item)
        status = get_status(item)
        nominal_share = _decimal(getattr(apartment, shares_attr))
        nominal[apartment.id] = nominal_share
        if status == "Κ":
            closed += nominal_share
        else:
            open_total += nominal_share

    result = {}
    if open_total == ZERO:
        for item in items:
            apartment = get_apartment(item)
            status = get_status(item)
            result[apartment.id] = OWNER_SHARE * nominal[apartment.id] if status == "Κ" else ZERO
        return result

    for item in items:
        apartment = get_apartment(item)
        status = get_status(item)
        nominal_share = nominal[apartment.id]
        if status == "Κ":
            adjusted = OWNER_SHARE * nominal_share
        else:
            adjusted = nominal_share + (TENANT_SHARE * closed * nominal_share / open_total)
        result[apartment.id] = adjusted
    return result


def _bill_amounts(db, building_id, year, month, bill_type):
    stmt = (
        select(UtilityBill)
        .where(
            UtilityBill.building_id == building_id,
            UtilityBill.billing_year == year,
            UtilityBill.billing_month == month,
            UtilityBill.bill_type == bill_type,
        )
    )
    bills = list(db.scalars(stmt))
    return sum((_decimal(bill.amount) for bill in bills), ZERO)


def calculate_monthly_utilities(db, building_id, year, month):
    """Υπολογίζει μηνιαία κοινόχρηστα ανά διαμέρισμα."""
    period_start = date(year, month, 1)
    apartments = list(db.scalars(
        select(Apartment)
        .where(Apartment.building_id == building_id)
        .order_by(Apartment.sort_order, Apartment.id)
    ))

    statuses = []
    for apartment in apartments:
        status, is_first_month, lease = get_active_lease(db, apartment.id, year, month)
        statuses.append({"apartment": apartment, "status": status, "lease": lease, "is_first_month": is_first_month})

    general_adjusted = calculate_closed_redistribution(statuses, "general_shares")
    heating_adjusted = calculate_closed_redistribution(statuses, "heating_shares")

    general_total = _bill_amounts(db, building_id, year, month, "Γενικό")
    heating_total = _bill_amounts(db, building_id, year, month, "Πετρελαίου")

    monthly_setting = db.scalars(
        select(MonthlySetting).where(
            MonthlySetting.building_id == building_id,
            MonthlySetting.billing_year == year,
            MonthlySetting.billing_month == month,
        )
    ).first()

    included_purchase = None
    if monthly_setting and monthly_setting.included_oil_purchase_id:
        included_purchase = db.get(OilPurchase, monthly_setting.included_oil_purchase_id)

    total_general_nominal = sum((_decimal(a.general_shares) for a in apartments), ZERO)
    total_heating_nominal = sum((_decimal(a.heating_shares) for a in apartments), ZERO)

    rows = []
    for item in statuses:
        apartment = item["apartment"]
        status = item["status"]
        lease = item["lease"]
        tenant_name = lease.tenant_name if lease else apartment.owner_name

        if total_general_nominal:
            general_tenant_share = general_adjusted[apartment.id]
            general_tenant_charge = _money(general_total * general_tenant_share / total_general_nominal)
        else:
            general_tenant_charge = ZERO

        if total_heating_nominal:
            heating_tenant_share = heating_adjusted[apartment.id]
            heating_tenant_charge = _money(heating_total * heating_tenant_share / total_heating_nominal)
        else:
            heating_tenant_charge = ZERO

        general_owner_charge = ZERO
        heating_owner_charge = ZERO
        if status == "Κ":
            general_owner_charge = general_tenant_charge
            heating_owner_charge = heating_tenant_charge
            general_tenant_charge = ZERO
            heating_tenant_charge = ZERO

        latest_receipt = db.scalars(
            select(Receipt)
            .where(
                Receipt.apartment_id == apartment.id,
                Receipt.tenant_name == tenant_name,
                or_(
                    Receipt.billing_year < year,
                    and_(Receipt.billing_year == year, Receipt.billing_month < month),
                ),
            )
            .order_by(Receipt.id.desc())
        ).first()
        previous_balance = _decimal(latest_receipt.carryover_balance) if latest_receipt else ZERO

        oil_purchase_charge = ZERO
        oil_purchase_payments = ZERO
        if included_purchase:
            allocation = db.scalars(
                select(OilPurchaseAllocation).where(
                    OilPurchaseAllocation.oil_purchase_id == included_purchase.id,
                    OilPurchaseAllocation.apartment_id == apartment.id,
                )
            ).first()
            oil_purchase_charge = _decimal(allocation.amount) if allocation else ZERO

            payments = db.scalars(
                select(OilPayment).where(
                    OilPayment.oil_purchase_id == included_purchase.id,
                    OilPayment.apartment_id == apartment.id,
                )
            )
            oil_purchase_payments = sum((_decimal(payment.amount) for payment in payments), ZERO)

        oil_purchase_balance = _money(oil_purchase_charge - oil_purchase_payments)

        tenant_month_payments = list(db.scalars(
            select(TenantPayment).where(
                TenantPayment.apartment_id == apartment.id,
                TenantPayment.billing_year == year,
                TenantPayment.billing_month == month,
            )
        ))
        paid_amount = sum((_decimal(payment.utilities_amount_paid) for payment in tenant_month_payments), ZERO)
        payment_dates = sorted({payment.utilities_payment_date for payment in tenant_month_payments if payment.utilities_payment_date})

        monthly_charge = _money(
            general_tenant_charge
            + heating_tenant_charge
            + oil_purchase_balance
        )
        diff = _money(previous_balance + monthly_charge - paid_amount)
        next_balance = ZERO if abs(diff) <= CENT else diff

        later_payments = db.scalars(
            select(TenantPayment)
            .where(
                TenantPayment.apartment_id == apartment.id,
                TenantPayment.utilities_payment_date.is_not(None),
                TenantPayment.utilities_payment_date >= period_start,
                TenantPayment.utilities_amount_paid > ZERO,
            )
            .order_by(TenantPayment.utilities_payment_date, TenantPayment.id)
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
            "general_tenant_charge": _money(general_tenant_charge),
            "general_owner_charge": _money(general_owner_charge),
            "heating_tenant_charge": _money(heating_tenant_charge),
            "heating_owner_charge": _money(heating_owner_charge),
            "oil_purchase_charge": _money(oil_purchase_charge),
            "oil_purchase_payments": _money(oil_purchase_payments),
            "oil_purchase_balance": oil_purchase_balance,
            "previous_balance": _money(previous_balance),
            "monthly_charge": monthly_charge,
            "paid_amount": _money(paid_amount),
            "payment_dates": payment_dates,
            "next_month_balance": next_balance,
            "find_later_utilities_payment_date": later_payment_date,
        })

    return {
        "year": year,
        "month": month,
        "building_id": building_id,
        "included_oil_purchase": included_purchase,
        "general_total": _money(general_total),
        "heating_total": _money(heating_total),
        "apartments": rows,
    }


def calculate_dashboard(db, year, month):
    """KPIs συνολικά & ανά κτήριο, και αναλυτικές γραμμές διαμερισμάτων (Επισκόπηση)."""
    apartments = list(
        db.scalars(
            select(Apartment).order_by(Apartment.building_id, Apartment.sort_order, Apartment.id)
        )
    )
    buildings = {b.id: b for b in db.scalars(select(Building).order_by(Building.id))}

    utilities_by_apt = {}
    purchase_by_building = {}
    for b_id in buildings:
        res = calculate_monthly_utilities(db, b_id, year, month)
        purchase_by_building[b_id] = res.get("included_oil_purchase")
        for r in res["apartments"]:
            utilities_by_apt[r["apartment_id"]] = r

    tank_pending_by_apt = {}
    for r in db.scalars(select(OilTankBalance).where(OilTankBalance.paid_date.is_(None))):
        tank_pending_by_apt[r.apartment_id] = tank_pending_by_apt.get(r.apartment_id, ZERO) + _decimal(r.charge_amount)

    # Υπολογισμός Κοινών Παροχών ανά διαμέρισμα (λογαριασμοί έως τον επιλεγμένο μήνα)
    ss_charge_by_apt = {}
    ss_paid_by_apt = {}
    ss_unpaid_by_apt = {}
    for sup in db.scalars(select(SharedSupply)):
        bills_sup = list(
            db.scalars(
                select(SharedSupplyBill)
                .where(SharedSupplyBill.shared_supply_id == sup.id)
                .order_by(SharedSupplyBill.bill_date.asc(), SharedSupplyBill.id.asc())
            )
        )
        for b, d in zip(bills_sup, calculate_shared_supply_distribution(sup, bills_sup)):
            if (b.bill_date.year, b.bill_date.month) > (year, month):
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

    unpaid_rent_total = ZERO
    unpaid_utilities_total = ZERO
    shared_supplies_unpaid_total = ZERO
    oil_pending_total = ZERO

    building_totals = {
        b.id: {
            "building_id": b.id,
            "building_name": b.name,
            "unpaid_rent": ZERO,
            "unpaid_utilities": ZERO,
            "shared_supplies_unpaid": ZERO,
            "oil_pending": ZERO,
        }
        for b in buildings.values()
    }

    rows = []

    for apt in apartments:
        building = buildings.get(apt.building_id)
        building_name = building.name if building else "—"
        status, is_first_month, lease = get_active_lease(db, apt.id, year, month)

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

        curr_payments = list(
            db.scalars(
                select(TenantPayment).where(
                    TenantPayment.apartment_id == apt.id,
                    TenantPayment.billing_year == year,
                    TenantPayment.billing_month == month,
                )
            )
        )
        rent_paid = _money(sum((_decimal(p.rent_amount_paid) for p in curr_payments), ZERO))

        rent_unpaid = ZERO
        if status == "Α" and lease and not is_owner_occupied and monthly_rent > ZERO:
            recorded_payments = list(
                db.scalars(
                    select(TenantPayment).where(
                        TenantPayment.apartment_id == apt.id,
                        or_(
                            TenantPayment.billing_year > lease.start_date.year,
                            and_(
                                TenantPayment.billing_year == lease.start_date.year,
                                TenantPayment.billing_month >= lease.start_date.month,
                            ),
                        ),
                        or_(
                            TenantPayment.billing_year < year,
                            and_(
                                TenantPayment.billing_year == year,
                                TenantPayment.billing_month <= month,
                            ),
                        ),
                    )
                )
            )
            distinct_months = {(p.billing_year, p.billing_month) for p in recorded_payments}
            distinct_months.add((year, month))
            expected_rent = monthly_rent * Decimal(len(distinct_months))
            total_paid = sum((_decimal(p.rent_amount_paid) for p in recorded_payments), ZERO)
            rent_unpaid = max(ZERO, _money(expected_rent - total_paid))
        unpaid_rent_total += rent_unpaid

        u_row = utilities_by_apt.get(apt.id, {})
        apt_includes_utils = bool(apt.includes_utilities) and (bool(building.includes_utilities) if building else True)
        util_balance = _money(u_row.get("next_month_balance", ZERO)) if (not is_closed and apt_includes_utils) else ZERO
        util_unpaid = util_balance if (util_balance > ZERO and not is_muted) else ZERO
        unpaid_utilities_total += util_unpaid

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
            unused_advances = _money(
                sum(
                    (
                        _decimal(p.amount)
                        for p in db.scalars(
                            select(OilPayment).where(
                                OilPayment.apartment_id == apt.id,
                                OilPayment.payment_type == "Προκαταβολή",
                                OilPayment.oil_purchase_id.is_(None),
                            )
                        )
                    ),
                    ZERO,
                )
            )

        tank_share = _money(tank_pending_by_apt.get(apt.id, ZERO)) if not is_closed else ZERO
        apt_oil_pending = oil_unpaid + tank_share
        oil_pending_total += apt_oil_pending

        if apt.building_id in building_totals:
            bt = building_totals[apt.building_id]
            bt["unpaid_rent"] += rent_unpaid
            bt["unpaid_utilities"] += util_unpaid
            bt["shared_supplies_unpaid"] += ss_unpaid
            bt["oil_pending"] += apt_oil_pending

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
            "utilities_balance": util_balance,
            "utilities_unpaid": util_unpaid,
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
        }
        for bt in building_totals.values()
    ]

    return {
        "year": year,
        "month": month,
        "unpaid_rent": _money(unpaid_rent_total),
        "unpaid_utilities": _money(unpaid_utilities_total),
        "shared_supplies_unpaid": _money(shared_supplies_unpaid_total),
        "oil_pending": _money(oil_pending_total),
        "by_building": by_building,
        "apartments": rows,
    }


def calculate_gas_distribution(bills):
    """Υπολογίζει κατανομή φυσικού αερίου 5ου και 4ου ορόφου."""
    ordered = sorted(list(bills), key=lambda bill: (bill.bill_date, bill.id))
    previous_readings = {"meter_5th": None, "meter_4th": None}
    previous_clearings = {"meter_5th": None, "meter_4th": None}

    results = []
    for bill in ordered:
        meter_5th = _decimal(bill.meter_5th)
        meter_4th = _decimal(bill.meter_4th)

        if bill.bill_type == "Έναντι":
            consumption_5th = meter_5th - previous_readings["meter_5th"] if previous_readings["meter_5th"] is not None else ZERO
            consumption_4th = meter_4th - previous_readings["meter_4th"] if previous_readings["meter_4th"] is not None else ZERO
        else:
            consumption_5th = meter_5th - previous_clearings["meter_5th"] if previous_clearings["meter_5th"] is not None else ZERO
            consumption_4th = meter_4th - previous_clearings["meter_4th"] if previous_clearings["meter_4th"] is not None else ZERO

        consumption_5th = max(ZERO, consumption_5th)
        consumption_4th = max(ZERO, consumption_4th)
        total = consumption_5th + consumption_4th

        if total:
            pct_5th = consumption_5th / total * Decimal("100")
            pct_4th = consumption_4th / total * Decimal("100")
        else:
            pct_5th = ZERO
            pct_4th = ZERO

        bill_amount = _decimal(bill.amount)
        amount_5th = _money(bill_amount * consumption_5th / total) if total else ZERO
        amount_4th = _money(bill_amount - amount_5th)

        results.append({
            "bill_id": bill.id,
            "bill_type": bill.bill_type,
            "bill_date": bill.bill_date,
            "hours_5th": _money(consumption_5th),
            "hours_4th": _money(consumption_4th),
            "percentage_5th": pct_5th.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
            "percentage_4th": pct_4th.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
            "amount_5th": amount_5th,
            "amount_4th": amount_4th,
        })

        if bill.bill_type == "Έναντι":
            previous_readings["meter_5th"] = meter_5th
            previous_readings["meter_4th"] = meter_4th
        elif bill.bill_type == "Εκκαθαριστικός":
            previous_clearings["meter_5th"] = meter_5th
            previous_clearings["meter_4th"] = meter_4th

    return results


def calculate_shared_supply_distribution(supply, bills):
    """Υπολογίζει κατανομή λογαριασμών κοινής παροχής για N διαμερίσματα."""
    members = sorted(list(supply.members), key=lambda m: (m.sort_order, m.id))
    apt_ids = [m.apartment_id for m in members]
    fixed_pct_map = {m.apartment_id: _decimal(m.fixed_percentage) for m in members}
    uses_readings = bool(supply.meter_type.uses_readings) if supply.meter_type else True

    ordered = sorted(list(bills), key=lambda b: (b.bill_date, b.id))
    prev_any = {aid: None for aid in apt_ids}
    prev_clearing = {aid: None for aid in apt_ids}

    results = []
    for bill in ordered:
        readings_by_apt = {r.apartment_id: r for r in bill.readings}
        bill_amount = _decimal(bill.amount)
        breakdown = []

        if uses_readings:
            consumptions = {}
            for aid in apt_ids:
                r_obj = readings_by_apt.get(aid)
                curr = _decimal(r_obj.meter_reading) if r_obj is not None else ZERO
                base = prev_any[aid] if bill.bill_type == "Έναντι" else prev_clearing[aid]
                diff = max(ZERO, curr - base) if base is not None else ZERO
                consumptions[aid] = diff

            total_units = sum(consumptions.values(), ZERO)
            allocated_sum = ZERO
            for idx, aid in enumerate(apt_ids):
                r_obj = readings_by_apt.get(aid)
                curr = _decimal(r_obj.meter_reading) if r_obj is not None else ZERO
                units = consumptions[aid]
                if total_units > ZERO:
                    pct = (units / total_units * Decimal("100")).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                    if idx == len(apt_ids) - 1:
                        amt = _money(bill_amount - allocated_sum)
                    else:
                        amt = _money(bill_amount * units / total_units)
                        allocated_sum += amt
                else:
                    pct = ZERO
                    amt = ZERO

                breakdown.append({
                    "apartment_id": aid,
                    "meter_reading": curr.quantize(CENT, rounding=ROUND_HALF_UP),
                    "consumption": _money(units),
                    "percentage": pct,
                    "amount": amt,
                    "paid_date": r_obj.paid_date if r_obj else None,
                })

            for aid in apt_ids:
                r_obj = readings_by_apt.get(aid)
                if r_obj is not None:
                    val = _decimal(r_obj.meter_reading)
                    if bill.bill_type == "Έναντι":
                        prev_any[aid] = val
                    elif bill.bill_type == "Εκκαθαριστικός":
                        prev_clearing[aid] = val
        else:
            total_pct = sum(fixed_pct_map.values(), ZERO)
            allocated_sum = ZERO
            for idx, aid in enumerate(apt_ids):
                r_obj = readings_by_apt.get(aid)
                raw_p = fixed_pct_map.get(aid, ZERO)
                share_ratio = (raw_p / total_pct) if total_pct > ZERO else (Decimal("1") / Decimal(len(apt_ids)) if apt_ids else ZERO)
                pct = (share_ratio * Decimal("100")).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                if idx == len(apt_ids) - 1 and bill_amount > ZERO:
                    amt = _money(bill_amount - allocated_sum)
                else:
                    amt = _money(bill_amount * share_ratio)
                    allocated_sum += amt

                breakdown.append({
                    "apartment_id": aid,
                    "meter_reading": ZERO,
                    "consumption": ZERO,
                    "percentage": pct,
                    "amount": amt,
                    "paid_date": r_obj.paid_date if r_obj else None,
                })

        results.append({
            "bill_id": bill.id,
            "bill_type": bill.bill_type,
            "bill_date": bill.bill_date,
            "breakdown": breakdown,
        })

    return results

