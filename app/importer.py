"""Import legacy Koinohrista spreadsheets into the SQLite database.

Supported formats: .ods (odfpy), .xlsx (openpyxl), .xls (xlrd).
"""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Sequence

from app.database import DATABASE_PATH, SessionLocal, init_database
from app.models.models import (
    Apartment, Building, Lease, MeterType, MonthlySetting,
    NaturalGasBill, OilPayment, OilPurchase, OilPurchaseAllocation,
    OilTankBalance, Receipt, SharedSupply, SharedSupplyApartment,
    SharedSupplyBill, SharedSupplyReading, TenantPayment, UtilityBill, UtilitySupplyType,
)


logger = logging.getLogger(__name__)

IGNORED_SHEETS = {"sheet1", "sheet2", "οδηγίες χρήσης", "οδηγιες χρησης"}


def _normalise(value: object) -> str:
    text = "" if value is None else str(value).strip()
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if unicodedata.category(c) != "Mn").casefold()


def _parse_date(value: object) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)):
        if value <= 0 or value > 100000:
            return None
        try:
            return date(1899, 12, 30) + timedelta(days=int(value))
        except (OverflowError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    if "T" in text and len(text) >= 10:
        text = text[:10]
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d", "%d/%m/%y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _decimal(value: object) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        return Decimal("1" if value else "0")
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    text = str(value).strip().replace("€", "").replace("%", "").replace(" ", "")
    if not text or text in {"-", "—", "#N/A", "#VALUE!"}:
        return Decimal("0")
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return Decimal("0")


def _month(value: object) -> int:
    n = _decimal(value)
    try:
        month = int(n)
    except (ValueError, InvalidOperation):
        month = 0
    if 1 <= month <= 12:
        return month
    names = {
        "ιανουαριος": 1, "ιανουαριο": 1, "ιανουαριου": 1,
        "φεβρουαριος": 2, "φεβρουαριο": 2, "φεβρουαριου": 2,
        "μαρτιος": 3, "μαρτιο": 3, "μαρτιου": 3,
        "απριλιος": 4, "απριλιο": 4, "απριλιου": 4,
        "μαιος": 5, "μαιο": 5, "μαιου": 5,
        "ιουνιος": 6, "ιουνιο": 6, "ιουνιου": 6,
        "ιουλιος": 7, "ιουλιο": 7, "ιουλιου": 7,
        "αυγουστος": 8, "αυγουστο": 8, "αυγουστου": 8, "αυγουστο": 8,
        "σεπτεμβριος": 9, "σεπτεμβριο": 9, "σεπτεμβριου": 9,
        "οκτωβριος": 10, "οκτωβριο": 10, "οκτωβριου": 10,
        "νοεμβριος": 11, "νοεμβριο": 11, "νοεμβριου": 11,
        "δεκεμβριος": 12, "δεκεμβριο": 12, "δεκεμβριου": 12,
    }
    return names.get(_normalise(value), 0)


def _cell(row: Sequence[object], idx: int) -> object:
    return row[idx] if 0 <= idx < len(row) else None


def _str(row: Sequence[object], idx: int) -> str:
    val = _cell(row, idx)
    return "" if val is None else str(val).strip()


def _sheet_rows_xlsx(path: Path, sheet_name: str) -> list[list[object]]:
    from openpyxl import load_workbook

    workbook = load_workbook(path, data_only=True, read_only=True)
    try:
        sheet = workbook[sheet_name]
        return [list(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        workbook.close()


def _sheet_rows_xls(path: Path, sheet_name: str) -> list[list[object]]:
    import xlrd

    workbook = xlrd.open_workbook(str(path), on_demand=True)
    sheet = workbook.sheet_by_name(sheet_name)
    rows: list[list[object]] = []
    for r in range(sheet.nrows):
        row: list[object] = []
        for c in range(sheet.ncols):
            value = sheet.cell_value(r, c)
            ctype = sheet.cell_type(r, c)
            if ctype == xlrd.XL_CELL_DATE:
                try:
                    value = xlrd.xldate_as_datetime(value, workbook.datemode).date()
                except Exception:
                    value = None
            elif ctype == xlrd.XL_CELL_EMPTY:
                value = None
            row.append(value)
        rows.append(row)
    workbook.release_resources()
    return rows


def _sheet_rows_ods(path: Path, sheet_name: str) -> list[list[object]]:
    ns = {
        "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
        "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
        "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    }
    t_name = f"{{{ns['table']}}}name"
    t_row_rep = f"{{{ns['table']}}}number-rows-repeated"
    t_col_rep = f"{{{ns['table']}}}number-columns-repeated"
    o_val_type = f"{{{ns['office']}}}value-type"
    o_val = f"{{{ns['office']}}}value"
    o_date_val = f"{{{ns['office']}}}date-value"

    with zipfile.ZipFile(path, "r") as zf:
        root = ET.fromstring(zf.read("content.xml"))

    target_table = None
    for table in root.findall(".//table:table", ns):
        if table.attrib.get(t_name) == sheet_name:
            target_table = table
            break
    if target_table is None:
        return []

    rows: list[list[object]] = []
    for row in target_table.findall("table:table-row", ns):
        row_repeat = int(row.attrib.get(t_row_rep, "1"))
        result: list[object] = []

        for cell in row.findall("table:table-cell", ns):
            col_repeat = int(cell.attrib.get(t_col_rep, "1"))
            val_type = cell.attrib.get(o_val_type, "")
            raw_val = cell.attrib.get(o_val, "")
            raw_date = cell.attrib.get(o_date_val, "")

            text_parts = ["".join(p.itertext()) for p in cell.findall("text:p", ns)]
            text_val = "\n".join(text_parts).strip()

            value: object = text_val if text_val else None
            if val_type in {"float", "currency", "percentage"} and raw_val != "":
                try:
                    value = float(raw_val)
                except ValueError:
                    pass
            elif val_type == "date":
                value = _parse_date(raw_date) or _parse_date(text_val)

            if value is None and col_repeat > 60:
                break
            result.extend([value] * min(col_repeat, 60))

        if any(v is not None for v in result):
            rows.extend([result] * min(row_repeat, 50))
        else:
            rows.extend([[]] * min(row_repeat, 500))
    return rows


def _read_workbook(path: Path) -> tuple[list[str], dict[str, list[list[object]]]]:
    suffix = path.suffix.casefold()
    if suffix == ".xlsx":
        from openpyxl import load_workbook

        workbook = load_workbook(path, data_only=True, read_only=True)
        names = workbook.sheetnames
        sheets = {name: _sheet_rows_xlsx(path, name) for name in names}
        workbook.close()
        return names, sheets
    if suffix == ".xls":
        import xlrd

        workbook = xlrd.open_workbook(str(path), on_demand=True)
        names = workbook.sheet_names()
        sheets = {name: _sheet_rows_xls(path, name) for name in names}
        workbook.release_resources()
        return names, sheets
    if suffix == ".ods":
        from odf.opendocument import load
        from odf.table import Table

        workbook = load(str(path))
        names = [item.getAttribute("name") for item in workbook.spreadsheet.getElementsByType(Table)]
        sheets = {name: _sheet_rows_ods(path, name) for name in names}
        return names, sheets
    raise ValueError("Μη υποστηριζόμενη μορφή αρχείου. Χρησιμοποιήστε .ods, .xlsx ή .xls")


def backup_database(database_path: Path | None = None) -> Path:
    source = database_path or DATABASE_PATH
    if not source.exists():
        init_database()
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = source.with_name(f"{source.stem}-{timestamp}.bak")
    shutil.copy2(source, backup)
    return backup

                
def _clear_transactional_data(session) -> None:
    session.query(Receipt).delete()
    session.query(TenantPayment).delete()
    session.query(OilTankBalance).delete()
    session.query(OilPayment).delete()
    session.query(OilPurchaseAllocation).delete()
    session.query(MonthlySetting).delete()
    session.query(OilPurchase).delete()
    session.query(UtilityBill).delete()
    session.query(NaturalGasBill).delete()
    session.query(Lease).delete()
    session.query(SharedSupplyReading).delete()
    session.query(SharedSupplyBill).delete()
    session.query(SharedSupplyApartment).delete()
    session.query(SharedSupply).delete()
    session.query(Apartment).delete()
    session.flush()



def import_file(path: str | Path, dry_run: bool = False) -> dict[str, int]:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)

    names, sheets = _read_workbook(path)
    init_database()
    if not dry_run:
        backup_database(DATABASE_PATH)

    session = SessionLocal()
    try:
        _clear_transactional_data(session)
        counts = {
            "buildings": 0,
            "apartments": 0,
            "leases": 0,
            "extra_doorbell_names": 0,
            "utility_bills": 0,
            "oil_purchases": 0,
            "oil_purchase_allocations": 0,
            "oil_payments": 0,
            "oil_tank_balances": 0,
            "tenant_payments": 0,
            "receipts": 0,
            "natural_gas_bills": 0,
        }

        sheet_key = {_normalise(name): name for name in names}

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
                    apt = apartments_map.get(("Ευδόξου 26", _normalise(a_name)))                    
                    if apt:
                        apt.extra_doorbell_name = extra
                        counts["extra_doorbell_names"] += 1

        # 5. Λογαριασμοί κοινοχρήστων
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
                session.add(
                    UtilityBill(
                        building_id=evdoxou.id,
                        billing_year=year,
                        billing_month=month,
                        description=desc,
                        bill_type=b_type,
                        bill_date=b_date,
                        amount=amount,
                        sort_order=100 + idx if b_type == "Πετρελαίου" else idx,
                    )
                )
                counts["utility_bills"] += 1
        # 6. Αγορές πετρελαίου
        oil_p_sheet = sheet_key.get(_normalise("Αγορές πετρελαίου"))
        purchase_by_date: dict[date, OilPurchase] = {}
        if oil_p_sheet:
            evdoxou = buildings.get("Ευδόξου 26")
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

        # 7. Πληρωμές πετρελαίου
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

        # 8. Υπόλοιπο πετρελαίου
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
                session.add(
                    OilTankBalance(
                        oil_purchase_id=purchase.id,
                        measurement_date=m_date,
                        remaining_cm=_decimal(_cell(row, 2)),
                        remaining_liters=_decimal(_cell(row, 3)),
                        remaining_value=_decimal(_cell(row, 4)),
                        apartment_id=apt.id,
                        tenant_name=_str(row, 10) or apt.owner_name,
                        percentage=pct,
                        charge_amount=_decimal(_cell(row, 12)),
                        paid_date=_parse_date(_cell(row, 13)),
                    )
                )
                counts["oil_tank_balances"] += 1
        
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

            gas_type = session.query(UtilitySupplyType).filter_by(name="Φυσικό Αέριο").first()
            hour_meter = session.query(MeterType).filter_by(name="Ωρομετρητής").first()
            supply_obj = None
            if evdoxou and apt_col_a and apt_col_b and apt_col_a.id != apt_col_b.id and gas_type and hour_meter:
                supply_obj = SharedSupply(
                    building_id=evdoxou.id, supply_type_id=gas_type.id, meter_type_id=hour_meter.id,
                    name=f"Φυσικό Αέριο ({apt_col_a.name} – {apt_col_b.name})", notes="Εισαγωγή από Excel",
                )
                session.add(supply_obj)
                session.flush()
                session.add(SharedSupplyApartment(shared_supply_id=supply_obj.id, apartment_id=apt_col_a.id, fixed_percentage=Decimal("50.0000"), sort_order=1))
                session.add(SharedSupplyApartment(shared_supply_id=supply_obj.id, apartment_id=apt_col_b.id, fixed_percentage=Decimal("50.0000"), sort_order=2))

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
                        shared_supply_id=supply_obj.id, bill_type=b_type, bill_date=b_date,
                        period_from=p_from, period_to=p_to, issue_date=i_date, due_date=d_date, amount=amt, payment_date=pay_date,
                    )
                    session.add(sb)
                    session.flush()
                    session.add(SharedSupplyReading(bill_id=sb.id, apartment_id=apt_col_a.id, meter_reading=m_a, paid_date=pay_date))
                    session.add(SharedSupplyReading(bill_id=sb.id, apartment_id=apt_col_b.id, meter_reading=m_b, paid_date=None))
                counts["natural_gas_bills"] += 1


        if dry_run:
            session.rollback()
        else:
            session.commit()
            logger.info("Excel import completed: %s", counts)
        return counts
    except Exception:
        session.rollback()
        logger.exception("Excel import failed")
        raise
    finally:
        session.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Εισαγωγή Excel/ODS αρχείου στη βάση Koinohrista")
    parser.add_argument("file", help="Διαδρομή .ods, .xlsx ή .xls αρχείου")
    parser.add_argument("--dry-run", action="store_true", help="Προεπισκόπηση χωρίς εγγραφή")
    args = parser.parse_args(argv)
    try:
        counts = import_file(args.file, dry_run=args.dry_run)
    except Exception as exc:
        print(f"Σφάλμα εισαγωγής: {exc}", file=sys.stderr)
        return 1
    print("Πλήθη εγγραφών:")
    for table, count in counts.items():
        print(f"  {table}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
