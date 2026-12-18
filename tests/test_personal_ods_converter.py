from __future__ import annotations

import io
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from odf.opendocument import OpenDocumentSpreadsheet
from odf.table import CoveredTableCell, Table, TableCell, TableRow
from odf.text import P
from sqlalchemy.orm import sessionmaker

from app.database import create_db_engine
from app.db.models.iam import IamOrganization
from app.importer import CanonicalExcelAdapter
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from scripts.convert_personal_ods import (
    ConversionResult,
    main as cli_main,
    parse_personal_ods,
    verify_parity,
)


def _build_ods_bytes(sheets: dict[str, list[list[tuple[str, object]]]]) -> bytes:
    """Create a real `.ods` workbook using `odfpy` with typed & covered cells."""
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


@pytest.fixture()
def synthetic_single_file_ods(tmp_path: Path) -> Path:
    """Build a synthetic 15-sheet `.ods` mirroring `single_file.ods` (9 operational + 6 ignored)."""
    ods_bytes = _build_ods_bytes(
        {
            # --- 6 Ignored / Legacy Helper Sheets ---
            "Επισκόπηση": [
                [("string", "Μήνας"), ("float", 12), ("string", "Έτος"), ("float", 2026)],
            ],
            "Πίνακας κοινοχρήστων Ευδόξου": [
                [("string", "ΠΙΝΑΚΑΣ ΚΟΙΝΟΧΡΗΣΤΩΝ ΔΕΚΕΜΒΡΙΟΥ 2026")],
            ],
            "Απόδειξη": [
                [("string", "ΑΠΟΔΕΙΞΗ ΕΙΣΠΡΑΞΗΣ"), ("string", "Helper διαμέρισμα")],
            ],
            "Sheet1": [
                [("string", "Helper Calc"), ("float", 100)],
            ],
            "Sheet2": [
                [("string", "Receipt Helper"), ("string", "κείμενο")],
            ],
            "Οδηγίες χρήσης": [
                [("string", "Οδηγίες"), ("string", "Εισάγετε μόνο Γενικό ή Πετρελαίου")],
            ],
            # --- 9 Operational Sheets ---
            "Ενοικιαστές": [
                [("string", "ΡΥΘΜΙΣΕΙΣ ΚΤΗΡΙΩΝ")],
                [
                    ("string", "Οδός"),
                    ("string", "Πόλη"),
                    ("string", "Περιλαμβάνει Κοινόχρηστα"),
                    ("string", "Κανόνας Περιόδου"),
                    ("string", "Δεξαμενή Πετρελαίου"),
                ],
                [
                    ("string", "Ευδόξου 26"),
                    ("string", "Αθήνα"),
                    ("string", "Ναι"),
                    ("string", "Ημερολογιακός μήνας"),
                    ("string", "Ναι"),
                ],
                [
                    ("string", "Ποσειδώνος 65"),
                    ("string", "Αθήνα"),
                    ("string", "Όχι"),
                    ("string", "15η - 15η"),
                    ("string", "Όχι"),
                ],
                [],
                [("string", "Τρέχουσα Κατάσταση")],
                [
                    ("string", "Οδός"),
                    ("string", "Διαμέρισμα"),
                    ("string", "Ιδιοκτήτης"),
                    ("string", "Όροφος"),
                    ("string", "Helper μήνας ενοικίου"),
                    ("string", "Helper πρώτος μήνας"),
                ],
                [
                    ("string", "Ευδόξου 26"),
                    ("string", "Ισόγειο"),
                    ("string", "Χατζηκωνσταντίνου Αντώνης"),
                    ("string", "Ισόγειο"),
                    ("string", "12"),
                    ("string", "Όχι"),
                ],
                [
                    ("string", "Ευδόξου 26"),
                    ("string", "1ος εξωτερικό"),
                    ("string", "Χατζηκωνσταντίνου Αχιλλέας"),
                    ("string", "1ος"),
                    ("string", "12"),
                    ("string", "Όχι"),
                ],
                [
                    ("string", "Ευδόξου 26"),
                    ("string", "2ος εξωτερικό"),
                    ("string", "Χατζηκωνσταντίνου Αχιλλέας"),
                    ("string", "2ος"),
                    ("string", "12"),
                    ("string", "Όχι"),
                ],
                [
                    ("string", "Ευδόξου 26"),
                    ("string", "4ος"),
                    ("string", "Χατζηκωνσταντίνου Αντώνης"),
                    ("string", "4ος"),
                    ("string", "12"),
                    ("string", "Όχι"),
                ],
                [
                    ("string", "Ποσειδώνος 65"),
                    ("string", "2ος εσωτερικό"),
                    ("string", "Χατζηκωνσταντίνου Αντώνης"),
                    ("string", "2ος"),
                    ("string", "12"),
                    ("string", "Όχι"),
                ],
                [],
                [("string", "Ιστορικό Μισθωτηρίων")],
                [
                    ("string", "Οδός"),
                    ("string", "Διαμέρισμα"),
                    ("string", "Ενοικιαστής"),
                    ("string", "Ημ/νία Έναρξης"),
                    ("string", "Ημ/νία Λήξης"),
                    ("string", "Ενοίκιο"),
                    ("string", "Προσφώνηση"),
                    ("string", "Ιδιοκατοίκηση"),
                ],
                [
                    ("string", "Ευδόξου 26"),
                    ("string", "Ισόγειο"),
                    ("string", "Κοσσίδας Γιώργος"),
                    ("date", "2024-01-01"),
                    ("string", None),
                    ("currency", "400.00"),
                    ("string", "κύριος"),
                    ("string", "Όχι"),
                ],
                [
                    ("string", "Ευδόξου 26"),
                    ("string", "1ος εξωτερικό"),
                    ("string", "Παπαγεωργίου Σόνια"),
                    ("date", "2024-06-01"),
                    ("string", None),
                    ("currency", "450.00"),
                    ("string", "κυρία"),
                    ("string", "Όχι"),
                ],
                [
                    ("string", "Ευδόξου 26"),
                    ("string", "4ος"),
                    ("string", "Χατζηκωνσταντίνου Αντώνης"),
                    ("date", "2020-01-01"),
                    ("string", None),
                    ("currency", "0.00"),
                    ("string", None),
                    ("string", "Ναι"),
                ],
                [
                    ("string", "Ποσειδώνος 65"),
                    ("string", "2ος εσωτερικό"),
                    ("string", "Αρσένιος Γιαρμενίτης"),
                    ("date", "2025-03-15"),
                    ("string", None),
                    ("currency", "500.00"),
                    ("string", "κύριος"),
                    ("string", "Όχι"),
                ],
            ],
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
                    ("currency", "150.00"),
                ],
                [
                    ("float", 2026),
                    ("float", 12),
                    ("string", "Δεκέμβριος"),
                    ("string", "Συντήρηση καυστήρα πετρελαίου"),
                    ("string", "Πετρελαίου"),
                    ("date", "2026-12-08"),
                    ("currency", "100.00"),
                ],
                [
                    ("string", "ΣΥΝΟΛΟ"),
                    ("string", None),
                    ("string", None),
                    ("string", None),
                    ("string", None),
                    ("string", None),
                    ("currency", "250.00"),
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
                    ("string", None),
                    ("string", None),
                    ("string", None),
                    ("string", None),
                    ("string", None),
                    ("string", "Ημ/νία"),
                    ("string", "Ποσό"),
                    ("string", None),
                    ("string", "Ημ/νία"),
                    ("string", "Ποσό"),
                    ("string", None),
                    ("string", None),
                    ("string", None),
                ],
                [
                    ("float", 2026),
                    ("float", 12),
                    ("string", "Δεκέμβριος"),
                    ("string", "Ευδόξου 26"),
                    ("string", "Ισόγειο"),
                    ("date", "2026-12-03"),
                    ("currency", "400.00"),
                    ("string", None),
                    ("date", "2026-12-10"),
                    ("currency", "45.00"),
                    ("string", "Ναι"),
                    ("currency", "400.00"),
                    ("date", "2026-12-01"),
                ],
                [
                    ("float", 2026),
                    ("float", 12),
                    ("string", "Δεκέμβριος"),
                    ("string", "Ποσειδώνος 65"),
                    ("string", "2ος εσωτερικό"),
                    ("date", "2026-12-15"),
                    ("currency", "500.00"),
                    ("string", None),
                    ("string", None),
                    ("string", None),
                    ("string", "Όχι"),
                    ("currency", "500.00"),
                    ("date", "2026-12-01"),
                ],
            ],
            "Αποδείξεις": [
                [
                    ("string", "Έτος"),
                    ("string", "Μήνας"),
                    ("string", "Οδός"),
                    ("string", "Διαμέρισμα"),
                    ("string", "Ένοικος"),
                    ("string", "Ημ/νία"),
                    ("string", "Υπόλοιπο μεταφοράς"),
                ],
                [
                    ("float", 2026),
                    ("float", 11),
                    ("string", "Ευδόξου 26"),
                    ("string", "Ισόγειο"),
                    ("string", "Κοσσίδας Γιώργος"),
                    ("date", "2026-11-28"),
                    ("currency", "12.50"),
                ],
            ],
            "Αγορές πετρελαίου": [
                [
                    ("string", "Ημ/νία αγοράς"),
                    ("string", "Λίτρα"),
                    ("string", "Τιμή/λίτρο"),
                    ("string", "Συνολικό κόστος"),
                    ("string", "Προμηθευτής"),
                    ("string", "Αρ. Τιμολογίου"),
                    ("string", "Ημ/νία εξόφλησης"),
                    ("string", None),
                    ("string", None),
                    ("string", "Helper λεκτικό αγοράς"),
                    ("string", "Helper 2"),
                    ("string", None),
                    ("string", "Ημ/νία αγοράς"),
                    ("string", "Οδός"),
                    ("string", "Διαμέρισμα"),
                ],
                [
                    ("date", "2026-11-15"),
                    ("float", 700),
                    ("float", 1.14),
                    ("currency", "798.00"),
                    ("string", "EKO Θέρμανση"),
                    ("string", "INV-2026-11"),
                    ("date", "2026-11-15"),
                    ("string", None),
                    ("string", None),
                    ("string", "15/11/2026 Πετρέλαιο 700 λίτρα"),
                    ("string", "ignore"),
                    ("string", None),
                    ("date", "2026-11-15"),
                    ("string", "Ευδόξου 26"),
                    ("string", "Ισόγειο"),
                ],
            ],
            "Πληρωμές πετρελαίου": [
                [
                    ("string", "Τύπος"),
                    ("string", "Οδός"),
                    ("string", "Διαμέρισμα"),
                    ("string", "Ένοικος"),
                    ("string", "Ημ/νία"),
                    ("string", "Ποσό"),
                    ("string", "Ημ/νία αγοράς που αφορά"),
                ],
                [
                    ("string", "Πληρωμή"),
                    ("string", "Ευδόξου 26"),
                    ("string", "Ισόγειο"),
                    ("string", "Κοσσίδας Γιώργος"),
                    ("date", "2026-11-20"),
                    ("currency", "80.00"),
                    ("date", "2026-11-15"),
                ],
                [
                    ("string", "Προκαταβολή"),
                    ("string", "Ευδόξου 26"),
                    ("string", "1ος εξωτερικό"),
                    ("string", "Παπαγεωργίου Σόνια"),
                    ("date", "2026-12-01"),
                    ("currency", "50.00"),
                    ("string", None),
                ],
            ],
            "Υπόλοιπο πετρελαίου": [
                [
                    ("string", "Αγορά"),
                    ("string", "Ημ/νία"),
                    ("string", "Εκατοστά"),
                    ("string", "Λίτρα"),
                    ("string", "Αξία"),
                    ("string", "Helper υπόλοιπο"),
                    ("string", None),
                    ("string", "Οδός"),
                    ("string", "Διαμέρισμα"),
                    ("string", "Ένοικος"),
                    ("string", "Ποσοστό %"),
                    ("string", "Ποσό"),
                    ("string", "Ημ/νία εξόφλησης"),
                ],
                [
                    ("date", "2026-11-15"),
                    ("date", "2026-12-02"),
                    ("float", 15),
                    ("float", 300),
                    ("currency", "342.00"),
                    ("string", "300L helper text"),
                    ("string", None),
                    ("string", "Ευδόξου 26"),
                    ("string", "1ος εξωτερικό"),
                    ("string", "Παπαγεωργίου Σόνια"),
                    ("float", 14),
                    ("currency", "47.88"),
                    ("date", "2026-12-10"),
                ],
            ],
            "Κουδούνια": [
                [
                    ("string", "Όνομα"),
                    ("string", "Επιπλέον όνομα"),
                    ("string", "Συνολικό όνομα"),
                    ("string", "Όροφος"),
                    ("string", "Ετικέτα κουδουνιού"),
                ],
                [
                    ("string", "Παπαγεωργίου Σόνια"),
                    ("string", "Μαρία Π."),
                    ("string", "Παπαγεωργίου Σόνια\nΜαρία Π."),
                    ("string", "1ος εξωτερικό"),
                    ("string", "Παπαγεωργίου Σόνια 1ος εξ"),
                ],
            ],
            "Φυσικό αέριο": [
                [("string", "ΚΑΤΑΝΟΜΗ ΦΥΣΙΚΟΥ ΑΕΡΙΟΥ 4ος & 5ος")],
                [
                    ("string", "Τύπος"),
                    ("string", "Ημερομηνία"),
                    ("string", "Περίοδος"),
                    ("string", "Ωρωμετρητής 5ος"),
                    ("string", "Ωρωμετρητής 4ος"),
                    ("string", "Ποσό"),
                ],
                [
                    ("string", "Έναντι"),
                    ("date", "2025-11-01"),
                    ("string", "Αρχική μέτρηση"),
                    ("float", 0),
                    ("float", 0),
                    ("currency", "0.00"),
                ],
                [
                    ("string", "Εκκαθαριστικός"),
                    ("date", "2026-12-10"),
                    ("string", "Νοέ-Δεκ 2026"),
                    ("float", 120),
                    ("float", 80),
                    ("currency", "240.00"),
                ],
            ],
        }
    )
    ods_path = tmp_path / "single_file.ods"
    ods_path.write_bytes(ods_bytes)
    return ods_path


