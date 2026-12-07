"""Legacy Koinohrista Excel/Calc workbook importer."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.calculator.settlement import recalculate_apartment_allocations
from app.database import _match_utility_supply_name
from app.importer.readers import (
    _cell,
    _decimal,
    _get_or_create_meter_type,
    _month,
    _normalise,
    _parse_date,
    _str,
)
from app.models.models import (
    AllocationProfile,
    AllocationProfileApartment,
    Apartment,
    Building,
    Lease,
    NaturalGasBill,
    OilPayment,
    OilPurchase,
    OilPurchaseAllocation,
    OilTankBalance,
    PaymentBillAllocation,
    Receipt,
    SharedSupply,
    SharedSupplyApartment,
    SharedSupplyBill,
    SharedSupplyBillAllocation,
    SharedSupplyReading,
    TenantPayment,
)


def _seed_legacy_profiles_and_supplies(
    session,
    buildings: dict[str, Building],
    apartments_map: dict[tuple[str, str], Apartment],
) -> tuple[dict[tuple[int, str], AllocationProfile], dict[tuple[int, str], SharedSupply]]:
    """Δημιουργεί τα 2 Προφίλ Κατανομής 30/70 και τις στάνταρ παροχές από legacy χιλιοστά."""
    profiles_by_bld: dict[tuple[int, str], AllocationProfile] = {}
    supplies_by_bld: dict[tuple[int, str], SharedSupply] = {}

    standard_specs = [
        ("ΔΕΗ", "Γενικά Κοινόχρηστα 30/70", False, 1),
        ("ΕΥΔΑΠ", "Γενικά Κοινόχρηστα 30/70", False, 2),
        ("Συντήρηση Ασανσέρ", "Γενικά Κοινόχρηστα 30/70", False, 3),
        ("Εβδομαδιαίος Καθαρισμός", "Γενικά Κοινόχρηστα 30/70", False, 4),
        ("Πετρέλαιο", "Θέρμανση / Πετρέλαιο 30/70", True, 5),
        ("Συντήρηση Καυστήρα", "Θέρμανση / Πετρέλαιο 30/70", False, 6),
        ("Φυσικό Αέριο", "Θέρμανση / Πετρέλαιο 30/70", False, 7),
    ]

    for b_obj in buildings.values():
        if not b_obj.includes_utilities:
            continue
        b_apts = sorted(
            [a for a in apartments_map.values() if a.building_id == b_obj.id],
            key=lambda a: (a.sort_order, a.id),
        )
        for prof_name, share_attr in (
            ("Γενικά Κοινόχρηστα 30/70", "general_shares"),
            ("Θέρμανση / Πετρέλαιο 30/70", "heating_shares"),
        ):
            prof = AllocationProfile(
                building_id=b_obj.id,
                name=prof_name,
                allocation_mode="closed_30_70",
                closed_owner_pct=Decimal("30.00"),
            )
            session.add(prof)
            session.flush()
            for idx, apt in enumerate(b_apts, start=1):
                session.add(
                    AllocationProfileApartment(
                        profile_id=prof.id,
                        apartment_id=apt.id,
                        share_value=getattr(apt, share_attr) or Decimal("0"),
                        sort_order=idx,
                    )
                )
            profiles_by_bld[(b_obj.id, prof_name)] = prof

        for s_name, prof_name, is_oil, sort_ord in standard_specs:
            prof = profiles_by_bld.get((b_obj.id, prof_name))
            sup = SharedSupply(
                building_id=b_obj.id,
                supply_type_id=None,
                meter_type_id=None,
                allocation_profile_id=prof.id if prof else None,
                name=s_name,
                allocation_mode="closed_30_70",
                include_in_monthly_sheet=True,
                is_oil=is_oil,
                is_active=True,
                sort_order=sort_ord,
            )
            session.add(sup)
            session.flush()
            supplies_by_bld[(b_obj.id, s_name)] = sup

    return profiles_by_bld, supplies_by_bld


def _import_legacy_workbook(
    session,
    sheet_key: dict[str, str],
    sheets: dict[str, list[list[object]]],
) -> dict[str, int]:
    counts: dict[str, int] = {
        "buildings": 0,
        "apartments": 0,
        "leases": 0,
        "extra_doorbell_names": 0,
        "allocation_profiles": 0,
        "shared_supplies": 0,
        "shared_supply_bills": 0,
        "oil_purchases": 0,
        "oil_purchase_allocations": 0,
        "oil_payments": 0,
        "oil_tank_balances": 0,
        "tenant_payments": 0,
        "payment_bill_allocations": 0,
        "receipts": 0,
        "natural_gas_bills": 0,
    }

    # 1. Κτήρια (Ενοικιαστές rows 2-3: B=Κτήριο, C=Ναι/Όχι)
    buildings: dict[str, Building] = {}
    tenant_sheet = sheet_key.get(_normalise("Ενοικιαστές"))
    tenant_rows = sheets.get(tenant_sheet, []) if tenant_sheet else []

    for r_idx in (1, 2):
        if r_idx < len(tenant_rows):
            b_name = _str(tenant_rows[r_idx], 1)
            inc_util = _normalise(_str(tenant_rows[r_idx], 2)) in {"ναι", "yes", "true", "1"}
            if b_name:
                b_obj = session.query(Building).filter_by(name=b_name).first()
                if b_obj is None:
                    b_obj = Building(name=b_name, city="Αθήνα", includes_utilities=inc_util)
                    session.add(b_obj)
                else:
                    b_obj.includes_utilities = inc_util
                session.flush()
                buildings[b_name] = b_obj

    for default_name, inc_util in (("Ευδόξου 26", True), ("Ποσειδώνος 65", False)):
        if default_name not in buildings:
            b_obj = session.query(Building).filter_by(name=default_name).first()
            if b_obj is None:
                b_obj = Building(name=default_name, city="Αθήνα", includes_utilities=inc_util)
                session.add(b_obj)
                session.flush()
            buildings[default_name] = b_obj
    counts["buildings"] = len(buildings)

    # Χιλιοστά από Sheet1 (rows 5..15 -> 0-based 4..14, B=1 Όνομα, M=12 Γενικά, T=19 Πετρελαίου)
    shares_map: dict[str, tuple[Decimal, Decimal]] = {}
    sheet1_name = sheet_key.get(_normalise("Sheet1"))
    if sheet1_name:
        for row in sheets[sheet1_name][4:15]:
            apt_n = _str(row, 1)
            if apt_n:
                shares_map[apt_n] = (_decimal(_cell(row, 12)), _decimal(_cell(row, 19)))

    # 2. Διαμερίσματα (Ενοικιαστές rows 8..22 -> 0-based 7..21, C=2 Οδός, D=3 Διαμέρισμα, I=8 Ιδιοκτήτης)
    apartments_map: dict[tuple[str, str], Apartment] = {}
    apt_order = 0
    for row in tenant_rows[7:22]:
        b_name = _str(row, 2)
        a_name = _str(row, 3)
        owner = _str(row, 8)
        if not b_name or not a_name:
            continue
        # Αγνόηση γραμμών που δεν είναι διαμερίσματα (π.χ. συγκεντρωτικά κτηρίων ή αριθμητικά ποσά)
        if a_name in buildings or _normalise(a_name) in {_normalise("Διαμέρισμα"), _normalise("Σύνολο")}:
            continue
        try:
            float(owner.replace(",", "."))
            continue
        except ValueError:
            pass

        b_obj = buildings.get(b_name)
        if b_obj is None:
            continue
        apt_order += 1
        gen_sh, heat_sh = shares_map.get(a_name, (Decimal("0"), Decimal("0"))) if b_name == "Ευδόξου 26" else (Decimal("0"), Decimal("0"))
        period_type = "mid_month_15" if b_name == "Ποσειδώνος 65" else "calendar_month"
        apt = Apartment(
            building_id=b_obj.id,
            name=a_name,
            sort_order=apt_order,
            owner_name=owner or "Χατζηκωνσταντίνου Αντώνης",
            general_shares=gen_sh,
            heating_shares=heat_sh,
            rent_period_type=period_type,
        )
        session.add(apt)
        session.flush()
        apartments_map[(_normalise(b_name), _normalise(a_name))] = apt
        counts["apartments"] += 1

    # 2b. Προφίλ Κατανομής 30/70 & Στάνταρ Παροχές από χιλιοστά Sheet1
    profiles_by_bld, supplies_by_bld = _seed_legacy_profiles_and_supplies(
        session, buildings, apartments_map
    )
    counts["allocation_profiles"] = len(profiles_by_bld)
    counts["shared_supplies"] = len(supplies_by_bld)

    # 3. ΙΣΤΟΡΙΚΟ Μισθωτηρίων
    hist_row = next(
        (i for i, r in enumerate(tenant_rows) if any(_normalise(c) == "ιστορικο" for c in r)),
        21,
    )
    for row in tenant_rows[hist_row + 2 :]:
        gender = _str(row, 0) or None
        t_name = _str(row, 1)
        b_name = _str(row, 2)
        a_name = _str(row, 3)
        s_date = _parse_date(_cell(row, 4))
        if not t_name or not b_name or not a_name or s_date is None:
            continue
        apt = apartments_map.get((_normalise(b_name), _normalise(a_name)))
        if apt is None:
            continue
        e_date = _parse_date(_cell(row, 5))
        rent = _decimal(_cell(row, 6))
        notes = _str(row, 7) or None
        ref_code = _str(row, 8) or None
        is_owner = bool(notes and ("ιδιοκατοικ" in _normalise(notes) or "ιδιοχρησ" in _normalise(notes)))
        session.add(
            Lease(
                apartment_id=apt.id,
                tenant_name=t_name,
                salutation_gender=gender,
                start_date=s_date,
                end_date=e_date,
                monthly_rent=rent,
                is_owner_occupied=is_owner,
                notes=notes,
                rent_reference_code=ref_code,
            )
        )
        counts["leases"] += 1

    # 4. Κουδούνια
    bells_sheet = sheet_key.get(_normalise("Κουδούνια"))
    if bells_sheet:
        for row in sheets[bells_sheet][1:12]:
            extra = _str(row, 1)
            a_name = _str(row, 3)
            if extra and a_name:
                apt = apartments_map.get((_normalise("Ευδόξου 26"), _normalise(a_name)))
                if apt:
                    apt.extra_doorbell_name = extra
                    counts["extra_doorbell_names"] += 1

    # 5. Λογαριασμοί κοινοχρήστων -> SharedSupplyBill (χωρίς utility_bills)
    bills_sheet = sheet_key.get(_normalise("Λογαριασμοί κοινοχρήστων"))
    if bills_sheet:
        evdoxou = buildings["Ευδόξου 26"]
        for idx, row in enumerate(sheets[bills_sheet][1:], start=1):
            year = int(_decimal(_cell(row, 0)))
            month = _month(_cell(row, 1))
            desc = _str(row, 3)
            if not year or not month or not desc:
                continue
            b_type = _str(row, 4)
            if b_type not in {"Γενικό", "Πετρελαίου"}:
                b_type = "Πετρελαίου" if "πετρελ" in _normalise(b_type) else "Γενικό"
            b_date = _parse_date(_cell(row, 5))
            amount = _decimal(_cell(row, 6))
            sort_ord = 100 + idx if b_type == "Πετρελαίου" else idx

            sup_name = "Πετρέλαιο" if b_type == "Πετρελαίου" else _match_utility_supply_name(desc)
            sup = supplies_by_bld.get((evdoxou.id, sup_name))
            if sup is None:
                prof_name = "Θέρμανση / Πετρέλαιο 30/70" if b_type == "Πετρελαίου" else "Γενικά Κοινόχρηστα 30/70"
                prof = profiles_by_bld.get((evdoxou.id, prof_name))
                sup = SharedSupply(
                    building_id=evdoxou.id,
                    supply_type_id=None,
                    meter_type_id=None,
                    allocation_profile_id=prof.id if prof else None,
                    name=sup_name,
                    allocation_mode="closed_30_70",
                    include_in_monthly_sheet=True,
                    is_oil=(b_type == "Πετρελαίου"),
                    is_active=True,
                )
                session.add(sup)
                session.flush()
                supplies_by_bld[(evdoxou.id, sup_name)] = sup
                counts["shared_supplies"] += 1

            session.add(
                SharedSupplyBill(
                    building_id=evdoxou.id,
                    shared_supply_id=sup.id,
                    allocation_target="profile",
                    allocation_profile_id=sup.allocation_profile_id,
                    include_in_monthly_sheet=True,
                    track_settlement=(b_type == "Πετρελαίου"),
                    bill_type=b_type,
                    bill_date=b_date or date(year, month, 1),
                    billing_year=year,
                    billing_month=month,
                    description=desc,
                    amount=amount,
                    sort_order=sort_ord,
                )
            )
            counts["shared_supply_bills"] += 1

    # 6. Αγορές πετρελαίου -> OilPurchase + SharedSupplyBill (παροχή Πετρέλαιο)
    oil_p_sheet = sheet_key.get(_normalise("Αγορές πετρελαίου"))
    purchase_by_date: dict[date, OilPurchase] = {}
    oil_bill_by_date: dict[date, SharedSupplyBill] = {}
    if oil_p_sheet:
        evdoxou = buildings.get("Ευδόξου 26")
        oil_sup = supplies_by_bld.get((evdoxou.id, "Πετρέλαιο")) if evdoxou else None
        oil_rows = list(sheets.get(oil_p_sheet, ()))
        for row in oil_rows[2:]:
            p_date = _parse_date(_cell(row, 0))
            liters = _decimal(_cell(row, 1))
            if p_date is None or liters <= 0:
                continue
            before_cm = _decimal(_cell(row, 2)) if _cell(row, 2) is not None else None
            after_cm = _decimal(_cell(row, 3)) if _cell(row, 3) is not None else None
            ppl = _decimal(_cell(row, 4))
            total = _decimal(_cell(row, 5)) or (liters * ppl)
            purchase = OilPurchase(
                building_id=evdoxou.id,
                purchase_date=p_date,
                liters=liters,
                level_before_cm=before_cm,
                level_after_cm=after_cm,
                price_per_liter=ppl,
                total_cost=total,
            )
            session.add(purchase)
            session.flush()
            purchase_by_date[p_date] = purchase
            counts["oil_purchases"] += 1

            if oil_sup is not None:
                oil_sb = SharedSupplyBill(
                    building_id=evdoxou.id,
                    shared_supply_id=oil_sup.id,
                    allocation_target="profile",
                    allocation_profile_id=oil_sup.allocation_profile_id,
                    include_in_monthly_sheet=True,
                    track_settlement=True,
                    bill_type="Πετρελαίου",
                    bill_date=p_date,
                    billing_year=p_date.year,
                    billing_month=p_date.month,
                    description=f"Αγορά Πετρελαίου ({p_date.isoformat()})",
                    amount=total,
                    liters=liters,
                    level_before_cm=before_cm,
                    level_after_cm=after_cm,
                    price_per_liter=ppl,
                )
                session.add(oil_sb)
                session.flush()
                oil_bill_by_date[p_date] = oil_sb
                counts["shared_supply_bills"] += 1

        for row in oil_rows[2:]:
            alloc_date = _parse_date(_cell(row, 12))
            b_name = _str(row, 13) or "Ευδόξου 26"
            a_name = _str(row, 14)
            if alloc_date is None or not a_name:
                continue
            purchase = purchase_by_date.get(alloc_date)
            apt = apartments_map.get((_normalise(b_name), _normalise(a_name)))
            if purchase is None or apt is None:
                continue
            t_owner = _str(row, 15) or apt.owner_name
            raw_pct = _decimal(_cell(row, 16))
            pct = raw_pct * Decimal("100") if Decimal("0") < raw_pct <= Decimal("1") else raw_pct
            amount = _decimal(_cell(row, 17))
            notes = _str(row, 18) or None
            session.add(
                OilPurchaseAllocation(
                    oil_purchase_id=purchase.id,
                    apartment_id=apt.id,
                    tenant_or_owner_name=t_owner,
                    percentage=pct,
                    amount=amount,
                    notes=notes,
                )
            )
            counts["oil_purchase_allocations"] += 1

            oil_sb = oil_bill_by_date.get(alloc_date)
            if oil_sb is not None:
                session.add(
                    SharedSupplyBillAllocation(
                        bill_id=oil_sb.id,
                        apartment_id=apt.id,
                        tenant_or_owner_name=t_owner,
                        percentage=pct,
                        amount=amount,
                        owner_amount=Decimal("0"),
                        notes=notes,
                    )
                )

    # 7. Πληρωμές πετρελαίου -> OilPayment + TenantPayment (reserved_supply_id / pins)
    oil_pay_sheet = sheet_key.get(_normalise("Πληρωμές πετρελαίου"))
    if oil_pay_sheet:
        for row in list(sheets.get(oil_pay_sheet, ()))[2:]:
            p_type = _str(row, 0)
            b_name = _str(row, 1) or "Ευδόξου 26"
            raw_apt = _str(row, 2)
            a_name = raw_apt.replace("(κλειστό)", "").strip()
            pay_date = _parse_date(_cell(row, 4))
            amount = _decimal(_cell(row, 5))
            if not p_type or not a_name or pay_date is None or amount <= 0:
                continue
            apt = apartments_map.get((_normalise(b_name), _normalise(a_name)))
            if apt is None:
                continue
            if p_type not in {"Προκαταβολή", "Πληρωμή"}:
                p_type = "Προκαταβολή" if "προκατα" in _normalise(p_type) else "Πληρωμή"
            ref_date = _parse_date(_cell(row, 6))
            purchase = purchase_by_date.get(ref_date) if ref_date else None
            payer = _str(row, 3) or None
            notes = _str(row, 8) or None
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

            # Αντιστοίχιση και στο νέο ενιαίο μοντέλο πληρωμών (reserved_supply_id / pins)
            apt_oil_sup = supplies_by_bld.get((apt.building_id, "Πετρέλαιο"))
            matched_oil_sb = oil_bill_by_date.get(ref_date) if ref_date else None
            is_advance = p_type == "Προκαταβολή"
            use_pin = (not is_advance) and (matched_oil_sb is not None)
            oil_tp = TenantPayment(
                apartment_id=apt.id,
                billing_year=pay_date.year,
                billing_month=pay_date.month,
                rent_amount_paid=Decimal("0.00"),
                utilities_payment_date=pay_date,
                utilities_amount_paid=amount,
                reserved_supply_id=(apt_oil_sup.id if (apt_oil_sup and not use_pin) else None),
                settlement_source="payment",
                receipt_printed=False,
                notes=notes or f"{p_type} πετρελαίου (εισαγωγή Excel)",
                source="excel_import",
            )
            session.add(oil_tp)
            session.flush()
            counts["tenant_payments"] += 1
            if use_pin and matched_oil_sb is not None:
                session.add(
                    PaymentBillAllocation(
                        tenant_payment_id=oil_tp.id,
                        bill_id=matched_oil_sb.id,
                        amount=amount,
                        allocation_type="pin",
                        is_locked=False,
                        notes=notes,
                    )
                )

    # 8. Υπόλοιπο πετρελαίου -> OilTankBalance + SharedSupplyBill συμμετοχής & TenantPayment (pin)
    tank_sheet = sheet_key.get(_normalise("Υπόλοιπο πετρελαίου"))
    if tank_sheet:
        for row in list(sheets.get(tank_sheet, ()))[1:]:
            m_date = _parse_date(_cell(row, 1))
            b_name = _str(row, 8) or "Ευδόξου 26"
            a_name = _str(row, 9)
            if m_date is None or not a_name:
                continue
            apt = apartments_map.get((_normalise(b_name), _normalise(a_name)))
            if apt is None:
                continue
            candidates = [p for d, p in purchase_by_date.items() if d <= m_date]
            purchase = max(candidates, key=lambda p: p.purchase_date) if candidates else next(iter(purchase_by_date.values()), None)
            if purchase is None:
                continue
            raw_pct = _decimal(_cell(row, 11))
            pct = raw_pct * Decimal("100") if Decimal("0") < raw_pct <= Decimal("1") else raw_pct
            rem_cm = _decimal(_cell(row, 2))
            rem_liters = _decimal(_cell(row, 3))
            rem_value = _decimal(_cell(row, 4))
            t_name = _str(row, 10) or apt.owner_name
            charge_amt = _decimal(_cell(row, 12))
            paid_date = _parse_date(_cell(row, 13))
            session.add(
                OilTankBalance(
                    oil_purchase_id=purchase.id,
                    measurement_date=m_date,
                    remaining_cm=rem_cm,
                    remaining_liters=rem_liters,
                    remaining_value=rem_value,
                    apartment_id=apt.id,
                    tenant_name=t_name,
                    percentage=pct,
                    charge_amount=charge_amt,
                    paid_date=paid_date,
                )
            )
            counts["oil_tank_balances"] += 1

            if charge_amt > 0:
                apt_oil_sup = supplies_by_bld.get((apt.building_id, "Πετρέλαιο"))
                tank_bill = SharedSupplyBill(
                    building_id=apt.building_id,
                    shared_supply_id=apt_oil_sup.id if apt_oil_sup else None,
                    allocation_target="apartments",
                    apartment_split_mode="custom",
                    include_in_monthly_sheet=False,
                    track_settlement=True,
                    bill_type="Πετρέλαιο",
                    bill_date=m_date,
                    billing_year=m_date.year,
                    billing_month=m_date.month,
                    description=f"Συμμετοχή Υπολοίπου Δεξαμενής Πετρελαίου — {apt.name}",
                    amount=charge_amt,
                    liters=rem_liters if rem_liters > 0 else None,
                    price_per_liter=purchase.price_per_liter,
                )
                session.add(tank_bill)
                session.flush()
                session.add(
                    SharedSupplyBillAllocation(
                        bill_id=tank_bill.id,
                        apartment_id=apt.id,
                        tenant_or_owner_name=t_name,
                        percentage=Decimal("100.0000"),
                        amount=charge_amt,
                        owner_amount=Decimal("0.00"),
                        paid_date=paid_date,
                    )
                )
                counts["shared_supply_bills"] += 1

                if paid_date is not None:
                    tank_tp = TenantPayment(
                        apartment_id=apt.id,
                        billing_year=paid_date.year,
                        billing_month=paid_date.month,
                        rent_amount_paid=Decimal("0.00"),
                        utilities_payment_date=paid_date,
                        utilities_amount_paid=charge_amt,
                        settlement_source="payment",
                        receipt_printed=False,
                        notes=f"Εξόφληση συμμετοχής δεξαμενής ({m_date.isoformat()})",
                        source="excel_import",
                    )
                    session.add(tank_tp)
                    session.flush()
                    session.add(
                        PaymentBillAllocation(
                            tenant_payment_id=tank_tp.id,
                            bill_id=tank_bill.id,
                            amount=charge_amt,
                            allocation_type="pin",
                            is_locked=False,
                        )
                    )
                    counts["tenant_payments"] += 1

    # 9. Πληρωμές Ενοικιαστών
    tp_sheet = sheet_key.get(_normalise("Πληρωμές Ενοικιαστών"))
    payments_lookup: dict[tuple[int, int, int], list[TenantPayment]] = {}
    if tp_sheet:
        for row in list(sheets.get(tp_sheet, ()))[2:]:
            year = int(_decimal(_cell(row, 0)))
            month = _month(_cell(row, 1))
            b_name = _str(row, 3)
            a_name = _str(row, 4)
            if not year or not month or not b_name or not a_name:
                continue
            apt = apartments_map.get((_normalise(b_name), _normalise(a_name)))
            if apt is None:
                continue
            r_date = _parse_date(_cell(row, 5))
            r_amt = _decimal(_cell(row, 6))
            u_init_raw = _cell(row, 7)
            u_init = _decimal(u_init_raw) if (u_init_raw is not None and str(u_init_raw).strip() != "") else None
            u_date = _parse_date(_cell(row, 8))
            u_amt = _decimal(_cell(row, 9))
            printed = _normalise(_str(row, 10)) in {"ναι", "yes", "true", "1"}
            notes = _str(row, 14) or None
            src = _str(row, 15) or "excel_import"
            tp = TenantPayment(
                apartment_id=apt.id,
                billing_year=year,
                billing_month=month,
                rent_payment_date=r_date,
                rent_amount_paid=r_amt,
                utilities_initial_amount=u_init,
                utilities_payment_date=u_date,
                utilities_amount_paid=u_amt,
                receipt_printed=printed,
                notes=notes,
                source=src,
            )
            session.add(tp)
            session.flush()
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
                    notice_reference_code=_str(row, 8) or None,
                )
            )
            counts["receipts"] += 1

    # 11. Φυσικό αέριο -> NaturalGasBill & γενικευμένο SharedSupply βάσει τίτλων στηλών
    gas_sheet = sheet_key.get(_normalise("Φυσικό αέριο"))
    if gas_sheet:
        gas_rows = list(sheets.get(gas_sheet, ()))
        evdoxou = buildings.get("Ευδόξου 26") or next(iter(buildings.values()), None)
        ev_apts = [a for a in apartments_map.values() if evdoxou and a.building_id == evdoxou.id]

        # Αντιστοίχιση στηλών 4 (E) και 5 (F) με ονόματα διαμερισμάτων από τις κεφαλίδες (γραμμές 1-3)
        apt_col_a, apt_col_b = None, None
        for hdr_row in gas_rows[:5]:
            h_a, h_b = _normalise(_str(hdr_row, 4)), _normalise(_str(hdr_row, 5))
            if not apt_col_a and h_a:
                apt_col_a = next((a for a in ev_apts if _normalise(a.name) == h_a), None)
            if not apt_col_b and h_b:
                apt_col_b = next((a for a in ev_apts if _normalise(a.name) == h_b), None)

        hour_meter = _get_or_create_meter_type(session, "Ωρομετρητής", unit_name="ώρες", uses_readings=True)
        supply_obj = None
        if evdoxou and apt_col_a and apt_col_b and apt_col_a.id != apt_col_b.id and hour_meter:
            gas_name = f"Φυσικό Αέριο ({apt_col_a.name} – {apt_col_b.name})"
            gas_prof = AllocationProfile(
                building_id=evdoxou.id,
                name=gas_name,
                allocation_mode="meter_readings",
                closed_owner_pct=Decimal("30.00"),
                notes="Αυτόματο προφίλ μετρητή (εισαγωγή από Excel)",
            )
            session.add(gas_prof)
            session.flush()
            session.add(AllocationProfileApartment(profile_id=gas_prof.id, apartment_id=apt_col_a.id, share_value=Decimal("50.0000"), sort_order=1))
            session.add(AllocationProfileApartment(profile_id=gas_prof.id, apartment_id=apt_col_b.id, share_value=Decimal("50.0000"), sort_order=2))
            counts["allocation_profiles"] += 1

            supply_obj = SharedSupply(
                building_id=evdoxou.id,
                supply_type_id=None,
                meter_type_id=hour_meter.id,
                allocation_profile_id=gas_prof.id,
                name=gas_name,
                allocation_mode="meter_readings",
                include_in_monthly_sheet=False,
                notes="Εισαγωγή από Excel",
            )
            session.add(supply_obj)
            session.flush()
            session.add(SharedSupplyApartment(shared_supply_id=supply_obj.id, apartment_id=apt_col_a.id, fixed_percentage=Decimal("50.0000"), sort_order=1))
            session.add(SharedSupplyApartment(shared_supply_id=supply_obj.id, apartment_id=apt_col_b.id, fixed_percentage=Decimal("50.0000"), sort_order=2))
            counts["shared_supplies"] += 1

        for row in gas_rows:
            b_type = _str(row, 0)
            b_date = _parse_date(_cell(row, 1))
            if not b_type or b_date is None:
                continue
            p_from, p_to = _parse_date(_cell(row, 2)), _parse_date(_cell(row, 3))
            m_a, m_b = _decimal(_cell(row, 4)), _decimal(_cell(row, 5))
            i_date, d_date = _parse_date(_cell(row, 8)), _parse_date(_cell(row, 9))
            amt, pay_date = _decimal(_cell(row, 10)), _parse_date(_cell(row, 15))

            session.add(NaturalGasBill(
                bill_type=b_type, bill_date=b_date, period_from=p_from, period_to=p_to,
                meter_5th=m_a, meter_4th=m_b, issue_date=i_date, due_date=d_date, amount=amt, payment_date=pay_date,
            ))
            if supply_obj:
                sb = SharedSupplyBill(
                    building_id=evdoxou.id,
                    shared_supply_id=supply_obj.id,
                    allocation_target="profile",
                    allocation_profile_id=supply_obj.allocation_profile_id,
                    include_in_monthly_sheet=False,
                    track_settlement=True,
                    bill_type=b_type,
                    bill_date=b_date,
                    billing_year=b_date.year,
                    billing_month=b_date.month,
                    period_from=p_from,
                    period_to=p_to,
                    issue_date=i_date,
                    due_date=d_date,
                    amount=amt,
                    payment_date=pay_date,
                )
                session.add(sb)
                session.flush()
                session.add(SharedSupplyReading(bill_id=sb.id, apartment_id=apt_col_a.id, meter_reading=m_a, paid_date=pay_date))
                session.add(SharedSupplyReading(bill_id=sb.id, apartment_id=apt_col_b.id, meter_reading=m_b, paid_date=None))
                counts["shared_supply_bills"] += 1
            counts["natural_gas_bills"] += 1

    # 12. Εκκαθάριση FIFO / Pins / Advances για όλα τα διαμερίσματα
    session.flush()
    for apt in apartments_map.values():
        recalculate_apartment_allocations(session, apt.id)
    counts["payment_bill_allocations"] = session.query(PaymentBillAllocation).count()

    return counts
