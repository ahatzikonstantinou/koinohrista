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
from app.db.models.iam import IamOrganization, IamUser, IamUserRole
from app.db.models.building import LeasePayer, UnitOwner
from app.db.models.ledger import CommonChargeAssessment, Payment
from app.importer import CanonicalExcelAdapter
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from scripts.convert_personal_ods import (
    ConversionResult,
    import_bundle_direct,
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
    sheets = {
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
                    ("string", "Ευδόξου 26"),
                    ("string", "Γκαρσονιέρα"),
                    ("string", "Χατζηκωνσταντίνου Αντώνης"),
                    ("string", "5ος"),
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
                    ("string", "Ευδόξου 26"),
                    ("string", "Γκαρσονιέρα"),
                    ("string", "Δημητρίου Ελένη"),
                    ("date", "2025-01-01"),
                    ("string", None),
                    ("currency", "300.00"),
                    ("string", "κυρία"),
                    ("string", "Όχι"),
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
                [("string", "ΚΑΤΑΝΟΜΗ ΦΥΣΙΚΟΥ ΑΕΡΙΟΥ 4ος & Γκαρσονιέρα")],
                [
                    ("string", "Τύπος"),
                    ("string", "Ημερομηνία"),
                    ("string", "Περίοδος"),
                    ("covered", None),
                    ("string", "Ωρομετρητής"),
                    ("covered", None),
                    ("string", "Ποσό"),
                    ("string", "Πληρωμή"),
                ],
                [
                    ("string", None),
                    ("string", None),
                    ("string", "Από"),
                    ("string", "Έως"),
                    ("string", "Γκαρσονιέρα"),
                    ("string", "4ος"),
                    ("string", None),
                    ("string", None),
                ],
                [
                    ("string", "Αρχική"),
                    ("date", "2025-11-01"),
                    ("date", "2025-11-01"),
                    ("date", "2025-11-01"),
                    ("float", 0),
                    ("float", 0),
                    ("currency", "0.00"),
                    ("string", None),
                ],
                [
                    ("string", "Εκκαθαριστικός"),
                    ("date", "2026-01-18"),
                    ("date", "2025-11-05"),
                    ("date", "2026-01-12"),
                    ("float", 156.51),
                    ("float", 114.90),
                    ("currency", "132.45"),
                    ("string", None),
                ],
                [
                    ("string", "Έναντι"),
                    ("date", "2026-03-13"),
                    ("date", "2026-01-13"),
                    ("date", "2026-02-19"),
                    ("float", 364.88),
                    ("float", 224.09),
                    ("currency", "28.17"),
                    ("date", "2026-03-13"),
                ],
                [
                    ("string", "Εκκαθαριστικός"),
                    ("date", "2026-03-18"),
                    ("date", "2026-01-13"),
                    ("date", "2026-03-10"),
                    ("float", 383.66),
                    ("float", 231.09),
                    ("currency", "209.40"),
                    ("date", "2026-04-06"),
                ],
                [
                    ("string", "Έναντι"),
                    ("date", "2026-06-13"),
                    ("date", "2026-05-05"),
                    ("date", "2026-06-11"),
                    ("float", 446.52),
                    ("float", 261.10),
                    ("currency", "102.86"),
                    ("date", "2026-06-13"),
                ],
                [
                    ("string", "Εκκαθαριστικός"),
                    ("date", "2026-09-20"),
                    ("date", "2026-05-05"),
                    ("date", "2026-09-07"),
                    ("float", 446.52),
                    ("float", 261.10),
                    ("currency", "14.87"),
                    ("date", "2026-09-30"),
                ],
                [
                    ("string", "Εκκαθαριστικός"),
                    ("date", "2026-11-23"),
                    ("date", "2026-09-08"),
                    ("date", "2026-11-04"),
                    ("float", 463.75),
                    ("float", 278.30),
                    ("currency", "18.95"),
                    ("date", "2026-12-01"),
                ],
            ],
    }
    ods_bytes = _build_ods_bytes(sheets)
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
    assert shares_by_key[("Ευδόξου 26", "general", "Ισόγειο")].share_value == Decimal("156.8627")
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

    # Expense bills: 2 common-charge bills (ΣΥΝΟΛΟ skipped) + 6 standalone natural gas bills (0€ init baseline excluded)
    assert len(bundle.expense_bills) == 8
    categories = {b.category for b in bundle.expense_bills}
    assert categories == {"general", "heating_oil", "natural_gas"}

    gas_bills = [b for b in bundle.expense_bills if b.category == "natural_gas"]
    assert len(gas_bills) == 6
    assert all(b.collection_mode == "standalone" and b.status == "issued" and b.payer_responsibility == "tenant" for b in gas_bills)
    assert sum((b.amount_base for b in gas_bills), Decimal("0")) == Decimal("506.70")

    apt_name_by_uuid = {a.public_uuid: a.name for a in bundle.apartments if a.public_uuid}
    gas_shares = [s for s in bundle.allocation_shares if s.profile_code == "natural_gas"]
    assert {s.apartment_name for s in gas_shares} == {"4ος", "Γκαρσονιέρα"}
    assert all(s.allocation_method == "submeter" and s.default_collection_mode == "standalone" for s in gas_shares)
    assert {apt_name_by_uuid[p.apartment_uuid] for p in bundle.submeter_participants} == {"4ος", "Γκαρσονιέρα"}

    initial_readings = [r for r in bundle.meter_readings if r.reading_type == "initial"]
    assert len(initial_readings) == 2
    assert all(r.expense_bill_uuid is None and r.reading_value == Decimal("0") and r.reading_date == date(2025, 11, 1) for r in initial_readings)
    assert len(bundle.meter_readings) == 14

    gas_totals_by_apt: dict[str, Decimal] = {}
    for alloc in bundle.expense_allocations:
        name = apt_name_by_uuid[alloc.apartment_uuid]
        gas_totals_by_apt[name] = gas_totals_by_apt.get(name, Decimal("0")) + alloc.amount_due
    assert gas_totals_by_apt == {"4ος": Decimal("184.14"), "Γκαρσονιέρα": Decimal("322.56")}
    assert any("20/09/2026" in w and "14.87" in w for w in conv.warnings)

    # Payments: 2 from Ισόγειο (rent + common_charge_assessment), 1 from Ποσειδώνος 65 (rent), 1 regular oil payment
    # The `Προκαταβολή` oil row is converted into an AdvanceRequestRow (not a PaymentRow).
    assert len(bundle.payments) == 2
    target_types = [p.target_type for p in bundle.payments]
    assert "rent" not in target_types
    assert len(bundle.rent_payments) == len(bundle.rent_payment_allocations) == 2
    assert len(bundle.lease_payers) == len(bundle.leases) == 5
    assert {r.period_start for r in bundle.rent_charges} == {date(2026, 12, 1), date(2026, 11, 15)}
    assert target_types.count("common_charge_assessment") == 1
    assert target_types.count("oil") == 1

    assert len(bundle.advance_requests) == 1
    adv_req = bundle.advance_requests[0]
    assert adv_req.status == "issued"
    assert adv_req.total_amount == Decimal("50.00")
    assert adv_req.currency == "EUR"
    assert adv_req.billing_year == 2026 and adv_req.billing_month == 12
    assert adv_req.allocation_profile_uuid is not None
    heating_uuids = {
        s.profile_public_uuid
        for s in bundle.allocation_shares
        if s.building_address == "Ευδόξου 26" and s.profile_code == "heating"
    }
    assert adv_req.allocation_profile_uuid in heating_uuids
    assert adv_req.notes is not None and "Παπαγεωργίου Σόνια" in adv_req.notes
    assert len(bundle.advance_settlements) == 0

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
    measurement, = bundle.oil_tank_balances
    settlement, = bundle.oil_tank_settlements
    payer, = bundle.oil_tank_settlement_payers
    assert measurement.apartment_name is None and measurement.lease_uuid is None
    assert measurement.tenant_name is None and measurement.measurement_type == "periodic"
    assert settlement.oil_tank_balance_uuid == measurement.public_uuid
    assert settlement.share_pct == 14 and settlement.net_amount == Decimal("47.88")
    assert settlement.status == "settled" and settlement.settlement_type == "move_in"
    assert payer.settlement_uuid == settlement.public_uuid and payer.net_amount == settlement.net_amount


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
    assert report.direct_counts["apartments"] == 6
    assert report.direct_counts["owners"] == 6
    assert report.direct_counts["leases"] == 5
    assert report.direct_counts["expense_bills"] == 8
    assert report.direct_counts["submeters"] == 2
    assert report.direct_counts["submeter_participants"] == 2
    assert report.direct_counts["meter_readings"] == 14
    assert report.direct_counts["expense_allocations"] == 12
    assert report.direct_counts["payments"] == 4
    assert report.direct_counts["advance_requests"] == 1
    assert report.direct_counts["advance_settlements"] == 0
    assert report.direct_counts["oil_purchases"] == 1
    assert report.direct_counts["oil_tank_balances"] == 1
    assert report.direct_counts["oil_tank_settlements"] == 1
    assert report.direct_counts["statements"] >= 1
    assert report.direct_counts["assessments"] >= 1
    assert report.direct_owner_users == 2
    assert report.roundtrip_owner_users == 0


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
    assert len(parsed.bundle.leases) == 5
    assert len(parsed.bundle.expense_bills) == 8

    # Direct DB target must contain the committed v2 data
    eng = create_db_engine(db_url)
    try:
        SessionMaker = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)
        with SessionMaker() as session:
            org = session.query(IamOrganization).filter_by(name="Personal Migration Org").one()
            assert org.id is not None
            active = session.query(IamUser).filter_by(is_active=True).all()
            owners = session.query(UnitOwner).all()
            assert len(active) == 2
            assert {o.user_id for o in owners} == {u.id for u in active}
            assert len({(o.owner_name, o.user_id) for o in owners}) == 2
            roles = session.query(IamUserRole).filter_by(revoked_at=None).all()
            assert len(roles) == len(owners) == 6
            assert {(r.user_id, r.scope_id, r.role, r.scope_type) for r in roles} == {
                (o.user_id, o.apartment_id, "unit_owner", "unit") for o in owners
            }
            assert session.query(LeasePayer).filter(LeasePayer.user_id.is_not(None)).count() == 0
            assert session.query(Payment).count() == 4
            from app.db.models.ledger import AdvanceRequest
            adv_reqs = session.query(AdvanceRequest).all()
            assert len(adv_reqs) == 1
            assert adv_reqs[0].status == "issued"
            assert adv_reqs[0].total_requested == Decimal("50.00")
            b_repo = SQLAlchemyBuildingRepository(session)
            l_repo = SQLAlchemyLedgerRepository(session)
            buildings = b_repo.list_buildings(organization_id=org.id, active_only=False)
            assert {b.address for b in buildings} == {"Ευδόξου 26", "Ποσειδώνος 65"}
            eudoxou = next(b for b in buildings if b.address == "Ευδόξου 26")
            assert eudoxou.id is not None
            assert len(l_repo.list_expense_bills(eudoxou.id, organization_id=org.id)) == 8
            assert len(b_repo.list_oil_purchases(eudoxou.id, organization_id=org.id)) == 1
            assert len(b_repo.list_oil_tank_balances(eudoxou.id, organization_id=org.id)) == 1

            december = l_repo.get_statement_by_period(eudoxou.id, 2026, 12, organization_id=org.id)
            assert december is not None and december.id is not None
            assert december.status == "partially_paid"
            apartments = b_repo.list_apartments_for_building(eudoxou.id, organization_id=org.id)
            apartment_names = {apt.id: apt.name for apt in apartments}
            assessments = l_repo.list_assessments_for_statement(december.id, organization_id=org.id)
            exterior = next(a for a in assessments if apartment_names[a.apartment_id] == "1ος εξωτερικό")
            assert exterior.payer_responsibility == "tenant"
            assert exterior.amount_due == Decimal("44.12")
            ground_floor = next(a for a in assessments if apartment_names[a.apartment_id] == "Ισόγειο")
            assert ground_floor.amount_paid == Decimal("45.00")
            payment = session.query(Payment).filter_by(
                organization_id=org.id, apartment_id=ground_floor.apartment_id,
                payment_date=date(2026, 12, 10), payment_domain="common_charges",
            ).one()
            (allocation,) = l_repo.list_allocations_for_payment(payment.id, organization_id=org.id)
            assert allocation.common_charge_assessment_id == ground_floor.id
            assert allocation.allocated_amount == Decimal("45.00")
    finally:
        eng.dispose()

    replay = import_bundle_direct(
        parsed.bundle, database_url=db_url, organization_name="Personal Migration Org",
    )
    assert replay.payments_created == 0