def test_parse_personal_ods_extracts_all_operational_sheets_and_excludes_helpers(
    synthetic_single_file_ods: Path,
) -> None:
    conv: ConversionResult = parse_personal_ods(synthetic_single_file_ods)
    bundle = conv.bundle

    # All 6 legacy/helper sheets are explicitly excluded
    assert set(conv.ignored_sheets) == {
        "Επισκόπηση",
        "Πίνακας κοινοχρήστων Ευδόξου",
        "Απόδειξη",
        "Sheet1",
        "Sheet2",
        "Οδηγίες χρήσης",
    }
    assert len(conv.processed_sheets) == 9

    # Buildings (Ευδόξου 26 + Ποσειδώνος 65)
    b_by_addr = {b.address: b for b in bundle.buildings}
    assert set(b_by_addr) == {"Ευδόξου 26", "Ποσειδώνος 65"}
    assert b_by_addr["Ευδόξου 26"].includes_utilities is True
    assert b_by_addr["Ευδόξου 26"].has_oil_tank is True
    assert b_by_addr["Ευδόξου 26"].rent_period_type == "calendar_month"
    assert b_by_addr["Ποσειδώνος 65"].includes_utilities is False
    assert b_by_addr["Ποσειδώνος 65"].rent_period_type == "mid_month_15"

    # Apartments contain no legacy mill fields; nominal weights become allocation profile shares
    apts_by_key = {(a.building_address, a.name): a for a in bundle.apartments}
    iso_apt = apts_by_key[("Ευδόξου 26", "Ισόγειο")]
    assert not hasattr(iso_apt, "general_mills")
    assert not hasattr(iso_apt, "heating_mills")
    assert not hasattr(iso_apt, "elevator_mills")
    shares_by_key = {
        (s.building_address, s.profile_code, s.apartment_name): s
        for s in bundle.allocation_shares
    }
    assert shares_by_key[("Ευδόξου 26", "general", "Ισόγειο")].share_value == Decimal("181.8182")
    assert sum(
        s.share_value
        for s in bundle.allocation_shares
        if s.building_address == "Ευδόξου 26" and s.profile_code == "general"
    ) == Decimal("1000.0000")

    # Leases: Greek salutations normalized & extra doorbell name merged from `Κουδούνια`
    leases_by_apt = {(l.building_address, l.apartment_name): l for l in bundle.leases}
    assert leases_by_apt[("Ευδόξου 26", "Ισόγειο")].salutation_gender == "male"
    assert leases_by_apt[("Ευδόξου 26", "1ος εξωτερικό")].salutation_gender == "female"
    assert leases_by_apt[("Ευδόξου 26", "1ος εξωτερικό")].extra_doorbell_name == "Μαρία Π."
    assert leases_by_apt[("Ευδόξου 26", "4ος")].is_owner_occupied is True

    # Expense bills: 2 common-charge bills (ΣΥΝΟΛΟ skipped) + 1 natural gas bill (0€ init skipped)
    assert len(bundle.expense_bills) == 3
    categories = {b.category for b in bundle.expense_bills}
    assert categories == {"general", "heating_oil", "natural_gas"}

    # Payments: 2 from Ισόγειο (rent + common_charge_assessment), 1 from Ποσειδώνος 65 (rent), 2 oil
    assert len(bundle.payments) == 5
    target_types = [p.target_type for p in bundle.payments]
    assert target_types.count("rent") == 2
    assert target_types.count("common_charge_assessment") == 1
    assert target_types.count("oil") == 2

    # Carryovers, oil purchases, and oil tank balances
    assert len(bundle.carryovers) == 1
    assert bundle.carryovers[0].carryover_balance == Decimal("12.50")
    assert len(bundle.oil_purchases) == 1
    assert bundle.oil_purchases[0].liters == Decimal("700")
    assert bundle.oil_purchases[0].total_cost == Decimal("798.00")
    assert len(bundle.oil_tank_balances) == 1
    assert bundle.oil_tank_balances[0].level_cm == Decimal("15")
    assert bundle.oil_tank_balances[0].liters == Decimal("300")
    assert bundle.oil_tank_balances[0].reference_purchase_date == date(2026, 11, 15)


