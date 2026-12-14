"""Canonical Excel (.xlsx) roundtrip parser and natural-key cross-reference validator.

Zero SQLAlchemy or FastAPI imports (operates strictly on `RawWorkbook` and `app.importer.schema`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, BinaryIO

from app.importer._cell_parsers import (
    clean_cell_value,
    parse_bool_cell,
    parse_date_cell,
    parse_decimal_cell,
)
from app.importer.readers import ImporterError, RawSheet, RawWorkbook, read_spreadsheet
from app.importer.schema import (
    CANONICAL_SHEETS,
    META_SHEET_NAME,
    SCHEMA_VERSION,
    SHEET_ALLOCATION_PROFILES,
    SHEET_APARTMENTS_OWNERS,
    SHEET_BUILDINGS,
    SHEET_CARRYOVERS,
    SHEET_EXPENSE_BILLS,
    SHEET_LEASES,
    SHEET_OIL,
    SHEET_PAYMENTS,
    AllocationShareRow,
    ApartmentRow,
    BuildingRow,
    CarryoverRow,
    ColumnMappingSuggestion,
    ExpenseBillRow,
    ImportWarning,
    LeaseRow,
    OilPurchaseRow,
    OilTankBalanceRow,
    OwnerRow,
    PaymentRow,
    SheetMappingPreview,
    WorkbookBundle,
)

_ZERO = Decimal("0.0000")
_ONE_FX = Decimal("1.000000")
_THIRTY = Decimal("30.0000")
_HUNDRED = Decimal("100.0000")

_OIL_PURCHASE_TOKENS = frozenset({"αγορά", "αγορα", "purchase"})
_OIL_MEASUREMENT_TOKENS = frozenset({"μέτρηση", "μετρηση", "measurement"})

_CANONICAL_HEADERS: dict[str, tuple[str, ...]] = {
    SHEET_BUILDINGS: (
        "Όνομα Κτηρίου", "Οδός", "Πόλη", "Χώρα", "Βασικό Νόμισμα", "Μοντέλο Χρέωσης",
        "Τύπος Περιόδου Ενοικίου", "Περιλαμβάνει Κοινόχρηστα", "Δεξαμενή Πετρελαίου",
        "Αρχικό Αποθεματικό", "Μήκος Δεξαμενής (cm)", "Πλάτος Δεξαμενής (cm)",
        "Ύψος Δεξαμενής (cm)", "Συντελεστής (L/cm)", "Δικαιούχος", "IBAN (Masked)",
        "Ενεργό", "UUID Κτηρίου",
    ),
    SHEET_APARTMENTS_OWNERS: (
        "Οδός Κτηρίου", "Διαμέρισμα", "Όροφος", "Τ.Μ.", "Χιλιοστά Γενικά",
        "Χιλιοστά Θέρμανσης", "Χιλιοστά Ανελκυστήρα", "Τύπος Μονάδας", "Ένοικοι (Άτομα)",
        "Όριο Διανυκτερεύσεων STR", "Αριθμός Μητρώου ΑΜΑ/STR", "iCal URL",
        "Κωδικοί Ακινήτου (JSON)", "Μετρητές Παροχών (JSON)", "Ενεργό Διαμέρισμα",
        "UUID Διαμερίσματος", "Ιδιοκτήτης", "Ποσοστό Κυριότητας (%)", "Τύπος Κυριότητας",
        "Ισχύς Από", "Ισχύς Έως", "Αιτία Κτήσης", "Αρ. Συμβολαίου",
        "Προτιμώμενο Νόμισμα", "IBAN Πληρωμής (Masked)", "Ενεργός Ιδιοκτήτης", "UUID Ιδιοκτήτη",
    ),
    SHEET_ALLOCATION_PROFILES: (
        "Οδός Κτηρίου", "Όνομα Προφίλ", "Κωδικός Προφίλ", "Μέθοδος Κατανομής",
        "% Κλειστών Διαμερισμάτων", "Προεπιλογή", "Διαμέρισμα", "Τιμή Μεριδίου", "UUID Προφίλ",
    ),
    SHEET_LEASES: (
        "Οδός Κτηρίου", "Διαμέρισμα", "Ένοικος", "Ημ/νία Έναρξης", "Ημ/νία Λήξης",
        "Μηνιαίο Ενοίκιο", "Νόμισμα", "Αρχικό Υπόλοιπο", "Εγγύηση", "Προσφώνηση (Φύλο)",
        "Επιπλέον Κουδούνι", "Ιδιοκατοίκηση", "Ενεργό", "Σημειώσεις", "UUID Μισθωτηρίου",
    ),
    SHEET_EXPENSE_BILLS: (
        "Οδός Κτηρίου", "Διαμέρισμα (Ειδική)", "Τίτλος Δαπάνης", "Κατηγορία",
        "Έτος Χρέωσης", "Μήνας Χρέωσης", "Προφίλ Κατανομής", "Υπόχρεος",
        "Στον Μηνιαίο Πίνακα", "Παρακολούθηση Εξόφλησης", "Ημ/νία Λογαριασμού",
        "Λήξη Πληρωμής", "Έναρξη Υπενθύμισης", "Πάροχος", "Ημ/νία Πληρωμής Παρόχου",
        "Νόμισμα Πρωτότυπο", "Ποσό Πρωτότυπο", "Ισοτιμία", "Βασικό Νόμισμα",
        "Ποσό (Βάσης)", "Σημειώσεις", "UUID Λογαριασμού",
    ),
    SHEET_PAYMENTS: (
        "Οδός Κτηρίου", "Διαμέρισμα", "Ημερομηνία Πληρωμής", "Πληρωτής",
        "Τύπος Πληρωτή", "Τρόπος Πληρωμής", "Στόχος Κατανομής", "Έτος Χρέωσης",
        "Μήνας Χρέωσης", "Ημ/νία Αναφοράς Αγοράς", "Νόμισμα Πρωτότυπο", "Ποσό Πρωτότυπο",
        "Ισοτιμία", "Βασικό Νόμισμα", "Ποσό (Βάσης)", "Παρακράτηση Φόρου",
        "Κατάσταση Επαλήθευσης", "Κωδικός Αναφοράς", "Εκτυπώθηκε Απόδειξη",
        "Σημειώσεις", "UUID Πληρωμής",
    ),
    SHEET_CARRYOVERS: (
        "Οδός Κτηρίου", "Διαμέρισμα", "Έτος Χρέωσης", "Μήνας Χρέωσης", "Ένοικος",
        "Μεταφερόμενο Υπόλοιπο", "Ημ/νία Έκδοσης", "Σημειώσεις", "UUID Μεταφοράς",
    ),
    SHEET_OIL: (
        "Τύπος Εγγραφής", "Οδός Κτηρίου", "Ημερομηνία / Ώρα", "Λίτρα", "Τιμή / Λίτρο",
        "Συνολικό Κόστος / Αξία", "Στάθμη (cm)", "Τύπος Μέτρησης", "Προμηθευτής",
        "Αρ. Παραστατικού", "Έτος Χρέωσης", "Μήνας Χρέωσης", "Υπόλοιπο Λίτρα (FIFO)",
        "Ημ/νία Πληρωμής Παρόχου", "Διαμέρισμα", "Ένοικος", "Ημ/νία Αναφοράς Αγοράς",
        "Ημ/νία Εξόφλησης", "Σημειώσεις", "UUID Εγγραφής",
    ),
}


class CanonicalFormatError(ImporterError):
    """Raised when a workbook is not a valid canonical Koinohrista v2 `.xlsx` export."""

    http_status: int = 400


@dataclass(frozen=True, slots=True)
class CanonicalParseResult:
    """Output of parsing a canonical `.xlsx` workbook into a `WorkbookBundle`."""

    bundle: WorkbookBundle
    warnings: tuple[ImportWarning, ...] = ()
    sheet_previews: tuple[SheetMappingPreview, ...] = ()
    metadata: dict[str, str] | None = None

    @property
    def has_errors(self) -> bool:
        return any(w.severity == "error" for w in self.warnings)


def _str_or_none(value: Any) -> str | None:
    cleaned = clean_cell_value(value)
    if cleaned is None:
        return None
    text = str(cleaned).strip()
    return text if text else None


def _header_index_map(sheet: RawSheet) -> dict[str, int]:
    if not sheet.rows:
        return {}
    mapping: dict[str, int] = {}
    for idx, cell in enumerate(sheet.rows[0]):
        name = _str_or_none(cell)
        if name is not None and name not in mapping:
            mapping[name] = idx
    return mapping


class _RowCursor:
    """Typed cell extractor bound to a single worksheet row and diagnostic collector."""

    __slots__ = ("sheet", "row_num", "row", "idx_map", "warnings")

    def __init__(
        self,
        sheet: str,
        row_num: int,
        row: tuple[Any, ...],
        idx_map: dict[str, int],
        warnings: list[ImportWarning],
    ) -> None:
        self.sheet = sheet
        self.row_num = row_num
        self.row = row
        self.idx_map = idx_map
        self.warnings = warnings

    def raw(self, col: str) -> Any:
        idx = self.idx_map.get(col)
        return self.row[idx] if (idx is not None and idx < len(self.row)) else None

    def warn(self, code: str, message: str, *, col: str | None = None, severity: str = "error") -> None:
        self.warnings.append(
            ImportWarning(
                sheet_name=self.sheet,
                row_number=self.row_num,
                column_name=col,
                code=code,
                severity=severity,
                message=message,
            )
        )

    def text(self, col: str) -> str | None:
        return _str_or_none(self.raw(col))

    def integer(self, col: str) -> int | None:
        cleaned = clean_cell_value(self.raw(col))
        if cleaned is None:
            return None
        if isinstance(cleaned, bool):
            self.warn("invalid_int", f"Αναμενόταν ακέραιος στη στήλη '{col}', βρέθηκε boolean.", col=col)
            return None
        try:
            dec = parse_decimal_cell(cleaned)
            if dec is None:
                return None
            if dec != dec.to_integral_value():
                raise ValueError("non-integer")
            return int(dec)
        except ValueError:
            self.warn("invalid_int", f"Μη έγκυρος ακέραιος '{cleaned}' στη στήλη '{col}'.", col=col)
            return None

    def dec(self, col: str, default: Decimal | None = None) -> Decimal | None:
        val = self.raw(col)
        try:
            return parse_decimal_cell(val, default=default)
        except ValueError:
            self.warn("invalid_decimal", f"Μη έγκυρος δεκαδικός αριθμός '{val}' στη στήλη '{col}'.", col=col)
            return default

    def dt_date(self, col: str) -> date | None:
        val = self.raw(col)
        try:
            return parse_date_cell(val, default=None)
        except ValueError:
            self.warn("invalid_date", f"Μη έγκυρη ημερομηνία '{val}' στη στήλη '{col}'.", col=col)
            return None

    def dt_utc(self, col: str) -> datetime | None:
        cleaned = clean_cell_value(self.raw(col))
        if cleaned is None:
            return None
        if isinstance(cleaned, datetime):
            return cleaned if cleaned.tzinfo is not None else cleaned.replace(tzinfo=timezone.utc)
        if isinstance(cleaned, date):
            return datetime(cleaned.year, cleaned.month, cleaned.day, tzinfo=timezone.utc)
        if isinstance(cleaned, str):
            text = cleaned.strip()
            try:
                dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
                return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                pass
            for fmt in ("%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
                try:
                    return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
        parsed_date = self.dt_date(col)
        if parsed_date is not None:
            return datetime(parsed_date.year, parsed_date.month, parsed_date.day, tzinfo=timezone.utc)
        return None

    def flag(self, col: str, default: bool | None = None) -> bool | None:
        val = self.raw(col)
        try:
            return parse_bool_cell(val, default=default)
        except ValueError:
            self.warn("invalid_bool", f"Μη έγκυρη λογική τιμή '{val}' στη στήλη '{col}'.", col=col)
            return default

    def json_dict(self, col: str) -> dict[str, Any]:
        text = self.text(col)
        if text is None:
            return {}
        if text.startswith("'"):
            text = text[1:]
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            self.warn("invalid_json", f"Μη έγκυρο JSON στη στήλη '{col}' — αγνοήθηκε.", col=col, severity="warning")
            return {}
        if not isinstance(parsed, dict):
            self.warn("invalid_json_type", f"Αναμενόταν JSON object στη στήλη '{col}' — αγνοήθηκε.", col=col, severity="warning")
            return {}
        return parsed


def _build_sheet_preview(sheet: RawSheet, target_entity: str) -> SheetMappingPreview:
    idx_map = _header_index_map(sheet)
    data_rows = sheet.rows[1:] if len(sheet.rows) > 1 else ()
    col_suggestions: list[ColumnMappingSuggestion] = []
    for header in _CANONICAL_HEADERS.get(sheet.name, ()):
        col_idx = idx_map.get(header, -1)
        samples = [
            str(r[col_idx])
            for r in data_rows[:3]
            if col_idx >= 0 and col_idx < len(r) and r[col_idx] is not None
        ]
        col_suggestions.append(
            ColumnMappingSuggestion(
                source_column_index=col_idx,
                source_header=header,
                target_field=header,
                confidence=1.0 if col_idx >= 0 else 0.0,
                sample_values=tuple(samples),
                is_ignored=(col_idx < 0),
            )
        )
    sample_rows = tuple(tuple("" if c is None else str(c) for c in r) for r in data_rows[:5])
    return SheetMappingPreview(
        source_sheet_name=sheet.name,
        target_entity=target_entity,
        confidence=1.0,
        header_row_index=0 if sheet.rows else None,
        data_row_count=len(data_rows),
        is_ignored=False,
        column_mappings=tuple(col_suggestions),
        sample_rows=sample_rows,
    )


def _iter_cursors(sheet: RawSheet, warnings: list[ImportWarning]):
    idx_map = _header_index_map(sheet)
    for r_num, row in enumerate(sheet.rows[1:], start=2):
        if row:
            yield _RowCursor(sheet.name, r_num, row, idx_map, warnings)


class CanonicalExcelAdapter:
    """Parses canonical Koinohrista v2 `.xlsx` workbooks into a validated `WorkbookBundle`."""

    def parse_file(
        self,
        source: bytes | bytearray | Path | str | BinaryIO,
        *,
        filename: str | None = None,
    ) -> CanonicalParseResult:
        """Read a canonical `.xlsx` file/bytes and parse it into a `CanonicalParseResult`."""
        return self.parse_workbook(read_spreadsheet(source, filename=filename))

    def parse_workbook(self, workbook: RawWorkbook) -> CanonicalParseResult:
        """Validate `_koinohrista_meta`, parse canonical sheets, and verify natural-key references."""
        meta = self._parse_meta_sheet(workbook)
        warnings: list[ImportWarning] = []
        previews: list[SheetMappingPreview] = []

        present = {s.name: s for s in workbook.sheets if s.name != META_SHEET_NAME}
        for name in present:
            if name not in CANONICAL_SHEETS:
                warnings.append(
                    ImportWarning(
                        sheet_name=name,
                        code="unknown_sheet",
                        severity="warning",
                        message=f"Άγνωστο φύλλο '{name}' αγνοήθηκε κατά το canonical import.",
                    )
                )

        buildings = self._parse_buildings(present.get(SHEET_BUILDINGS), warnings, previews)
        apartments, owners = self._parse_apartments_and_owners(
            present.get(SHEET_APARTMENTS_OWNERS), warnings, previews
        )
        allocation_shares = self._parse_allocation_profiles(
            present.get(SHEET_ALLOCATION_PROFILES), warnings, previews
        )
        leases = self._parse_leases(present.get(SHEET_LEASES), warnings, previews)
        expense_bills = self._parse_expense_bills(present.get(SHEET_EXPENSE_BILLS), warnings, previews)
        payments = self._parse_payments(present.get(SHEET_PAYMENTS), warnings, previews)
        carryovers = self._parse_carryovers(present.get(SHEET_CARRYOVERS), warnings, previews)
        oil_purchases, oil_balances = self._parse_oil(present.get(SHEET_OIL), warnings, previews)

        bundle = WorkbookBundle(
            schema_version=meta.get("schema_version", SCHEMA_VERSION),
            source_format=meta.get("source_format", "canonical_xlsx"),
            exported_at=meta.get("exported_at") or None,
            buildings=tuple(buildings),
            apartments=tuple(apartments),
            owners=tuple(owners),
            allocation_shares=tuple(allocation_shares),
            leases=tuple(leases),
            expense_bills=tuple(expense_bills),
            payments=tuple(payments),
            oil_purchases=tuple(oil_purchases),
            oil_tank_balances=tuple(oil_balances),
            carryovers=tuple(carryovers),
        )
        self._validate_cross_references(
            bundle,
            has_buildings_sheet=(SHEET_BUILDINGS in present),
            has_apartments_sheet=(SHEET_APARTMENTS_OWNERS in present),
            has_profiles_sheet=(SHEET_ALLOCATION_PROFILES in present),
            warnings=warnings,
        )
        return CanonicalParseResult(
            bundle=bundle,
            warnings=tuple(warnings),
            sheet_previews=tuple(previews),
            metadata=meta,
        )

    def _parse_meta_sheet(self, workbook: RawWorkbook) -> dict[str, str]:
        meta_sheet = workbook.get_sheet(META_SHEET_NAME)
        if meta_sheet is None:
            raise CanonicalFormatError(
                f"Λείπει το υποχρεωτικό φύλλο μεταδεδομένων '{META_SHEET_NAME}'. "
                "Χρησιμοποιήστε το Smart Import για εξωτερικά αρχεία Excel/ODS."
            )
        meta: dict[str, str] = {}
        for row in meta_sheet.rows:
            if len(row) >= 2:
                k = _str_or_none(row[0])
                if k is not None and k != "key":
                    meta[k] = _str_or_none(row[1]) or ""
        version = meta.get("schema_version")
        if version != SCHEMA_VERSION:
            raise CanonicalFormatError(
                f"Μη υποστηριζόμενη έκδοση canonical σχήματος '{version}' (αναμενόταν '{SCHEMA_VERSION}')."
            )
        return meta

    def _parse_buildings(
        self, sheet: RawSheet | None, warnings: list[ImportWarning], previews: list[SheetMappingPreview]
    ) -> list[BuildingRow]:
        if sheet is None:
            return []
        previews.append(_build_sheet_preview(sheet, "buildings"))
        rows: list[BuildingRow] = []
        for c in _iter_cursors(sheet, warnings):
            name, addr = c.text("Όνομα Κτηρίου"), c.text("Οδός")
            if not name and not addr:
                continue
            resolved_name = name or addr or ""
            rows.append(
                BuildingRow(
                    name=resolved_name,
                    address=addr or resolved_name,
                    city=c.text("Πόλη") or "",
                    country_code=(c.text("Χώρα") or "GR").upper(),
                    base_currency=(c.text("Βασικό Νόμισμα") or "EUR").upper(),
                    billing_model=c.text("Μοντέλο Χρέωσης") or "monthly_actual",
                    rent_period_type=c.text("Τύπος Περιόδου Ενοικίου") or "calendar_month",
                    includes_utilities=bool(c.flag("Περιλαμβάνει Κοινόχρηστα", True)),
                    has_oil_tank=c.flag("Δεξαμενή Πετρελαίου", None),
                    initial_reserve_fund=c.dec("Αρχικό Αποθεματικό", _ZERO) or _ZERO,
                    oil_tank_length_cm=c.dec("Μήκος Δεξαμενής (cm)"),
                    oil_tank_width_cm=c.dec("Πλάτος Δεξαμενής (cm)"),
                    oil_tank_height_cm=c.dec("Ύψος Δεξαμενής (cm)"),
                    oil_cm_to_liters=c.dec("Συντελεστής (L/cm)"),
                    beneficiary_name=c.text("Δικαιούχος"),
                    iban_masked=c.text("IBAN (Masked)"),
                    is_active=bool(c.flag("Ενεργό", True)),
                    public_uuid=c.text("UUID Κτηρίου"),
                )
            )
        return rows

    def _parse_apartments_and_owners(
        self, sheet: RawSheet | None, warnings: list[ImportWarning], previews: list[SheetMappingPreview]
    ) -> tuple[list[ApartmentRow], list[OwnerRow]]:
        if sheet is None:
            return [], []
        previews.append(_build_sheet_preview(sheet, "apartments_owners"))
        apartments: list[ApartmentRow] = []
        seen_apts: set[tuple[str, str]] = set()
        owners: list[OwnerRow] = []
        for c in _iter_cursors(sheet, warnings):
            b_addr, apt_name = c.text("Οδός Κτηρίου"), c.text("Διαμέρισμα")
            if not b_addr or not apt_name:
                c.warn("missing_required_key", "Λείπει η 'Οδός Κτηρίου' ή το 'Διαμέρισμα'.")
                continue
            apt_key = (b_addr, apt_name)
            if apt_key not in seen_apts:
                seen_apts.add(apt_key)
                occ = c.integer("Ένοικοι (Άτομα)")
                apartments.append(
                    ApartmentRow(
                        building_address=b_addr,
                        name=apt_name,
                        floor=c.text("Όροφος"),
                        sqm=c.dec("Τ.Μ."),
                        general_mills=c.dec("Χιλιοστά Γενικά", _ZERO) or _ZERO,
                        heating_mills=c.dec("Χιλιοστά Θέρμανσης", _ZERO) or _ZERO,
                        elevator_mills=c.dec("Χιλιοστά Ανελκυστήρα", _ZERO) or _ZERO,
                        unit_mode=c.text("Τύπος Μονάδας") or "long_term",
                        occupant_count=1 if occ is None else occ,
                        str_night_cap=c.integer("Όριο Διανυκτερεύσεων STR"),
                        str_license_number=c.text("Αριθμός Μητρώου ΑΜΑ/STR"),
                        ical_import_url=c.text("iCal URL"),
                        property_identifiers=c.json_dict("Κωδικοί Ακινήτου (JSON)"),
                        utility_meters=c.json_dict("Μετρητές Παροχών (JSON)"),
                        is_active=bool(c.flag("Ενεργό Διαμέρισμα", True)),
                        public_uuid=c.text("UUID Διαμερίσματος"),
                    )
                )
            owner_name = c.text("Ιδιοκτήτης")
            if owner_name:
                share_pct = c.dec("Ποσοστό Κυριότητας (%)", _HUNDRED)
                owners.append(
                    OwnerRow(
                        building_address=b_addr,
                        apartment_name=apt_name,
                        owner_name=owner_name,
                        ownership_share_pct=_HUNDRED if share_pct is None else share_pct,
                        ownership_type=c.text("Τύπος Κυριότητας") or "full_ownership",
                        valid_from=c.dt_date("Ισχύς Από"),
                        valid_to=c.dt_date("Ισχύς Έως"),
                        acquisition_reason=c.text("Αιτία Κτήσης") or "initial",
                        deed_reference=c.text("Αρ. Συμβολαίου"),
                        preferred_currency=c.text("Προτιμώμενο Νόμισμα"),
                        payout_iban_masked=c.text("IBAN Πληρωμής (Masked)"),
                        is_active=bool(c.flag("Ενεργός Ιδιοκτήτης", True)),
                        public_uuid=c.text("UUID Ιδιοκτήτη"),
                    )
                )
        return apartments, owners

    def _parse_allocation_profiles(
        self, sheet: RawSheet | None, warnings: list[ImportWarning], previews: list[SheetMappingPreview]
    ) -> list[AllocationShareRow]:
        if sheet is None:
            return []
        previews.append(_build_sheet_preview(sheet, "allocation_shares"))
        rows: list[AllocationShareRow] = []
        for c in _iter_cursors(sheet, warnings):
            b_addr, prof_name, apt_name = c.text("Οδός Κτηρίου"), c.text("Όνομα Προφίλ"), c.text("Διαμέρισμα")
            share_val = c.dec("Τιμή Μεριδίου")
            if not b_addr or not prof_name or not apt_name or share_val is None:
                c.warn("missing_required_key", "Λείπει υποχρεωτικό πεδίο προφίλ κατανομής (Οδός/Προφίλ/Διαμέρισμα/Τιμή).")
                continue
            closed_pct = c.dec("% Κλειστών Διαμερισμάτων", _THIRTY)
            rows.append(
                AllocationShareRow(
                    building_address=b_addr,
                    profile_name=prof_name,
                    apartment_name=apt_name,
                    share_value=share_val,
                    profile_code=c.text("Κωδικός Προφίλ") or "custom",
                    allocation_method=c.text("Μέθοδος Κατανομής") or "per_mill",
                    closed_unit_owner_pct=_THIRTY if closed_pct is None else closed_pct,
                    is_default=bool(c.flag("Προεπιλογή", False)),
                    profile_public_uuid=c.text("UUID Προφίλ"),
                )
            )
        return rows

    def _parse_leases(
        self, sheet: RawSheet | None, warnings: list[ImportWarning], previews: list[SheetMappingPreview]
    ) -> list[LeaseRow]:
        if sheet is None:
            return []
        previews.append(_build_sheet_preview(sheet, "leases"))
        rows: list[LeaseRow] = []
        for c in _iter_cursors(sheet, warnings):
            b_addr, apt_name, tenant = c.text("Οδός Κτηρίου"), c.text("Διαμέρισμα"), c.text("Ένοικος")
            start_date = c.dt_date("Ημ/νία Έναρξης")
            if not b_addr or not apt_name or not tenant or start_date is None:
                c.warn("missing_required_key", "Λείπει υποχρεωτικό πεδίο μισθωτηρίου (Οδός/Διαμέρισμα/Ένοικος/Έναρξη).")
                continue
            end_date = c.dt_date("Ημ/νία Λήξης")
            if end_date is not None and end_date < start_date:
                c.warn("invalid_date_range", "Η ημερομηνία λήξης μισθωτηρίου προηγείται της έναρξης.", col="Ημ/νία Λήξης")
                continue
            rows.append(
                LeaseRow(
                    building_address=b_addr,
                    apartment_name=apt_name,
                    tenant_name=tenant,
                    start_date=start_date,
                    end_date=end_date,
                    monthly_rent=c.dec("Μηνιαίο Ενοίκιο", _ZERO) or _ZERO,
                    currency=(c.text("Νόμισμα") or "EUR").upper(),
                    opening_balance=c.dec("Αρχικό Υπόλοιπο", _ZERO) or _ZERO,
                    deposit_amount=c.dec("Εγγύηση", _ZERO) or _ZERO,
                    salutation_gender=c.text("Προσφώνηση (Φύλο)"),
                    extra_doorbell_name=c.text("Επιπλέον Κουδούνι"),
                    is_owner_occupied=bool(c.flag("Ιδιοκατοίκηση", False)),
                    is_active=bool(c.flag("Ενεργό", True)),
                    notes=c.text("Σημειώσεις"),
                    public_uuid=c.text("UUID Μισθωτηρίου"),
                )
            )
        return rows

    def _parse_expense_bills(
        self, sheet: RawSheet | None, warnings: list[ImportWarning], previews: list[SheetMappingPreview]
    ) -> list[ExpenseBillRow]:
        if sheet is None:
            return []
        previews.append(_build_sheet_preview(sheet, "expense_bills"))
        rows: list[ExpenseBillRow] = []
        for c in _iter_cursors(sheet, warnings):
            b_addr, title = c.text("Οδός Κτηρίου"), c.text("Τίτλος Δαπάνης")
            b_year, b_month, amount_base = c.integer("Έτος Χρέωσης"), c.integer("Μήνας Χρέωσης"), c.dec("Ποσό (Βάσης)")
            if not b_addr or not title or b_year is None or b_month is None or amount_base is None:
                c.warn("missing_required_key", "Λείπει υποχρεωτικό πεδίο λογαριασμού (Οδός/Τίτλος/Έτος/Μήνας/Ποσό).")
                continue
            if not (1 <= b_month <= 12):
                c.warn("invalid_month", f"Ο μήνας χρέωσης πρέπει να είναι 1..12 (βρέθηκε {b_month}).", col="Μήνας Χρέωσης")
                continue
            rows.append(
                ExpenseBillRow(
                    building_address=b_addr,
                    title=title,
                    billing_year=b_year,
                    billing_month=b_month,
                    amount_base=amount_base,
                    apartment_name=c.text("Διαμέρισμα (Ειδική)"),
                    allocation_profile_name=c.text("Προφίλ Κατανομής"),
                    category=c.text("Κατηγορία") or "general",
                    payer_responsibility=c.text("Υπόχρεος") or "tenant",
                    include_in_monthly_sheet=bool(c.flag("Στον Μηνιαίο Πίνακα", True)),
                    track_settlement=bool(c.flag("Παρακολούθηση Εξόφλησης", False)),
                    bill_date=c.dt_date("Ημ/νία Λογαριασμού"),
                    due_date=c.dt_date("Λήξη Πληρωμής"),
                    reminder_start_date=c.dt_date("Έναρξη Υπενθύμισης"),
                    provider_name=c.text("Πάροχος"),
                    provider_paid_date=c.dt_date("Ημ/νία Πληρωμής Παρόχου"),
                    currency_original=(c.text("Νόμισμα Πρωτότυπο") or "EUR").upper(),
                    amount_original=c.dec("Ποσό Πρωτότυπο"),
                    exchange_rate_to_base=c.dec("Ισοτιμία", _ONE_FX) or _ONE_FX,
                    base_currency=(c.text("Βασικό Νόμισμα") or "EUR").upper(),
                    notes=c.text("Σημειώσεις"),
                    public_uuid=c.text("UUID Λογαριασμού"),
                )
            )
        return rows

    def _parse_payments(
        self, sheet: RawSheet | None, warnings: list[ImportWarning], previews: list[SheetMappingPreview]
    ) -> list[PaymentRow]:
        if sheet is None:
            return []
        previews.append(_build_sheet_preview(sheet, "payments"))
        rows: list[PaymentRow] = []
        for c in _iter_cursors(sheet, warnings):
            b_addr, apt_name = c.text("Οδός Κτηρίου"), c.text("Διαμέρισμα")
            pmt_date, amount_base = c.dt_date("Ημερομηνία Πληρωμής"), c.dec("Ποσό (Βάσης)")
            if not b_addr or not apt_name or pmt_date is None or amount_base is None:
                c.warn("missing_required_key", "Λείπει υποχρεωτικό πεδίο πληρωμής (Οδός/Διαμέρισμα/Ημερομηνία/Ποσό).")
                continue
            rows.append(
                PaymentRow(
                    building_address=b_addr,
                    apartment_name=apt_name,
                    payment_date=pmt_date,
                    amount_base=amount_base,
                    payer_name=c.text("Πληρωτής"),
                    payer_type=c.text("Τύπος Πληρωτή") or "tenant",
                    payment_method=c.text("Τρόπος Πληρωμής") or "bank_transfer",
                    target_type=c.text("Στόχος Κατανομής") or "common_charge_assessment",
                    billing_year=c.integer("Έτος Χρέωσης"),
                    billing_month=c.integer("Μήνας Χρέωσης"),
                    reference_purchase_date=c.dt_date("Ημ/νία Αναφοράς Αγοράς"),
                    currency_original=(c.text("Νόμισμα Πρωτότυπο") or "EUR").upper(),
                    amount_original=c.dec("Ποσό Πρωτότυπο"),
                    exchange_rate_to_base=c.dec("Ισοτιμία", _ONE_FX) or _ONE_FX,
                    base_currency=(c.text("Βασικό Νόμισμα") or "EUR").upper(),
                    withholding_tax_amount=c.dec("Παρακράτηση Φόρου", _ZERO) or _ZERO,
                    verification_status=c.text("Κατάσταση Επαλήθευσης") or "verified",
                    reference_code=c.text("Κωδικός Αναφοράς"),
                    receipt_printed=bool(c.flag("Εκτυπώθηκε Απόδειξη", False)),
                    notes=c.text("Σημειώσεις"),
                    public_uuid=c.text("UUID Πληρωμής"),
                )
            )
        return rows

    def _parse_carryovers(
        self, sheet: RawSheet | None, warnings: list[ImportWarning], previews: list[SheetMappingPreview]
    ) -> list[CarryoverRow]:
        if sheet is None:
            return []
        previews.append(_build_sheet_preview(sheet, "carryovers"))
        rows: list[CarryoverRow] = []
        for c in _iter_cursors(sheet, warnings):
            b_addr, apt_name = c.text("Οδός Κτηρίου"), c.text("Διαμέρισμα")
            b_year, b_month, balance = c.integer("Έτος Χρέωσης"), c.integer("Μήνας Χρέωσης"), c.dec("Μεταφερόμενο Υπόλοιπο")
            if not b_addr or not apt_name or b_year is None or b_month is None or balance is None:
                c.warn("missing_required_key", "Λείπει υποχρεωτικό πεδίο μεταφοράς υπολοίπου.")
                continue
            rows.append(
                CarryoverRow(
                    building_address=b_addr,
                    apartment_name=apt_name,
                    billing_year=b_year,
                    billing_month=b_month,
                    tenant_name=c.text("Ένοικος") or "",
                    carryover_balance=balance,
                    issued_date=c.dt_date("Ημ/νία Έκδοσης"),
                    notes=c.text("Σημειώσεις"),
                    public_uuid=c.text("UUID Μεταφοράς"),
                )
            )
        return rows

    def _parse_oil(
        self, sheet: RawSheet | None, warnings: list[ImportWarning], previews: list[SheetMappingPreview]
    ) -> tuple[list[OilPurchaseRow], list[OilTankBalanceRow]]:
        if sheet is None:
            return [], []
        previews.append(_build_sheet_preview(sheet, "oil"))
        purchases: list[OilPurchaseRow] = []
        balances: list[OilTankBalanceRow] = []
        for c in _iter_cursors(sheet, warnings):
            rec_type = (c.text("Τύπος Εγγραφής") or "").lower()
            b_addr = c.text("Οδός Κτηρίου")
            if not b_addr:
                c.warn("missing_required_key", "Λείπει η 'Οδός Κτηρίου' στο φύλλο Πετρέλαιο.", col="Οδός Κτηρίου")
                continue
            if rec_type in _OIL_PURCHASE_TOKENS:
                p_date = c.dt_date("Ημερομηνία / Ώρα")
                liters, ppl, total = c.dec("Λίτρα"), c.dec("Τιμή / Λίτρο"), c.dec("Συνολικό Κόστος / Αξία")
                if p_date is None or liters is None or ppl is None or total is None:
                    c.warn("missing_required_key", "Λείπουν υποχρεωτικά πεδία αγοράς πετρελαίου.")
                    continue
                purchases.append(
                    OilPurchaseRow(
                        building_address=b_addr,
                        purchase_date=p_date,
                        liters=liters,
                        price_per_liter=ppl,
                        total_cost=total,
                        supplier_name=c.text("Προμηθευτής"),
                        invoice_number=c.text("Αρ. Παραστατικού"),
                        billing_year=c.integer("Έτος Χρέωσης"),
                        billing_month=c.integer("Μήνας Χρέωσης"),
                        remaining_liters=c.dec("Υπόλοιπο Λίτρα (FIFO)"),
                        provider_paid_date=c.dt_date("Ημ/νία Πληρωμής Παρόχου"),
                        notes=c.text("Σημειώσεις"),
                        public_uuid=c.text("UUID Εγγραφής"),
                    )
                )
            elif rec_type in _OIL_MEASUREMENT_TOKENS:
                measured_at = c.dt_utc("Ημερομηνία / Ώρα")
                if measured_at is None:
                    c.warn("missing_required_key", "Λείπει η ημερομηνία/ώρα μέτρησης δεξαμενής πετρελαίου.", col="Ημερομηνία / Ώρα")
                    continue
                balances.append(
                    OilTankBalanceRow(
                        building_address=b_addr,
                        measured_at=measured_at,
                        level_cm=c.dec("Στάθμη (cm)"),
                        liters=c.dec("Λίτρα", _ZERO) or _ZERO,
                        unit_price=c.dec("Τιμή / Λίτρο"),
                        estimated_value=c.dec("Συνολικό Κόστος / Αξία", _ZERO) or _ZERO,
                        measurement_type=c.text("Τύπος Μέτρησης") or "periodic",
                        apartment_name=c.text("Διαμέρισμα"),
                        tenant_name=c.text("Ένοικος"),
                        reference_purchase_date=c.dt_date("Ημ/νία Αναφοράς Αγοράς"),
                        settled_date=c.dt_date("Ημ/νία Εξόφλησης"),
                        notes=c.text("Σημειώσεις"),
                        public_uuid=c.text("UUID Εγγραφής"),
                    )
                )
            else:
                c.warn(
                    "invalid_oil_type",
                    f"Άγνωστος τύπος εγγραφής πετρελαίου '{rec_type}' (αναμενόταν 'Αγορά' ή 'Μέτρηση').",
                    col="Τύπος Εγγραφής",
                )
        return purchases, balances

    def _validate_cross_references(
        self,
        bundle: WorkbookBundle,
        *,
        has_buildings_sheet: bool,
        has_apartments_sheet: bool,
        has_profiles_sheet: bool,
        warnings: list[ImportWarning],
    ) -> None:
        known_buildings = {(b.address.strip() or b.name.strip()) for b in bundle.buildings}
        known_apartments = {(a.building_address, a.name) for a in bundle.apartments}
        known_profiles = {(s.building_address, s.profile_name) for s in bundle.allocation_shares}

        def _add(sheet: str, row: int, col: str, code: str, msg: str, severity: str = "error") -> None:
            warnings.append(ImportWarning(sheet_name=sheet, row_number=row, column_name=col, code=code, severity=severity, message=msg))

        if has_buildings_sheet and known_buildings:
            for idx, apt in enumerate(bundle.apartments, start=2):
                if apt.building_address not in known_buildings:
                    _add(SHEET_APARTMENTS_OWNERS, idx, "Οδός Κτηρίου", "unresolved_building_ref", f"Το διαμέρισμα '{apt.name}' αναφέρεται σε άγνωστο κτήριο '{apt.building_address}'.")
            for idx, eb in enumerate(bundle.expense_bills, start=2):
                if eb.building_address not in known_buildings:
                    _add(SHEET_EXPENSE_BILLS, idx, "Οδός Κτηρίου", "unresolved_building_ref", f"Ο λογαριασμός '{eb.title}' αναφέρεται σε άγνωστο κτήριο '{eb.building_address}'.")
            for idx, op in enumerate(bundle.oil_purchases, start=2):
                if op.building_address not in known_buildings:
                    _add(SHEET_OIL, idx, "Οδός Κτηρίου", "unresolved_building_ref", f"Η αγορά πετρελαίου αναφέρεται σε άγνωστο κτήριο '{op.building_address}'.")
            for idx, ot in enumerate(bundle.oil_tank_balances, start=2):
                if ot.building_address not in known_buildings:
                    _add(SHEET_OIL, idx, "Οδός Κτηρίου", "unresolved_building_ref", f"Η μέτρηση πετρελαίου αναφέρεται σε άγνωστο κτήριο '{ot.building_address}'.")

        if has_apartments_sheet and known_apartments:
            for idx, sh in enumerate(bundle.allocation_shares, start=2):
                if (sh.building_address, sh.apartment_name) not in known_apartments:
                    _add(SHEET_ALLOCATION_PROFILES, idx, "Διαμέρισμα", "unresolved_apartment_ref", f"Το μερίδιο προφίλ '{sh.profile_name}' αναφέρεται σε άγνωστο διαμέρισμα '{sh.apartment_name}'.")
            for idx, ls in enumerate(bundle.leases, start=2):
                if (ls.building_address, ls.apartment_name) not in known_apartments:
                    _add(SHEET_LEASES, idx, "Διαμέρισμα", "unresolved_apartment_ref", f"Το μισθωτήριο για '{ls.tenant_name}' αναφέρεται σε άγνωστο διαμέρισμα '{ls.apartment_name}'.")
            for idx, eb in enumerate(bundle.expense_bills, start=2):
                if eb.apartment_name and (eb.building_address, eb.apartment_name) not in known_apartments:
                    _add(SHEET_EXPENSE_BILLS, idx, "Διαμέρισμα (Ειδική)", "unresolved_apartment_ref", f"Η ειδική δαπάνη '{eb.title}' αναφέρεται σε άγνωστο διαμέρισμα '{eb.apartment_name}'.")
            for idx, pmt in enumerate(bundle.payments, start=2):
                if (pmt.building_address, pmt.apartment_name) not in known_apartments:
                    _add(SHEET_PAYMENTS, idx, "Διαμέρισμα", "unresolved_apartment_ref", f"Η πληρωμή ({pmt.payment_date}) αναφέρεται σε άγνωστο διαμέρισμα '{pmt.apartment_name}'.")
            for idx, co in enumerate(bundle.carryovers, start=2):
                if (co.building_address, co.apartment_name) not in known_apartments:
                    _add(SHEET_CARRYOVERS, idx, "Διαμέρισμα", "unresolved_apartment_ref", f"Η μεταφορά υπολοίπου αναφέρεται σε άγνωστο διαμέρισμα '{co.apartment_name}'.")

        if has_profiles_sheet and known_profiles:
            for idx, eb in enumerate(bundle.expense_bills, start=2):
                if eb.allocation_profile_name and (eb.building_address, eb.allocation_profile_name) not in known_profiles:
                    _add(SHEET_EXPENSE_BILLS, idx, "Προφίλ Κατανομής", "unresolved_profile_ref", f"Ο λογαριασμός '{eb.title}' αναφέρεται σε προφίλ '{eb.allocation_profile_name}' εκτός φύλλου προφίλ.", severity="warning")


__all__ = [
    "CanonicalExcelAdapter",
    "CanonicalFormatError",
    "CanonicalParseResult",
]