def test_cli_requires_at_least_one_action_flag(synthetic_single_file_ods: Path) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli_main([str(synthetic_single_file_ods)])
    assert exc_info.value.code == 2


def test_unmatched_period_fails_before_writing(synthetic_single_file_ods: Path) -> None:
    from dataclasses import replace
    from scripts._personal_ledger import with_ledger

    bundle = parse_personal_ods(synthetic_single_file_ods).bundle
    orphan = replace(bundle.payments[0], billing_year=1998)
    with pytest.raises(ValueError, match="0 leases"):
        with_ledger(bundle, [orphan])


def test_split_headers_installments_grouped_transfer_and_offsets(synthetic_single_file_ods: Path) -> None:
    from dataclasses import replace
    from app.importer import RawSheet
    from scripts.convert_personal_ods import _parse_tenant_payments
    from scripts._personal_ledger import with_ledger

    source = parse_personal_ods(synthetic_single_file_ods).bundle
    base = replace(source, payments=())
    rows = [
        ("Ημερομηνία Ενοικίου", None, None, "Οδός", "Διαμέρισμα", "Πληρωμή Ενοικίου",
         None, "Κοινόχρηστα", None, None, "Εκτυπώθηκε απόδειξη", "Υπόλοιπο για επόμενο μήνα"),
        ("Έτος", "Μήνας", None, None, None, "Ημερομηνία", "Πληρωμή", "Ποσό", "Ημερομηνία", "Πληρωμή"),
        *((2026, m, None, "Ποσειδώνος 65", "2ος εσωτερικό", date(2026, 7, 6), 500) for m in (5, 6, 7)),
        (2026, 8, None, "Ευδόξου 26", "Ισόγειο", date(2026, 8, 2), 100, 25, date(2026, 8, 3), -5),
        (2026, 8, None, "Ευδόξου 26", "Ισόγειο", date(2026, 8, 9), 300, 25, None, None),
        (2026, 9, None, "Ευδόξου 26", "Ισόγειο", None, None, 2, date(2026, 9, 1), 0, "Ναι", -3),
    ]
    sheet = RawSheet(name="Πληρωμές Ενοικιαστών", rows=tuple(rows))
    result = with_ledger(base, _parse_tenant_payments(sheet, []))
    assert [r.amount_base for r in result.rent_payments] == [1500, 100, 300]
    assert len(result.rent_charges) == 4
    lines = result.rent_payment_allocations
    assert len({r.payment_uuid for r in lines[:3]}) == 1
    assert len({r.rent_charge_payer_uuid for r in lines[:3]}) == 3
    assert lines[3].rent_charge_payer_uuid == lines[4].rent_charge_payer_uuid
    assert [p.amount_base for p in result.payments] == [0, 0]
    assert "-5.00" in result.payments[0].notes
    assert "-3.00" in result.payments[1].notes
    assert result.payments[1].receipt_printed


