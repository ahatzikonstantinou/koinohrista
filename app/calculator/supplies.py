"""Υπολογισμοί κατανομής φυσικού αερίου και ενιαίων κοινών παροχών / δαπανών (3 modes)."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

from app.calculator.common import (
    CENT,
    ZERO,
    _bill_period,
    _decimal,
    _money,
    _resolve_supply_mode,
    get_active_lease,
    resolve_active_lease_from_list,
)
from app.models.models import AllocationProfile, Apartment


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


def _make_resolvers(db, apt_names: dict[int, str], leases_by_apt=None):
    status_cache: dict[tuple[int, int, int], str] = {}

    def get_apt_name(aid: int, *objs) -> str:
        if aid in apt_names:
            return apt_names[aid]
        for obj in objs:
            apt = getattr(obj, "apartment", None) if obj is not None else None
            if apt is not None and getattr(apt, "name", None):
                apt_names[aid] = apt.name
                return apt.name
        if db is not None:
            apt = db.get(Apartment, aid)
            if apt is not None and apt.name:
                apt_names[aid] = apt.name
                return apt.name
        return f"#{aid}"

    def get_status(aid: int, yr: int, mo: int) -> str:
        key = (aid, yr, mo)
        if key not in status_cache:
            if leases_by_apt is not None:
                status_cache[key] = resolve_active_lease_from_list(leases_by_apt.get(aid, ()), yr, mo)[0]
            elif db is None:
                return "Α"
            else:
                status_cache[key] = get_active_lease(db, aid, yr, mo)[0]
        return status_cache[key]

    return get_apt_name, get_status


def _extract_profile_or_supply_members(profile, supply):
    """Επιστρέφει (apt_ids, weights_map, apt_names, closed_owner_pct)."""
    raw_closed_pct = getattr(profile, "closed_owner_pct", None) if profile is not None else None
    closed_owner_pct = _decimal(raw_closed_pct) if raw_closed_pct is not None else Decimal("30.00")
    closed_owner_pct = max(ZERO, min(Decimal("100.00"), closed_owner_pct))

    prof_members = (
        sorted(list(getattr(profile, "members", None) or []), key=lambda m: (m.sort_order, m.id))
        if profile is not None
        else []
    )
    supply_members = (
        sorted(list(getattr(supply, "members", None) or []), key=lambda m: (m.sort_order, m.id))
        if supply is not None
        else []
    )

    apt_names: dict[int, str] = {}
    if prof_members:
        apt_ids = [m.apartment_id for m in prof_members]
        weights_map = {
            m.apartment_id: _decimal(
                getattr(m, "share_value", None)
                if getattr(m, "share_value", None) is not None
                else getattr(m, "percentage", ZERO)
            )
            for m in prof_members
        }
        for m in prof_members:
            apt = getattr(m, "apartment", None)
            if apt is not None and getattr(apt, "name", None):
                apt_names[m.apartment_id] = apt.name
    else:
        apt_ids = [m.apartment_id for m in supply_members]
        weights_map = {m.apartment_id: _decimal(m.fixed_percentage) for m in supply_members}
        for m in supply_members:
            apt = getattr(m, "apartment", None)
            if apt is not None and getattr(apt, "name", None):
                apt_names[m.apartment_id] = apt.name

    return apt_ids, weights_map, apt_names, closed_owner_pct


def _compute_snapshot_breakdown(
    bill,
    allocs,
    apt_ids,
    mode,
    prev_any,
    prev_clearing,
    b_year,
    b_month,
    readings_by_apt,
    get_apt_name,
    get_status,
):
    alloc_by_apt = {a.apartment_id: a for a in allocs}
    ordered_aids = list(apt_ids) + [a.apartment_id for a in allocs if a.apartment_id not in apt_ids]
    breakdown = []
    for aid in ordered_aids:
        a_obj = alloc_by_apt.get(aid)
        r_obj = readings_by_apt.get(aid)
        st = get_status(aid, b_year, b_month)
        if a_obj is not None:
            pct = _decimal(a_obj.percentage).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            amt = _money(a_obj.amount)
            owner_amt = _money(getattr(a_obj, "owner_amount", ZERO))
            if owner_amt > ZERO and amt == ZERO:
                tenant_charge, owner_charge = ZERO, owner_amt
                total_amt = owner_amt
            elif owner_amt > ZERO:
                tenant_charge, owner_charge = amt, owner_amt
                total_amt = _money(amt + owner_amt)
            else:
                if st == "Κ":
                    tenant_charge, owner_charge = ZERO, amt
                else:
                    tenant_charge, owner_charge = amt, ZERO
                total_amt = amt
            paid_date = a_obj.paid_date or (r_obj.paid_date if r_obj else None)
        else:
            pct, total_amt, tenant_charge, owner_charge = ZERO, ZERO, ZERO, ZERO
            paid_date = r_obj.paid_date if r_obj else None

        curr_reading = _decimal(r_obj.meter_reading).quantize(CENT, rounding=ROUND_HALF_UP) if r_obj is not None else ZERO
        cons = ZERO
        if mode == "meter_readings" and r_obj is not None:
            base = prev_any.get(aid) if bill.bill_type == "Έναντι" else prev_clearing.get(aid)
            cons = _money(max(ZERO, _decimal(r_obj.meter_reading) - base)) if base is not None else ZERO

        breakdown.append({
            "apartment_id": aid,
            "apartment_name": get_apt_name(aid, a_obj, r_obj),
            "status": st,
            "meter_reading": curr_reading,
            "consumption": cons,
            "percentage": pct,
            "amount": total_amt,
            "tenant_charge": tenant_charge,
            "owner_charge": owner_charge,
            "paid_date": paid_date,
        })
    return breakdown


def _compute_weighted_breakdown(
    apt_ids,
    weights_map,
    bill_amount,
    b_year,
    b_month,
    readings_by_apt,
    get_apt_name,
    get_status,
):
    """Αναλογική κατανομή βάσει βαρών (fixed_pct, equal, general_shares, heating_shares)."""
    if not apt_ids:
        return []
    total_weight = sum((_decimal(weights_map.get(aid, ZERO)) for aid in apt_ids), ZERO)
    share_ratios = [
        (_decimal(weights_map.get(aid, ZERO)) / total_weight)
        if total_weight > ZERO
        else (Decimal("1") / Decimal(len(apt_ids)))
        for aid in apt_ids
    ]
    last_nonzero_idx = max((i for i, sr in enumerate(share_ratios) if sr > ZERO), default=-1)
    allocated_sum = ZERO
    breakdown = []
    for idx, aid in enumerate(apt_ids):
        r_obj = readings_by_apt.get(aid)
        share_ratio = share_ratios[idx]
        pct = (share_ratio * Decimal("100")).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        if share_ratio == ZERO or bill_amount == ZERO:
            amt = ZERO
        elif idx == last_nonzero_idx:
            amt = _money(bill_amount - allocated_sum)
        else:
            amt = _money(bill_amount * share_ratio)
            allocated_sum += amt

        st = get_status(aid, b_year, b_month)
        tenant_charge = ZERO if st == "Κ" else amt
        owner_charge = amt if st == "Κ" else ZERO

        breakdown.append({
            "apartment_id": aid,
            "apartment_name": get_apt_name(aid, r_obj),
            "status": st,
            "meter_reading": ZERO,
            "consumption": ZERO,
            "percentage": pct,
            "amount": amt,
            "tenant_charge": tenant_charge,
            "owner_charge": owner_charge,
            "paid_date": r_obj.paid_date if r_obj else None,
        })
    return breakdown


def _compute_closed_30_70_breakdown(
    apt_ids,
    weights_map,
    closed_owner_pct,
    bill_amount,
    b_year,
    b_month,
    readings_by_apt,
    get_apt_name,
    get_status,
):
    owner_share = closed_owner_pct / Decimal("100")
    tenant_share = (Decimal("100") - closed_owner_pct) / Decimal("100")

    closed_total = ZERO
    open_total = ZERO
    statuses_map = {}
    for aid in apt_ids:
        st = get_status(aid, b_year, b_month)
        statuses_map[aid] = st
        nominal = weights_map.get(aid, ZERO)
        if st == "Κ":
            closed_total += nominal
        else:
            open_total += nominal

    total_nominal = closed_total + open_total
    share_ratios: list[Decimal] = []
    for aid in apt_ids:
        nominal = weights_map.get(aid, ZERO)
        st = statuses_map[aid]
        if total_nominal == ZERO:
            share_ratio = ZERO
        elif open_total == ZERO:
            adjusted = owner_share * nominal if st == "Κ" else ZERO
            share_ratio = adjusted / total_nominal
        else:
            if st == "Κ":
                adjusted = owner_share * nominal
            else:
                adjusted = nominal + (tenant_share * closed_total * nominal / open_total)
            share_ratio = adjusted / total_nominal
        share_ratios.append(share_ratio)

    last_nonzero_idx = max((i for i, sr in enumerate(share_ratios) if sr > ZERO), default=-1)
    allocated_sum = ZERO
    breakdown = []
    for idx, aid in enumerate(apt_ids):
        r_obj = readings_by_apt.get(aid)
        st = statuses_map[aid]
        share_ratio = share_ratios[idx]
        pct = (share_ratio * Decimal("100")).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        if share_ratio == ZERO:
            amt = ZERO
        elif idx == last_nonzero_idx and bill_amount > ZERO and open_total > ZERO:
            amt = _money(bill_amount - allocated_sum)
        else:
            amt = _money(bill_amount * share_ratio)
            allocated_sum += amt

        tenant_charge = ZERO if st == "Κ" else amt
        owner_charge = amt if st == "Κ" else ZERO

        breakdown.append({
            "apartment_id": aid,
            "apartment_name": get_apt_name(aid, r_obj),
            "status": st,
            "meter_reading": ZERO,
            "consumption": ZERO,
            "percentage": pct,
            "amount": amt,
            "tenant_charge": tenant_charge,
            "owner_charge": owner_charge,
            "paid_date": r_obj.paid_date if r_obj else None,
        })
    return breakdown


def calculate_bill_distribution(
    bill,
    db=None,
    supply=None,
    target_apartment_ids=None,
    leases_by_apt=None,
    apt_names_cache=None,
):
    """Υπολογίζει κατανομή μεμονωμένης δαπάνης (με ή χωρίς παροχή) στα 3 modes:
    - 'profile': βάσει AllocationProfile (fixed_pct, closed_30_70, meter_readings) ή μελών παροχής
    - 'apartments': βάσει επιλεγμένων διαμερισμάτων (equal, general_shares, heating_shares, custom)
    - 'owner_only': 100% σε owner_amount (0% κοινόχρηστα), προαιρετικά συνδεδεμένο με owner_apartment_id
    """
    sup = supply if supply is not None else getattr(bill, "shared_supply", None)
    b_year, b_month = _bill_period(bill)
    readings_by_apt = {r.apartment_id: r for r in getattr(bill, "readings", [])}
    allocs = list(getattr(bill, "allocations", None) or [])
    bill_amount = _money(bill.amount)
    target = getattr(bill, "allocation_target", "profile") or "profile"

    apt_names: dict[int, str] = dict(apt_names_cache) if apt_names_cache else {}
    get_apt_name, get_status = _make_resolvers(db, apt_names, leases_by_apt=leases_by_apt)

    if allocs:
        breakdown = _compute_snapshot_breakdown(
            bill,
            allocs,
            [],
            "fixed_pct",
            {},
            {},
            b_year,
            b_month,
            readings_by_apt,
            get_apt_name,
            get_status,
        )
        return {
            "bill_id": bill.id,
            "bill_type": bill.bill_type,
            "bill_date": bill.bill_date,
            "breakdown": breakdown,
        }

    if target == "owner_only":
        owner_apt_id = getattr(bill, "owner_apartment_id", None)
        breakdown = []
        if owner_apt_id is not None:
            st = get_status(owner_apt_id, b_year, b_month)
            breakdown.append({
                "apartment_id": owner_apt_id,
                "apartment_name": get_apt_name(owner_apt_id),
                "status": st,
                "meter_reading": ZERO,
                "consumption": ZERO,
                "percentage": Decimal("100.0000"),
                "amount": bill_amount,
                "tenant_charge": ZERO,
                "owner_charge": bill_amount,
                "paid_date": None,
            })
        return {
            "bill_id": bill.id,
            "bill_type": bill.bill_type,
            "bill_date": bill.bill_date,
            "breakdown": breakdown,
        }

    if target == "apartments":
        seen: set[int] = set()
        apt_ids: list[int] = []
        for aid in (target_apartment_ids or []):
            if aid not in seen:
                seen.add(aid)
                apt_ids.append(aid)

        split_mode = getattr(bill, "apartment_split_mode", None) or "equal"
        weights_map: dict[int, Decimal] = {}
        if db is not None and apt_ids:
            apts_by_id = {
                a.id: a
                for a in db.query(Apartment).filter(Apartment.id.in_(apt_ids)).all()
            }
            for aid in apt_ids:
                apt = apts_by_id.get(aid)
                if apt is not None:
                    apt_names[aid] = apt.name
                    if split_mode == "general_shares":
                        weights_map[aid] = _decimal(apt.general_shares)
                    elif split_mode == "heating_shares":
                        weights_map[aid] = _decimal(apt.heating_shares)
                    else:
                        weights_map[aid] = Decimal("1")
                else:
                    weights_map[aid] = Decimal("1")
        else:
            for aid in apt_ids:
                weights_map[aid] = Decimal("1")

        breakdown = _compute_weighted_breakdown(
            apt_ids,
            weights_map,
            bill_amount,
            b_year,
            b_month,
            readings_by_apt,
            get_apt_name,
            get_status,
        )
        return {
            "bill_id": bill.id,
            "bill_type": bill.bill_type,
            "bill_date": bill.bill_date,
            "breakdown": breakdown,
        }

    # Mode 'profile'
    profile = getattr(bill, "allocation_profile", None)
    if profile is None and getattr(bill, "allocation_profile_id", None) and db is not None:
        profile = db.get(AllocationProfile, bill.allocation_profile_id)
    if profile is None and sup is not None:
        profile = getattr(sup, "allocation_profile", None)

    apt_ids, weights_map, prof_names, closed_owner_pct = _extract_profile_or_supply_members(profile, sup)
    apt_names.update(prof_names)

    if profile is not None and getattr(profile, "allocation_mode", None) in ("fixed_pct", "closed_30_70", "meter_readings"):
        mode = profile.allocation_mode
    elif sup is not None:
        mode = _resolve_supply_mode(sup)
    else:
        mode = "fixed_pct"

    if mode == "closed_30_70":
        breakdown = _compute_closed_30_70_breakdown(
            apt_ids,
            weights_map,
            closed_owner_pct,
            bill_amount,
            b_year,
            b_month,
            readings_by_apt,
            get_apt_name,
            get_status,
        )
    elif mode == "meter_readings":
        # Χωρίς ιστορικό προηγούμενων λογαριασμών παροχής, οι καταναλώσεις είναι μηδενικές
        breakdown = [
            {
                "apartment_id": aid,
                "apartment_name": get_apt_name(aid, readings_by_apt.get(aid)),
                "status": get_status(aid, b_year, b_month),
                "meter_reading": (
                    _decimal(readings_by_apt[aid].meter_reading).quantize(CENT, rounding=ROUND_HALF_UP)
                    if aid in readings_by_apt
                    else ZERO
                ),
                "consumption": ZERO,
                "percentage": ZERO,
                "amount": ZERO,
                "tenant_charge": ZERO,
                "owner_charge": ZERO,
                "paid_date": readings_by_apt[aid].paid_date if aid in readings_by_apt else None,
            }
            for aid in apt_ids
        ]
    else:
        breakdown = _compute_weighted_breakdown(
            apt_ids,
            weights_map,
            bill_amount,
            b_year,
            b_month,
            readings_by_apt,
            get_apt_name,
            get_status,
        )

    return {
        "bill_id": bill.id,
        "bill_type": bill.bill_type,
        "bill_date": bill.bill_date,
        "breakdown": breakdown,
    }


def calculate_shared_supply_distribution(
    supply,
    bills,
    db=None,
    leases_by_apt=None,
    apt_names_cache=None,
):
    """Υπολογίζει κατανομή λογαριασμών κοινής παροχής για N διαμερίσματα (fixed_pct, closed_30_70, meter_readings, 3 modes & snapshots)."""
    profile = getattr(supply, "allocation_profile", None)
    mode = _resolve_supply_mode(supply)
    apt_ids, weights_map, prof_names, closed_owner_pct = _extract_profile_or_supply_members(profile, supply)
    apt_names: dict[int, str] = dict(apt_names_cache) if apt_names_cache else {}
    apt_names.update(prof_names)
    get_apt_name, get_status = _make_resolvers(db, apt_names, leases_by_apt=leases_by_apt)

    ordered = sorted(list(bills), key=lambda b: (b.bill_date, b.id))
    prev_any = {aid: None for aid in apt_ids}
    prev_clearing = {aid: None for aid in apt_ids}

    results = []
    for bill in ordered:
        b_year, b_month = _bill_period(bill)
        readings_by_apt = {r.apartment_id: r for r in getattr(bill, "readings", [])}
        allocs = list(getattr(bill, "allocations", None) or [])
        bill_amount = _decimal(bill.amount)
        target = getattr(bill, "allocation_target", "profile") or "profile"
        bill_prof_id = getattr(bill, "allocation_profile_id", None)
        supply_prof_id = getattr(supply, "allocation_profile_id", None)

        if allocs:
            breakdown = _compute_snapshot_breakdown(
                bill,
                allocs,
                apt_ids if target == "profile" else [],
                mode,
                prev_any,
                prev_clearing,
                b_year,
                b_month,
                readings_by_apt,
                get_apt_name,
                get_status,
            )
            if mode == "meter_readings":
                for aid in apt_ids:
                    r_obj = readings_by_apt.get(aid)
                    if r_obj is not None:
                        val = _decimal(r_obj.meter_reading)
                        if bill.bill_type == "Έναντι":
                            prev_any[aid] = val
                        elif bill.bill_type == "Εκκαθαριστικός":
                            prev_clearing[aid] = val

        elif target in ("apartments", "owner_only") or (bill_prof_id is not None and bill_prof_id != supply_prof_id):
            single = calculate_bill_distribution(
                bill,
                db=db,
                supply=supply,
                leases_by_apt=leases_by_apt,
                apt_names_cache=apt_names,
            )
            breakdown = single["breakdown"]

        elif mode == "meter_readings":
            consumptions = {}
            for aid in apt_ids:
                r_obj = readings_by_apt.get(aid)
                curr = _decimal(r_obj.meter_reading) if r_obj is not None else ZERO
                base = prev_any[aid] if bill.bill_type == "Έναντι" else prev_clearing[aid]
                diff = max(ZERO, curr - base) if base is not None else ZERO
                consumptions[aid] = diff

            total_units = sum(consumptions.values(), ZERO)
            allocated_sum = ZERO
            breakdown = []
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

                st = get_status(aid, b_year, b_month)
                tenant_charge = ZERO if st == "Κ" else amt
                owner_charge = amt if st == "Κ" else ZERO

                breakdown.append({
                    "apartment_id": aid,
                    "apartment_name": get_apt_name(aid, r_obj),
                    "status": st,
                    "meter_reading": curr.quantize(CENT, rounding=ROUND_HALF_UP),
                    "consumption": _money(units),
                    "percentage": pct,
                    "amount": amt,
                    "tenant_charge": tenant_charge,
                    "owner_charge": owner_charge,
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

        elif mode == "closed_30_70":
            breakdown = _compute_closed_30_70_breakdown(
                apt_ids,
                weights_map,
                closed_owner_pct,
                bill_amount,
                b_year,
                b_month,
                readings_by_apt,
                get_apt_name,
                get_status,
            )

        else:
            breakdown = _compute_weighted_breakdown(
                apt_ids,
                weights_map,
                bill_amount,
                b_year,
                b_month,
                readings_by_apt,
                get_apt_name,
                get_status,
            )

        results.append({
            "bill_id": bill.id,
            "bill_type": bill.bill_type,
            "bill_date": bill.bill_date,
            "breakdown": breakdown,
        })

    return results
