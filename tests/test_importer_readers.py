from __future__ import annotations

import io
import subprocess
import sys
import zipfile
from dataclasses import FrozenInstanceError
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest
import xlrd
from odf.opendocument import OpenDocumentSpreadsheet
from odf.table import Table, TableCell, TableRow
from odf.text import P
from app.importer.smart_adapter import SmartHeuristicAdapter

from app.importer import (
    CANONICAL_SHEETS,
    MAX_ROWS_PER_SHEET,
    MAX_UNCOMPRESSED_ZIP_BYTES,
    MAX_UPLOAD_BYTES,
    META_SHEET_NAME,
    SCHEMA_VERSION,
    AllocationShareRow,
    ApartmentRow,
    BuildingRow,
    CarryoverRow,
    ColumnMappingSuggestion,
    ExpenseBillRow,
    FileTooLargeError,
    ImportCommitResult,
    ImportPreview,
    ImportWarning,
    LeaseRow,
    MaxRowsExceededError,
    OilPurchaseRow,
    OilTankBalanceRow,
    OwnerRow,
    PaymentRow,
    SheetMappingPreview,
    SpreadsheetFormatError,
    WorkbookBundle,
    ZipBombError,
    clean_cell_value,
    is_spreadsheet_error,
    parse_bool_cell,
    parse_date_cell,
    parse_decimal_cell,
    read_spreadsheet,
)


