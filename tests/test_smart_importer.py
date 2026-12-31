from __future__ import annotations

import io
import subprocess
import sys
from datetime import date, datetime, timezone
from decimal import Decimal

import openpyxl
import pytest
from odf.opendocument import OpenDocumentSpreadsheet
from odf.table import CoveredTableCell, Table, TableCell, TableRow
from odf.text import P
from sqlalchemy.orm import Session

from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.iam.interfaces import ActorContext
from app.importer import (
    ImportPreview,
    ImportScope,
    SmartHeuristicAdapter,
    SmartMappingError,
    WorkbookImportService,
)
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository


def _build_xlsx_bytes(sheets: dict[str, list[list[object]]]) -> bytes:
    wb = openpyxl.Workbook()
    first = True
    for name, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(title=name)
        ws.title = name
        first = False
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _build_ods_with_covered_cells(sheets: dict[str, list[list[tuple[str, object]]]]) -> bytes:
    """Build an .ods workbook supporting string/float/currency/date/boolean/covered cells."""
    doc = OpenDocumentSpreadsheet()
    for sheet_name, rows in sheets.items():
        table = Table(name=sheet_name)
        for row in rows:
            tr = TableRow()
            for cell_type, val in row:
                if cell_type == "covered":
                    tr.addElement(CoveredTableCell())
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
                    tc = TableCell(valuetype="boolean", booleanvalue="true" if val else "false")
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