def test_credit_offset_on_renewal_is_non_cash_and_replayable(
    synthetic_single_file_ods: Path, tmp_path: Path,
) -> None:
    from dataclasses import replace
    from app.importer import OccupancyPeriodRow

    source = parse_personal_ods(synthetic_single_file_ods).bundle
    payment = source.payments[0]
    current = next(l for l in source.leases if l.tenant_name == payment.payer_name)
    old = replace(current, public_uuid=None, start_date=date(2020, 1, 1),
                  end_date=date(2023, 12, 31), is_active=False)
    offset = replace(payment, amount_base=Decimal(0), amount_original=Decimal(0),
                     payment_method="credit_offset", notes="Υπόλοιπο -12.50 EUR")
    occupancy = OccupancyPeriodRow(
        building_address=current.building_address, apartment_name=current.apartment_name,
        valid_from=current.start_date, status="occupied",
    )
    bundle = replace(source, leases=(old, *source.leases), payments=(offset,), occupancy_periods=(occupancy,))
    db_url = f"sqlite:///{(tmp_path / 'offset.db').as_posix()}"
    for _ in range(2):
        import_bundle_direct(bundle, database_url=db_url)
    engine = create_db_engine(db_url)
    try:
        with sessionmaker(bind=engine)() as session:
            marker = session.query(Payment).filter_by(payment_method="credit_offset").one()
            assert marker.lease_id is None and marker.lease_payer_id is None
            assert marker.amount_base == 0 and not marker.allocations
            assert marker.notes == offset.notes
            charge = session.query(CommonChargeAssessment).filter_by(
                apartment_id=marker.apartment_id, payer_responsibility="tenant", lease_payer_id=None,
            ).filter(CommonChargeAssessment.statement.has(month=12)).one()
            assert charge.amount_due == charge.amount_paid > 0
            assert charge.status == "paid"
    finally:
        engine.dispose()


