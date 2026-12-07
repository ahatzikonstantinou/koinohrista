"""Spreadsheet readers, cell parsers, DB backup & shared DB helpers for importer."""

from __future__ import annotations

import shutil
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Sequence

from app import database as db_module
from app.models.models import (
    AllocationProfile,
    AllocationProfileApartment,
    Apartment,
    Lease,
    MaintenanceTask,
    MeterType,
    MonthlySetting,
    NaturalGasBill,
    OilPayment,
    OilPurchase,
    OilPurchaseAllocation,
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
    UtilitySupplyType,
)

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
        "αυγουστος": 8, "αυγουστο": 8, "αυγουστου": 8,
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


def _bool(value: object) -> bool:
    return _normalise(value) in {"ναι", "yes", "true", "1"}


def _opt_decimal(value: object) -> Decimal | None:
    if value is None or str(value).strip() == "":
        return None
    return _decimal(value)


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
    source = database_path or db_module.DATABASE_PATH
    if not source.exists():
        db_module.init_database()
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = source.with_name(f"{source.stem}-{timestamp}.bak")
    shutil.copy2(source, backup)
    return backup


def _get_or_create_supply_type(session, name: str) -> UtilitySupplyType | None:
    clean = (name or "").strip()
    if not clean:
        return None
    obj = session.query(UtilitySupplyType).filter_by(name=clean).first()
    if obj is None:
        obj = UtilitySupplyType(name=clean)
        session.add(obj)
        session.flush()
    return obj


def _get_or_create_meter_type(
    session, name: str, unit_name: str = "", uses_readings: bool = True
) -> MeterType | None:
    clean = (name or "").strip()
    if not clean or not uses_readings or "χωρις μετρητη" in _normalise(clean):
        return None
    obj = session.query(MeterType).filter_by(name=clean).first()
    if obj is None:
        obj = MeterType(name=clean, unit_name=unit_name or "", uses_readings=True)
        session.add(obj)
        session.flush()
    return obj


def _clear_transactional_data(session) -> None:
    session.query(PaymentBillAllocation).delete()
    session.query(Receipt).delete()
    session.query(TenantPayment).delete()
    session.query(OilTankBalance).delete()
    session.query(OilPayment).delete()
    session.query(OilPurchaseAllocation).delete()
    session.query(MonthlySetting).delete()
    session.query(OilPurchase).delete()
    session.query(NaturalGasBill).delete()
    session.query(Lease).delete()
    session.query(MaintenanceTask).delete()
    session.query(RecurringOccurrenceLog).delete()
    session.query(RecurringExpenseWindow).delete()
    session.query(SharedSupplyBillAllocation).delete()
    session.query(SharedSupplyReading).delete()
    session.query(SharedSupplyBill).delete()
    session.query(RecurringExpenseRule).delete()
    session.query(SharedSupplyApartment).delete()
    session.query(SharedSupply).delete()
    session.query(AllocationProfileApartment).delete()
    session.query(AllocationProfile).delete()
    session.query(Apartment).delete()
    session.flush()