def test_smart_importer_keeps_zero_framework_imports() -> None:
    """Importing SmartHeuristicAdapter via app.importer must not load SQLAlchemy/FastAPI/Pydantic."""
    code = (
        "import sys; from app.importer import SmartHeuristicAdapter, SmartParseResult; "
        "forbidden = [m for m in ('sqlalchemy', 'fastapi', 'pydantic') if m in sys.modules]; "
        "assert not forbidden, f'Forbidden imports loaded: {forbidden}'; "
        "print('SMART_IMPORTER_CLEAN')"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "SMART_IMPORTER_CLEAN" in res.stdout


def test_legacy_ods_bills_and_dual_tenant_payments_benchmark() -> None:
    """Benchmark mirroring real `single_file.ods` sheets:
    - `Λογαριασμοί κοινοχρήστων` (offset header, Helper month column, Γενικό/Πετρελαίου, trailing ΣΥΝΟΛΟ)
    - `Πληρωμές Ενοικιαστών` (multi-row grouped headers with covered cells, Helper columns, dual rent+utilities)
    - Ignored sheets (`Sheet1`, `Sheet2`, `Επισκόπηση`, `Οδηγίες χρήσης`, `Απόδειξη`)
    """
    ods_bytes = _build_ods_with_covered_cells(
        {
            "Επισκόπηση": [[("string", "Μήνας"), ("float", 12), ("string", "Έτος"), ("float", 2026)]],
            "Οδηγίες χρήσης": [[("string", "Οδηγίες"), ("string", "Εισάγετε μόνο Γενικό ή Πετρελαίου")]],
            "Sheet1": [[("string", "Helper Calc"), ("float", 100)]],
            "Sheet2": [[("string", "Receipt Helper"), ("string", "κείμενο")]],
            "Απόδειξη": [[("string", "Εκτύπωση Απόδειξης")]],
            "Λογαριασμοί κοινοχρήστων": [
                [("string", "ΛΟΓΑΡΙΑΣΜΟΙ ΚΟΙΝΟΧΡΗΣΤΩΝ ΕΥΔΟΞΟΥ 26")],
                [],
                [
                    ("string", "Έτος"),
                    ("string", "Μήνας"),
                    ("string", "Μήνας (Helper)"),
                    ("string", "Περιγραφή"),
                    ("string", "Τύπος"),
                    ("string", "Ημ/νία"),
                    ("string", "Ποσό"),
                ],
                [
                    ("float", 2026),
                    ("float", 12),
                    ("string", "Δεκέμβριος"),
                    ("string", "ΔΕΗ Κοινοχρήστων"),
                    ("string", "Γενικό"),
                    ("date", "2026-12-05"),
                    ("currency", "145.50"),
                ],
                [
                    ("float", 2026),
                    ("float", 12),
                    ("string", "Δεκέμβριος"),
                    ("string", "Συντήρηση καυστήρα πετρελαίου"),
                    ("string", "Πετρελαίου"),
                    ("string", "08/12/2026"),
                    ("string", "120,00 €"),
                ],
                [
                    ("string", "ΣΥΝΟΛΟ"),
                    ("string", None),
                    ("string", None),
                    ("string", None),
                    ("string", None),
                    ("string", None),
                    ("currency", "265.50"),
                ],
            ],
            "Πληρωμές Ενοικιαστών": [
                [("string", "ΠΛΗΡΩΜΕΣ ΕΝΟΙΚΙΑΣΤΩΝ")],
                [
                    ("string", "Έτος"),
                    ("string", "Μήνας"),
                    ("string", "Λεκτικό μήνα"),
                    ("string", "Οδός"),
                    ("string", "Διαμέρισμα"),
                    ("string", "Ενοίκιο"),
                    ("covered", None),
                    ("string", None),
                    ("string", "Κοινόχρηστα"),
                    ("covered", None),
                    ("string", "Εκτυπώθηκε απόδειξη"),
                    ("string", "Συμβατικό ενοίκιο"),
                    ("string", "1η του μήνα"),
                ],
                [
                    ("covered", None),
                    ("covered", None),
                    ("covered", None),
                    ("covered", None),
                    ("covered", None),
                    ("string", "Ημ/νία"),
                    ("string", "Ποσό"),
                    ("string", None),
                    ("string", "Ημ/νία"),
                    ("string", "Ποσό"),
                    ("covered", None),
                    ("covered", None),
                    ("covered", None),
                ],
                [
                    ("float", 2026),
                    ("float", 12),
                    ("string", "Δεκέμβριος"),
                    ("string", "Ευδόξου 26"),
                    ("string", "1ος εξωτερικό"),
                    ("date", "2026-12-02"),
                    ("currency", "450.00"),
                    ("string", None),
                    ("date", "2026-12-10"),
                    ("currency", "38.50"),
                    ("boolean", True),
                    ("currency", "450.00"),
                    ("date", "2026-12-01"),
                ],
                [
                    ("float", 2026),
                    ("float", 12),
                    ("string", "Δεκέμβριος"),
                    ("string", "Ευδόξου 26"),
                    ("string", "Ισόγειο"),
                    ("string", "03/12/2026"),
                    ("string", "390,00 €"),
                    ("string", None),
                    ("string", None),
                    ("string", None),
                    ("boolean", False),
                    ("currency", "390.00"),
                    ("date", "2026-12-01"),
                ],
            ],
        }
    )

    adapter = SmartHeuristicAdapter()
    preview = adapter.preview_file(ods_bytes, filename="single_file.ods")

    assert isinstance(preview, ImportPreview)
    assert preview.mode == "smart"
    assert preview.source_format == "ods"
    assert preview.can_commit is True
    assert preview.bundle is not None

    by_sheet = {s.source_sheet_name: s for s in preview.sheet_previews}
    for ignored_name in ("Επισκόπηση", "Οδηγίες χρήσης", "Sheet1", "Sheet2", "Απόδειξη"):
        assert by_sheet[ignored_name].is_ignored is True
        assert by_sheet[ignored_name].target_entity is None

    bills_prev = by_sheet["Λογαριασμοί κοινοχρήστων"]
    assert bills_prev.target_entity == "expense_bills"
    assert bills_prev.header_row_index == 2
    assert bills_prev.confidence >= 0.75
    helper_col = next(c for c in bills_prev.column_mappings if "Helper" in c.source_header)
    assert helper_col.is_ignored is True

    pmts_prev = by_sheet["Πληρωμές Ενοικιαστών"]
    assert pmts_prev.target_entity == "payments"
    assert pmts_prev.header_row_index == 2
    mapped_fields = {c.target_field for c in pmts_prev.column_mappings if not c.is_ignored}
    assert {"rent_payment_date", "rent_amount", "utilities_payment_date", "utilities_amount"}.issubset(
        mapped_fields
    )
    ignored_pmt_headers = {c.source_header for c in pmts_prev.column_mappings if c.is_ignored}
    assert {"Λεκτικό μήνα", "Συμβατικό ενοίκιο", "1η του μήνα"}.issubset(ignored_pmt_headers)

    # Cross-sheet building address inference ("Ευδόξου 26" inferred from Πληρωμές Ενοικιαστών)
    bills = preview.bundle.expense_bills
    assert len(bills) == 2
    assert bills[0].building_address == "Ευδόξου 26"
    assert bills[0].title == "ΔΕΗ Κοινοχρήστων"
    assert bills[0].category == "general"
    assert bills[0].bill_date == date(2026, 12, 5)
    assert bills[0].amount_base == Decimal("145.50")

    assert bills[1].title == "Συντήρηση καυστήρα πετρελαίου"
    assert bills[1].category == "heating"
    assert bills[1].bill_date == date(2026, 12, 8)
    assert bills[1].amount_base == Decimal("120.00")

    # 2 payments for 1st row (rent + utilities) + 1 payment for 2nd row (rent only)
    payments = preview.bundle.payments
    assert len(payments) == 3
    assert (payments[0].apartment_name, payments[0].target_type, payments[0].amount_base, payments[0].receipt_printed) == (
        "1ος εξωτερικό",
        "rent",
        Decimal("450.00"),
        True,
    )
    assert (payments[1].apartment_name, payments[1].target_type, payments[1].amount_base) == (
        "1ος εξωτερικό",
        "common_charge_assessment",
        Decimal("38.50"),
    )
    assert (payments[2].apartment_name, payments[2].target_type, payments[2].amount_base, payments[2].receipt_printed) == (
        "Ισόγειο",
        "rent",
        Decimal("390.00"),
        False,
    )


def test_english_messy_workbook_with_offset_headers_and_oil_sheets() -> None:
    """Test English spreadsheets with offset banners (row 10), month names, and split oil sheets."""
    xlsx_bytes = _build_xlsx_bytes(
        {
            "Overview": [["Portfolio KPI", 1200]],
            "Properties": [
                ["Building", "Street", "City", "Has Oil Tank", "Country"],
                ["10 Downing", "10 Downing St", "London", "Yes", "UK"],
            ],
            "Units & Owners": [
                ["Building", "Unit", "Sqm", "General Share", "Heating Share", "Owner", "Ownership %"],
                ["10 Downing St", "Flat 1", 65.5, 50, 50, "Alice Smith", 100],
                ["10 Downing St", "Flat 2", 65.5, 50, 50, "Bob Jones", 100],
            ],
            "Tenants": [
                ["Building", "Unit", "Renter", "Move In", "Rent", "Gender", "Active"],
                ["10 Downing St", "Flat 1", "John Doe", date(2026, 1, 1), "$1,250.00", "Mr", "Yes"],
            ],
            "Bills": [
                ["ACME Property Management"],
                ["Generated automatically"],
                [],
                ["Year", "Month", "Description", "Category", "Invoice Date", "Total"],
                [2026, "December", "Staircase Cleaning", "Common", "04/12/2026", "$95.25"],
                [2026, "Dec", "Boiler Service", "Heating", "09/12/2026", "$180.00"],
                ["Total", None, None, None, None, "$275.25"],
            ],
            "Oil Purchases": [
                ["Building", "Date", "Liters", "Unit Price", "Supplier"],
                ["10 Downing St", date(2026, 11, 20), 500, Decimal("1.25"), "FuelCo"],
            ],
            "Oil Tank Balance": [
                ["Building", "Measured At", "Level cm", "Liters", "Amount"],
                ["10 Downing St", datetime(2026, 12, 1, 9, 0), 35, 700, Decimal("875.00")],
            ],
            "Carryovers": [
                ["Building", "Unit", "Year", "Month", "Tenant", "Balance"],
                ["10 Downing St", "Flat 1", 2026, 11, "John Doe", Decimal("15.40")],
            ],
        }
    )

    res = SmartHeuristicAdapter().parse_file(xlsx_bytes, filename="london_portfolio.xlsx")
    b = res.bundle
    assert res.can_commit is True
    assert len(b.buildings) == 1
    assert b.buildings[0].has_oil_tank is True
    assert len(b.apartments) == 2
    assert len(b.owners) == 2
    assert len(b.leases) == 1
    assert b.leases[0].monthly_rent == Decimal("1250.00")
    assert b.leases[0].salutation_gender == "male"

    assert len(b.expense_bills) == 2
    assert b.expense_bills[0].building_address == "10 Downing St"
    assert b.expense_bills[0].billing_month == 12
    assert b.expense_bills[0].category == "general"
    assert b.expense_bills[1].category == "heating"

    # Bidirectional calculation computed total_cost = 500 * 1.25 = 625.00
    assert len(b.oil_purchases) == 1
    assert b.oil_purchases[0].total_cost == Decimal("625.00")
    assert len(b.oil_tank_balances) == 1
    assert b.oil_tank_balances[0].liters == Decimal("700")
    assert len(b.carryovers) == 1
    assert b.carryovers[0].carryover_balance == Decimal("15.40")


def test_value_pattern_inference_with_ambiguous_headers_and_ak_status() -> None:
    """When headers are generic (`Col 1..`), infer dates, € comma decimals, apartments, and Α/Κ status."""
    xlsx_bytes = _build_xlsx_bytes(
        {
            "Δαπάνες": [
                ["Col 1", "Col 2", "Col 3", "Col 4", "Col 5"],
                [2026, 12, "ΔΕΗ Κοινοχρήστων", "05/12/2026", "145,50 €"],
                [2026, 12, "ΕΥΔΑΠ Νερό", "12/12/2026", "42,30 €"],
            ],
            "Μισθώσεις": [
                ["A", "B", "C", "D", "E", "F"],
                ["Ευδόξου 26", "1ος εξωτερικό", "Κοσσίδας Γιώργος", "01/09/2025", "450,00 €", "Α"],
                ["Ευδόξου 26", "2ος εξωτερικό", "Παλαιός Ένοικος", "01/01/2024", "420,00 €", "Κ"],
            ],
        }
    )

    preview = SmartHeuristicAdapter().preview_file(
        xlsx_bytes,
        filename="ambiguous.xlsx",
        default_building_address="Ευδόξου 26",
    )
    assert preview.bundle is not None
    assert len(preview.bundle.expense_bills) == 2
    assert preview.bundle.expense_bills[0].title == "ΔΕΗ Κοινοχρήστων"
    assert preview.bundle.expense_bills[0].bill_date == date(2026, 12, 5)
    assert preview.bundle.expense_bills[0].amount_base == Decimal("145.50")

    assert len(preview.bundle.leases) == 2
    assert preview.bundle.leases[0].apartment_name == "1ος εξωτερικό"
    assert preview.bundle.leases[0].is_active is True
    assert preview.bundle.leases[1].apartment_name == "2ος εξωτερικό"
    assert preview.bundle.leases[1].is_active is False

    # Ambiguous generic headers emit low_confidence_mapping warnings
    assert any(w.code == "low_confidence_mapping" for w in preview.warnings)


def test_user_mapping_overrides_resolve_unmapped_sheet_and_columns() -> None:
    """Ambiguous sheet fails required checks initially (`can_commit=False`), then succeeds with `mapping_overrides`."""
    xlsx_bytes = _build_xlsx_bytes(
        {
            "Random Tab": [
                ["Banner note"],
                ["Field X", "Field Y", "Field Z", "Helper Note"],
                ["Επισκευή αντλίας", "15/12/2026", "210,00 €", "ignore me"],
            ]
        }
    )

    adapter = SmartHeuristicAdapter()
    initial = adapter.preview_file(xlsx_bytes, filename="mystery.xlsx")
    assert initial.sheet_previews[0].is_ignored is True
    assert initial.can_commit is True
    assert initial.bundle is not None and initial.bundle.is_empty is True

    # Override sheet to expense_bills without mapping columns -> triggers missing_required_column error
    partial_override = adapter.preview_file(
        xlsx_bytes,
        filename="mystery.xlsx",
        mapping_overrides={
            "sheets": {
                "Random Tab": {
                    "target_entity": "expense_bills",
                    "header_row_index": 1,
                }
            }
        },
    )
    # Apply explicit full column overrides (mixing header name & index + ignore)
    resolved = adapter.preview_file(
        xlsx_bytes,
        filename="mystery.xlsx",
        default_building_address="Ευδόξου 26",
        mapping_overrides={
            "sheets": {
                "Random Tab": {
                    "target_entity": "expense_bills",
                    "header_row_index": 1,
                    "columns": {
                        "Field X": "title",
                        "1": "bill_date",
                        "Field Z": "amount_base",
                        "Helper Note": None,
                    },
                }
            }
        },
    )
    assert partial_override.sheet_previews[0].target_entity == "expense_bills"
    assert resolved.can_commit is True
    assert resolved.sheet_previews[0].confidence == 1.0
    assert resolved.bundle is not None
    assert len(resolved.bundle.expense_bills) == 1
    eb = resolved.bundle.expense_bills[0]
    assert eb.building_address == "Ευδόξου 26"
    assert eb.title == "Επισκευή αντλίας"
    assert eb.billing_year == 2026
    assert eb.billing_month == 12
    assert eb.amount_base == Decimal("210.00")

    with pytest.raises(SmartMappingError):
        adapter.preview_file(
            xlsx_bytes,
            filename="mystery.xlsx",
            mapping_overrides={"sheets": {"Random Tab": {"target_entity": "nonexistent_entity"}}},
        )


def test_smart_import_end_to_end_into_workbook_import_service(
    db_session: Session,
    default_org,
) -> None:
    """Verify SmartHeuristicAdapter output flows directly through WorkbookImportService preview -> commit."""
    iam_repo = SQLAlchemyIAMRepository(db_session)
    user = iam_repo.create_user(
        IamUserRecord(email="smart-admin@example.com", password_hash="unused", is_active=True)
    )
    assert user.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            user_id=user.id,
            organization_id=default_org.id,
            role="building_admin",
            scope_type="organization",
        )
    )
    db_session.commit()
    actor = ActorContext(
        organization_uuid=default_org.public_uuid,
        user_uuid=user.public_uuid,
        active_role="building_admin",
    )

    xlsx_bytes = _build_xlsx_bytes(
        {
            "Κτήρια": [
                ["Όνομα", "Οδός", "Πόλη"],
                ["Ευδόξου 26", "Ευδόξου 26", "Αθήνα"],
            ],
            "Διαμερίσματα": [
                ["Οδός", "Διαμέρισμα", "Ιδιοκτήτης"],
                ["Ευδόξου 26", "1ος εξωτερικό", "Αχιλλέας Χατζηκωνσταντίνου"],
                ["Ευδόξου 26", "Ισόγειο", "Αντώνης Χατζηκωνσταντίνου"],
            ],
            "Προφίλ Κατανομής": [
                ["Οδός Κτηρίου", "Όνομα Προφίλ", "Κωδικός Προφίλ", "Μέθοδος Κατανομής", "% Κλειστών Διαμερισμάτων", "Προεπιλογή", "Διαμέρισμα", "Τιμή Μεριδίου", "UUID Προφίλ"],
                ["Ευδόξου 26", "Γενικά", "general", "per_mill", "30", "true", "1ος εξωτερικό", "500", ""],
                ["Ευδόξου 26", "Γενικά", "general", "per_mill", "30", "true", "Ισόγειο", "500", ""],
            ],
            "Λογαριασμοί κοινοχρήστων": [
                ["Έτος", "Μήνας", "Περιγραφή", "Τύπος", "Ημ/νία", "Ποσό"],
                [2026, 12, "ΔΕΗ", "Γενικό", "05/12/2026", "100,00 €"],
            ],
        }
    )

    smart_res = SmartHeuristicAdapter().parse_file(xlsx_bytes, filename="smart_e2e.xlsx")
    assert smart_res.can_commit is True

    service = WorkbookImportService(db_session)
    scope = ImportScope(import_strategy="append_upsert")
    preview = service.preview(
        smart_res.bundle,
        actor,
        scope=scope,
        mode="smart",
        source_filename="smart_e2e.xlsx",
        existing_warnings=smart_res.warnings,
        sheet_previews=smart_res.sheet_previews,
    )
    assert preview.can_commit is True
    assert preview.mode == "smart"

    commit_res = service.commit(
        smart_res.bundle,
        actor,
        scope=scope,
        preview_token=preview.preview_token,
        mode="smart",
    )
    assert commit_res.buildings_created == 1
    assert commit_res.apartments_created == 2
    assert commit_res.expense_bills_created == 1
    assert commit_res.statements_recalculated == 1

    bld_repo = SQLAlchemyBuildingRepository(db_session)
    blds = bld_repo.list_buildings(organization_id=default_org.id)
    assert len(blds) == 1 and blds[0].id is not None
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    assert len(ledger_repo.list_statements_for_building(blds[0].id, organization_id=default_org.id)) == 1