def test_documented_credits_ambiguous_offsets_and_review_warnings(
    synthetic_single_file_ods: Path,
) -> None:
    from dataclasses import replace
    from scripts._personal_expenses import ParsedNaturalGas
    from scripts._personal_ledger import with_ledger
    from scripts.convert_personal_ods import _collect_review_warnings
    from app.importer.schema import PaymentRow

    base = parse_personal_ods(synthetic_single_file_ods).bundle
    base = replace(base, payments=(), credit_sources=())

    # 6 Jan/Feb 2026 payments without source bills totaling exactly 107.03 EUR
    missing_amounts = [
        (2026, 2, date(2026, 2, 6), Decimal("10.00")),
        (2026, 2, date(2026, 2, 6), Decimal("15.55")),
        (2026, 2, date(2026, 2, 4), Decimal("11.93")),
        (2026, 1, date(2026, 1, 18), Decimal("35.00")),
        (2026, 2, date(2026, 2, 4), Decimal("15.55")),
        (2026, 2, date(2026, 2, 5), Decimal("19.00")),
    ]
    movements = [
        PaymentRow(
            building_address="Ευδόξου 26",
            apartment_name="Ισόγειο",
            payment_date=p_date,
            amount_base=amt,
            amount_original=amt,
            payment_method="bank_transfer",
            target_type="common_charge_assessment",
            billing_year=yr,
            billing_month=mo,
            reference_code=f"missing #{idx}",
        )
        for idx, (yr, mo, p_date, amt) in enumerate(missing_amounts, start=1)
    ]
    # Documented third-party expense offset (-95.28 EUR) -> CreditSourceRow, zero fake cash
    movements.append(
        PaymentRow(
            building_address="Ευδόξου 26",
            apartment_name="Ισόγειο",
            payment_date=date(2026, 5, 8),
            amount_base=Decimal("0.00"),
            amount_original=Decimal("0.00"),
            payment_method="credit_offset",
            target_type="common_charge_assessment",
            billing_year=2026,
            billing_month=5,
            reference_code="doc-offset",
            notes="Εξόφληση για απόφραξη\nΣυμψηφισμός 05/2026 · κίνηση -95.28 EUR",
        )
    )
    # Ambiguous offset with discrepancy note (16,32€ vs 15,26€) -> NO CreditSourceRow
    movements.append(
        PaymentRow(
            building_address="Ευδόξου 26",
            apartment_name="Ισόγειο",
            payment_date=date(2026, 12, 1),
            amount_base=Decimal("0.00"),
            amount_original=Decimal("0.00"),
            payment_method="credit_offset",
            target_type="common_charge_assessment",
            billing_year=2026,
            billing_month=12,
            reference_code="disc-offset",
            notes="Είχε σφάλμα ο υπολογισμός. Τα σωστά κοινόχρηστα είναι 16,32€ - υπόλοιπο = 0,13€\nΣυμψηφισμός 12/2026 · κίνηση 0.00 EUR",
        )
    )
    # Equal-date equal-amount rent payments outside the confirmed 2026-07-06 transfer
    for mo in (8, 9):
        movements.append(
            PaymentRow(
                building_address="Ποσειδώνος 65",
                apartment_name="2ος εσωτερικό",
                payment_date=date(2026, 9, 10),
                amount_base=Decimal("500.00"),
                amount_original=Decimal("500.00"),
                payment_method="bank_transfer",
                target_type="rent",
                billing_year=2026,
                billing_month=mo,
                reference_code=f"dup-rent-{mo}",
            )
        )

    result = with_ledger(base, movements)
    assert len(result.credit_sources) == 1
    cs = result.credit_sources[0]
    assert cs.source_type == "third_party_expense"
    assert cs.amount == Decimal("95.28")
    assert cs.silo == "building" and cs.beneficiary_type == "building"
    assert [p.amount_base for p in result.payments if p.payment_method == "credit_offset"] == [0, 0]
    # Unconfirmed equal-date rent entries remain separate payments
    assert len(result.rent_payments) == 2

    empty_gas = ParsedNaturalGas(
        building_address="Ευδόξου 26",
        profile_name="Φυσικό αέριο",
        participant_apartments=(),
        baseline=None,
        readings=(),
        bills=(),
    )
    warnings = _collect_review_warnings(result, empty_gas)
    assert any("6 κινήσεις" in w and "107.03 EUR" in w for w in warnings)
    assert any("τεκμηριωμένη πίστωση" in w and "-95.28 EUR" in w for w in warnings)
    assert any("ασαφής συμψηφισμός" in w for w in warnings)
    assert any("απόκλιση υπολογισμού" in w and "16.32 EUR" in w for w in warnings)
    assert any("ίδιο ποσό (500.00 EUR)" in w for w in warnings)