def test_verify_parity_direct_vs_canonical_xlsx_roundtrip(
    synthetic_single_file_ods: Path,
) -> None:
    """Direct DB Import and ODS -> Canonical .xlsx -> Standard Import must produce 100% identical DB state."""
    conv = parse_personal_ods(synthetic_single_file_ods)
    report = verify_parity(conv.bundle)

    assert report.is_identical is True, f"Parity differences: {report.differences}"
    assert report.differences == ()
    assert report.direct_counts == report.roundtrip_counts
    assert report.direct_counts["buildings"] == 2
    assert report.direct_counts["apartments"] == 5
    assert report.direct_counts["owners"] == 5
    assert report.direct_counts["leases"] == 4
    assert report.direct_counts["expense_bills"] == 3
    assert report.direct_counts["payments"] == 5
    assert report.direct_counts["oil_purchases"] == 1
    assert report.direct_counts["oil_tank_balances"] == 1
    assert report.direct_counts["statements"] >= 1
    assert report.direct_counts["assessments"] >= 1


def test_cli_to_xlsx_verify_parity_and_import_direct(
    synthetic_single_file_ods: Path,
    tmp_path: Path,
) -> None:
    out_xlsx = tmp_path / "out" / "personal_canonical.xlsx"
    target_db = tmp_path / "direct_target.db"
    db_url = f"sqlite:///{target_db.as_posix()}"

    exit_code = cli_main(
        [
            str(synthetic_single_file_ods),
            "--verify-parity",
            "--to-xlsx",
            str(out_xlsx),
            "--import-direct",
            "--database-url",
            db_url,
            "--organization",
            "Personal Migration Org",
        ]
    )
    assert exit_code == 0
    assert out_xlsx.is_file()

    # Exported .xlsx must parse cleanly through CanonicalExcelAdapter with zero errors
    parsed = CanonicalExcelAdapter().parse_file(out_xlsx)
    assert not parsed.has_errors
    assert len(parsed.bundle.buildings) == 2
    assert len(parsed.bundle.leases) == 4
    assert len(parsed.bundle.expense_bills) == 3

    # Direct DB target must contain the committed v2 data
    eng = create_db_engine(db_url)
    try:
        SessionMaker = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)
        with SessionMaker() as session:
            org = session.query(IamOrganization).filter_by(name="Personal Migration Org").one()
            assert org.id is not None
            b_repo = SQLAlchemyBuildingRepository(session)
            l_repo = SQLAlchemyLedgerRepository(session)
            buildings = b_repo.list_buildings(organization_id=org.id, active_only=False)
            assert {b.address for b in buildings} == {"Ευδόξου 26", "Ποσειδώνος 65"}
            eudoxou = next(b for b in buildings if b.address == "Ευδόξου 26")
            assert eudoxou.id is not None
            assert len(l_repo.list_expense_bills(eudoxou.id, organization_id=org.id)) == 3
            assert len(b_repo.list_oil_purchases(eudoxou.id, organization_id=org.id)) == 1
            assert len(b_repo.list_oil_tank_balances(eudoxou.id, organization_id=org.id)) == 1
    finally:
        eng.dispose()


def test_cli_requires_at_least_one_action_flag(synthetic_single_file_ods: Path) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli_main([str(synthetic_single_file_ods)])
    assert exc_info.value.code == 2