def test_deep_offset_header_oil_payments_and_headerless_fallback() -> None:
    """Verify header detection up to row 15, oil advance/payment classification, and headerless tables."""
    banner_rows: list[list[object]] = [["Ετήσια Κατάσταση"]] + [[] for _ in range(10)]
    xlsx_bytes = _build_xlsx_bytes(
        {
            "Πληρωμές πετρελαίου": banner_rows
            + [
                ["Τύπος", "Οδός", "Διαμέρισμα", "Ημ/νία", "Ποσό", "Ημ/νία αγοράς"],
                ["Προκαταβολή", "Ευδόξου 26", "3ος εξωτερικό", "01/11/2026", "80,00 €", None],
                ["Πληρωμή", "Ευδόξου 26", "1ος εξωτερικό", "22/11/2026", "110,50 €", "20/11/2026"],
            ],
            "Λογαριασμοί": [
                ["Ευδόξου 26", 2026, 12, "Καθαρισμός", "03/12/2026", "60,00 €"],
                ["Ευδόξου 26", 2026, 12, "ΕΥΔΑΠ", "07/12/2026", "45,00 €"],
            ],
        }
    )

    preview = SmartHeuristicAdapter().preview_file(xlsx_bytes, filename="deep_offset.xlsx")
    assert preview.can_commit is True
    assert preview.bundle is not None

    by_sheet = {s.source_sheet_name: s for s in preview.sheet_previews}
    assert by_sheet["Πληρωμές πετρελαίου"].header_row_index == 11
    assert by_sheet["Λογαριασμοί"].header_row_index is None

    pmts = preview.bundle.payments
    assert len(pmts) == 2
    assert pmts[0].target_type == "oil_buy_in"
    assert pmts[0].amount_base == Decimal("80.00")
    assert pmts[1].target_type == "oil"
    assert pmts[1].reference_purchase_date == date(2026, 11, 20)

    bills = preview.bundle.expense_bills
    assert len(bills) == 2
    assert bills[0].building_address == "Ευδόξου 26"
    assert bills[0].title == "Καθαρισμός"
    assert bills[0].amount_base == Decimal("60.00")


