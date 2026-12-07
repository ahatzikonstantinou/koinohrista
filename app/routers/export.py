from __future__ import annotations

from datetime import datetime
from io import BytesIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from openpyxl import Workbook
from sqlalchemy.orm import Session, joinedload

from app.database import DATABASE_PATH, get_db
from app.models.models import (
    AllocationProfile,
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
    RecurringOccurrenceLog,
    SharedSupply,
    SharedSupplyBill,
    TenantPayment,
)

router = APIRouter()


def _write_row(ws, row_idx: int, values: list) -> None:
    for col_idx, val in enumerate(values, start=1):
        ws.cell(row=row_idx, column=col_idx, value=val)


def _bool_str(val: bool) -> str:
    return "Ναι" if val else "Όχι"


def _float_or_none(val):
    return float(val) if val is not None else None


@router.get("/api/export/db")
def export_sqlite_backup():
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    with TemporaryDirectory(prefix="koinohrista-backup-") as tmp:
        dest_path = Path(tmp) / f"koinohrista_{stamp}.db"
        src_conn = sqlite3.connect(str(DATABASE_PATH))
        dst_conn = sqlite3.connect(str(dest_path))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()
        data = dest_path.read_bytes()
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="koinohrista_{stamp}.db"'},
    )


@router.get("/api/export/excel")
def export_excel_workbook(db: Session = Depends(get_db)):
    wb = Workbook()

    ws_props = wb.active
    ws_props.title = "Κτήρια & Διαμερίσματα"
    ws_leases = wb.create_sheet("Μισθωτήρια")
    ws_profiles = wb.create_sheet("Προφίλ Κατανομής")
    ws_supplies = wb.create_sheet("Παροχές")
    ws_bills = wb.create_sheet("Λογαριασμοί Παροχών")
    ws_allocs = wb.create_sheet("Χρεώσεις & Ενδείξεις")
    ws_oil_pay = wb.create_sheet("Πληρωμές Πετρελαίου")
    ws_tank = wb.create_sheet("Υπόλοιπο Δεξαμενής")
    ws_tp = wb.create_sheet("Πληρωμές Ενοικιαστών")
    ws_rec = wb.create_sheet("Αποδείξεις")
    ws_pba = wb.create_sheet("Αντιστοιχίσεις Πληρωμών")
    ws_rules = wb.create_sheet("Επαναλαμβανόμενες Δαπάνες")
    ws_occ = wb.create_sheet("Ημερολόγιο Επαναλαμβανόμενων")
    ws_tasks = wb.create_sheet("Εργασίες Συντήρησης")

    buildings = db.query(Building).order_by(Building.id).all()
    apartments = db.query(Apartment).order_by(Apartment.building_id, Apartment.sort_order, Apartment.id).all()
    bld_by_id = {b.id: b for b in buildings}
    apt_by_id = {a.id: a for a in apartments}

    # 1. Κτήρια & Διαμερίσματα
    _write_row(
        ws_props,
        1,
        [
            "Κτήριο",
            "Κοινόχρηστα Κτηρίου",
            "Διαμέρισμα",
            "Ιδιοκτήτης",
            "Επιπλέον Κουδούνι",
            "Συμμετοχή Κοινοχρήστων",
            "Χιλιοστά Γενικά",
            "Χιλιοστά Θέρμανσης",
            "Σειρά",
            "Αρχικό Αποθεματικό Κτηρίου",
        ],
    )
    row = 2
    apts_by_bld: dict[int, list[Apartment]] = {}
    for a in apartments:
        apts_by_bld.setdefault(a.building_id, []).append(a)
    for b in buildings:
        b_apts = apts_by_bld.get(b.id, [])
        reserve_val = float(b.initial_reserve_fund or 0)
        if not b_apts:
            _write_row(ws_props, row, [b.name, _bool_str(b.includes_utilities), "", "", "", "", None, None, 0, reserve_val])
            row += 1
            continue
        for a in b_apts:
            _write_row(
                ws_props,
                row,
                [
                    b.name,
                    _bool_str(b.includes_utilities),
                    a.name,
                    a.owner_name,
                    a.extra_doorbell_name or "",
                    _bool_str(a.includes_utilities),
                    float(a.general_shares),
                    float(a.heating_shares),
                    a.sort_order,
                    reserve_val,
                ],
            )
            row += 1

    # 2. Μισθωτήρια (χωρίς rent_reference_code, με εγγυήσεις & επιστροφές πετρελαίου)
    _write_row(
        ws_leases,
        1,
        [
            "Κτήριο",
            "Διαμέρισμα",
            "Γένος",
            "Ενοικιαστής",
            "Έναρξη",
            "Λήξη",
            "Ενοίκιο",
            "Σημειώσεις",
            "Ιδιοκατοίκηση",
            "Αρχικό Υπόλοιπο",
            "Εγγύηση",
            "Παρακράτηση Εγγύησης",
            "Αιτιολογία Παρακράτησης",
            "Επιστροφή Εγγύησης",
            "Κατάσταση Εγγύησης",
            "Επιστροφή Πετρελαίου",
            "Ημ/νία Επιστροφής Πετρελαίου",
        ],
    )
    row = 2
    for lease in db.query(Lease).order_by(Lease.id).all():
        apt = apt_by_id.get(lease.apartment_id)
        if not apt or apt.building_id not in bld_by_id:
            continue
        _write_row(
            ws_leases,
            row,
            [
                bld_by_id[apt.building_id].name,
                apt.name,
                lease.salutation_gender or "",
                lease.tenant_name,
                lease.start_date,
                lease.end_date,
                float(lease.monthly_rent),
                lease.notes or "",
                _bool_str(lease.is_owner_occupied),
                float(lease.opening_balance or 0),
                float(lease.deposit_amount or 0),
                float(lease.deposit_deducted_amount or 0),
                lease.deposit_deduction_notes or "",
                float(lease.deposit_returned_amount or 0),
                lease.deposit_status or "held",
                float(lease.oil_refund_amount or 0),
                lease.oil_refund_date,
            ],
        )
        row += 1

    # 3. Προφίλ Κατανομής
    _write_row(
        ws_profiles,
        1,
        [
            "Κτήριο",
            "Προφίλ",
            "Τρόπος Κατανομής",
            "Ποσοστό Ιδιοκτήτη Κλειστού (%)",
            "Σημειώσεις Προφίλ",
            "Διαμέρισμα",
            "Ποσοστό",
            "Σειρά",
        ],
    )
    profiles = (
        db.query(AllocationProfile)
        .options(joinedload(AllocationProfile.members))
        .order_by(AllocationProfile.building_id, AllocationProfile.id)
        .all()
    )
    profile_by_id = {p.id: p for p in profiles}
    row = 2
    for prof in profiles:
        b_name = bld_by_id[prof.building_id].name if prof.building_id in bld_by_id else ""
        closed_pct = float(prof.closed_owner_pct) if prof.closed_owner_pct is not None else 30.0
        if not prof.members:
            _write_row(
                ws_profiles,
                row,
                [b_name, prof.name, prof.allocation_mode, closed_pct, prof.notes or "", "", None, 0],
            )
            row += 1
            continue
        for m in prof.members:
            apt = apt_by_id.get(m.apartment_id)
            _write_row(
                ws_profiles,
                row,
                [
                    b_name,
                    prof.name,
                    prof.allocation_mode,
                    closed_pct,
                    prof.notes or "",
                    apt.name if apt else "",
                    float(m.share_value),
                    m.sort_order,
                ],
            )
            row += 1

    # 4. Παροχές
    _write_row(
        ws_supplies,
        1,
        [
            "Κτήριο",
            "Παροχή",
            "Τύπος Παροχής",
            "Τύπος Μετρητή",
            "Μονάδα Μετρητή",
            "Χρήση Ενδείξεων",
            "Τρόπος Κατανομής",
            "Προφίλ Κατανομής",
            "Στον Μηνιαίο Πίνακα",
            "Είναι Πετρέλαιο",
            "Ενεργή",
            "Σειρά",
            "Σημειώσεις",
            "Διαμερίσματα (Όνομα:Ποσοστό)",
        ],
    )
    supplies = (
        db.query(SharedSupply)
        .options(
            joinedload(SharedSupply.supply_type),
            joinedload(SharedSupply.meter_type),
            joinedload(SharedSupply.allocation_profile),
            joinedload(SharedSupply.members),
        )
        .order_by(SharedSupply.building_id, SharedSupply.sort_order, SharedSupply.id)
        .all()
    )
    supply_by_id = {s.id: s for s in supplies}
    row = 2
    for sup in supplies:
        b_name = bld_by_id[sup.building_id].name if sup.building_id in bld_by_id else ""
        members_str = ";".join(
            f"{apt_by_id[m.apartment_id].name}:{float(m.fixed_percentage):.4f}"
            for m in sup.members
            if m.apartment_id in apt_by_id
        )
        _write_row(
            ws_supplies,
            row,
            [
                b_name,
                sup.name,
                sup.supply_type.name if sup.supply_type else "",
                sup.meter_type.name if sup.meter_type else "",
                sup.meter_type.unit_name if sup.meter_type else "",
                _bool_str(sup.meter_type.uses_readings if sup.meter_type else False),
                sup.allocation_mode,
                sup.allocation_profile.name if sup.allocation_profile else "",
                _bool_str(sup.include_in_monthly_sheet),
                _bool_str(sup.is_oil),
                _bool_str(sup.is_active),
                sup.sort_order,
                sup.notes or "",
                members_str,
            ],
        )
        row += 1

    # 5. Λογαριασμοί Παροχών & 6. Χρεώσεις & Ενδείξεις
    _write_row(
        ws_bills,
        1,
        [
            "ID Λογαριασμού",
            "Κτήριο",
            "Παροχή",
            "Τύπος",
            "Ημερομηνία",
            "Έτος",
            "Μήνας",
            "Περιγραφή",
            "Από",
            "Έως",
            "Έκδοση",
            "Λήξη",
            "Ποσό",
            "Λίτρα",
            "Στάθμη Πριν (cm)",
            "Στάθμη Μετά (cm)",
            "Τιμή/Λίτρο",
            "Ημ/νία Πληρωμής",
            "Σειρά",
            "Τύπος Κατανομής",
            "Προφίλ Κατανομής",
            "Τρόπος Επιμερισμού Διαμ.",
            "Διαμέρισμα Ιδιοκτήτη",
            "Στον Μηνιαίο Πίνακα",
            "Παρακολούθηση Εξόφλησης",
            "ID Επαναλαμβανόμενου Κανόνα",
        ],
    )
    _write_row(
        ws_allocs,
        1,
        [
            "ID Λογαριασμού",
            "Κτήριο",
            "Παροχή",
            "Ημερομηνία",
            "Διαμέρισμα",
            "Ενοικιαστής/Ιδιοκτήτης",
            "Ποσοστό",
            "Χρέωση Ενοικιαστή",
            "Χρέωση Ιδιοκτήτη",
            "Ένδειξη Μετρητή",
            "Ημ/νία Εξόφλησης",
            "Σημειώσεις",
        ],
    )
    bills = (
        db.query(SharedSupplyBill)
        .options(
            joinedload(SharedSupplyBill.allocations),
            joinedload(SharedSupplyBill.readings),
        )
        .order_by(SharedSupplyBill.bill_date, SharedSupplyBill.sort_order, SharedSupplyBill.id)
        .all()
    )
    bill_row = 2
    alloc_row = 2
    for bill in bills:
        sup = supply_by_id.get(bill.shared_supply_id) if bill.shared_supply_id else None
        b_obj = bld_by_id.get(bill.building_id)
        if not b_obj:
            continue
        b_name = b_obj.name
        sup_name = sup.name if sup else ""
        bill_prof = profile_by_id.get(bill.allocation_profile_id) if bill.allocation_profile_id else None
        owner_apt = apt_by_id.get(bill.owner_apartment_id) if bill.owner_apartment_id else None
        _write_row(
            ws_bills,
            bill_row,
            [
                bill.id,
                b_name,
                sup_name,
                bill.bill_type,
                bill.bill_date,
                bill.billing_year,
                bill.billing_month,
                bill.description or "",
                bill.period_from,
                bill.period_to,
                bill.issue_date,
                bill.due_date,
                float(bill.amount),
                _float_or_none(bill.liters),
                _float_or_none(bill.level_before_cm),
                _float_or_none(bill.level_after_cm),
                _float_or_none(bill.price_per_liter),
                bill.payment_date,
                bill.sort_order,
                bill.allocation_target or "profile",
                bill_prof.name if bill_prof else "",
                bill.apartment_split_mode or "",
                owner_apt.name if owner_apt else "",
                _bool_str(bill.include_in_monthly_sheet),
                _bool_str(bill.track_settlement),
                bill.recurring_rule_id,
            ],
        )
        bill_row += 1

        alloc_by_apt = {al.apartment_id: al for al in bill.allocations}
        read_by_apt = {rd.apartment_id: rd for rd in bill.readings}
        apt_ids = sorted(
            set(alloc_by_apt.keys()) | set(read_by_apt.keys()),
            key=lambda aid: (apt_by_id[aid].sort_order, aid) if aid in apt_by_id else (9999, aid),
        )
        for aid in apt_ids:
            apt = apt_by_id.get(aid)
            if not apt:
                continue
            al = alloc_by_apt.get(aid)
            rd = read_by_apt.get(aid)
            paid_date = (al.paid_date if al and al.paid_date else None) or (rd.paid_date if rd else None)
            _write_row(
                ws_allocs,
                alloc_row,
                [
                    bill.id,
                    b_name,
                    sup_name,
                    bill.bill_date,
                    apt.name,
                    al.tenant_or_owner_name if al else "",
                    float(al.percentage) if al else None,
                    float(al.amount) if al else None,
                    float(al.owner_amount) if al else None,
                    float(rd.meter_reading) if rd else None,
                    paid_date,
                    (al.notes or "") if al else "",
                ],
            )
            alloc_row += 1

    # 7. Πληρωμές Πετρελαίου
    _write_row(
        ws_oil_pay,
        1,
        ["Τύπος", "Κτήριο", "Διαμέρισμα", "Πληρωτής", "Ημ/νία Πληρωμής", "Ποσό", "Ημ/νία Αγοράς Αναφοράς", "Σημειώσεις"],
    )
    purchases = db.query(OilPurchase).all()
    p_by_id = {p.id: p for p in purchases}
    row = 2
    for op in db.query(OilPayment).order_by(OilPayment.payment_date, OilPayment.id).all():
        apt = apt_by_id.get(op.apartment_id)
        if not apt or apt.building_id not in bld_by_id:
            continue
        ref_p = p_by_id.get(op.oil_purchase_id) if op.oil_purchase_id else None
        _write_row(
            ws_oil_pay,
            row,
            [
                op.payment_type,
                bld_by_id[apt.building_id].name,
                apt.name,
                op.payer_name or "",
                op.payment_date,
                float(op.amount),
                ref_p.purchase_date if ref_p else None,
                op.notes or "",
            ],
        )
        row += 1

    # 8. Υπόλοιπο Δεξαμενής
    _write_row(
        ws_tank,
        1,
        [
            "Ημ/νία Μέτρησης",
            "Υπόλοιπο (cm)",
            "Υπόλοιπο (Λίτρα)",
            "Αξία Υπολοίπου",
            "Κτήριο",
            "Διαμέρισμα",
            "Ενοικιαστής",
            "Ποσοστό",
            "Ποσό Χρέωσης",
            "Ημ/νία Πληρωμής",
        ],
    )
    row = 2
    for tb in db.query(OilTankBalance).order_by(OilTankBalance.measurement_date, OilTankBalance.id).all():
        apt = apt_by_id.get(tb.apartment_id)
        if not apt or apt.building_id not in bld_by_id:
            continue
        _write_row(
            ws_tank,
            row,
            [
                tb.measurement_date,
                float(tb.remaining_cm),
                float(tb.remaining_liters),
                float(tb.remaining_value),
                bld_by_id[apt.building_id].name,
                apt.name,
                tb.tenant_name,
                float(tb.percentage),
                float(tb.charge_amount),
                tb.paid_date,
            ],
        )
        row += 1

    # 9. Πληρωμές Ενοικιαστών
    _write_row(
        ws_tp,
        1,
        [
            "Έτος",
            "Μήνας",
            "Κτήριο",
            "Διαμέρισμα",
            "Ημ/νία Ενοικίου",
            "Ποσό Ενοικίου",
            "Αρχικά Κοινόχρηστα",
            "Ημ/νία Κοινοχρήστων",
            "Ποσό Κοινοχρήστων",
            "Εκτυπώθηκε Απόδειξη",
            "Πηγή",
            "Σημειώσεις",
            "ID Πληρωμής",
            "Δεσμευμένη Παροχή",
            "Τύπος Εκκαθάρισης",
        ],
    )
    tp_by_id: dict[int, TenantPayment] = {}
    row = 2
    for tp in db.query(TenantPayment).order_by(TenantPayment.billing_year, TenantPayment.billing_month, TenantPayment.id).all():
        apt = apt_by_id.get(tp.apartment_id)
        if not apt or apt.building_id not in bld_by_id:
            continue
        tp_by_id[tp.id] = tp
        res_sup = supply_by_id.get(tp.reserved_supply_id) if tp.reserved_supply_id else None
        _write_row(
            ws_tp,
            row,
            [
                tp.billing_year,
                tp.billing_month,
                bld_by_id[apt.building_id].name,
                apt.name,
                tp.rent_payment_date,
                float(tp.rent_amount_paid),
                _float_or_none(tp.utilities_initial_amount),
                tp.utilities_payment_date,
                float(tp.utilities_amount_paid),
                _bool_str(tp.receipt_printed),
                getattr(tp, "source", None) or "manual",
                tp.notes or "",
                tp.id,
                res_sup.name if res_sup else "",
                tp.settlement_source or "payment",
            ],
        )
        row += 1

    # 10. Αποδείξεις (χωρίς notice_reference_code)
    _write_row(
        ws_rec,
        1,
        ["Έτος", "Μήνας", "Κτήριο", "Διαμέρισμα", "Ενοικιαστής", "Ημ/νία Έκδοσης", "Μεταφερόμενο Υπόλοιπο", "Σημειώσεις"],
    )
    row = 2
    for rec in db.query(Receipt).order_by(Receipt.id).all():
        apt = apt_by_id.get(rec.apartment_id)
        if not apt or apt.building_id not in bld_by_id:
            continue
        _write_row(
            ws_rec,
            row,
            [
                rec.billing_year,
                rec.billing_month,
                bld_by_id[apt.building_id].name,
                apt.name,
                rec.tenant_name,
                rec.issue_date,
                float(rec.carryover_balance),
                rec.notes or "",
            ],
        )
        row += 1

    # 11. Αντιστοιχίσεις Πληρωμών (payment_bill_allocations)
    _write_row(
        ws_pba,
        1,
        [
            "ID Πληρωμής",
            "ID Λογαριασμού",
            "Κτήριο",
            "Διαμέρισμα",
            "Ποσό",
            "Τύπος Αντιστοίχισης",
            "Κλειδωμένη",
            "Σημειώσεις",
        ],
    )
    row = 2
    for pba in db.query(PaymentBillAllocation).order_by(PaymentBillAllocation.id).all():
        tp = tp_by_id.get(pba.tenant_payment_id)
        apt = apt_by_id.get(tp.apartment_id) if tp else None
        b_name = bld_by_id[apt.building_id].name if (apt and apt.building_id in bld_by_id) else ""
        _write_row(
            ws_pba,
            row,
            [
                pba.tenant_payment_id,
                pba.bill_id,
                b_name,
                apt.name if apt else "",
                float(pba.amount),
                pba.allocation_type,
                _bool_str(pba.is_locked),
                pba.notes or "",
            ],
        )
        row += 1

    # 12. Επαναλαμβανόμενες Δαπάνες (recurring_expense_rules + recurring_expense_windows)
    _write_row(
        ws_rules,
        1,
        [
            "ID Κανόνα",
            "Κτήριο",
            "Τίτλος",
            "Παροχή",
            "Τύπος Προγράμματος",
            "Κύκλος (Μήνες)",
            "Μήνας Αφετηρίας",
            "Εκτιμώμενο Ποσό Κανόνα",
            "Τύπος Κατανομής",
            "Προφίλ Κατανομής",
            "Παρακολούθηση Εξόφλησης",
            "Ενεργός",
            "Σημειώσεις",
            "ID Παραθύρου",
            "Ετικέτα Παραθύρου",
            "Μήνας Έναρξης",
            "Μήνας Λήξης",
            "Εκτιμώμενο Ποσό Παραθύρου",
            "Προπληρωμένο/Δωρεάν",
            "Σειρά Παραθύρου",
        ],
    )
    rules = (
        db.query(RecurringExpenseRule)
        .options(joinedload(RecurringExpenseRule.windows))
        .order_by(RecurringExpenseRule.building_id, RecurringExpenseRule.id)
        .all()
    )
    row = 2
    for rule in rules:
        b_name = bld_by_id[rule.building_id].name if rule.building_id in bld_by_id else ""
        r_sup = supply_by_id.get(rule.shared_supply_id) if rule.shared_supply_id else None
        r_prof = profile_by_id.get(rule.allocation_profile_id) if rule.allocation_profile_id else None
        base_cols = [
            rule.id,
            b_name,
            rule.title,
            r_sup.name if r_sup else "",
            rule.schedule_type,
            rule.interval_months,
            rule.anchor_month,
            _float_or_none(rule.estimated_amount),
            rule.allocation_target,
            r_prof.name if r_prof else "",
            _bool_str(rule.track_settlement),
            _bool_str(rule.is_active),
            rule.notes or "",
        ]
        if not rule.windows:
            _write_row(ws_rules, row, base_cols + [None, "", None, None, None, "", None])
            row += 1
            continue
        for win in rule.windows:
            _write_row(
                ws_rules,
                row,
                base_cols
                + [
                    win.id,
                    win.label or "",
                    win.start_month,
                    win.end_month,
                    _float_or_none(win.estimated_amount),
                    _bool_str(win.is_prepaid_or_free),
                    win.sort_order,
                ],
            )
            row += 1

    # 13. Ημερολόγιο Επαναλαμβανόμενων (recurring_occurrence_logs)
    _write_row(
        ws_occ,
        1,
        [
            "ID Κανόνα",
            "ID Παραθύρου",
            "Έτος",
            "Μήνας",
            "Κατάσταση",
            "ID Λογαριασμού",
            "Ημ/νία Ενέργειας",
            "Σημειώσεις",
        ],
    )
    row = 2
    for log in db.query(RecurringOccurrenceLog).order_by(RecurringOccurrenceLog.id).all():
        _write_row(
            ws_occ,
            row,
            [
                log.rule_id,
                log.window_id,
                log.occurrence_year,
                log.occurrence_month,
                log.status,
                log.linked_bill_id,
                log.action_date,
                log.notes or "",
            ],
        )
        row += 1

    # 14. Εργασίες Συντήρησης (maintenance_tasks)
    _write_row(
        ws_tasks,
        1,
        [
            "Κτήριο",
            "Διαμέρισμα",
            "Τίτλος",
            "Περιγραφή",
            "Προτεραιότητα",
            "Κατάσταση",
            "Προθεσμία",
            "Εκτιμώμενο Κόστος",
            "ID Λογαριασμού",
            "Ημ/νία Ολοκλήρωσης",
        ],
    )
    row = 2
    for task in db.query(MaintenanceTask).order_by(MaintenanceTask.id).all():
        b_name = bld_by_id[task.building_id].name if task.building_id in bld_by_id else ""
        t_apt = apt_by_id.get(task.apartment_id) if task.apartment_id else None
        _write_row(
            ws_tasks,
            row,
            [
                b_name,
                t_apt.name if t_apt else "",
                task.title,
                task.description or "",
                task.priority,
                task.status,
                task.due_date,
                _float_or_none(task.estimated_cost),
                task.linked_bill_id,
                task.completed_at.isoformat() if task.completed_at else None,
            ],
        )
        row += 1

    buf = BytesIO()
    wb.save(buf)
    stamp = datetime.now().strftime("%Y-%m-%d")
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="koinohrista_backup_{stamp}.xlsx"'},
    )