def _build_xlsx_bytes(
    sheets: dict[str, list[list[object]]],
    *,
    hidden_sheets: set[str] | None = None,
) -> bytes:
    wb = openpyxl.Workbook()
    first = True
    hidden = hidden_sheets or set()
    for name, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(title=name)
        ws.title = name
        first = False
        if name in hidden:
            ws.sheet_state = "hidden"
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _build_ods_bytes(
    sheets: dict[str, list[tuple[list[tuple[str, object]], int]]],
) -> bytes:
    """Build an .ods workbook from {(sheet_name): [([(val_type, value), ...], row_repeat), ...]}."""
    doc = OpenDocumentSpreadsheet()
    for sheet_name, rows in sheets.items():
        table = Table(name=sheet_name)
        for cells, row_repeat in rows:
            tr_kwargs = {"numberrowsrepeated": str(row_repeat)} if row_repeat > 1 else {}
            tr = TableRow(**tr_kwargs)
            for cell_type, val in cells:
                if cell_type == "empty_repeat":
                    tr.addElement(TableCell(numbercolumnsrepeated=str(val)))
                elif cell_type == "float":
                    tc = TableCell(valuetype="float", value=str(val))
                    tc.addElement(P(text=str(val)))
                    tr.addElement(tc)
                elif cell_type == "currency":
                    tc = TableCell(valuetype="currency", value=str(val))
                    tc.addElement(P(text=f"{val} €"))
                    tr.addElement(tc)
                elif cell_type == "date":
                    tc = TableCell(valuetype="date", datevalue=str(val))
                    tc.addElement(P(text=str(val)))
                    tr.addElement(tc)
                elif cell_type == "boolean":
                    b_str = "true" if val else "false"
                    tc = TableCell(valuetype="boolean", booleanvalue=b_str)
                    tc.addElement(P(text="Ναι" if val else "Όχι"))
                    tr.addElement(tc)
                else:
                    tc = TableCell(valuetype="string")
                    if val is not None:
                        tc.addElement(P(text=str(val)))
                    tr.addElement(tc)
            table.addElement(tr)
        doc.spreadsheet.addElement(table)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_importer_package_has_zero_framework_dependencies() -> None:
    """Importing app.importer in a fresh interpreter must not load SQLAlchemy, FastAPI, or Pydantic."""
    code = (
        "import sys, app.importer; "
        "forbidden = [m for m in ('sqlalchemy', 'fastapi', 'pydantic') if m in sys.modules]; "
        "assert not forbidden, f'Forbidden imports loaded: {forbidden}'; "
        "print('CLEAN_IMPORTER_IMPORTS')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CLEAN_IMPORTER_IMPORTS" in result.stdout


def test_canonical_schema_constants_and_frozen_dataclasses() -> None:
    assert SCHEMA_VERSION == "2.0"
    assert META_SHEET_NAME == "_koinohrista_meta"
    assert len(CANONICAL_SHEETS) == 8
    assert len(set(CANONICAL_SHEETS)) == 8

    today = date(2026, 12, 12)
    now = datetime(2026, 12, 12, 8, 0, tzinfo=timezone.utc)

    b = BuildingRow(name="Ευδόξου 26", address="Ευδόξου 26", city="Αθήνα")
    a1 = ApartmentRow(building_address="Ευδόξου 26", name="1ος εξωτερικό", sqm=Decimal("72.50"))
    a2 = ApartmentRow(building_address="Ευδόξου 26", name="1ος εσωτερικό")
    assert a1.property_identifiers is not a2.property_identifiers

    o = OwnerRow(building_address="Ευδόξου 26", apartment_name="1ος εξωτερικό", owner_name="Χατζηκωνσταντίνου Αχιλλέας")
    s = AllocationShareRow(building_address="Ευδόξου 26", profile_name="Φυσικό Αέριο", apartment_name="4ος", share_value=Decimal("60"))
    l = LeaseRow(building_address="Ευδόξου 26", apartment_name="1ος εξωτερικό", tenant_name="Κοσσίδας Γιώργος", start_date=today)
    eb = ExpenseBillRow(building_address="Ευδόξου 26", title="ΔΕΗ", billing_year=2026, billing_month=12, amount_base=Decimal("120.50"))
    p = PaymentRow(building_address="Ευδόξου 26", apartment_name="1ος εξωτερικό", payment_date=today, amount_base=Decimal("400.00"), target_type="rent")
    op = OilPurchaseRow(building_address="Ευδόξου 26", purchase_date=today, liters=Decimal("700"), price_per_liter=Decimal("1.14"), total_cost=Decimal("798.00"))
    ot = OilTankBalanceRow(building_address="Ευδόξου 26", measured_at=today, level_cm=Decimal("40"), liters=Decimal("800"))
    c = CarryoverRow(building_address="Ευδόξου 26", apartment_name="1ος εξωτερικό", billing_year=2026, billing_month=11, tenant_name="Κοσσίδας Γιώργος", carryover_balance=Decimal("12.30"))

    bundle = WorkbookBundle(
        buildings=(b,),
        apartments=(a1,),
        owners=(o,),
        allocation_shares=(s,),
        leases=(l,),
        expense_bills=(eb,),
        payments=(p,),
        oil_purchases=(op,),
        oil_tank_balances=(ot,),
        carryovers=(c,),
    )
    assert bundle.total_rows == 10
    assert bundle.is_empty is False
    assert WorkbookBundle().is_empty is True

    warn = ImportWarning(sheet_name="Λογαριασμοί", message="Invalid date", row_number=4)
    col_map = ColumnMappingSuggestion(source_column_index=0, source_header="Οδός", target_field="building_address", confidence=0.98)
    sheet_prev = SheetMappingPreview(source_sheet_name="Λογαριασμοί", target_entity="expense_bills", confidence=0.95, header_row_index=0, data_row_count=1, column_mappings=(col_map,))
    prev1 = ImportPreview(preview_token="tok-1", state_hash="hash-1", expires_at=now, mode="standard", import_strategy="append_upsert", sheet_previews=(sheet_prev,), warnings=(warn,), bundle=bundle)
    prev2 = ImportPreview(preview_token="tok-2", state_hash="hash-2", expires_at=now, mode="smart", import_strategy="replace_scope")
    assert prev1.counts is not prev2.counts
    commit_res = ImportCommitResult(import_strategy="append_upsert", mode="standard", buildings_created=1)

    for obj in (b, a1, o, s, l, eb, p, op, ot, c, bundle, warn, col_map, sheet_prev, prev1, commit_res):
        assert not hasattr(obj, "__dict__")

    with pytest.raises(FrozenInstanceError):
        b.name = "Modified"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        prev1.can_commit = False  # type: ignore[misc]


def test_smart_import_does_not_map_apartment_mills_to_units() -> None:
    xlsx_bytes = _build_xlsx_bytes(
        {
            "Διαμερίσματα": [
                ["Κτήριο", "Διαμέρισμα", "Τετραγωνικά", "Χιλιοστά γενικά"],
                ["Ευδόξου 26", "1ος εξωτερικό", 72.5, 100],
            ],
            "Προφίλ Κατανομής": [
                ["Κτήριο", "Όνομα προφίλ", "Διαμέρισμα", "Μερίδιο"],
                ["Ευδόξου 26", "Γενικά", "1ος εξωτερικό", 100],
            ],
        }
    )

    preview = SmartHeuristicAdapter().preview_file(
        xlsx_bytes,
        filename="profiles.xlsx",
        default_building_address="Ευδόξου 26",
    )

    apartment_preview = next(
        sheet for sheet in preview.sheet_previews if sheet.target_entity == "apartments_owners"
    )
    apartment_targets = {
        mapping.target_field
        for mapping in apartment_preview.column_mappings
        if not mapping.is_ignored and mapping.target_field is not None
    }
    assert "general_mills" not in apartment_targets
    assert "heating_mills" not in apartment_targets
    assert "elevator_mills" not in apartment_targets
    assert len(preview.bundle.allocation_shares) == 1
    assert preview.bundle.allocation_shares[0].share_value == Decimal("100")


def test_cell_error_and_decimal_date_bool_parsers() -> None:
    for err in ("#DIV/0!", "#VALUE!", "#REF!", "#N/A", "Err:502", "  ", None):
        if err is not None and err.strip():
            assert is_spreadsheet_error(err) is True
        assert clean_cell_value(err) is None
        assert parse_decimal_cell(err, default=Decimal("0")) == Decimal("0")
        assert parse_date_cell(err) is None
        assert parse_bool_cell(err) is None

    assert parse_decimal_cell("1.234,56 €") == Decimal("1234.56")
    assert parse_decimal_cell("1,234.56 USD") == Decimal("1234.56")
    assert parse_decimal_cell("-45,20") == Decimal("-45.20")
    assert parse_decimal_cell("(250,50)") == Decimal("-250.50")
    assert parse_decimal_cell("14,00%") == Decimal("14.00")
    assert parse_decimal_cell(42) == Decimal("42")
    assert parse_decimal_cell(12.5) == Decimal("12.5")

    with pytest.raises(ValueError):
        parse_decimal_cell(True)
    with pytest.raises(ValueError):
        parse_decimal_cell("not-a-number")

    assert parse_date_cell("2026-12-12") == date(2026, 12, 12)
    assert parse_date_cell("2026-12-12T10:30:00Z") == date(2026, 12, 12)
    assert parse_date_cell("04/03/2026") == date(2026, 3, 4)
    assert parse_date_cell("4-3-2026") == date(2026, 3, 4)
    assert parse_date_cell("04.03.2026") == date(2026, 3, 4)
    assert parse_date_cell("04/03/26") == date(2026, 3, 4)
    assert parse_date_cell(datetime(2026, 5, 1, 14, 0)) == date(2026, 5, 1)

    with pytest.raises(ValueError):
        parse_date_cell(False)
    with pytest.raises(ValueError):
        parse_date_cell("31/02/2026")

    assert parse_bool_cell("Ναι") is True
    assert parse_bool_cell("ναι") is True
    assert parse_bool_cell("TRUE") is True
    assert parse_bool_cell(1) is True
    assert parse_bool_cell("Όχι") is False
    assert parse_bool_cell("οχι") is False
    assert parse_bool_cell("false") is False
    assert parse_bool_cell(0) is False

    with pytest.raises(ValueError):
        parse_bool_cell("maybe")
    with pytest.raises(ValueError):
        parse_bool_cell(2)


def test_read_xlsx_workbook_and_hidden_meta_and_errors(tmp_path: Path) -> None:
    xlsx_bytes = _build_xlsx_bytes(
        {
            "Κτήρια": [
                ["Οδός", "Πόλη", "Νόμισμα", "Κοινόχρηστα"],
                ["Ευδόξου 26", "Αθήνα", "EUR", "Ναι"],
                ["Ποσειδώνος 65", "Αθήνα", "#DIV/0!", "Όχι"],
            ],
            META_SHEET_NAME: [["schema_version", "2.0"]],
        },
        hidden_sheets={META_SHEET_NAME},
    )
    xlsx_path = tmp_path / "sample.xlsx"
    xlsx_path.write_bytes(xlsx_bytes)

    wb_from_path = read_spreadsheet(xlsx_path)
    assert wb_from_path.source_format == "xlsx"
    assert wb_from_path.sheet_names == ("Κτήρια", META_SHEET_NAME)

    buildings = wb_from_path.get_sheet("Κτήρια")
    assert buildings is not None
    assert buildings.is_hidden is False
    assert buildings.rows[1] == ("Ευδόξου 26", "Αθήνα", "EUR", "Ναι")
    assert buildings.rows[2] == ("Ποσειδώνος 65", "Αθήνα", None, "Όχι")

    meta = wb_from_path.get_sheet(META_SHEET_NAME)
    assert meta is not None
    assert meta.is_hidden is True
    assert meta.rows[0] == ("schema_version", "2.0")

    # Format auto-detection without filename extension
    wb_no_ext = read_spreadsheet(xlsx_bytes, filename="upload_blob")
    assert wb_no_ext.source_format == "xlsx"


def test_read_ods_workbook_handles_types_errors_and_trailing_calc_repeats() -> None:
    ods_bytes = _build_ods_bytes(
        {
            "Λογαριασμοί": [
                ([("string", "Ημερομηνία"), ("string", "Περιγραφή"), ("string", "Ποσό"), ("string", "Ενεργό")], 1),
                ([("date", "2026-03-04"), ("string", "ΔΕΗ"), ("currency", "124.50"), ("boolean", True), ("empty_repeat", 1024)], 1),
                ([("string", "04/03/2026"), ("string", "Err:502"), ("string", "#N/A"), ("boolean", False)], 1),
                # LibreOffice Calc trailing empty rows repeat (must NOT trigger max-rows!)
                ([("empty_repeat", 1024)], 1048500),
            ]
        }
    )

    wb = read_spreadsheet(ods_bytes, filename="personal.ods")
    assert wb.source_format == "ods"
    sheet = wb.get_sheet("Λογαριασμοί")
    assert sheet is not None
    assert sheet.row_count == 3
    assert sheet.rows[0] == ("Ημερομηνία", "Περιγραφή", "Ποσό", "Ενεργό")
    assert sheet.rows[1] == (date(2026, 3, 4), "ΔΕΗ", Decimal("124.50"), True)
    assert sheet.rows[2] == ("04/03/2026", None, None, False)

    # Auto-detect ODS without extension
    wb_auto = read_spreadsheet(io.BytesIO(ods_bytes), filename="blob")
    assert wb_auto.source_format == "ods"


def test_read_xls_workbook_via_xlrd(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_cells = [
        [
            SimpleNamespace(ctype=xlrd.XL_CELL_TEXT, value="Οδός"),
            SimpleNamespace(ctype=xlrd.XL_CELL_TEXT, value="Ημερομηνία"),
            SimpleNamespace(ctype=xlrd.XL_CELL_TEXT, value="Ποσό"),
            SimpleNamespace(ctype=xlrd.XL_CELL_TEXT, value="Ενεργό"),
        ],
        [
            SimpleNamespace(ctype=xlrd.XL_CELL_TEXT, value="Ευδόξου 26"),
            SimpleNamespace(ctype=xlrd.XL_CELL_DATE, value=46085.0),
            SimpleNamespace(ctype=xlrd.XL_CELL_NUMBER, value=125.75),
            SimpleNamespace(ctype=xlrd.XL_CELL_BOOLEAN, value=1),
        ],
        [
            SimpleNamespace(ctype=xlrd.XL_CELL_TEXT, value="Ποσειδώνος 65"),
            SimpleNamespace(ctype=xlrd.XL_CELL_ERROR, value=7),
            SimpleNamespace(ctype=xlrd.XL_CELL_EMPTY, value=""),
            SimpleNamespace(ctype=xlrd.XL_CELL_BOOLEAN, value=0),
        ],
    ]

    class FakeSheet:
        name = "Ενοικιαστές"
        visibility = 0
        nrows = len(fake_cells)
        ncols = 4

        def cell(self, r: int, c: int) -> SimpleNamespace:
            return fake_cells[r][c]

    class FakeBook:
        datemode = 0

        def sheets(self) -> list[FakeSheet]:
            return [FakeSheet()]

    monkeypatch.setattr(xlrd, "open_workbook", lambda file_contents: FakeBook())
    ole2_header = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64
    wb = read_spreadsheet(ole2_header, filename="legacy.xls")
    assert wb.source_format == "xls"
    sheet = wb.get_sheet("Ενοικιαστές")
    assert sheet is not None
    assert sheet.rows[1][0] == "Ευδόξου 26"
    assert isinstance(sheet.rows[1][1], datetime)
    assert sheet.rows[1][2] == Decimal("125.75")
    assert sheet.rows[1][3] is True
    assert sheet.rows[2] == ("Ποσειδώνος 65", None, None, False)


def test_dos_file_size_zip_bomb_and_max_rows_guards(tmp_path: Path) -> None:
    assert MAX_UPLOAD_BYTES == 10 * 1024 * 1024
    assert MAX_UNCOMPRESSED_ZIP_BYTES == 50 * 1024 * 1024
    assert MAX_ROWS_PER_SHEET == 5_000

    # 1. File size limit guard (bytes and Path)
    oversized = b"0" * 2048
    with pytest.raises(FileTooLargeError):
        read_spreadsheet(oversized, filename="big.xlsx", max_bytes=1024)

    oversized_path = tmp_path / "big.xlsx"
    oversized_path.write_bytes(oversized)
    with pytest.raises(FileTooLargeError):
        read_spreadsheet(oversized_path, max_bytes=1024)

    # 2. Zip Bomb guard: small compressed archive expanding beyond max_uncompressed_bytes
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", "<workbook/>")
        zf.writestr("xl/bloat.xml", "A" * 2_000_000)
    bomb_bytes = bomb_buf.getvalue()
    assert len(bomb_bytes) < 10_000  # tiny compressed payload

    with pytest.raises(ZipBombError):
        read_spreadsheet(bomb_bytes, filename="bomb.xlsx", max_uncompressed_bytes=500_000)

    # 3. Max rows guard in .xlsx
    many_rows_xlsx = _build_xlsx_bytes({"SheetA": [[i, f"Row {i}"] for i in range(51)]})
    with pytest.raises(MaxRowsExceededError):
        read_spreadsheet(many_rows_xlsx, filename="many.xlsx", max_rows=50)

    # 4. Max rows guard in .ods
    many_rows_ods = _build_ods_bytes(
        {"SheetA": [([("string", "Row")], 51)]}
    )
    with pytest.raises(MaxRowsExceededError):
        read_spreadsheet(many_rows_ods, filename="many.ods", max_rows=50)

    # 5. Unsupported / macro / corrupt files
    with pytest.raises(SpreadsheetFormatError):
        read_spreadsheet(b"not a zip", filename="macro.xlsm")
    with pytest.raises(SpreadsheetFormatError):
        read_spreadsheet(b"not a zip", filename="corrupt.xlsx")
    with pytest.raises(SpreadsheetFormatError):
        read_spreadsheet(tmp_path / "does_not_exist.xlsx")