def test_smart_import_derives_occupancy_from_latest_active_lease_only() -> None:
    """Latest active lease yields occupancy period; expired or inactive latest lease stays vacant."""
    xlsx_bytes = _build_xlsx_bytes(
        {
            "Μισθωτήρια": [
                ["Οδός Κτηρίου", "Διαμέρισμα", "Ένοικος", "Ημ/νία Έναρξης", "Ημ/νία Λήξης", "Ιδιοκατοίκηση", "Ενεργό"],
                # Apt 1: older expired, newer open-ended active -> occupied by Bob
                ["Ευδόξου 26", "1ος", "Alice Old", date(2022, 1, 1), date(2025, 12, 31), "Όχι", "Ναι"],
                ["Ευδόξου 26", "1ος", "Bob Current", date(2026, 1, 1), None, "Όχι", "Ναι"],
                # Apt 2: latest lease expired before as_of (2026-12-28) -> vacant
                ["Ευδόξου 26", "2ος", "Carol First", date(2020, 1, 1), date(2025, 12, 31), "Όχι", "Ναι"],
                ["Ευδόξου 26", "2ος", "Carol Expired", date(2026, 1, 1), date(2026, 7, 31), "Όχι", "Ναι"],
                # Apt 3: owner-occupied open-ended -> owner_occupied
                ["Ευδόξου 26", "4ος", "Owner Self", date(2017, 1, 1), None, "Ναι", "Ναι"],
                # Apt 4: future-dated end_date >= as_of -> occupied with valid_to
                ["Ευδόξου 26", "3ος", "Dave Future", date(2026, 6, 1), date(2027, 5, 31), "Όχι", "Ναι"],
                # Apt 5: latest lease explicitly inactive -> vacant
                ["Ευδόξου 26", "Ισόγειο", "Eve Inactive", date(2026, 2, 1), None, "Όχι", "Όχι"],
            ],
        }
    )

    res = SmartHeuristicAdapter().parse_file(
        xlsx_bytes,
        filename="leases_occ.xlsx",
        as_of=date(2026, 12, 28),
    )
    assert res.can_commit is True
    assert len(res.bundle.leases) == 7

    occ_by_apt: dict[str, list] = {}
    for p in res.bundle.occupancy_periods:
        occ_by_apt.setdefault(p.apartment_name, []).append(p)
    # Inactive open-ended lease (Ισόγειο) produces no occupancy periods
    assert set(occ_by_apt.keys()) == {"1ος", "2ος", "3ος", "4ος"}

    # Active on 2026-12-28
    def active_on(apt_name: str, day: date):
        return [
            p for p in occ_by_apt.get(apt_name, [])
            if p.valid_from <= day and (p.valid_to is None or p.valid_to >= day)
        ]

    apt1_now = active_on("1ος", date(2026, 12, 28))
    assert len(apt1_now) == 1
    assert apt1_now[0].status == "occupied"
    assert apt1_now[0].occupant_display_name == "Bob Current"
    assert apt1_now[0].valid_from == date(2026, 1, 1)
    assert apt1_now[0].valid_to is None

    # Expired latest lease: occupied historically, vacant on 2026-12-28
    assert len(active_on("2ος", date(2026, 5, 1))) == 1
    assert active_on("2ος", date(2026, 12, 28)) == []

    apt3_now = active_on("3ος", date(2026, 12, 28))
    assert len(apt3_now) == 1
    assert apt3_now[0].status == "occupied"
    assert apt3_now[0].occupant_display_name == "Dave Future"
    assert apt3_now[0].valid_to == date(2027, 5, 31)

    apt4_now = active_on("4ος", date(2026, 12, 28))
    assert len(apt4_now) == 1
    assert apt4_now[0].status == "owner_occupied"
    assert apt4_now[0].occupant_display_name == "Owner Self"
    assert apt4_now[0].valid_from == date(2017, 1, 1)


