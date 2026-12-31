"""Normalized row extractors converting mapped smart-import rows into `WorkbookBundle` records.

Zero database, SQLAlchemy, FastAPI, or Pydantic dependencies.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.importer._cell_parsers import (
    clean_cell_value,
    parse_bool_cell,
    parse_date_cell,
    parse_decimal_cell,
)
from app.importer._smart_synonyms import is_summary_row_label, normalize_text
from app.importer.schema import (
    AllocationShareRow,
    ApartmentRow,
    BuildingRow,
    CarryoverRow,
    ExpenseBillRow,
    ImportWarning,
    LeaseRow,
    OccupancyPeriodRow,
    OilPurchaseRow,
    OilTankBalanceRow,
    OwnerRow,
    PaymentRow,
)

_ZERO = Decimal("0.0000")
_ONE_FX = Decimal("1.000000")
_THIRTY = Decimal("30.0000")
_HUNDRED = Decimal("100.0000")

_MONTH_NAME_TO_INT: dict[str, int] = {
    "ιανουαριος": 1, "ιανουαριου": 1, "ιανουαριο": 1, "ιαν": 1, "january": 1, "jan": 1,
    "φεβρουαριος": 2, "φεβρουαριου": 2, "φεβρουαριο": 2, "φεβ": 2, "february": 2, "feb": 2,
    "μαρτιος": 3, "μαρτιου": 3, "μαρτιο": 3, "μαρ": 3, "march": 3, "mar": 3,
    "απριλιος": 4, "απριλιου": 4, "απριλιο": 4, "απρ": 4, "april": 4, "apr": 4,
    "μαιος": 5, "μαιου": 5, "μαιο": 5, "μαι": 5, "may": 5,
    "ιουνιος": 6, "ιουνιου": 6, "ιουνιο": 6, "ιουν": 6, "june": 6, "jun": 6,
    "ιουλιος": 7, "ιουλιου": 7, "ιουλιο": 7, "ιουλ": 7, "july": 7, "jul": 7,
    "αυγουστος": 8, "αυγουστου": 8, "αυγουστο": 8, "αυγ": 8, "august": 8, "aug": 8,
    "σεπτεμβριος": 9, "σεπτεμβριου": 9, "σεπτεμβριο": 9, "σεπ": 9, "september": 9, "sep": 9, "sept": 9,
    "οκτωβριος": 10, "οκτωβριου": 10, "οκτωβριο": 10, "οκτ": 10, "october": 10, "oct": 10,
    "νοεμβριος": 11, "νοεμβριου": 11, "νοεμβριο": 11, "νοε": 11, "november": 11, "nov": 11,
    "δεκεμβριος": 12, "δεκεμβριου": 12, "δεκεμβριο": 12, "δεκ": 12, "december": 12, "dec": 12,
}

_CATEGORY_ALIASES: dict[str, str] = {
    "γενικο": "general", "γενικα": "general", "general": "general", "common": "general",
    "πετρελαιου": "heating", "πετρελαιο": "heating", "θερμανση": "heating",
    "θερμανσης": "heating", "heating": "heating", "oil": "heating", "fuel": "heating",
    "ανελκυστηρας": "elevator", "ασανσερ": "elevator", "elevator": "elevator", "lift": "elevator",
}

_PAYER_RESP_ALIASES: dict[str, str] = {
    "ενοικος": "tenant", "ενοικιαστης": "tenant", "tenant": "tenant", "renter": "tenant",
    "ιδιοκτητης": "owner", "owner": "owner", "landlord": "owner",
    "κοινο": "shared", "μεικτο": "shared", "shared": "shared", "both": "shared",
}

_COLLECTION_MODE_ALIASES: dict[str, str] = {
    "κοινοχρηστα": "common_charges", "μηνιαια": "common_charges", "μηνιαια κοινοχρηστα": "common_charges",
    "common_charges": "common_charges", "common charges": "common_charges", "monthly": "common_charges",
    "αυτοτελης": "standalone", "αυτοτελες": "standalone", "ανεξαρτητη": "standalone",
    "ειδικη": "standalone", "standalone": "standalone", "separate": "standalone", "direct": "standalone",
}

_ORIGIN_TYPE_ALIASES: dict[str, str] = {
    "χειροκινητη": "manual", "manual": "manual",
    "λογαριασμος": "bill", "bill": "bill",
    "αγορα πετρελαιου": "oil_purchase", "oil_purchase": "oil_purchase",
    "oil_move_in": "oil_move_in",
    "εκκαθαριση προκαταβολης": "advance_settlement", "advance_settlement": "advance_settlement",
    "διορθωση": "correction", "correction": "correction",
    "επαναλαμβανομενη": "recurring", "recurring": "recurring",
}

_BENEFICIARY_TYPE_ALIASES: dict[str, str] = {
    "κτηριο": "building", "κοινοχρηστο": "building", "building": "building",
    "ιδιοκτητης": "unit_owner", "owner": "unit_owner", "unit_owner": "unit_owner",
}

_ALLOCATION_METHOD_ALIASES: dict[str, str] = {
    "submeter": "submeter", "υπομετρητης": "submeter", "μετρητης": "submeter",
    "ωρες": "submeter", "ωρομετρηση": "submeter", "meter": "submeter",
    "per_mill": "per_mill", "χιλιοστα": "per_mill", "mills": "per_mill",
    "equal": "equal", "ισα": "equal", "ισομερης": "equal",
    "sqm": "sqm", "τμ": "sqm", "τετραγωνικα": "sqm",
    "fixed": "fixed", "σταθερο": "fixed",
}

_PAYMENT_TARGET_ALIASES: dict[str, str] = {
    "ενοικιο": "rent", "rent": "rent",
    "κοινοχρηστα": "common_charge_assessment", "utilities": "common_charge_assessment",
    "common charges": "common_charge_assessment", "common_charge_assessment": "common_charge_assessment",
    "πετρελαιο": "oil", "πληρωμη": "oil", "πληρωμη πετρελαιου": "oil", "oil": "oil",
    "προκαταβολη": "oil_buy_in", "προκαταβολη πετρελαιου": "oil_buy_in",
    "advance": "oil_buy_in", "oil_buy_in": "oil_buy_in",
    "αποθεματικο": "reserve_fund", "reserve": "reserve_fund", "reserve_fund": "reserve_fund",
    "ειδικη": "specific_bill", "specific": "specific_bill", "specific_bill": "specific_bill",
    "αρχικο υπολοιπο": "opening_balance", "opening_balance": "opening_balance",
}

_PAYMENT_METHOD_ALIASES: dict[str, str] = {
    "τραπεζα": "bank_transfer", "καταθεση": "bank_transfer", "εμβασμα": "bank_transfer",
    "bank": "bank_transfer", "bank transfer": "bank_transfer", "bank_transfer": "bank_transfer",
    "μετρητα": "cash", "cash": "cash",
    "καρτα": "card", "card": "card",
    "iris": "iris",
    "επιταγη": "check", "check": "check", "cheque": "check",
}

_PAYER_TYPE_ALIASES: dict[str, str] = {
    "ενοικος": "tenant", "ενοικιαστης": "tenant", "tenant": "tenant",
    "συγκατοικος": "co_tenant", "co_tenant": "co_tenant",
    "τριτος": "third_party", "third_party": "third_party",
    "ιδιοκτητης": "owner", "owner": "owner",
}

_GENDER_ALIASES: dict[str, str] = {
    "κυριος": "male", "κ": "male", "mr": "male", "male": "male", "m": "male", "ανδρας": "male",
    "κυρια": "female", "κα": "female", "mrs": "female", "ms": "female", "female": "female", "f": "female", "γυναικα": "female",
    "ουδετερο": "neutral", "neutral": "neutral", "company": "neutral", "εταιρεια": "neutral",
}

_OWNERSHIP_ALIASES: dict[str, str] = {
    "πληρης": "full_ownership", "πληρης κυριοτητα": "full_ownership", "full": "full_ownership", "full_ownership": "full_ownership",
    "ψιλη": "bare_ownership", "ψιλη κυριοτητα": "bare_ownership", "bare": "bare_ownership", "bare_ownership": "bare_ownership",
    "επικαρπια": "usufruct", "usufruct": "usufruct",
}

_OIL_PURCHASE_TOKENS = frozenset({"αγορα", "purchase"})
_OIL_MEASUREMENT_TOKENS = frozenset({"μετρηση", "measurement", "υπολοιπο", "balance"})


def _text_or_none(value: Any) -> str | None:
    cleaned = clean_cell_value(value)
    if cleaned is None:
        return None
    txt = str(cleaned).strip()
    return txt if txt else None


def _is_row_empty_or_summary(row: tuple[Any, ...]) -> bool:
    has_data = False
    for cell in row:
        if clean_cell_value(cell) is not None:
            has_data = True
            break
    if not has_data:
        return True
    for cell in row[:4]:
        cleaned = clean_cell_value(cell)
        if isinstance(cleaned, str) and is_summary_row_label(cleaned):
            return True
    return False


class _SmartRowCursor:
    """Typed cell extractor keyed by canonical field name -> source column index."""

    __slots__ = ("sheet", "row_num", "row", "field_to_idx", "headers", "warnings")

    def __init__(
        self,
        sheet: str,
        row_num: int,
        row: tuple[Any, ...],
        field_to_idx: dict[str, int],
        headers: Sequence[str],
        warnings: list[ImportWarning],
    ) -> None:
        self.sheet = sheet
        self.row_num = row_num
        self.row = row
        self.field_to_idx = field_to_idx
        self.headers = headers
        self.warnings = warnings

    def has(self, field: str) -> bool:
        return field in self.field_to_idx

    def _col_label(self, field: str) -> str:
        idx = self.field_to_idx.get(field)
        if idx is not None and 0 <= idx < len(self.headers) and self.headers[idx]:
            return self.headers[idx]
        return field

    def raw(self, field: str) -> Any:
        idx = self.field_to_idx.get(field)
        return self.row[idx] if (idx is not None and idx < len(self.row)) else None

    def warn(
        self,
        code: str,
        message: str,
        *,
        field: str | None = None,
        severity: str = "error",
    ) -> None:
        col_name = self._col_label(field) if field else None
        self.warnings.append(
            ImportWarning(
                sheet_name=self.sheet,
                row_number=self.row_num,
                column_name=col_name,
                code=code,
                severity=severity,
                message=message,
            )
        )

    def text(self, field: str) -> str | None:
        return _text_or_none(self.raw(field))

    def integer(self, field: str) -> int | None:
        cleaned = clean_cell_value(self.raw(field))
        if cleaned is None:
            return None
        if isinstance(cleaned, bool):
            self.warn("invalid_int", f"Αναμενόταν ακέραιος στο πεδίο '{field}'.", field=field)
            return None
        try:
            dec = parse_decimal_cell(cleaned)
            if dec is None:
                return None
            if dec != dec.to_integral_value():
                raise ValueError("non-integer")
            return int(dec)
        except ValueError:
            self.warn("invalid_int", f"Μη έγκυρος ακέραιος '{cleaned}' στο πεδίο '{field}'.", field=field)
            return None

    def month_int(self, field: str) -> int | None:
        cleaned = clean_cell_value(self.raw(field))
        if cleaned is None:
            return None
        if isinstance(cleaned, str):
            norm = normalize_text(cleaned)
            if norm in _MONTH_NAME_TO_INT:
                return _MONTH_NAME_TO_INT[norm]
        val = self.integer(field)
        if val is not None and not (1 <= val <= 12):
            self.warn("invalid_month", f"Μη έγκυρος μήνας '{val}' (αναμενόταν 1..12).", field=field)
            return None
        return val

    def dec(self, field: str, default: Decimal | None = None) -> Decimal | None:
        val = self.raw(field)
        try:
            return parse_decimal_cell(val, default=default)
        except ValueError:
            self.warn("invalid_decimal", f"Μη έγκυρος δεκαδικός '{val}' στο πεδίο '{field}'.", field=field)
            return default

    def dt_date(self, field: str) -> date | None:
        val = self.raw(field)
        try:
            return parse_date_cell(val, default=None)
        except ValueError:
            self.warn("invalid_date", f"Μη έγκυρη ημερομηνία '{val}' στο πεδίο '{field}'.", field=field)
            return None

    def dt_utc(self, field: str) -> datetime | None:
        cleaned = clean_cell_value(self.raw(field))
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
        parsed_date = self.dt_date(field)
        if parsed_date is not None:
            return datetime(parsed_date.year, parsed_date.month, parsed_date.day, tzinfo=timezone.utc)
        return None

    def flag(self, field: str, default: bool | None = None) -> bool | None:
        cleaned = clean_cell_value(self.raw(field))
        if cleaned is None:
            return default
        if isinstance(cleaned, str):
            norm = normalize_text(cleaned)
            if norm in ("α", "ανοιχτο", "open", "ενεργο", "active"):
                return True
            if norm in ("κ", "κλειστο", "closed", "ανενεργο", "inactive"):
                return False
        try:
            return parse_bool_cell(cleaned, default=default)
        except ValueError:
            self.warn("invalid_bool", f"Μη έγκυρη λογική τιμή '{cleaned}' στο πεδίο '{field}'.", field=field)
            return default

    def json_dict(self, field: str) -> dict[str, Any]:
        text = self.text(field)
        if text is None:
            return {}
        if text.startswith("'"):
            text = text[1:]
        try:
            parsed = json.loads(text)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            self.warn("invalid_json", f"Μη έγκυρο JSON στο πεδίο '{field}' — αγνοήθηκε.", field=field, severity="warning")
            return {}


class _MissingBuildingTracker:
    __slots__ = ("emitted",)

    def __init__(self) -> None:
        self.emitted = False

    def resolve(
        self,
        c: _SmartRowCursor,
        fallback_building: str | None,
        warnings: list[ImportWarning],
        *,
        field: str = "building_address",
    ) -> str:
        explicit = c.text(field)
        if explicit:
            return explicit
        if fallback_building:
            return fallback_building
        if not self.emitted:
            self.emitted = True
            warnings.append(
                ImportWarning(
                    sheet_name=c.sheet,
                    code="missing_building_address",
                    severity="warning",
                    message=(
                        f"Το φύλλο '{c.sheet}' δεν περιέχει στήλη κτηρίου/οδού. "
                        "Επιλέξτε κτήριο-στόχο κατά την επιβεβαίωση."
                    ),
                )
            )
        return ""


def _iter_smart_cursors(
    sheet_name: str,
    rows: tuple[tuple[Any, ...], ...],
    data_start_row: int,
    field_to_idx: dict[str, int],
    headers: Sequence[str],
    warnings: list[ImportWarning],
):
    for r_num, row in enumerate(rows[data_start_row:], start=data_start_row + 1):
        if _is_row_empty_or_summary(row):
            continue
        yield _SmartRowCursor(sheet_name, r_num, row, field_to_idx, headers, warnings)


def extract_buildings(
    sheet_name: str,
    rows: tuple[tuple[Any, ...], ...],
    data_start_row: int,
    field_to_idx: dict[str, int],
    headers: Sequence[str],
    warnings: list[ImportWarning],
) -> list[BuildingRow]:
    """Extract `BuildingRow` records from a mapped smart worksheet."""
    result: list[BuildingRow] = []
    for c in _iter_smart_cursors(sheet_name, rows, data_start_row, field_to_idx, headers, warnings):
        name, addr = c.text("name"), c.text("address")
        if not name and not addr:
            continue
        resolved_name = name or addr or ""
        result.append(
            BuildingRow(
                name=resolved_name,
                address=addr or resolved_name,
                city=c.text("city") or "",
                country_code=(c.text("country_code") or "GR").upper(),
                base_currency=(c.text("base_currency") or "EUR").upper(),
                billing_model=c.text("billing_model") or "monthly_actual",
                rent_period_type=c.text("rent_period_type") or "calendar_month",
                includes_utilities=bool(c.flag("includes_utilities", True)),
                has_oil_tank=c.flag("has_oil_tank", None),
                initial_reserve_fund=c.dec("initial_reserve_fund", _ZERO) or _ZERO,
                oil_tank_length_cm=c.dec("oil_tank_length_cm"),
                oil_tank_width_cm=c.dec("oil_tank_width_cm"),
                oil_tank_height_cm=c.dec("oil_tank_height_cm"),
                oil_cm_to_liters=c.dec("oil_cm_to_liters"),
                beneficiary_name=c.text("beneficiary_name"),
                iban_masked=c.text("iban_masked"),
                is_active=bool(c.flag("is_active", True)),
                public_uuid=c.text("public_uuid"),
            )
        )
    return result


def extract_apartments_and_owners(
    sheet_name: str,
    rows: tuple[tuple[Any, ...], ...],
    data_start_row: int,
    field_to_idx: dict[str, int],
    headers: Sequence[str],
    fallback_building: str | None,
    warnings: list[ImportWarning],
) -> tuple[list[ApartmentRow], list[OwnerRow]]:
    """Extract `ApartmentRow` and `OwnerRow` records from a mapped smart worksheet."""
    apartments: list[ApartmentRow] = []
    owners: list[OwnerRow] = []
    seen_apts: set[tuple[str, str]] = set()
    tracker = _MissingBuildingTracker()

    for c in _iter_smart_cursors(sheet_name, rows, data_start_row, field_to_idx, headers, warnings):
        apt_name = c.text("name")
        if not apt_name:
            continue
        b_addr = tracker.resolve(c, fallback_building, warnings)
        apt_key = (b_addr, apt_name)
        if apt_key not in seen_apts:
            seen_apts.add(apt_key)
            occ = c.integer("occupant_count")
            apartments.append(
                ApartmentRow(
                    building_address=b_addr,
                    name=apt_name,
                    floor=c.text("floor"),
                    sqm=c.dec("sqm"),
                    unit_mode=c.text("unit_mode") or "long_term",
                    occupant_count=1 if occ is None else occ,
                    str_night_cap=c.integer("str_night_cap"),
                    str_license_number=c.text("str_license_number"),
                    ical_import_url=c.text("ical_import_url"),
                    property_identifiers=c.json_dict("property_identifiers"),
                    is_active=bool(c.flag("is_active", True)),
                    public_uuid=c.text("public_uuid"),
                )
            )
        owner_name = c.text("owner_name")
        if owner_name:
            share_pct = c.dec("ownership_share_pct", _HUNDRED)
            own_type_raw = normalize_text(c.text("ownership_type") or "")
            owners.append(
                OwnerRow(
                    building_address=b_addr,
                    apartment_name=apt_name,
                    owner_name=owner_name,
                    ownership_share_pct=_HUNDRED if share_pct is None else share_pct,
                    ownership_type=_OWNERSHIP_ALIASES.get(own_type_raw, c.text("ownership_type") or "full_ownership"),
                    valid_from=c.dt_date("valid_from"),
                    valid_to=c.dt_date("valid_to"),
                    acquisition_reason=c.text("acquisition_reason") or "initial",
                    deed_reference=c.text("deed_reference"),
                    preferred_currency=c.text("preferred_currency"),
                    payout_iban_masked=c.text("payout_iban_masked"),
                    is_active=bool(c.flag("owner_is_active", True)),
                    public_uuid=c.text("owner_public_uuid"),
                )
            )
    return apartments, owners


def extract_allocation_shares(
    sheet_name: str,
    rows: tuple[tuple[Any, ...], ...],
    data_start_row: int,
    field_to_idx: dict[str, int],
    headers: Sequence[str],
    fallback_building: str | None,
    warnings: list[ImportWarning],
) -> list[AllocationShareRow]:
    """Extract `AllocationShareRow` records from a mapped smart worksheet."""
    result: list[AllocationShareRow] = []
    tracker = _MissingBuildingTracker()
    for c in _iter_smart_cursors(sheet_name, rows, data_start_row, field_to_idx, headers, warnings):
        apt_name = c.text("apartment_name")
        share_val = c.dec("share_value")
        if not apt_name or share_val is None:
            continue
        b_addr = tracker.resolve(c, fallback_building, warnings)
        prof_name = c.text("profile_name") or sheet_name
        closed_pct = c.dec("closed_unit_owner_pct", _THIRTY)
        raw_method = normalize_text(c.text("allocation_method") or "")
        alloc_method = _ALLOCATION_METHOD_ALIASES.get(raw_method, c.text("allocation_method") or "per_mill")
        raw_coll = normalize_text(c.text("default_collection_mode") or "")
        default_coll = _COLLECTION_MODE_ALIASES.get(raw_coll, "common_charges") if raw_coll else "common_charges"
        if raw_coll and raw_coll not in _COLLECTION_MODE_ALIASES:
            c.warn("invalid_collection_mode", f"Άγνωστος τρόπος είσπραξης '{raw_coll}'.", field="default_collection_mode")
        result.append(
            AllocationShareRow(
                building_address=b_addr,
                profile_name=prof_name,
                apartment_name=apt_name,
                share_value=share_val,
                profile_code=c.text("profile_code") or "custom",
                allocation_method=alloc_method,
                closed_unit_owner_pct=_THIRTY if closed_pct is None else closed_pct,
                is_default=bool(c.flag("is_default", False)),
                profile_public_uuid=c.text("profile_public_uuid"),
                default_collection_mode=default_coll,
                submeter_uuid=c.text("submeter_uuid"),
                submeter_label=c.text("submeter_label"),
                initial_reading=c.dec("initial_reading"),
            )
        )
    return result


def extract_leases(
    sheet_name: str,
    rows: tuple[tuple[Any, ...], ...],
    data_start_row: int,
    field_to_idx: dict[str, int],
    headers: Sequence[str],
    fallback_building: str | None,
    warnings: list[ImportWarning],
) -> list[LeaseRow]:
    """Extract `LeaseRow` records from a mapped smart worksheet."""
    result: list[LeaseRow] = []
    tracker = _MissingBuildingTracker()
    for c in _iter_smart_cursors(sheet_name, rows, data_start_row, field_to_idx, headers, warnings):
        apt_name, tenant = c.text("apartment_name"), c.text("tenant_name")
        start_date = c.dt_date("start_date")
        if not apt_name or not tenant:
            continue
        if start_date is None:
            c.warn("missing_required_key", "Λείπει η ημερομηνία έναρξης μισθωτηρίου.", field="start_date")
            continue
        end_date = c.dt_date("end_date")
        if end_date is not None and end_date < start_date:
            c.warn("invalid_date_range", "Η ημερομηνία λήξης προηγείται της έναρξης.", field="end_date")
            continue
        b_addr = tracker.resolve(c, fallback_building, warnings)
        gender_raw = normalize_text(c.text("salutation_gender") or "")
        salutation = _GENDER_ALIASES.get(gender_raw) if gender_raw else None
        result.append(
            LeaseRow(
                building_address=b_addr,
                apartment_name=apt_name,
                tenant_name=tenant,
                start_date=start_date,
                end_date=end_date,
                monthly_rent=c.dec("monthly_rent", _ZERO) or _ZERO,
                currency=(c.text("currency") or "EUR").upper(),
                opening_balance=c.dec("opening_balance", _ZERO) or _ZERO,
                deposit_amount=c.dec("deposit_amount", _ZERO) or _ZERO,
                salutation_gender=salutation,
                extra_doorbell_name=c.text("extra_doorbell_name"),
                is_owner_occupied=bool(c.flag("is_owner_occupied", False)),
                is_active=bool(c.flag("is_active", True)),
                notes=c.text("notes"),
                public_uuid=c.text("public_uuid"),
            )
        )
    return result


def derive_occupancy_from_leases(
    leases: Sequence[LeaseRow],
    *,
    as_of: date | None = None,
) -> tuple[OccupancyPeriodRow, ...]:
    """Derive non-overlapping apartment occupancy periods from lease rows.

    Includes historical dated lease intervals so billing recalculation for past
    months resolves occupancy accurately (e.g. ``credit_offset`` matching).
    When the latest lease has an ``end_date`` in the past, no open-ended period
    is emitted, so the apartment resolves as vacant (``Κ``) after that date.
    Explicitly inactive open-ended leases (``end_date is None and not is_active``)
    are skipped so they do not keep an apartment occupied indefinitely.
    """
    _ = as_of
    grouped: dict[tuple[str, str], list[LeaseRow]] = {}
    for lease in leases:
        grouped.setdefault((lease.building_address, lease.apartment_name), []).append(lease)

    periods: list[OccupancyPeriodRow] = []
    for apt_leases in grouped.values():
        ordered = sorted(
            (ls for ls in apt_leases if not (ls.end_date is None and not ls.is_active)),
            key=lambda ls: (ls.start_date, ls.end_date is None, ls.end_date or date.min),
        )
        for idx, current in enumerate(ordered):
            valid_to = current.end_date
            if idx + 1 < len(ordered):
                next_start = ordered[idx + 1].start_date
                if valid_to is None or valid_to >= next_start:
                    valid_to = next_start - timedelta(days=1)
                    if valid_to < current.start_date:
                        continue
            periods.append(
                OccupancyPeriodRow(
                    building_address=current.building_address,
                    apartment_name=current.apartment_name,
                    valid_from=current.start_date,
                    valid_to=valid_to,
                    status="owner_occupied" if current.is_owner_occupied else "occupied",
                    occupant_display_name=current.tenant_name,
                    notes=current.notes,
                )
            )
    return tuple(periods)


def extract_expense_bills(
    sheet_name: str,
    rows: tuple[tuple[Any, ...], ...],
    data_start_row: int,
    field_to_idx: dict[str, int],
    headers: Sequence[str],
    fallback_building: str | None,
    warnings: list[ImportWarning],
) -> list[ExpenseBillRow]:
    """Extract `ExpenseBillRow` records from a mapped smart worksheet."""
    result: list[ExpenseBillRow] = []
    tracker = _MissingBuildingTracker()
    for c in _iter_smart_cursors(sheet_name, rows, data_start_row, field_to_idx, headers, warnings):
        title = c.text("title")
        bill_date = c.dt_date("bill_date")
        due_date = c.dt_date("due_date")
        b_year = c.integer("billing_year")
        b_month = c.month_int("billing_month")
        if b_year is None and bill_date is not None:
            b_year = bill_date.year
        elif b_year is None and due_date is not None:
            b_year = due_date.year
        if b_month is None and bill_date is not None:
            b_month = bill_date.month
        elif b_month is None and due_date is not None:
            b_month = due_date.month

        fx_rate = c.dec("exchange_rate_to_base", _ONE_FX) or _ONE_FX
        amount_orig = c.dec("amount_original")
        amount_base = c.dec("amount_base")
        if amount_base is None and amount_orig is not None:
            amount_base = (amount_orig * fx_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        if not title or b_year is None or b_month is None or amount_base is None:
            if any(v is not None for v in (title, amount_base, bill_date)):
                c.warn(
                    "missing_required_key",
                    "Λείπει υποχρεωτικό πεδίο δαπάνης (Τίτλος/Έτος/Μήνας/Ποσό).",
                )
            continue

        b_addr = tracker.resolve(c, fallback_building, warnings)
        apt_name = c.text("apartment_name")
        prof_name = c.text("allocation_profile_name")
        apt_uuid = c.text("apartment_uuid")
        prof_uuid = c.text("allocation_profile_uuid")
        if (apt_name or apt_uuid) and (prof_name or prof_uuid):
            c.warn(
                "dual_distribution_target",
                "Η δαπάνη δεν μπορεί να έχει ταυτόχρονα προφίλ κατανομής και συγκεκριμένο διαμέρισμα.",
            )
            continue

        cat_raw = normalize_text(c.text("category") or "")
        category = _CATEGORY_ALIASES.get(cat_raw, "general" if not cat_raw else cat_raw)
        resp_raw = normalize_text(c.text("payer_responsibility") or "")
        responsibility = _PAYER_RESP_ALIASES.get(resp_raw, "tenant")

        coll_raw = normalize_text(c.text("collection_mode") or "")
        collection_mode: str | None = None
        if coll_raw:
            if coll_raw not in _COLLECTION_MODE_ALIASES:
                c.warn("invalid_collection_mode", f"Άγνωστος τρόπος είσπραξης '{coll_raw}'.", field="collection_mode")
                continue
            collection_mode = _COLLECTION_MODE_ALIASES[coll_raw]
        elif c.has("include_in_monthly_sheet"):
            inc_flag = c.flag("include_in_monthly_sheet")
            if inc_flag is not None:
                collection_mode = "common_charges" if inc_flag else "standalone"

        origin_raw = normalize_text(c.text("origin_type") or "")
        origin_type = _ORIGIN_TYPE_ALIASES.get(origin_raw, "manual") if origin_raw else "manual"
        ben_raw = normalize_text(c.text("beneficiary_type") or "")
        beneficiary_type = _BENEFICIARY_TYPE_ALIASES.get(ben_raw, "building") if ben_raw else "building"
        ben_owner_uuid = c.text("beneficiary_unit_owner_uuid")
        if beneficiary_type == "building" and ben_owner_uuid is not None:
            c.warn(
                "ambiguous_beneficiary",
                "Ο δικαιούχος κτηρίου δεν μπορεί να συνοδεύεται από UUID ιδιοκτήτη.",
                field="beneficiary_unit_owner_uuid",
            )
            continue

        include_flag = (
            collection_mode == "common_charges"
            if collection_mode is not None
            else bool(c.flag("include_in_monthly_sheet", True))
        )

        result.append(
            ExpenseBillRow(
                building_address=b_addr,
                title=title,
                billing_year=b_year,
                billing_month=b_month,
                amount_base=amount_base,
                apartment_name=apt_name,
                allocation_profile_name=prof_name,
                category=category,
                payer_responsibility=responsibility,
                include_in_monthly_sheet=include_flag,
                track_settlement=bool(c.flag("track_settlement", False)),
                bill_date=bill_date,
                due_date=due_date,
                reminder_start_date=c.dt_date("reminder_start_date"),
                provider_name=c.text("provider_name"),
                provider_paid_date=c.dt_date("provider_paid_date"),
                currency_original=(c.text("currency_original") or "EUR").upper(),
                amount_original=amount_orig,
                exchange_rate_to_base=fx_rate,
                base_currency=(c.text("base_currency") or "EUR").upper(),
                notes=c.text("notes"),
                public_uuid=c.text("public_uuid"),
                origin_type=origin_type,
                collection_mode=collection_mode,
                status=c.text("status") or "issued",
                silo=c.text("silo") or "building",
                beneficiary_type=beneficiary_type,
                beneficiary_unit_owner_uuid=ben_owner_uuid,
                allocation_profile_uuid=prof_uuid,
                apartment_uuid=apt_uuid,
            )
        )
    return result


def extract_payments(
    sheet_name: str,
    rows: tuple[tuple[Any, ...], ...],
    data_start_row: int,
    field_to_idx: dict[str, int],
    headers: Sequence[str],
    fallback_building: str | None,
    warnings: list[ImportWarning],
) -> list[PaymentRow]:
    """Extract single or dual-column (`rent` + `utilities`) `PaymentRow` records."""
    result: list[PaymentRow] = []
    tracker = _MissingBuildingTracker()
    is_oil_sheet = "πετρελ" in normalize_text(sheet_name) or "oil" in normalize_text(sheet_name)
    is_dual = any(f in field_to_idx for f in ("rent_amount", "rent_payment_date", "utilities_amount", "utilities_payment_date"))

    for c in _iter_smart_cursors(sheet_name, rows, data_start_row, field_to_idx, headers, warnings):
        apt_name = c.text("apartment_name")
        if not apt_name:
            continue
        b_addr = tracker.resolve(c, fallback_building, warnings)
        b_year = c.integer("billing_year")
        b_month = c.month_int("billing_month")
        payer_name = c.text("payer_name")
        payer_type = _PAYER_TYPE_ALIASES.get(normalize_text(c.text("payer_type") or ""), "tenant")
        pmt_method = _PAYMENT_METHOD_ALIASES.get(normalize_text(c.text("payment_method") or ""), "bank_transfer")
        ref_purchase = c.dt_date("reference_purchase_date")
        fx_rate = c.dec("exchange_rate_to_base", _ONE_FX) or _ONE_FX
        curr_orig = (c.text("currency_original") or "EUR").upper()
        curr_base = (c.text("base_currency") or "EUR").upper()
        withholding = c.dec("withholding_tax_amount", _ZERO) or _ZERO
        verif = c.text("verification_status") or "verified"
        ref_code = c.text("reference_code")
        receipt_printed = bool(c.flag("receipt_printed", False))
        notes = c.text("notes")
        pub_uuid = c.text("public_uuid")

        if is_dual:
            rent_amt = c.dec("rent_amount")
            rent_dt = c.dt_date("rent_payment_date") or c.dt_date("payment_date")
            if rent_amt is not None and rent_amt != _ZERO:
                if rent_dt is None:
                    c.warn("missing_required_key", "Λείπει η ημερομηνία πληρωμής ενοικίου.", field="rent_payment_date")
                else:
                    result.append(
                        PaymentRow(
                            building_address=b_addr,
                            apartment_name=apt_name,
                            payment_date=rent_dt,
                            amount_base=rent_amt,
                            payer_name=payer_name,
                            payer_type=payer_type,
                            payment_method=pmt_method,
                            target_type="rent",
                            billing_year=b_year,
                            billing_month=b_month,
                            reference_purchase_date=ref_purchase,
                            currency_original=curr_orig,
                            exchange_rate_to_base=fx_rate,
                            base_currency=curr_base,
                            withholding_tax_amount=withholding,
                            verification_status=verif,
                            reference_code=ref_code,
                            receipt_printed=receipt_printed,
                            notes=notes,
                        )
                    )

            util_amt = c.dec("utilities_amount")
            util_dt = c.dt_date("utilities_payment_date") or c.dt_date("payment_date")
            if util_amt is not None and util_amt != _ZERO:
                if util_dt is None:
                    c.warn("missing_required_key", "Λείπει η ημερομηνία πληρωμής κοινοχρήστων.", field="utilities_payment_date")
                else:
                    result.append(
                        PaymentRow(
                            building_address=b_addr,
                            apartment_name=apt_name,
                            payment_date=util_dt,
                            amount_base=util_amt,
                            payer_name=payer_name,
                            payer_type=payer_type,
                            payment_method=pmt_method,
                            target_type="common_charge_assessment",
                            billing_year=b_year,
                            billing_month=b_month,
                            reference_purchase_date=ref_purchase,
                            currency_original=curr_orig,
                            exchange_rate_to_base=fx_rate,
                            base_currency=curr_base,
                            withholding_tax_amount=withholding,
                            verification_status=verif,
                            reference_code=ref_code,
                            receipt_printed=receipt_printed,
                            notes=notes,
                        )
                    )
            continue

        pmt_date = c.dt_date("payment_date")
        amount_orig = c.dec("amount_original")
        amount_base = c.dec("amount_base")
        if amount_base is None and amount_orig is not None:
            amount_base = (amount_orig * fx_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        if pmt_date is None and amount_base is None:
            continue
        if pmt_date is None or amount_base is None:
            c.warn("missing_required_key", "Λείπει ημερομηνία ή ποσό πληρωμής.")
            continue

        target_raw = normalize_text(c.text("target_type") or "")
        if target_raw in _PAYMENT_TARGET_ALIASES:
            target_type = _PAYMENT_TARGET_ALIASES[target_raw]
            if target_type == "oil" and is_oil_sheet and ref_purchase is None and target_raw == "προκαταβολη":
                target_type = "oil_buy_in"
        elif is_oil_sheet:
            target_type = "oil_buy_in" if ref_purchase is None else "oil"
        else:
            target_type = "common_charge_assessment"

        alloc_target_uuid = c.text("allocation_target_uuid")
        exp_alloc_uuid = c.text("expense_allocation_uuid")
        if alloc_target_uuid and exp_alloc_uuid and alloc_target_uuid != exp_alloc_uuid:
            c.warn(
                "dual_payment_target",
                "Η πληρωμή δεν μπορεί να έχει διαφορετικούς στόχους UUID.",
                field="expense_allocation_uuid",
            )
            continue
        ben_raw = normalize_text(c.text("beneficiary_type") or "")
        ben_type = _BENEFICIARY_TYPE_ALIASES.get(ben_raw) if ben_raw else None
        ben_owner_uuid = c.text("beneficiary_unit_owner_uuid")
        if ben_type == "building" and ben_owner_uuid is not None:
            c.warn(
                "ambiguous_beneficiary",
                "Ο δικαιούχος κτηρίου δεν μπορεί να συνοδεύεται από UUID ιδιοκτήτη.",
                field="beneficiary_unit_owner_uuid",
            )
            continue

        result.append(
            PaymentRow(
                building_address=b_addr,
                apartment_name=apt_name,
                payment_date=pmt_date,
                amount_base=amount_base,
                payer_name=payer_name,
                payer_type=payer_type,
                payment_method=pmt_method,
                target_type=target_type,
                billing_year=b_year,
                billing_month=b_month,
                reference_purchase_date=ref_purchase,
                currency_original=curr_orig,
                amount_original=amount_orig,
                exchange_rate_to_base=fx_rate,
                base_currency=curr_base,
                withholding_tax_amount=withholding,
                verification_status=verif,
                reference_code=ref_code,
                receipt_printed=receipt_printed,
                notes=notes,
                public_uuid=pub_uuid,
                allocation_target_uuid=alloc_target_uuid,
                expense_allocation_uuid=exp_alloc_uuid,
                beneficiary_type=ben_type,
                beneficiary_unit_owner_uuid=ben_owner_uuid,
            )
        )
    return result


def extract_carryovers(
    sheet_name: str,
    rows: tuple[tuple[Any, ...], ...],
    data_start_row: int,
    field_to_idx: dict[str, int],
    headers: Sequence[str],
    fallback_building: str | None,
    warnings: list[ImportWarning],
) -> list[CarryoverRow]:
    """Extract `CarryoverRow` records from a mapped smart worksheet."""
    result: list[CarryoverRow] = []
    tracker = _MissingBuildingTracker()
    for c in _iter_smart_cursors(sheet_name, rows, data_start_row, field_to_idx, headers, warnings):
        apt_name = c.text("apartment_name")
        issued_date = c.dt_date("issued_date")
        b_year = c.integer("billing_year") or (issued_date.year if issued_date else None)
        b_month = c.month_int("billing_month") or (issued_date.month if issued_date else None)
        balance = c.dec("carryover_balance", _ZERO)
        if not apt_name or b_year is None or b_month is None:
            continue
        b_addr = tracker.resolve(c, fallback_building, warnings)
        result.append(
            CarryoverRow(
                building_address=b_addr,
                apartment_name=apt_name,
                billing_year=b_year,
                billing_month=b_month,
                tenant_name=c.text("tenant_name") or "",
                carryover_balance=_ZERO if balance is None else balance,
                issued_date=issued_date,
                notes=c.text("notes"),
                public_uuid=c.text("public_uuid"),
            )
        )
    return result


def extract_oil(
    sheet_name: str,
    rows: tuple[tuple[Any, ...], ...],
    data_start_row: int,
    field_to_idx: dict[str, int],
    headers: Sequence[str],
    fallback_building: str | None,
    warnings: list[ImportWarning],
) -> tuple[list[OilPurchaseRow], list[OilTankBalanceRow]]:
    """Extract `OilPurchaseRow` and `OilTankBalanceRow` records from a smart worksheet."""
    purchases: list[OilPurchaseRow] = []
    balances: list[OilTankBalanceRow] = []
    tracker = _MissingBuildingTracker()
    sheet_norm = normalize_text(sheet_name)
    default_is_measurement = (
        "level_cm" in field_to_idx
        or "measurement_type" in field_to_idx
        or "υπολοιπο" in sheet_norm
        or "balance" in sheet_norm
        or "tank" in sheet_norm
    )

    for c in _iter_smart_cursors(sheet_name, rows, data_start_row, field_to_idx, headers, warnings):
        rec_raw = normalize_text(c.text("record_type") or "")
        is_measurement = (
            rec_raw in _OIL_MEASUREMENT_TOKENS
            if rec_raw
            else default_is_measurement
        )
        if rec_raw and rec_raw not in _OIL_PURCHASE_TOKENS and rec_raw not in _OIL_MEASUREMENT_TOKENS:
            c.warn("invalid_oil_type", f"Άγνωστος τύπος εγγραφής πετρελαίου '{rec_raw}'.", field="record_type")
            continue

        b_addr = tracker.resolve(c, fallback_building, warnings)
        if not is_measurement:
            p_date = c.dt_date("measured_at")
            liters = c.dec("liters")
            ppl = c.dec("price_per_liter")
            total = c.dec("total_cost")
            if liters is not None and ppl is not None and total is None:
                total = (liters * ppl).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            elif liters is not None and total is not None and ppl is None and liters > _ZERO:
                ppl = (total / liters).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            elif ppl is not None and total is not None and liters is None and ppl > _ZERO:
                liters = (total / ppl).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

            if p_date is None or liters is None or ppl is None or total is None:
                if any(v is not None for v in (p_date, liters, ppl, total)):
                    c.warn("missing_required_key", "Λείπουν υποχρεωτικά πεδία αγοράς πετρελαίου.")
                continue
            purchases.append(
                OilPurchaseRow(
                    building_address=b_addr,
                    purchase_date=p_date,
                    liters=liters,
                    price_per_liter=ppl,
                    total_cost=total,
                    supplier_name=c.text("supplier_name"),
                    invoice_number=c.text("invoice_number"),
                    billing_year=c.integer("billing_year"),
                    billing_month=c.month_int("billing_month"),
                    remaining_liters=c.dec("remaining_liters"),
                    provider_paid_date=c.dt_date("provider_paid_date"),
                    notes=c.text("notes"),
                    public_uuid=c.text("public_uuid"),
                )
            )
        else:
            measured_at = c.dt_utc("measured_at")
            if measured_at is None:
                continue
            balances.append(
                OilTankBalanceRow(
                    building_address=b_addr,
                    measured_at=measured_at,
                    level_cm=c.dec("level_cm"),
                    liters=c.dec("liters", _ZERO) or _ZERO,
                    unit_price=c.dec("price_per_liter"),
                    estimated_value=c.dec("total_cost", _ZERO) or _ZERO,
                    measurement_type=c.text("measurement_type") or "periodic",
                    apartment_name=c.text("apartment_name"),
                    tenant_name=c.text("tenant_name"),
                    reference_purchase_date=c.dt_date("reference_purchase_date"),
                    settled_date=c.dt_date("settled_date"),
                    notes=c.text("notes"),
                    public_uuid=c.text("public_uuid"),
                )
            )
    return purchases, balances
