"""Unified 14-sheet round-trip Excel export importer."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from app.importer.readers import (
    _bool,
    _cell,
    _decimal,
    _get_or_create_meter_type,
    _get_or_create_supply_type,
    _month,
    _normalise,
    _opt_decimal,
    _parse_date,
    _str,
)
from app.models.models import (
    AllocationProfile,
    AllocationProfileApartment,
    Apartment,
    Building,
    Lease,
    MaintenanceTask,
    OilPayment,
    OilPurchase,
    OilTankBalance,
    PaymentBillAllocation,
    Receipt,
    RecurringExpenseRule,
    RecurringExpenseWindow,
    RecurringOccurrenceLog,
    SharedSupply,
    SharedSupplyApartment,
    SharedSupplyBill,
    SharedSupplyBillAllocation,
    SharedSupplyReading,
    TenantPayment,
)


def _opt_int(value: object) -> int | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        return int(_decimal(value))
    except (ValueError, InvalidOperation):
        return None


def _parse_datetime(value: object) -> datetime | None:
    if value is None or str(value).strip() == "":
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    text = str(value).strip()
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        d = _parse_date(text)
        return datetime(d.year, d.month, d.day) if d else None


def _is_unified_export_format(sheet_key: dict[str, str]) -> bool:
    has_props = _normalise("Κτήρια & Διαμερίσματα") in sheet_key
    has_unified_marker = any(
        _normalise(name) in sheet_key
        for name in ("Προφίλ Κατανομής", "Παροχές", "Λογαριασμοί Παροχών")
    )
    return has_props and has_unified_marker


def _import_unified_export(
    session,
    sheet_key: dict[str, str],
    sheets: dict[str, list[list[object]]],
) -> dict[str, int]:
    counts: dict[str, int] = {
        "buildings": 0,
        "apartments": 0,
        "leases": 0,
        "allocation_profiles": 0,
        "shared_supplies": 0,
        "shared_supply_bills": 0,
        "shared_supply_bill_allocations": 0,
        "shared_supply_readings": 0,
        "oil_purchases": 0,
        "oil_payments": 0,
        "oil_tank_balances": 0,
        "tenant_payments": 0,
        "payment_bill_allocations": 0,
        "receipts": 0,
        "recurring_expense_rules": 0,
        "recurring_expense_windows": 0,
        "recurring_occurrence_logs": 0,
        "maintenance_tasks": 0,
    }

    buildings: dict[str, Building] = {}
    apartments_map: dict[tuple[str, str], Apartment] = {}

    # 1. Κτήρια & Διαμερίσματα
    props_sheet = sheet_key.get(_normalise("Κτήρια & Διαμερίσματα"))
    if props_sheet:
        for row in list(sheets.get(props_sheet, ()))[1:]:
            b_name = _str(row, 0)
            if not b_name:
                continue
            inc_util = _bool(_cell(row, 1))
            reserve_raw = _opt_decimal(_cell(row, 9))
            b_key = _normalise(b_name)
            if b_key not in buildings:
                b_obj = session.query(Building).filter_by(name=b_name).first()
                if b_obj is None:
                    b_obj = Building(
                        name=b_name,
                        city="Αθήνα",
                        includes_utilities=inc_util,
                        initial_reserve_fund=reserve_raw if reserve_raw is not None else Decimal("0.00"),
                    )
                    session.add(b_obj)
                else:
                    b_obj.includes_utilities = inc_util
                    if reserve_raw is not None:
                        b_obj.initial_reserve_fund = reserve_raw
                session.flush()
                buildings[b_key] = b_obj
                counts["buildings"] += 1
            b_obj = buildings[b_key]

            a_name = _str(row, 2)
            if not a_name:
                continue
            owner = _str(row, 3) or "Ιδιοκτήτης"
            extra = _str(row, 4) or None
            apt_inc = _bool(_cell(row, 5)) if _cell(row, 5) is not None and str(_cell(row, 5)).strip() != "" else True
            gen_sh = _decimal(_cell(row, 6))
            heat_sh = _decimal(_cell(row, 7))
            sort_ord = int(_decimal(_cell(row, 8)))
            period_type = "mid_month_15" if "ποσειδων" in b_key else "calendar_month"
            apt = Apartment(
                building_id=b_obj.id,
                name=a_name,
                sort_order=sort_ord,
                owner_name=owner,
                extra_doorbell_name=extra,
                includes_utilities=apt_inc,
                general_shares=gen_sh,
                heating_shares=heat_sh,
                rent_period_type=period_type,
            )
            session.add(apt)
            session.flush()
            apartments_map[(b_key, _normalise(a_name))] = apt
            counts["apartments"] += 1

    # 2. Μισθωτήρια
    leases_sheet = sheet_key.get(_normalise("Μισθωτήρια"))
    if leases_sheet:
        for row in list(sheets.get(leases_sheet, ()))[1:]:
            b_name = _str(row, 0)
            a_name = _str(row, 1)
            gender = _str(row, 2) or None
            t_name = _str(row, 3)
            s_date = _parse_date(_cell(row, 4))
            if not b_name or not a_name or not t_name or s_date is None:
                continue
            apt = apartments_map.get((_normalise(b_name), _normalise(a_name)))
            if apt is None:
                continue
            e_date = _parse_date(_cell(row, 5))
            rent = _decimal(_cell(row, 6))
            notes = _str(row, 7) or None
            owner_occ_cell = _cell(row, 8)
            if owner_occ_cell is not None and str(owner_occ_cell).strip() != "":
                is_owner = _bool(owner_occ_cell)
            else:
                is_owner = bool(notes and ("ιδιοκατοικ" in _normalise(notes) or "ιδιοχρησ" in _normalise(notes)))
            opening_bal = _decimal(_cell(row, 9))
            dep_amt = _decimal(_cell(row, 10))
            dep_ded = _decimal(_cell(row, 11))
            dep_notes = _str(row, 12) or None
            dep_ret = _decimal(_cell(row, 13))
            dep_status_raw = _str(row, 14)
            dep_status = dep_status_raw if dep_status_raw in {"held", "transferred", "settled"} else "held"
            oil_ref_amt = _decimal(_cell(row, 15))
            oil_ref_date = _parse_date(_cell(row, 16))
            session.add(
                Lease(
                    apartment_id=apt.id,
                    tenant_name=t_name,
                    salutation_gender=gender,
                    start_date=s_date,
                    end_date=e_date,
                    monthly_rent=rent,
                    is_owner_occupied=is_owner,
                    opening_balance=opening_bal,
                    deposit_amount=dep_amt,
                    deposit_deducted_amount=dep_ded,
                    deposit_deduction_notes=dep_notes,
                    deposit_returned_amount=dep_ret,
                    deposit_status=dep_status,
                    oil_refund_amount=oil_ref_amt,
                    oil_refund_date=oil_ref_date,
                    notes=notes,
                )
            )
            counts["leases"] += 1
        session.flush()

    # 3. Προφίλ Κατανομής
    profiles_map: dict[tuple[str, str], AllocationProfile] = {}
    profiles_sheet = sheet_key.get(_normalise("Προφίλ Κατανομής"))
    if profiles_sheet:
        prof_rows = list(sheets.get(profiles_sheet, ()))
        prof_header = prof_rows[0] if prof_rows else []
        has_closed_pct_col = len(prof_header) >= 8 or (
            len(prof_header) > 3
            and ("κλειστ" in _normalise(prof_header[3]) or "closed" in _normalise(prof_header[3]))
        )
        for row in prof_rows[1:]:
            b_name = _str(row, 0)
            p_name = _str(row, 1)
            if not b_name or not p_name:
                continue
            b_key = _normalise(b_name)
            b_obj = buildings.get(b_key)
            if b_obj is None:
                continue
            p_key = (b_key, _normalise(p_name))
            prof = profiles_map.get(p_key)
            if has_closed_pct_col:
                closed_raw = _opt_decimal(_cell(row, 3))
                closed_pct = (
                    closed_raw
                    if closed_raw is not None and Decimal("0") <= closed_raw <= Decimal("100")
                    else Decimal("30.00")
                )
                notes = _str(row, 4) or None
                a_name = _str(row, 5)
                share_col, sort_col = 6, 7
            else:
                closed_pct = Decimal("30.00")
                notes = _str(row, 3) or None
                a_name = _str(row, 4)
                share_col, sort_col = 5, 6

            if prof is None:
                mode = _str(row, 2) or "closed_30_70"
                prof = AllocationProfile(
                    building_id=b_obj.id,
                    name=p_name,
                    allocation_mode=mode,
                    closed_owner_pct=closed_pct,
                    notes=notes,
                )
                session.add(prof)
                session.flush()
                profiles_map[p_key] = prof
                counts["allocation_profiles"] += 1

            if a_name:
                apt = apartments_map.get((b_key, _normalise(a_name)))
                if apt is not None:
                    share = _decimal(_cell(row, share_col))
                    sort_ord = int(_decimal(_cell(row, sort_col)))
                    session.add(
                        AllocationProfileApartment(
                            profile_id=prof.id,
                            apartment_id=apt.id,
                            share_value=share,
                            sort_order=sort_ord,
                        )
                    )
        session.flush()

    # 4. Παροχές
    supplies_map: dict[tuple[str, str], SharedSupply] = {}
    supplies_sheet = sheet_key.get(_normalise("Παροχές"))
    if supplies_sheet:
        for row in list(sheets.get(supplies_sheet, ()))[1:]:
            b_name = _str(row, 0)
            s_name = _str(row, 1)
            if not b_name or not s_name:
                continue
            b_key = _normalise(b_name)
            b_obj = buildings.get(b_key)
            if b_obj is None:
                continue

            alloc_mode = _str(row, 6) or "fixed_pct"
            prof_name = _str(row, 7)
            prof = profiles_map.get((b_key, _normalise(prof_name))) if prof_name else None
            effective_mode = prof.allocation_mode if prof is not None else alloc_mode

            st_obj = _get_or_create_supply_type(session, _str(row, 2))
            mt_name = _str(row, 3)
            mt_uses = _bool(_cell(row, 5))
            mt_obj = (
                _get_or_create_meter_type(
                    session,
                    mt_name,
                    unit_name=_str(row, 4),
                    uses_readings=True,
                )
                if (effective_mode == "meter_readings" or mt_uses) and mt_name
                else None
            )
            inc_sheet = _bool(_cell(row, 8)) if _cell(row, 8) is not None and str(_cell(row, 8)).strip() != "" else True
            is_oil = _bool(_cell(row, 9))
            is_active = _bool(_cell(row, 10)) if _cell(row, 10) is not None and str(_cell(row, 10)).strip() != "" else True
            sort_ord = int(_decimal(_cell(row, 11)))
            notes = _str(row, 12) or None

            sup = SharedSupply(
                building_id=b_obj.id,
                supply_type_id=st_obj.id if st_obj else None,
                meter_type_id=mt_obj.id if mt_obj else None,
                allocation_profile_id=prof.id if prof else None,
                name=s_name,
                allocation_mode=effective_mode,
                include_in_monthly_sheet=inc_sheet,
                is_oil=is_oil,
                is_active=is_active,
                sort_order=sort_ord,
                notes=notes,
            )
            session.add(sup)
            session.flush()
            supplies_map[(b_key, _normalise(s_name))] = sup
            counts["shared_supplies"] += 1

            members_str = _str(row, 13)
            if members_str:
                for idx, chunk in enumerate(members_str.split(";"), start=1):
                    chunk = chunk.strip()
                    if not chunk or ":" not in chunk:
                        continue
                    apt_part, pct_part = chunk.rsplit(":", 1)
                    apt = apartments_map.get((b_key, _normalise(apt_part)))
                    if apt is not None:
                        session.add(
                            SharedSupplyApartment(
                                shared_supply_id=sup.id,
                                apartment_id=apt.id,
                                fixed_percentage=_decimal(pct_part),
                                sort_order=idx,
                            )
                        )
        session.flush()

    # 4b. Επαναλαμβανόμενες Δαπάνες (rules + windows — εισαγωγή πριν από bills για FK recurring_rule_id)
    rule_by_old_id: dict[int, RecurringExpenseRule] = {}
    window_by_old_id: dict[int, RecurringExpenseWindow] = {}
    rules_sheet = sheet_key.get(_normalise("Επαναλαμβανόμενες Δαπάνες"))
    if rules_sheet:
        rule_by_key: dict[tuple[str, str], RecurringExpenseRule] = {}
        for row in list(sheets.get(rules_sheet, ()))[1:]:
            old_rule_id = _opt_int(_cell(row, 0))
            b_name = _str(row, 1)
            title = _str(row, 2)
            if not b_name or not title:
                continue
            b_key = _normalise(b_name)
            b_obj = buildings.get(b_key)
            if b_obj is None:
                continue

            rule = rule_by_old_id.get(old_rule_id) if old_rule_id is not None else None
            if rule is None:
                rule = rule_by_key.get((b_key, _normalise(title)))
            if rule is None:
                s_name = _str(row, 3)
                r_sup = supplies_map.get((b_key, _normalise(s_name))) if s_name else None
                sched_raw = _str(row, 4)
                sched_type = sched_raw if sched_raw in {"fixed_cycle", "windowed"} else "windowed"
                interval_m = _opt_int(_cell(row, 5))
                anchor_m = _opt_int(_cell(row, 6))
                if anchor_m is not None and not (1 <= anchor_m <= 12):
                    anchor_m = None
                est_amt = _opt_decimal(_cell(row, 7))
                alloc_tgt_raw = _str(row, 8)
                alloc_tgt = alloc_tgt_raw if alloc_tgt_raw in {"profile", "apartments", "owner_only"} else "profile"
                p_name = _str(row, 9)
                r_prof = profiles_map.get((b_key, _normalise(p_name))) if p_name else None
                track_s = _bool(_cell(row, 10))
                is_act_cell = _cell(row, 11)
                is_act = _bool(is_act_cell) if is_act_cell is not None and str(is_act_cell).strip() != "" else True
                notes = _str(row, 12) or None

                rule = RecurringExpenseRule(
                    building_id=b_obj.id,
                    shared_supply_id=r_sup.id if r_sup else None,
                    title=title,
                    schedule_type=sched_type,
                    interval_months=interval_m,
                    anchor_month=anchor_m,
                    estimated_amount=est_amt,
                    allocation_target=alloc_tgt,
                    allocation_profile_id=r_prof.id if r_prof else None,
                    track_settlement=track_s,
                    is_active=is_act,
                    notes=notes,
                )
                session.add(rule)
                session.flush()
                if old_rule_id is not None:
                    rule_by_old_id[old_rule_id] = rule
                rule_by_key[(b_key, _normalise(title))] = rule
                counts["recurring_expense_rules"] += 1

            old_win_id = _opt_int(_cell(row, 13))
            start_m = _opt_int(_cell(row, 15))
            end_m = _opt_int(_cell(row, 16))
            if start_m is not None and end_m is not None and 1 <= start_m <= 12 and 1 <= end_m <= 12:
                win = RecurringExpenseWindow(
                    rule_id=rule.id,
                    label=_str(row, 14) or None,
                    start_month=start_m,
                    end_month=end_m,
                    estimated_amount=_opt_decimal(_cell(row, 17)),
                    is_prepaid_or_free=_bool(_cell(row, 18)),
                    sort_order=_opt_int(_cell(row, 19)) or 0,
                )
                session.add(win)
                session.flush()
                if old_win_id is not None:
                    window_by_old_id[old_win_id] = win
                counts["recurring_expense_windows"] += 1

    # 5. Λογαριασμοί Παροχών (3 modes: profile / apartments / owner_only, nullable shared_supply_id)
    bill_by_old_id: dict[int, SharedSupplyBill] = {}
    bill_by_key: dict[tuple[str, str, date], SharedSupplyBill] = {}
    purchase_by_date: dict[date, OilPurchase] = {}
    bills_sheet = sheet_key.get(_normalise("Λογαριασμοί Παροχών"))
    if bills_sheet:
        for row in list(sheets.get(bills_sheet, ()))[1:]:
            old_id_raw = _cell(row, 0)
            b_name = _str(row, 1)
            s_name = _str(row, 2)
            b_type = _str(row, 3) or "Κοινόχρηστα"
            b_date = _parse_date(_cell(row, 4))
            if not b_name or b_date is None:
                continue
            b_key = _normalise(b_name)
            b_obj = buildings.get(b_key)
            if b_obj is None:
                continue
            sup = supplies_map.get((b_key, _normalise(s_name))) if s_name else None

            b_year = int(_decimal(_cell(row, 5))) if _cell(row, 5) not in (None, "") else b_date.year
            b_month = _month(_cell(row, 6)) if _cell(row, 6) not in (None, "") else b_date.month
            desc = _str(row, 7) or None
            p_from = _parse_date(_cell(row, 8))
            p_to = _parse_date(_cell(row, 9))
            i_date = _parse_date(_cell(row, 10))
            d_date = _parse_date(_cell(row, 11))
            amount = _decimal(_cell(row, 12))
            liters = _opt_decimal(_cell(row, 13))
            lvl_before = _opt_decimal(_cell(row, 14))
            lvl_after = _opt_decimal(_cell(row, 15))
            ppl = _opt_decimal(_cell(row, 16))
            pay_date = _parse_date(_cell(row, 17))
            sort_ord = int(_decimal(_cell(row, 18)))

            alloc_tgt_raw = _str(row, 19)
            alloc_tgt = alloc_tgt_raw if alloc_tgt_raw in {"profile", "apartments", "owner_only"} else "profile"
            bill_prof_name = _str(row, 20)
            bill_prof = profiles_map.get((b_key, _normalise(bill_prof_name))) if bill_prof_name else None
            if bill_prof is None and alloc_tgt == "profile" and sup is not None and sup.allocation_profile_id:
                bill_prof_id = sup.allocation_profile_id
            else:
                bill_prof_id = bill_prof.id if bill_prof else None

            split_mode_raw = _str(row, 21)
            split_mode = (
                split_mode_raw
                if split_mode_raw in {"equal", "general_shares", "heating_shares", "custom"}
                else None
            )
            owner_apt_name = _str(row, 22)
            owner_apt = apartments_map.get((b_key, _normalise(owner_apt_name))) if owner_apt_name else None

            inc_sheet_cell = _cell(row, 23)
            if inc_sheet_cell is not None and str(inc_sheet_cell).strip() != "":
                inc_sheet = _bool(inc_sheet_cell)
            else:
                inc_sheet = sup.include_in_monthly_sheet if sup is not None else True

            track_cell = _cell(row, 24)
            track_sett = _bool(track_cell) if track_cell is not None and str(track_cell).strip() != "" else False

            old_rec_rule_id = _opt_int(_cell(row, 25))
            linked_rule = rule_by_old_id.get(old_rec_rule_id) if old_rec_rule_id is not None else None

            sb = SharedSupplyBill(
                building_id=b_obj.id,
                shared_supply_id=sup.id if sup else None,
                allocation_target=alloc_tgt,
                allocation_profile_id=bill_prof_id,
                apartment_split_mode=split_mode,
                owner_apartment_id=owner_apt.id if owner_apt else None,
                include_in_monthly_sheet=inc_sheet,
                track_settlement=track_sett,
                recurring_rule_id=linked_rule.id if linked_rule else None,
                bill_type=b_type,
                bill_date=b_date,
                billing_year=b_year,
                billing_month=b_month,
                description=desc,
                period_from=p_from,
                period_to=p_to,
                issue_date=i_date,
                due_date=d_date,
                amount=amount,
                liters=liters,
                level_before_cm=lvl_before,
                level_after_cm=lvl_after,
                price_per_liter=ppl,
                payment_date=pay_date,
                sort_order=sort_ord,
            )
            session.add(sb)
            session.flush()
            old_bill_id = _opt_int(old_id_raw)
            if old_bill_id is not None:
                bill_by_old_id[old_bill_id] = sb
            bill_by_key[(b_key, _normalise(s_name), b_date)] = sb
            counts["shared_supply_bills"] += 1

            # Sync OilPurchase for OilPayment / OilTankBalance FK compatibility
            if sup is not None and sup.is_oil and liters is not None and liters > 0:
                op = OilPurchase(
                    building_id=b_obj.id,
                    purchase_date=b_date,
                    liters=liters,
                    level_before_cm=lvl_before,
                    level_after_cm=lvl_after,
                    price_per_liter=ppl or Decimal("0"),
                    total_cost=amount,
                )
                session.add(op)
                session.flush()
                purchase_by_date[b_date] = op
                counts["oil_purchases"] += 1

    # 6. Χρεώσεις & Ενδείξεις
    allocs_sheet = sheet_key.get(_normalise("Χρεώσεις & Ενδείξεις"))
    if allocs_sheet:
        for row in list(sheets.get(allocs_sheet, ()))[1:]:
            old_id_raw = _cell(row, 0)
            b_name = _str(row, 1)
            s_name = _str(row, 2)
            b_date = _parse_date(_cell(row, 3))
            a_name = _str(row, 4)
            if not b_name or not a_name:
                continue
            b_key = _normalise(b_name)
            apt = apartments_map.get((b_key, _normalise(a_name)))
            if apt is None:
                continue

            sb = None
            if old_id_raw is not None and str(old_id_raw).strip() != "":
                try:
                    sb = bill_by_old_id.get(int(_decimal(old_id_raw)))
                except (ValueError, InvalidOperation):
                    sb = None
            if sb is None and b_date is not None:
                sb = bill_by_key.get((b_key, _normalise(s_name), b_date))
            if sb is None:
                continue

            t_owner = _str(row, 5) or apt.owner_name
            pct = _opt_decimal(_cell(row, 6))
            amt = _opt_decimal(_cell(row, 7))
            owner_amt = _opt_decimal(_cell(row, 8))
            reading = _opt_decimal(_cell(row, 9))
            paid_date = _parse_date(_cell(row, 10))
            notes = _str(row, 11) or None

            if pct is not None or amt is not None or owner_amt is not None:
                session.add(
                    SharedSupplyBillAllocation(
                        bill_id=sb.id,
                        apartment_id=apt.id,
                        tenant_or_owner_name=t_owner,
                        percentage=pct if pct is not None else Decimal("0"),
                        amount=amt if amt is not None else Decimal("0"),
                        owner_amount=owner_amt if owner_amt is not None else Decimal("0"),
                        paid_date=paid_date,
                        notes=notes,
                    )
                )
                counts["shared_supply_bill_allocations"] += 1

            if reading is not None:
                session.add(
                    SharedSupplyReading(
                        bill_id=sb.id,
                        apartment_id=apt.id,
                        meter_reading=reading,
                        paid_date=paid_date,
                    )
                )
                counts["shared_supply_readings"] += 1
        session.flush()

    # 7. Πληρωμές Πετρελαίου
    oil_pay_sheet = sheet_key.get(_normalise("Πληρωμές Πετρελαίου"))
    if oil_pay_sheet:
        for row in list(sheets.get(oil_pay_sheet, ()))[1:]:
            p_type = _str(row, 0)
            b_name = _str(row, 1)
            a_name = _str(row, 2)
            payer = _str(row, 3) or None
            pay_date = _parse_date(_cell(row, 4))
            amount = _decimal(_cell(row, 5))
            ref_date = _parse_date(_cell(row, 6))
            notes = _str(row, 7) or None
            if not p_type or not b_name or not a_name or pay_date is None or amount <= 0:
                continue
            apt = apartments_map.get((_normalise(b_name), _normalise(a_name)))
            if apt is None:
                continue
            purchase = purchase_by_date.get(ref_date) if ref_date else None
            session.add(
                OilPayment(
                    apartment_id=apt.id,
                    oil_purchase_id=purchase.id if purchase else None,
                    payment_type=p_type,
                    payment_date=pay_date,
                    amount=amount,
                    payer_name=payer,
                    notes=notes,
                )
            )
            counts["oil_payments"] += 1

    # 8. Υπόλοιπο Δεξαμενής
    tank_sheet = sheet_key.get(_normalise("Υπόλοιπο Δεξαμενής"))
    if tank_sheet:
        for row in list(sheets.get(tank_sheet, ()))[1:]:
            m_date = _parse_date(_cell(row, 0))
            b_name = _str(row, 4)
            a_name = _str(row, 5)
            if m_date is None or not b_name or not a_name:
                continue
            apt = apartments_map.get((_normalise(b_name), _normalise(a_name)))
            if apt is None:
                continue
            candidates = [p for d, p in purchase_by_date.items() if d <= m_date]
            purchase = max(candidates, key=lambda p: p.purchase_date) if candidates else next(iter(purchase_by_date.values()), None)
            if purchase is None:
                continue
            session.add(
                OilTankBalance(
                    oil_purchase_id=purchase.id,
                    measurement_date=m_date,
                    remaining_cm=_decimal(_cell(row, 1)),
                    remaining_liters=_decimal(_cell(row, 2)),
                    remaining_value=_decimal(_cell(row, 3)),
                    apartment_id=apt.id,
                    tenant_name=_str(row, 6) or apt.owner_name,
                    percentage=_decimal(_cell(row, 7)),
                    charge_amount=_decimal(_cell(row, 8)),
                    paid_date=_parse_date(_cell(row, 9)),
                )
            )
            counts["oil_tank_balances"] += 1

    # 9. Πληρωμές Ενοικιαστών
    tp_sheet = sheet_key.get(_normalise("Πληρωμές Ενοικιαστών"))
    payments_lookup: dict[tuple[int, int, int], list[TenantPayment]] = {}
    tp_by_old_id: dict[int, TenantPayment] = {}
    if tp_sheet:
        for row in list(sheets.get(tp_sheet, ()))[1:]:
            year = int(_decimal(_cell(row, 0)))
            month = _month(_cell(row, 1))
            b_name = _str(row, 2)
            a_name = _str(row, 3)
            if not year or not month or not b_name or not a_name:
                continue
            b_key = _normalise(b_name)
            apt = apartments_map.get((b_key, _normalise(a_name)))
            if apt is None:
                continue
            old_tp_id = _opt_int(_cell(row, 12))
            res_sup_name = _str(row, 13)
            res_sup = supplies_map.get((b_key, _normalise(res_sup_name))) if res_sup_name else None
            sett_src_raw = _str(row, 14)
            sett_src = sett_src_raw if sett_src_raw in {"payment", "deposit_offset", "write_off"} else "payment"
            tp = TenantPayment(
                apartment_id=apt.id,
                billing_year=year,
                billing_month=month,
                rent_payment_date=_parse_date(_cell(row, 4)),
                rent_amount_paid=_decimal(_cell(row, 5)),
                utilities_initial_amount=_opt_decimal(_cell(row, 6)),
                utilities_payment_date=_parse_date(_cell(row, 7)),
                utilities_amount_paid=_decimal(_cell(row, 8)),
                reserved_supply_id=res_sup.id if res_sup else None,
                settlement_source=sett_src,
                receipt_printed=_bool(_cell(row, 9)),
                source=_str(row, 10) or "manual",
                notes=_str(row, 11) or None,
            )
            session.add(tp)
            session.flush()
            if old_tp_id is not None:
                tp_by_old_id[old_tp_id] = tp
            payments_lookup.setdefault((apt.id, year, month), []).append(tp)
            counts["tenant_payments"] += 1

    # 10. Αποδείξεις
    rec_sheet = sheet_key.get(_normalise("Αποδείξεις"))
    if rec_sheet:
        seen_receipt_keys: set[tuple[int, int, int, date]] = set()
        for row in list(sheets.get(rec_sheet, ()))[1:]:
            year = int(_decimal(_cell(row, 0)))
            month = _month(_cell(row, 1))
            b_name = _str(row, 2)
            a_name = _str(row, 3)
            issue_d = _parse_date(_cell(row, 5))
            if not year or not month or not b_name or not a_name or issue_d is None:
                continue
            apt = apartments_map.get((_normalise(b_name), _normalise(a_name)))
            if apt is None:
                continue
            dedup_key = (apt.id, year, month, issue_d)
            if dedup_key in seen_receipt_keys:
                continue
            seen_receipt_keys.add(dedup_key)
            candidates = payments_lookup.get((apt.id, year, month), [])
            first_candidate = next(iter(candidates), None)
            matched_tp = next(
                (p for p in candidates if p.rent_payment_date == issue_d or p.utilities_payment_date == issue_d),
                first_candidate,
            )
            session.add(
                Receipt(
                    apartment_id=apt.id,
                    tenant_payment_id=matched_tp.id if matched_tp else None,
                    billing_year=year,
                    billing_month=month,
                    tenant_name=_str(row, 4) or apt.owner_name,
                    issue_date=issue_d,
                    carryover_balance=_decimal(_cell(row, 6)),
                    notes=_str(row, 7) or None,
                )
            )
            counts["receipts"] += 1

    # 11. Αντιστοιχίσεις Πληρωμών (payment_bill_allocations)
    pba_sheet = sheet_key.get(_normalise("Αντιστοιχίσεις Πληρωμών"))
    if pba_sheet:
        for row in list(sheets.get(pba_sheet, ()))[1:]:
            old_tp_id = _opt_int(_cell(row, 0))
            old_bill_id = _opt_int(_cell(row, 1))
            if old_tp_id is None or old_bill_id is None:
                continue
            tp = tp_by_old_id.get(old_tp_id)
            sb = bill_by_old_id.get(old_bill_id)
            if tp is None or sb is None:
                continue
            alloc_type_raw = _str(row, 5)
            alloc_type = alloc_type_raw if alloc_type_raw in {"pin", "fifo", "advance"} else "fifo"
            session.add(
                PaymentBillAllocation(
                    tenant_payment_id=tp.id,
                    bill_id=sb.id,
                    amount=_decimal(_cell(row, 4)),
                    allocation_type=alloc_type,
                    is_locked=_bool(_cell(row, 6)),
                    notes=_str(row, 7) or None,
                )
            )
            counts["payment_bill_allocations"] += 1

    # 13. Ημερολόγιο Επαναλαμβανόμενων (recurring_occurrence_logs)
    occ_sheet = sheet_key.get(_normalise("Ημερολόγιο Επαναλαμβανόμενων"))
    if occ_sheet:
        for row in list(sheets.get(occ_sheet, ()))[1:]:
            old_rule_id = _opt_int(_cell(row, 0))
            if old_rule_id is None or old_rule_id not in rule_by_old_id:
                continue
            rule = rule_by_old_id[old_rule_id]
            old_win_id = _opt_int(_cell(row, 1))
            win = window_by_old_id.get(old_win_id) if old_win_id is not None else None
            occ_year = _opt_int(_cell(row, 2))
            if not occ_year:
                continue
            occ_month = _opt_int(_cell(row, 3))
            if occ_month is not None and not (1 <= occ_month <= 12):
                occ_month = None
            status_raw = _str(row, 4)
            status = status_raw if status_raw in {"completed", "skipped"} else "completed"
            old_bill_id = _opt_int(_cell(row, 5))
            linked_bill = bill_by_old_id.get(old_bill_id) if old_bill_id is not None else None
            act_date = _parse_date(_cell(row, 6)) or date.today()
            session.add(
                RecurringOccurrenceLog(
                    rule_id=rule.id,
                    window_id=win.id if win else None,
                    occurrence_year=occ_year,
                    occurrence_month=occ_month,
                    status=status,
                    linked_bill_id=linked_bill.id if linked_bill else None,
                    action_date=act_date,
                    notes=_str(row, 7) or None,
                )
            )
            counts["recurring_occurrence_logs"] += 1

    # 14. Εργασίες Συντήρησης (maintenance_tasks)
    tasks_sheet = sheet_key.get(_normalise("Εργασίες Συντήρησης"))
    if tasks_sheet:
        for row in list(sheets.get(tasks_sheet, ()))[1:]:
            b_name = _str(row, 0)
            title = _str(row, 2)
            if not b_name or not title:
                continue
            b_key = _normalise(b_name)
            b_obj = buildings.get(b_key)
            if b_obj is None:
                continue
            a_name = _str(row, 1)
            apt = apartments_map.get((b_key, _normalise(a_name))) if a_name else None
            prio_raw = _str(row, 4)
            prio = prio_raw if prio_raw in {"low", "normal", "high"} else "normal"
            status_raw = _str(row, 5)
            status = status_raw if status_raw in {"pending", "in_progress", "completed", "cancelled"} else "pending"
            old_bill_id = _opt_int(_cell(row, 8))
            linked_bill = bill_by_old_id.get(old_bill_id) if old_bill_id is not None else None
            session.add(
                MaintenanceTask(
                    building_id=b_obj.id,
                    apartment_id=apt.id if apt else None,
                    title=title,
                    description=_str(row, 3) or None,
                    priority=prio,
                    status=status,
                    due_date=_parse_date(_cell(row, 6)),
                    estimated_cost=_opt_decimal(_cell(row, 7)),
                    linked_bill_id=linked_bill.id if linked_bill else None,
                    completed_at=_parse_datetime(_cell(row, 9)),
                )
            )
            counts["maintenance_tasks"] += 1

    return counts