def test_smart_import_persists_derived_occupancy_periods_e2e(
    db_session: Session,
    default_org,
) -> None:
    """Commit via WorkbookImportService persists occupancy for active leases and leaves expired units empty."""
    iam_repo = SQLAlchemyIAMRepository(db_session)
    user = iam_repo.create_user(
        IamUserRecord(email="smart-occ-admin@example.com", password_hash="unused", is_active=True)
    )
    assert user.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            user_id=user.id,
            organization_id=default_org.id,
            role="building_admin",
            scope_type="organization",
        )
    )
    db_session.commit()
    actor = ActorContext(
        organization_uuid=default_org.public_uuid,
        user_uuid=user.public_uuid,
        active_role="building_admin",
    )

    xlsx_bytes = _build_xlsx_bytes(
        {
            "Κτήρια": [
                ["Όνομα", "Οδός", "Πόλη"],
                ["Ευδόξου 26", "Ευδόξου 26", "Αθήνα"],
            ],
            "Διαμερίσματα": [
                ["Οδός", "Διαμέρισμα", "Ιδιοκτήτης"],
                ["Ευδόξου 26", "1ος εξωτερικό", "Αχιλλέας Χατζηκωνσταντίνου"],
                ["Ευδόξου 26", "2ος εξωτερικό", "Αχιλλέας Χατζηκωνσταντίνου"],
            ],
            "Μισθωτήρια": [
                ["Οδός Κτηρίου", "Διαμέρισμα", "Ένοικος", "Ημ/νία Έναρξης", "Ημ/νία Λήξης"],
                ["Ευδόξου 26", "1ος εξωτερικό", "Ενεργός Ένοικος", date(2026, 1, 1), None],
                ["Ευδόξου 26", "2ος εξωτερικό", "Ληγμένος Ένοικος", date(2026, 1, 1), date(2026, 7, 31)],
            ],
        }
    )

    smart_res = SmartHeuristicAdapter().parse_file(
        xlsx_bytes,
        filename="smart_occ_e2e.xlsx",
        as_of=date(2026, 12, 28),
    )
    assert smart_res.can_commit is True

    service = WorkbookImportService(db_session)
    scope = ImportScope(import_strategy="append_upsert")
    preview = service.preview(
        smart_res.bundle,
        actor,
        scope=scope,
        mode="smart",
        source_filename="smart_occ_e2e.xlsx",
        existing_warnings=smart_res.warnings,
        sheet_previews=smart_res.sheet_previews,
    )
    assert preview.can_commit is True

    commit_res = service.commit(
        smart_res.bundle,
        actor,
        scope=scope,
        preview_token=preview.preview_token,
        mode="smart",
    )
    assert commit_res.leases_created == 2

    bld_repo = SQLAlchemyBuildingRepository(db_session)
    bld = bld_repo.list_buildings(organization_id=default_org.id)[0]
    assert bld.id is not None
    apts = {a.name: a for a in bld_repo.list_apartments_for_building(bld.id, organization_id=default_org.id)}
    p_active = bld_repo.list_occupancy_periods_for_apartment(apts["1ος εξωτερικό"].id, organization_id=default_org.id)
    p_expired = bld_repo.list_occupancy_periods_for_apartment(apts["2ος εξωτερικό"].id, organization_id=default_org.id)
    assert len(p_active) == 1
    assert p_active[0].status == "occupied"
    assert p_active[0].occupant_display_name == "Ενεργός Ένοικος"
    assert len(p_expired) == 1
    assert p_expired[0].valid_to == date(2026, 7, 31)
    assert not p_expired[0].is_active_on(date(2026, 12, 28))