def test_ods_double_import_documented_credit_explicit_owner_approval_and_real_db_untouched(
    synthetic_single_file_ods: Path,
    tmp_path: Path,
) -> None:
    import os
    from dataclasses import replace
    from sqlalchemy import func, select
    from app.database import DATABASE_PATH, _run_alembic_upgrade_head
    from app.db.models.building import MeterReadingSnapshot, Submeter, SubmeterParticipant
    from app.db.models.ledger import CreditSource, ExpenseAllocation
    from app.domain.iam import IamUserRecord, IamUserRoleRecord
    from app.exporter import ExcelExporter
    from app.iam.interfaces import ActorContext
    from app.importer import ImportScope, ImportValidationError, WorkbookImportService
    from app.importer.schema import PaymentRow
    from app.repositories.finance_repo import SQLAlchemyFinanceRepository
    from app.repositories.iam_repo import SQLAlchemyIAMRepository
    from app.repositories.rent_repo import SQLAlchemyRentRepository
    from scripts._personal_ledger import with_ledger

    def _db_stamp(path: Path) -> tuple[bool, int | None, int | None]:
        if not path.exists():
            return (False, None, None)
        st = path.stat()
        return (True, st.st_size, st.st_mtime_ns)

    real_db_before = _db_stamp(DATABASE_PATH)

    conv = parse_personal_ods(synthetic_single_file_ods)
    doc_credit = PaymentRow(
        building_address="Ευδόξου 26",
        apartment_name="Ισόγειο",
        payment_date=date(2026, 5, 8),
        amount_base=Decimal("0.00"),
        amount_original=Decimal("0.00"),
        payment_method="credit_offset",
        target_type="common_charge_assessment",
        billing_year=2026,
        billing_month=5,
        reference_code="doc-offset-55",
        notes="Εξόφληση για απόφραξη\nΣυμψηφισμός 05/2026 · κίνηση -95.28 EUR",
    )
    enriched_bundle = with_ledger(
        replace(conv.bundle, credit_sources=(), payments=()),
        [doc_credit],
    )
    enriched_bundle = replace(
        conv.bundle,
        credit_sources=enriched_bundle.credit_sources,
    )
    assert len(enriched_bundle.credit_sources) == 1
    assert enriched_bundle.credit_sources[0].source_type == "third_party_expense"
    assert enriched_bundle.credit_sources[0].amount == Decimal("95.28")

    # 1. Two-pass parity in isolated temporary DBs (Direct x2 vs XLSX x2)
    report = verify_parity(enriched_bundle, passes=2)
    assert report.is_identical is True, f"Parity differences: {report.differences}"
    assert report.direct_counts == report.roundtrip_counts
    assert report.direct_counts["submeters"] == 2
    assert report.direct_counts["submeter_participants"] == 2
    assert report.direct_counts["meter_readings"] == 14
    assert report.direct_counts["expense_allocations"] == 12
    assert report.direct_counts["credit_sources"] == 1
    assert report.direct_owner_users == 2
    assert report.roundtrip_owner_users == 0

    # 2. Active owner account creation happens ONLY with explicit opt-in in standard org-wide merge
    for lang in ("el", "en"):
        dst_db = tmp_path / f"opt_in_owners_{lang}.db"
        eng = create_db_engine(f"sqlite:///{dst_db.as_posix()}")
        try:
            _run_alembic_upgrade_head(eng)
            SessionMaker = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)
            xlsx_bytes = ExcelExporter().export_bundle_to_xlsx(enriched_bundle, lang=lang)
            parsed = CanonicalExcelAdapter().parse_file(xlsx_bytes, filename=f"personal_{lang}.xlsx")
            assert not parsed.has_errors, parsed.warnings

            with SessionMaker() as session:
                from sqlalchemy import event

                retained_orm: list[object] = []

                @event.listens_for(session, "after_flush")
                def _retain_identity_map(sess, _flush_ctx) -> None:
                    retained_orm.extend(sess.identity_map.values())

                iam = SQLAlchemyIAMRepository(session)
                org = IamOrganization(name=f"Org-{lang}", subscription_tier="pro")
                session.add(org)
                session.flush()
                admin = iam.create_user(IamUserRecord(email=f"admin-{lang}@example.com", is_active=True))
                iam.grant_user_role(
                    IamUserRoleRecord(
                        user_id=admin.id, organization_id=org.id, role="org_admin", scope_type="organization",
                    )
                )
                session.commit()
                actor = ActorContext(
                    user_uuid=admin.public_uuid, organization_uuid=org.public_uuid, active_role="org_admin",
                )
                svc = WorkbookImportService(session)

                # Default import (create_owner_users=False) creates 0 owner users
                default_scope = ImportScope(import_strategy="append_upsert")
                p1 = svc.preview(parsed.bundle, actor, scope=default_scope)
                assert p1.can_commit, p1.warnings
                r1 = svc.commit(parsed.bundle, actor, scope=default_scope, preview_token=p1.preview_token)
                assert r1.owner_users_created == 0
                assert session.scalar(select(func.count()).select_from(UnitOwner).where(UnitOwner.user_id.is_not(None))) == 0
                assert session.scalar(select(func.count()).select_from(Submeter)) == 2
                assert session.scalar(select(func.count()).select_from(SubmeterParticipant)) == 2
                assert session.scalar(select(func.count()).select_from(MeterReadingSnapshot)) == 14
                assert session.scalar(select(func.count()).select_from(ExpenseAllocation)) == 12
                assert session.scalar(select(func.count()).select_from(CreditSource)) == 1

                # Re-export DB with rent_repo + finance_repo and verify exact gas totals (184.14 / 322.56 / 506.70)
                re_xlsx = ExcelExporter().export_organization_to_xlsx(
                    SQLAlchemyBuildingRepository(session),
                    SQLAlchemyLedgerRepository(session),
                    org.id,
                    rent_repo=SQLAlchemyRentRepository(session),
                    finance_repo=SQLAlchemyFinanceRepository(session),
                    lang=lang,
                )
                re_parsed = CanonicalExcelAdapter().parse_file(re_xlsx, filename=f"re_{lang}.xlsx")
                assert not re_parsed.has_errors, re_parsed.warnings
                apt_name = {a.public_uuid: a.name for a in re_parsed.bundle.apartments}
                gas_totals: dict[str, Decimal] = {}
                for ea in re_parsed.bundle.expense_allocations:
                    key = apt_name[ea.apartment_uuid]
                    gas_totals[key] = gas_totals.get(key, Decimal("0")) + ea.amount_due
                assert gas_totals == {"4ος": Decimal("184.14"), "Γκαρσονιέρα": Decimal("322.56")}
                assert sum(gas_totals.values(), Decimal("0")) == Decimal("506.70")

                # Second import replay (still 0 owner accounts, 0 new duplicates)
                p2 = svc.preview(re_parsed.bundle, actor, scope=default_scope)
                assert p2.can_commit, p2.warnings
                r2 = svc.commit(re_parsed.bundle, actor, scope=default_scope, preview_token=p2.preview_token)
                assert r2.owner_users_created == 0
                assert r2.payments_created == 0
                assert r2.expense_bills_created == 0

                # Opt-in owner provisioning requires mode="standard" and org-wide append_upsert
                opt_in_scope = ImportScope(import_strategy="append_upsert", create_owner_users=True)
                with pytest.raises(ImportValidationError):
                    svc.preview(re_parsed.bundle, actor, scope=opt_in_scope, mode="personal_ods_direct")
                bld_uuid = re_parsed.bundle.buildings[0].public_uuid
                with pytest.raises(ImportValidationError):
                    ImportScope(
                        import_strategy="append_upsert",
                        target_building_uuid=bld_uuid,
                        create_owner_users=True,
                    )

                # Explicit approval in standard org-wide merge creates exactly 2 active passwordless owners
                p3 = svc.preview(re_parsed.bundle, actor, scope=opt_in_scope, mode="standard")
                assert p3.can_commit, p3.warnings
                r3 = svc.commit(
                    re_parsed.bundle, actor, scope=opt_in_scope, mode="standard", preview_token=p3.preview_token
                )
                assert r3.owner_users_created == 2
                owner_user_ids = {
                    uid for uid in session.scalars(select(UnitOwner.user_id).where(UnitOwner.organization_id == org.id))
                }
                assert len(owner_user_ids) == 2 and None not in owner_user_ids
                owner_users = session.scalars(select(IamUser).where(IamUser.id.in_(owner_user_ids))).all()
                assert all(u.is_active and not u.password_hash for u in owner_users)
                assert session.scalar(select(func.count()).select_from(LeasePayer).where(LeasePayer.user_id.is_not(None))) == 0

                # Replaying with create_owner_users=True creates 0 extra users
                p4 = svc.preview(re_parsed.bundle, actor, scope=opt_in_scope, mode="standard")
                r4 = svc.commit(
                    re_parsed.bundle, actor, scope=opt_in_scope, mode="standard", preview_token=p4.preview_token
                )
                assert r4.owner_users_created == 0
        finally:
            eng.dispose()

    assert _db_stamp(DATABASE_PATH) == real_db_before
    assert not os.path.exists("koinohrista.db") or real_db_before[0]


