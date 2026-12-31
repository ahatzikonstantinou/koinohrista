"""Canonical Excel (.xlsx) roundtrip parser and natural-key cross-reference validator.

Zero SQLAlchemy or FastAPI imports (operates strictly on `RawWorkbook` and `app.importer.schema`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, fields
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, BinaryIO, get_args, get_origin, get_type_hints
from uuid import UUID

from app.domain.building import OCCUPANCY_PERIOD_STATUSES, POST_ISSUE_CORRECTION_MODES, PREFERRED_DELIVERY_METHODS
from app.importer._canonical_rent import parse_ledger_row, validate_rent_references
from app.importer._cell_parsers import (
    clean_cell_value,
    is_spreadsheet_error,
    parse_bool_cell,
    parse_date_cell,
    parse_decimal_cell,
)
from app.importer._smart_extractors import derive_occupancy_from_leases

from app.importer.readers import ImporterError, RawSheet, RawWorkbook, read_spreadsheet
from app.importer.schema import (
    AMBIGUOUS_RENT_TARGET_MESSAGE,
    CANONICAL_SHEETS,
    FINANCE_LEDGER_SHEETS,
    IGNORED_LEGACY_SHEETS,
    META_SHEET_NAME,
    RENT_LEDGER_SHEETS,
    TYPED_LEDGER_SHEETS,
    SCHEMA_VERSION,
    SHEET_ADVANCE_SETTLEMENTS,
    SHEET_ALLOCATION_PROFILES,
    SHEET_APARTMENTS_OWNERS,
    SHEET_BUILDINGS,
    SHEET_CARRYOVERS,
    SHEET_CREDIT_ENTRIES,
    SHEET_EXPENSE_BILLS,
    SHEET_HEADERS_EN,
    SHEET_HEADERS_EL,
    SHEET_LEASES,
    SHEET_METER_READINGS,
    SHEET_OCCUPANCY_PERIODS,
    SHEET_OIL_MEASUREMENTS,
    SHEET_OIL_PURCHASES,
    SHEET_OIL_SETTLEMENTS,
    SHEET_PAYMENTS,
    SHEET_SUBMETER_PARTICIPANTS,
    SHEET_TITLES_EN,
    AllocationShareRow,
    ApartmentRow,
    BuildingRow,
    CarryoverRow,
    ColumnMappingSuggestion,
    ExpenseBillRow,
    ImportWarning,
    LeaseRow,
    OccupancyPeriodRow,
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
_VALID_COLLECTION_MODES = frozenset({"common_charges", "standalone"})
_VALID_BENEFICIARY_TYPES = frozenset({"building", "unit_owner"})
_BASELINE_READING_TYPES = frozenset({"initial", "replacement_initial"})

_CANONICAL_HEADERS: dict[str, tuple[str, ...]] = SHEET_HEADERS_EL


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


_EN_SHEET_TO_CANONICAL: dict[str, str] = {en_title: can_name for can_name, en_title in SHEET_TITLES_EN.items()}
_EN_HEADER_TO_CANONICAL: dict[str, dict[str, str]] = {
    sheet_key: dict(zip(en_cols, _CANONICAL_HEADERS[sheet_key], strict=True))
    for sheet_key, en_cols in SHEET_HEADERS_EN.items()
}


def _header_index_map(sheet: RawSheet, warnings: list[ImportWarning] | None = None) -> dict[str, int]:
    if not sheet.rows:
        return {}
    mapping: dict[str, int] = {}
    translations = _EN_HEADER_TO_CANONICAL.get(sheet.name, {})
    headers = _CANONICAL_HEADERS.get(sheet.name, ())
    for idx, cell in enumerate(sheet.rows[0]):
        raw_name = _str_or_none(cell)
        if raw_name is None:
            continue
        name = translations.get(raw_name, raw_name)
        if name in mapping:
            if warnings is not None and name in headers:
                warnings.append(ImportWarning(
                    sheet_name=sheet.name, row_number=1, column_name=name,
                    code="duplicate_header", severity="error",
                    message=f"Η στήλη '{name}' εμφανίζεται περισσότερες από μία φορές.",
                ))
            continue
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
    preview_headers = tuple(
        header for header in _CANONICAL_HEADERS.get(sheet.name, ()) if header != "Στιγμιότυπο (JSON)"
    )
    for header in preview_headers:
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
    canonical_indices = sorted(idx_map[header] for header in preview_headers if header in idx_map)
    sample_rows = tuple(
        tuple("" if idx >= len(row) or row[idx] is None else str(row[idx]) for idx in canonical_indices)
        for row in data_rows[:5]
    )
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
    idx_map = _header_index_map(sheet, warnings)
    is_ledger_sheet = sheet.name in TYPED_LEDGER_SHEETS or sheet.name in FINANCE_LEDGER_SHEETS
    if is_ledger_sheet:
        idx_map = {header: idx_map[header] for header in _CANONICAL_HEADERS[sheet.name] if header in idx_map}
    for r_num, row in enumerate(sheet.rows[1:], start=2):
        if not row:
            continue
        if is_ledger_sheet and not any(
            idx < len(row) and (_str_or_none(row[idx]) is not None or is_spreadsheet_error(row[idx]))
            for idx in idx_map.values()
        ):
            continue
        yield _RowCursor(sheet.name, r_num, row, idx_map, warnings)


def _parse_typed_row(cursor: _RowCursor, row_type: type):
    """Parse one workbook row DTO with strict UUID, type, and required-field checks."""
    headers = _CANONICAL_HEADERS[cursor.sheet]
    hints = get_type_hints(row_type)
    values: dict[str, Any] = {}
    before = len(cursor.warnings)
    for f, col in zip(fields(row_type), headers, strict=True):
        ann = hints[f.name]
        optional = type(None) in get_args(ann)
        kind = get_args(ann)[0] if optional else ann
        kind = get_origin(kind) or kind
        prev = len(cursor.warnings)
        if kind is date:
            val: Any = cursor.dt_date(col)
        elif kind is datetime:
            val = cursor.dt_utc(col)
        elif kind is Decimal:
            val = cursor.dec(col)
        elif kind is int:
            val = cursor.integer(col)
        elif kind is bool:
            val = cursor.flag(col, default=False if not optional else None)
        else:
            val = cursor.text(col)
            if val is not None and f.name.endswith("_uuid"):
                try:
                    val = str(UUID(val))
                except ValueError:
                    cursor.warn("invalid_uuid", "Απαιτείται έγκυρο UUID εγγραφής.", col=col)
                    val = None
            elif val is not None and f.name == "currency":
                val = val.upper()
        if len(cursor.warnings) == prev:
            if is_spreadsheet_error(cursor.raw(col)):
                cursor.warn("invalid_cell", "Το κελί περιέχει σφάλμα υπολογιστικού φύλλου.", col=col)
            elif val is None and not optional:
                cursor.warn("missing_required_key", f"Λείπει υποχρεωτικό πεδίο '{col}'.", col=col)
        values[f.name] = val
    if len(cursor.warnings) != before:
        return None
    return row_type(**values)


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

        present: dict[str, RawSheet] = {}
        for s in workbook.sheets:
            if s.name == META_SHEET_NAME or s.name in IGNORED_LEGACY_SHEETS:
                continue
            can_name = _EN_SHEET_TO_CANONICAL.get(s.name, s.name)
            if can_name in present:
                warnings.append(ImportWarning(
                    sheet_name=s.name, code="duplicate_sheet", severity="error",
                    message=f"Το φύλλο '{can_name}' εμφανίζεται περισσότερες από μία φορές.",
                ))
            elif can_name in CANONICAL_SHEETS or can_name in TYPED_LEDGER_SHEETS or can_name in FINANCE_LEDGER_SHEETS:
                present[can_name] = RawSheet(name=can_name, rows=s.rows)
            else:
                warnings.append(
                    ImportWarning(
                        sheet_name=s.name,
                        code="unknown_sheet",
                        severity="warning",
                        message=f"Άγνωστο φύλλο '{s.name}' αγνοήθηκε κατά το canonical import.",
                    )
                )

        buildings = self._parse_buildings(present.get(SHEET_BUILDINGS), warnings, previews)
        apartments, owners = self._parse_apartments_and_owners(
            present.get(SHEET_APARTMENTS_OWNERS), warnings, previews
        )
        occupancy_periods = self._parse_occupancy_periods(
            present.get(SHEET_OCCUPANCY_PERIODS), warnings, previews
        )
        allocation_shares = self._parse_allocation_profiles(
            present.get(SHEET_ALLOCATION_PROFILES), warnings, previews
        )
        leases = self._parse_leases(present.get(SHEET_LEASES), warnings, previews)
        expense_bills = self._parse_expense_bills(present.get(SHEET_EXPENSE_BILLS), warnings, previews)
        payments = self._parse_payments(present.get(SHEET_PAYMENTS), warnings, previews)
        carryovers = self._parse_carryovers(present.get(SHEET_CARRYOVERS), warnings, previews)
        oil_purchases = self._parse_oil_purchases(present.get(SHEET_OIL_PURCHASES), warnings, previews)
        oil_balances = self._parse_oil_measurements_and_settlements(
            present.get(SHEET_OIL_MEASUREMENTS),
            present.get(SHEET_OIL_SETTLEMENTS),
            warnings,
            previews,
        )

        rent_rows = {}
        ledger_collections = {}
        for sheet_name, (entity, _) in TYPED_LEDGER_SHEETS.items():
            sheet = present.get(sheet_name)
            if sheet is None:
                continue
            previews.append(_build_sheet_preview(sheet, entity))
            parsed_rows = []
            if SHEET_HEADERS_EL[sheet_name][0] not in _header_index_map(sheet):
                warnings.append(ImportWarning(
                    sheet_name=sheet_name, row_number=1, column_name=SHEET_HEADERS_EL[sheet_name][0],
                    code="missing_required_header", severity="error",
                    message="Λείπει η υποχρεωτική στήλη UUID εγγραφής.",
                ))
            for cursor in _iter_cursors(sheet, warnings):
                row = parse_ledger_row(cursor)
                if row is not None:
                    parsed_rows.append((cursor, row))
            if sheet_name in RENT_LEDGER_SHEETS:
                rent_rows[sheet_name] = parsed_rows
            ledger_collections[entity] = tuple(row for _, row in parsed_rows)

        finance_rows: dict[str, list[tuple[_RowCursor, Any]]] = {}
        for sheet_name, (entity, row_type) in FINANCE_LEDGER_SHEETS.items():
            sheet = present.get(sheet_name)
            if sheet is None:
                continue
            previews.append(_build_sheet_preview(sheet, entity))
            if SHEET_HEADERS_EL[sheet_name][0] not in _header_index_map(sheet):
                warnings.append(ImportWarning(
                    sheet_name=sheet_name, row_number=1, column_name=SHEET_HEADERS_EL[sheet_name][0],
                    code="missing_required_header", severity="error",
                    message="Λείπει η υποχρεωτική στήλη UUID εγγραφής.",
                ))
            parsed_fin: list[tuple[_RowCursor, Any]] = []
            for cursor in _iter_cursors(sheet, warnings):
                row = _parse_typed_row(cursor, row_type)
                if row is not None:
                    parsed_fin.append((cursor, row))
            finance_rows[sheet_name] = parsed_fin
            ledger_collections[entity] = tuple(row for _, row in parsed_fin)

        if not occupancy_periods and leases:
            occupancy_periods = list(derive_occupancy_from_leases(leases))

        bundle = WorkbookBundle(
            schema_version=meta.get("schema_version", SCHEMA_VERSION),
            source_format=meta.get("source_format", "canonical_xlsx"),
            exported_at=meta.get("exported_at") or None,
            buildings=tuple(buildings),
            apartments=tuple(apartments),
            owners=tuple(owners),
            occupancy_periods=tuple(occupancy_periods),
            allocation_shares=tuple(allocation_shares),
            leases=tuple(leases),
            expense_bills=tuple(expense_bills),
            payments=tuple(payments),
            oil_purchases=tuple(oil_purchases),
            oil_tank_balances=tuple(oil_balances),
            carryovers=tuple(carryovers),
            **ledger_collections,
        )
        validate_rent_references(rent_rows, set(present), bundle.leases, bundle.owners)
        self._validate_finance_references(finance_rows)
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
            correction_col = "Πολιτική Διόρθωσης μετά την Έκδοση"
            correction_mode = c.text(correction_col)
            if correction_mode is not None and correction_mode not in POST_ISSUE_CORRECTION_MODES:
                c.warn("invalid_value", "Μη έγκυρη πολιτική διόρθωσης μετά την έκδοση.", col=correction_col)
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
                    post_issue_correction_mode=correction_mode,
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
                        unit_mode=c.text("Τύπος Μονάδας") or "long_term",
                        occupant_count=1 if occ is None else occ,
                        str_night_cap=c.integer("Όριο Διανυκτερεύσεων STR"),
                        str_license_number=c.text("Αριθμός Μητρώου ΑΜΑ/STR"),
                        ical_import_url=c.text("iCal URL"),
                        property_identifiers=c.json_dict("Κωδικοί Ακινήτου (JSON)"),
                        is_active=bool(c.flag("Ενεργό Διαμέρισμα", True)),
                        public_uuid=c.text("UUID Διαμερίσματος"),
                    )
                )
            owner_name = c.text("Ιδιοκτήτης")
            if owner_name:
                share_pct = c.dec("Ποσοστό Κυριότητας (%)", _HUNDRED)
                delivery_col = "Προτιμώμενη Αποστολή Ιδιοκτήτη"
                delivery = c.text(delivery_col)
                if delivery is not None and delivery not in PREFERRED_DELIVERY_METHODS:
                    c.warn("invalid_value", "Μη έγκυρη μέθοδος αποστολής.", col=delivery_col)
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
                        contact_email=c.text("Email Ιδιοκτήτη"),
                        contact_phone=c.text("Τηλέφωνο Ιδιοκτήτη"),
                        postal_address=c.text("Ταχυδρομική Διεύθυνση Ιδιοκτήτη"),
                        preferred_delivery=delivery,
                    )
                )
        return apartments, owners

    def _parse_occupancy_periods(
        self, sheet: RawSheet | None, warnings: list[ImportWarning], previews: list[SheetMappingPreview]
    ) -> list[OccupancyPeriodRow]:
        if sheet is None:
            return []
        previews.append(_build_sheet_preview(sheet, "occupancy_periods"))
        rows = []
        for c in _iter_cursors(sheet, warnings):
            row = _parse_typed_row(c, OccupancyPeriodRow)
            if row is None:
                continue
            if row.status not in OCCUPANCY_PERIOD_STATUSES:
                c.warn("invalid_value", "Μη έγκυρη κατάσταση κατοίκησης.", col="Κατάσταση Κατοίκησης")
            if row.valid_to is not None and row.valid_to < row.valid_from:
                c.warn("invalid_date_range", "Η λήξη προηγείται της έναρξης.", col="Ισχύς Έως")
            if row.preferred_delivery is not None and row.preferred_delivery not in PREFERRED_DELIVERY_METHODS:
                c.warn("invalid_value", "Μη έγκυρη μέθοδος αποστολής.", col="Προτιμώμενη Αποστολή")
            rows.append(row)
        return rows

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
            coll_mode = c.text("Προεπιλεγμένος Τρόπος Είσπραξης") or "common_charges"
            if coll_mode not in _VALID_COLLECTION_MODES:
                c.warn(
                    "invalid_collection_mode",
                    f"Μη έγκυρος τρόπος είσπραξης '{coll_mode}'.",
                    col="Προεπιλεγμένος Τρόπος Είσπραξης",
                )
                continue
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
                    default_collection_mode=coll_mode,
                    is_submeter_participant=c.flag("Μέλος Υπομετρητή", None),
                    submeter_uuid=c.text("UUID Υπομετρητή"),
                    submeter_label=c.text("Ετικέτα Υπομετρητή"),
                    initial_reading=c.dec("Αρχική Ένδειξη"),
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
            today = date.today()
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
                    is_active=(end_date is None or end_date >= today),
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
            apt_name = c.text("Διαμέρισμα (Ειδική)")
            prof_name = c.text("Προφίλ Κατανομής")
            apt_uuid = c.text("UUID Διαμερίσματος")
            prof_uuid = c.text("UUID Προφίλ")
            if (apt_name or apt_uuid) and (prof_name or prof_uuid):
                c.warn(
                    "dual_distribution_target",
                    "Η δαπάνη δεν μπορεί να έχει ταυτόχρονα προφίλ κατανομής και συγκεκριμένο διαμέρισμα.",
                )
                continue
            coll_mode = c.text("Τρόπος Είσπραξης")
            if coll_mode is not None and coll_mode not in _VALID_COLLECTION_MODES:
                c.warn("invalid_collection_mode", f"Μη έγκυρος τρόπος είσπραξης '{coll_mode}'.", col="Τρόπος Είσπραξης")
                continue
            ben_type = c.text("Τύπος Δικαιούχου") or "building"
            if ben_type not in _VALID_BENEFICIARY_TYPES:
                c.warn("ambiguous_beneficiary", f"Μη έγκυρος τύπος δικαιούχου '{ben_type}'.", col="Τύπος Δικαιούχου")
                continue
            ben_owner_uuid = c.text("UUID Δικαιούχου Ιδιοκτήτη")
            if ben_type == "building" and ben_owner_uuid is not None:
                c.warn(
                    "ambiguous_beneficiary",
                    "Ο δικαιούχος κτηρίου δεν μπορεί να έχει UUID ιδιοκτήτη.",
                    col="UUID Δικαιούχου Ιδιοκτήτη",
                )
                continue
            rows.append(
                ExpenseBillRow(
                    building_address=b_addr,
                    title=title,
                    billing_year=b_year,
                    billing_month=b_month,
                    amount_base=amount_base,
                    apartment_name=apt_name,
                    allocation_profile_name=prof_name,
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
                    public_uuid=c.text("UUID Δαπάνης"),
                    lease_uuid=c.text("UUID Μίσθωσης"),
                    entry_direction=c.text("Κατεύθυνση Εγγραφής") or "charge",
                    origin_type=c.text("Προέλευση Δαπάνης") or "manual",
                    manual_override=bool(c.flag("Χειροκίνητη Προσαρμογή", False)),
                    manual_amounts=c.json_dict("Ποσά Χειροκίνητης Κατανομής")
                    if c.text("Ποσά Χειροκίνητης Κατανομής") is not None else None,
                    collection_mode=coll_mode,
                    status=c.text("Κατάσταση Δαπάνης") or "issued",
                    silo=c.text("Τομέας") or "building",
                    beneficiary_type=ben_type,
                    beneficiary_unit_owner_uuid=ben_owner_uuid,
                    allocation_profile_uuid=prof_uuid,
                    apartment_uuid=apt_uuid,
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
            target_type = c.text("Στόχος Κατανομής") or "common_charge_assessment"
            if target_type.casefold() == "rent":
                c.warn("ambiguous_rent_target", AMBIGUOUS_RENT_TARGET_MESSAGE, col="Στόχος Κατανομής")
                continue
            pmt_date, amount_base = c.dt_date("Ημερομηνία Πληρωμής"), c.dec("Ποσό (Βάσης)")
            if not b_addr or not apt_name or pmt_date is None or amount_base is None:
                c.warn("missing_required_key", "Λείπει υποχρεωτικό πεδίο πληρωμής (Οδός/Διαμέρισμα/Ημερομηνία/Ποσό).")
                continue
            alloc_target_uuid = c.text("UUID Στόχου")
            exp_alloc_uuid = c.text("UUID Επιμερισμού Δαπάνης")
            if alloc_target_uuid and exp_alloc_uuid and alloc_target_uuid != exp_alloc_uuid:
                c.warn(
                    "dual_payment_target",
                    "Η πληρωμή δεν μπορεί να έχει διαφορετικούς στόχους UUID.",
                    col="UUID Επιμερισμού Δαπάνης",
                )
                continue
            ben_type = c.text("Τύπος Δικαιούχου")
            ben_owner_uuid = c.text("UUID Δικαιούχου Ιδιοκτήτη")
            if ben_type is not None and ben_type not in _VALID_BENEFICIARY_TYPES:
                c.warn("ambiguous_beneficiary", f"Μη έγκυρος τύπος δικαιούχου '{ben_type}'.", col="Τύπος Δικαιούχου")
                continue
            if ben_type == "building" and ben_owner_uuid is not None:
                c.warn(
                    "ambiguous_beneficiary",
                    "Ο δικαιούχος κτηρίου δεν μπορεί να έχει UUID ιδιοκτήτη.",
                    col="UUID Δικαιούχου Ιδιοκτήτη",
                )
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
                    target_type=target_type,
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
                    allocation_target_uuid=alloc_target_uuid,
                    expense_allocation_uuid=exp_alloc_uuid,
                    beneficiary_type=ben_type,
                    beneficiary_unit_owner_uuid=ben_owner_uuid,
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
            responsibility = c.text("Ευθύνη Χρέωσης") or "tenant"
            if responsibility not in ("tenant", "owner"):
                c.warn("invalid_value", "Μη έγκυρη ευθύνη χρέωσης.", col="Ευθύνη Χρέωσης")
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
                    payer_responsibility=responsibility,
                    unit_owner_uuid=c.text("UUID Ιδιοκτήτη"),
                )
            )
        return rows

    def _parse_oil_purchases(
        self, sheet: RawSheet | None, warnings: list[ImportWarning], previews: list[SheetMappingPreview]
    ) -> list[OilPurchaseRow]:
        if sheet is None:
            return []
        previews.append(_build_sheet_preview(sheet, "oil_purchases"))
        purchases: list[OilPurchaseRow] = []
        for c in _iter_cursors(sheet, warnings):
            b_addr = c.text("Οδός Κτηρίου")
            p_date = c.dt_date("Ημ/νία Αγοράς")
            liters, ppl, total = c.dec("Λίτρα"), c.dec("Τιμή / Λίτρο"), c.dec("Συνολικό Κόστος")
            if not b_addr or p_date is None or liters is None or ppl is None or total is None:
                c.warn("missing_required_key", "Λείπουν υποχρεωτικά πεδία αγοράς πετρελαίου.")
                continue
            purchases.append(
                OilPurchaseRow(
                    building_address=b_addr,
                    purchase_date=p_date,
                    level_before_cm=c.dec("Στάθμη Πριν (cm)"),
                    level_after_cm=c.dec("Στάθμη Μετά (cm)"),
                    liters=liters,
                    price_per_liter=ppl,
                    total_cost=total,
                    supplier_name=c.text("Προμηθευτής"),
                    invoice_number=c.text("Αρ. Παραστατικού"),
                    billing_year=c.integer("Έτος Χρέωσης"),
                    billing_month=c.integer("Μήνας Χρέωσης"),
                    notes=c.text("Σημειώσεις"),
                    public_uuid=c.text("UUID Αγοράς"),
                )
            )
        return purchases

    def _parse_oil_measurements_and_settlements(
        self,
        meas_sheet: RawSheet | None,
        sett_sheet: RawSheet | None,
        warnings: list[ImportWarning],
        previews: list[SheetMappingPreview],
    ) -> list[OilTankBalanceRow]:
        balances: list[OilTankBalanceRow] = []
        if meas_sheet is not None:
            previews.append(_build_sheet_preview(meas_sheet, "oil_measurements"))
            for c in _iter_cursors(meas_sheet, warnings):
                b_addr = c.text("Οδός Κτηρίου")
                measured_at = c.dt_utc("Ημερομηνία / Ώρα")
                if not b_addr or measured_at is None:
                    c.warn("missing_required_key", "Λείπει οδός ή ημερομηνία μέτρησης πετρελαίου.")
                    continue
                measurement_type = c.text("Τύπος Μέτρησης") or "periodic"
                source_purchase_uuid = c.text("UUID Πηγής Αγοράς")
                is_purchase_level = measurement_type in ("purchase_before", "purchase_after")
                if is_purchase_level != (source_purchase_uuid is not None):
                    c.warn(
                        "invalid_source_purchase_link",
                        "Οι μετρήσεις purchase_before/purchase_after απαιτούν UUID Πηγής Αγοράς, "
                        "και οι υπόλοιποι τύποι μέτρησης δεν επιτρέπεται να το περιέχουν.",
                        col="UUID Πηγής Αγοράς",
                    )
                    continue
                balances.append(
                    OilTankBalanceRow(
                        building_address=b_addr,
                        measured_at=measured_at,
                        level_cm=c.dec("Στάθμη (cm)"),
                        liters=c.dec("Λίτρα", _ZERO) or _ZERO,
                        estimated_value=c.dec("Αξία Αποθέματος", _ZERO) or _ZERO,
                        measurement_type=measurement_type,
                        unit_price=c.dec("Τιμή / Λίτρο"),
                        reference_purchase_uuid=c.text("UUID Αγοράς Αναφοράς"),
                        source_purchase_uuid=source_purchase_uuid,
                        notes=c.text("Σημειώσεις"),
                        public_uuid=c.text("UUID Μέτρησης"),
                    )
                )
        if sett_sheet is not None:
            previews.append(_build_sheet_preview(sett_sheet, "oil_settlements"))
            for c in _iter_cursors(sett_sheet, warnings):
                b_addr = c.text("Οδός Κτηρίου")
                measured_at = c.dt_utc("Ημερομηνία")
                if not b_addr or measured_at is None:
                    c.warn("missing_required_key", "Λείπει οδός ή ημερομηνία διακανονισμού πετρελαίου.")
                    continue
                balances.append(
                    OilTankBalanceRow(
                        building_address=b_addr,
                        measured_at=measured_at,
                        level_cm=c.dec("Στάθμη (cm)"),
                        liters=c.dec("Λίτρα", _ZERO) or _ZERO,
                        unit_price=c.dec("Τιμή / Λίτρο"),
                        estimated_value=c.dec("Ποσό", _ZERO) or _ZERO,
                        measurement_type=c.text("Τύπος Διακανονισμού") or "handover",
                        apartment_name=c.text("Διαμέρισμα"),
                        tenant_name=c.text("Ένοικος"),
                        reference_purchase_date=c.dt_date("Ημ/νία Αναφοράς Αγοράς"),
                        notes=c.text("Σημειώσεις"),
                        public_uuid=c.text("UUID Διακανονισμού"),
                        lease_uuid=c.text("UUID Μίσθωσης"),
                        reference_purchase_uuid=c.text("UUID Αγοράς Αναφοράς"),
                    )
                )
        return balances

    def _validate_finance_references(self, finance_rows: dict[str, list[tuple[_RowCursor, Any]]]) -> None:
        for sheet_name, rows in finance_rows.items():
            seen_uuids: set[str] = set()
            seen_participants: set[tuple[str, str]] = set()
            for cursor, row in rows:
                if row.public_uuid in seen_uuids:
                    cursor.warn("duplicate_uuid", "Το UUID εμφανίζεται πάνω από μία φορά στο ίδιο φύλλο.")
                seen_uuids.add(row.public_uuid)
                if sheet_name == SHEET_SUBMETER_PARTICIPANTS:
                    key = (row.profile_uuid, row.apartment_uuid)
                    if key in seen_participants:
                        cursor.warn(
                            "duplicate_submeter_participant",
                            "Το διαμέρισμα εμφανίζεται περισσότερες από μία φορές στο ίδιο προφίλ υπομετρητή.",
                        )
                    seen_participants.add(key)
                elif sheet_name == SHEET_METER_READINGS:
                    if row.reading_type in _BASELINE_READING_TYPES and row.expense_bill_uuid is not None:
                        cursor.warn(
                            "baseline_with_expense",
                            "Η αρχική ένδειξη αναφοράς δεν επιτρέπεται να συνδέεται με δαπάνη.",
                            col="UUID Δαπάνης",
                        )
                elif sheet_name == SHEET_ADVANCE_SETTLEMENTS:
                    has_bill = row.expense_bill_uuid is not None
                    has_oil = row.oil_purchase_uuid is not None
                    if has_bill and has_oil:
                        cursor.warn(
                            "dual_settlement_target",
                            "Η εκκαθάριση προκαταβολής δεν μπορεί να συνδέεται ταυτόχρονα με δαπάνη και αγορά πετρελαίου.",
                        )
                    elif not has_bill and not has_oil:
                        cursor.warn(
                            "missing_settlement_target",
                            "Η εκκαθάριση προκαταβολής απαιτεί UUID δαπάνης ή UUID αγοράς πετρελαίου.",
                        )
                elif sheet_name == SHEET_CREDIT_ENTRIES:
                    if (row.target_type is None) != (row.target_uuid is None):
                        cursor.warn(
                            "ambiguous_credit_target",
                            "Ο τύπος στόχου και το UUID στόχου πίστωσης πρέπει να δίνονται μαζί.",
                        )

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
                    _add(SHEET_OIL_PURCHASES, idx, "Οδός Κτηρίου", "unresolved_building_ref", f"Η αγορά πετρελαίου αναφέρεται σε άγνωστο κτήριο '{op.building_address}'.")
            for idx, ot in enumerate(bundle.oil_tank_balances, start=2):
                if ot.building_address not in known_buildings:
                    target_sheet = (
                        SHEET_OIL_SETTLEMENTS
                        if (ot.measurement_type in ("move_out", "move_in", "handover") or ot.apartment_name is not None)
                        else SHEET_OIL_MEASUREMENTS
                    )
                    _add(target_sheet, idx, "Οδός Κτηρίου", "unresolved_building_ref", f"Η εγγραφή πετρελαίου αναφέρεται σε άγνωστο κτήριο '{ot.building_address}'.")

        if has_apartments_sheet and known_apartments:
            for idx, period in enumerate(bundle.occupancy_periods, start=2):
                if (period.building_address, period.apartment_name) not in known_apartments:
                    _add(SHEET_OCCUPANCY_PERIODS, idx, "Διαμέρισμα", "unresolved_apartment_ref",
                         "Η περίοδος κατοίκησης αναφέρεται σε άγνωστο διαμέρισμα.")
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