def test_oil_advances_grouped_and_settled_against_purchase_with_parity(tmp_path: Path) -> None:
    """Oil `Προκαταβολή` rows group into AdvanceRequestRow & AdvanceSettlementRow without duplicate PaymentRow."""
    from app.db.models.building import AllocationProfile, OilPurchase
    from app.db.models.ledger import AdvanceRequest, AdvanceSettlement

    sheets = {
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
            [],
            [("string", "Τρέχουσα Κατάσταση")],
            [
                ("string", "Οδός"),
                ("string", "Διαμέρισμα"),
                ("string", "Ιδιοκτήτης"),
                ("string", "Όροφος"),
            ],
            [("string", "Ευδόξου 26"), ("string", "Ισόγειο"), ("string", "Αντώνης"), ("string", "Ισόγειο")],
            [("string", "Ευδόξου 26"), ("string", "1ος εξωτερικό"), ("string", "Αχιλλέας"), ("string", "1ος")],
            [],
            [("string", "Ιστορικό Μισθωτηρίων")],
            [
                ("string", "Οδός"),
                ("string", "Διαμέρισμα"),
                ("string", "Ενοικιαστής"),
                ("string", "Ημ/νία Έναρξης"),
                ("string", "Ημ/νία Λήξης"),
                ("string", "Ενοίκιο"),
            ],
            [("string", "Ευδόξου 26"), ("string", "Ισόγειο"), ("string", "Κοσσίδας Γ."), ("date", "2024-01-01"), ("string", None), ("currency", "400.00")],
            [("string", "Ευδόξου 26"), ("string", "1ος εξωτερικό"), ("string", "Παπαγεωργίου Σ."), ("date", "2024-06-01"), ("string", None), ("currency", "450.00")],
        ],
        "Αγορές πετρελαίου": [
            [
                ("string", "Ημ/νία αγοράς"),
                ("string", "Λίτρα"),
                ("string", "Τιμή/λίτρο"),
                ("string", "Συνολικό κόστος"),
                ("string", "Προμηθευτής"),
                ("string", "Αρ. Τιμολογίου"),
            ],
            [
                ("date", "2026-11-15"),
                ("float", 700),
                ("float", 1.14),
                ("currency", "798.00"),
                ("string", "EKO"),
                ("string", "INV-700"),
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
            [("string", "Προκαταβολή"), ("string", "Ευδόξου 26"), ("string", "Ισόγειο"), ("string", "Κοσσίδας Γ."), ("date", "2026-11-10"), ("currency", "60.00"), ("date", "2026-11-15")],
            [("string", "Προκαταβολή"), ("string", "Ευδόξου 26"), ("string", "1ος εξωτερικό"), ("string", "Παπαγεωργίου Σ."), ("date", "2026-11-12"), ("currency", "40.00"), ("date", "2026-11-15")],
            [("string", "Προκαταβολή"), ("string", "Ευδόξου 26"), ("string", "Ισόγειο"), ("string", "Κοσσίδας Γ."), ("date", "2026-12-01"), ("currency", "35.00"), ("string", None)],
            [("string", "Προκαταβολή"), ("string", "Ευδόξου 26"), ("string", "1ος εξωτερικό"), ("string", "Παπαγεωργίου Σ."), ("date", "2026-12-05"), ("currency", "25.00"), ("string", None)],
            [("string", "Πληρωμή"), ("string", "Ευδόξου 26"), ("string", "Ισόγειο"), ("string", "Κοσσίδας Γ."), ("date", "2026-11-20"), ("currency", "80.00"), ("date", "2026-11-15")],
        ],
    }
    ods_path = tmp_path / "oil_advances.ods"
    ods_path.write_bytes(_build_ods_bytes(sheets))

    conv = parse_personal_ods(ods_path)
    bundle = conv.bundle

    # Only the 1 regular `Πληρωμή` stays in bundle.payments
    assert len(bundle.payments) == 1
    assert bundle.payments[0].amount_base == Decimal("80.00")
    assert bundle.payments[0].target_type == "oil"

    # Two grouped AdvanceRequestRows: one settled (2026-11-15), one issued (12/2026)
    assert len(bundle.advance_requests) == 2
    by_status = {r.status: r for r in bundle.advance_requests}
    assert set(by_status) == {"settled", "issued"}
    settled_req = by_status["settled"]
    issued_req = by_status["issued"]
    assert settled_req.total_amount == Decimal("100.00")
    assert issued_req.total_amount == Decimal("60.00")
    assert settled_req.allocation_profile_uuid is not None
    assert settled_req.allocation_profile_uuid == issued_req.allocation_profile_uuid

    # One AdvanceSettlementRow linked to the 2026-11-15 oil purchase
    assert len(bundle.advance_settlements) == 1
    settlement = bundle.advance_settlements[0]
    assert settlement.advance_request_uuid == settled_req.public_uuid
    assert settlement.expense_bill_uuid is None
    assert settlement.oil_purchase_uuid == bundle.oil_purchases[0].public_uuid
    assert settlement.actual_amount == Decimal("798.00")
    assert settlement.collected_amount == Decimal("100.00")
    assert settlement.settled_date == date(2026, 11, 15)

    # Full 2-pass parity between Direct DB Import and Canonical .xlsx Roundtrip
    report = verify_parity(bundle, passes=2)
    assert report.is_identical is True, f"Parity differences: {report.differences}"
    assert report.direct_counts["payments"] == 1
    assert report.direct_counts["advance_requests"] == 2
    assert report.direct_counts["advance_settlements"] == 1
    assert report.direct_counts["oil_purchases"] == 1

    # Verify direct DB persistence and FK links
    db_url = f"sqlite:///{(tmp_path / 'adv.db').as_posix()}"
    import_bundle_direct(bundle, database_url=db_url)
    eng = create_db_engine(db_url)
    try:
        with sessionmaker(bind=eng)() as session:
            heating = session.query(AllocationProfile).filter_by(code="heating").one()
            oil_p = session.query(OilPurchase).one()
            reqs = {r.status: r for r in session.query(AdvanceRequest).all()}
            assert len(reqs) == 2
            assert reqs["settled"].allocation_profile_id == heating.id
            assert reqs["settled"].oil_purchase_id == oil_p.id
            assert reqs["settled"].total_requested == Decimal("100.00")
            assert reqs["issued"].allocation_profile_id == heating.id
            assert reqs["issued"].oil_purchase_id is None
            assert reqs["issued"].total_requested == Decimal("60.00")
            st = session.query(AdvanceSettlement).one()
            assert st.advance_request_id == reqs["settled"].id
            assert st.oil_purchase_id == oil_p.id
            assert st.actual_total_amount == Decimal("798.00")
            assert st.collected_total_amount == Decimal("100.00")
            assert session.query(Payment).count() == 1
    finally:
        eng.dispose()


def test_optional_original_single_file_ods_parity_in_temp_dbs() -> None:
    import os
    from app.database import DATABASE_PATH

    candidates = []
    env_path = (os.getenv("KOINOHRISTA_ORIGINAL_ODS") or "").strip()
    if env_path:
        candidates.append(Path(env_path))
    candidates.append(Path("single_file.ods"))
    ods_path = next((p for p in candidates if p.is_file()), None)
    if ods_path is None:
        pytest.skip("Original single_file.ods is not available in this workspace.")

    before = (DATABASE_PATH.exists(), DATABASE_PATH.stat().st_size if DATABASE_PATH.exists() else None)
    conv = parse_personal_ods(ods_path)
    report = verify_parity(conv.bundle, passes=2)
    assert report.is_identical is True, f"Original ODS parity differences: {report.differences}"
    assert report.direct_counts == report.roundtrip_counts
    assert report.direct_owner_users == 2
    assert report.roundtrip_owner_users == 0
    after = (DATABASE_PATH.exists(), DATABASE_PATH.stat().st_size if DATABASE_PATH.exists() else None)
    assert after == before
