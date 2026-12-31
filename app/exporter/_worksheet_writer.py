"""Declarative column specifications and styled openpyxl worksheet writer for canonical `.xlsx`."""

from __future__ import annotations

import json
from dataclasses import dataclass, fields, replace
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, get_args, get_type_hints

from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet

from app.engines._common import currency_minor_units
from app.exporter._styles import WorkbookStyles, hex_to_openpyxl_rgb
from app.importer.schema import (
    FINANCE_LEDGER_SHEETS,
    TYPED_LEDGER_SHEETS,
    SHEET_ALLOCATION_PROFILES,
    SHEET_APARTMENTS_OWNERS,
    SHEET_BUILDINGS,
    SHEET_CARRYOVERS,
    SHEET_EXPENSE_BILLS,
    SHEET_HEADERS_EL,
    SHEET_HEADERS_EN,
    SHEET_LEASES,
    SHEET_OCCUPANCY_PERIODS,
    SHEET_OIL_MEASUREMENTS,
    SHEET_OIL_PURCHASES,
    SHEET_OIL_SETTLEMENTS,
    SHEET_PAYMENTS,
    SHEET_TITLES_EN,
    OwnerRow,
    WorkbookBundle,
)

FORMULA_INJECTION_PREFIXES: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r")
_FORMULA_LEAD_CHARS: tuple[str, ...] = ("=", "+", "-", "@")
_BOOL_DROPDOWN_EL = "Ναι,Όχι"
_BOOL_DROPDOWN_EN = "Yes,No"
_BOOL_DROPDOWN = _BOOL_DROPDOWN_EL

def resolve_sheet_title(canonical_sheet: str, lang: str = "el") -> str:
    """Return the localized worksheet tab title for `canonical_sheet`."""
    if lang == "en":
        return SHEET_TITLES_EN.get(canonical_sheet, canonical_sheet)
    return canonical_sheet


def resolve_sheet_columns(canonical_sheet: str, lang: str = "el") -> tuple[ColSpec, ...]:
    """Return `ColSpec` tuple with headers and dropdowns localized to `lang`."""
    base_cols = SHEET_COLUMNS[canonical_sheet]
    if lang != "en":
        return base_cols
    en_headers = SHEET_HEADERS_EN.get(canonical_sheet)
    if not en_headers:
        return base_cols
    resolved: list[ColSpec] = []
    for idx, col in enumerate(base_cols):
        header = en_headers[idx] if idx < len(en_headers) else col.header
        dropdown = col.dropdown
        if dropdown == _BOOL_DROPDOWN_EL:
            dropdown = _BOOL_DROPDOWN_EN
        resolved.append(replace(col, header=header, dropdown=dropdown))

    return tuple(resolved)


def sanitize_formula_cell(value: Any) -> Any:
    """Neutralize spreadsheet formula injection (`=`, `+`, `-`, `@`, `\\t`, `\\r`) on strings."""
    if not isinstance(value, str):
        return value
    if value == "":
        return None
    if value.startswith(FORMULA_INJECTION_PREFIXES) or value.lstrip(" ").startswith(_FORMULA_LEAD_CHARS):
        return f"'{value}"
    return value


@dataclass(frozen=True, slots=True)
class ColSpec:
    """Declarative column metadata for formatting and Excel DataValidation."""

    header: str
    fmt: str = "text"
    dropdown: str | None = None
    currency_index: int | None = None
    split_type_index: int | None = None


SHEET_COLUMNS: dict[str, tuple[ColSpec, ...]] = {
    SHEET_BUILDINGS: (
        ColSpec("Όνομα Κτηρίου"),
        ColSpec("Οδός"),
        ColSpec("Πόλη"),
        ColSpec("Χώρα"),
        ColSpec("Βασικό Νόμισμα"),
        ColSpec("Μοντέλο Χρέωσης", dropdown="monthly_actual,annual_budget_advance"),
        ColSpec("Δεξαμενή Πετρελαίου", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("Αρχικό Αποθεματικό", fmt="money"),
        ColSpec("Μήκος Δεξαμενής (cm)", fmt="decimal4"),
        ColSpec("Πλάτος Δεξαμενής (cm)", fmt="decimal4"),
        ColSpec("Ύψος Δεξαμενής (cm)", fmt="decimal4"),
        ColSpec("Ενεργό", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("UUID Κτηρίου"),
        ColSpec("Συντελεστής (L/cm)", fmt="decimal4"),
        ColSpec("Τύπος Περιόδου Ενοικίου", dropdown="calendar_month,mid_month_15"),
        ColSpec("Περιλαμβάνει Κοινόχρηστα", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("Πολιτική Διόρθωσης μετά την Έκδοση", dropdown="reissue,carryover_adjustment"),
    ),
    SHEET_APARTMENTS_OWNERS: (
        ColSpec("Οδός Κτηρίου"),
        ColSpec("Διαμέρισμα"),
        ColSpec("Όροφος"),
        ColSpec("Τ.Μ.", fmt="money"),
        ColSpec("Τύπος Μονάδας", dropdown="long_term,short_term,hybrid"),
        ColSpec("Ένοικοι (Άτομα)", fmt="int"),
        ColSpec("Όριο Διανυκτερεύσεων STR", fmt="int"),
        ColSpec("Αριθμός Μητρώου ΑΜΑ/STR"),
        ColSpec("iCal URL"),
        ColSpec("Κωδικοί Ακινήτου (JSON)", fmt="json"),
        ColSpec("Ενεργό Διαμέρισμα", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("UUID Διαμερίσματος"),
        ColSpec("Ιδιοκτήτης"),
        ColSpec("Ποσοστό Κυριότητας (%)", fmt="decimal4"),
        ColSpec("Τύπος Κυριότητας", dropdown="full_ownership,bare_ownership,usufruct"),
        ColSpec("Ισχύς Από", fmt="date"),
        ColSpec("Ισχύς Έως", fmt="date"),
        ColSpec("Αρ. Συμβολαίου"),
        ColSpec("Προτιμώμενο Νόμισμα"),
        ColSpec("IBAN Πληρωμής (Masked)"),
        ColSpec("Ενεργός Ιδιοκτήτης", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("UUID Ιδιοκτήτη"),
        ColSpec("Email Ιδιοκτήτη", fmt="literal_text"),
        ColSpec("Τηλέφωνο Ιδιοκτήτη", fmt="literal_text"),
        ColSpec("Ταχυδρομική Διεύθυνση Ιδιοκτήτη", fmt="literal_text"),
        ColSpec("Προτιμώμενη Αποστολή Ιδιοκτήτη", dropdown="email,print,messaging"),
    ),
    SHEET_OCCUPANCY_PERIODS: (
        ColSpec("Οδός Κτηρίου"),
        ColSpec("Διαμέρισμα"),
        ColSpec("Ισχύς Από", fmt="date"),
        ColSpec("Κατάσταση Κατοίκησης", dropdown="occupied,vacant,owner_occupied"),
        ColSpec("Ισχύς Έως", fmt="date"),
        ColSpec("Όνομα Ενοίκου", fmt="literal_text"),
        ColSpec("Email Ενοίκου", fmt="literal_text"),
        ColSpec("Τηλέφωνο Ενοίκου", fmt="literal_text"),
        ColSpec("Ταχυδρομική Διεύθυνση Ενοίκου", fmt="literal_text"),
        ColSpec("Προτιμώμενη Αποστολή", dropdown="email,print,messaging"),
        ColSpec("Σημειώσεις", fmt="literal_text"),
        ColSpec("UUID Περιόδου Κατοίκησης"),
    ),
    SHEET_ALLOCATION_PROFILES: (
        ColSpec("Οδός Κτηρίου"),
        ColSpec("Όνομα Προφίλ"),
        ColSpec("Κωδικός Προφίλ"),
        ColSpec("Μέθοδος Κατανομής", dropdown="per_mill,per_occupant,per_sqm,per_sqft,equal,submeter,custom"),
        ColSpec("% Κλειστών Διαμερισμάτων", fmt="decimal4"),
        ColSpec("Προεπιλογή", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("Διαμέρισμα"),
        ColSpec("Τιμή Μεριδίου", fmt="decimal4"),
        ColSpec("UUID Προφίλ"),
        ColSpec("Προεπιλεγμένος Τρόπος Είσπραξης", dropdown="common_charges,standalone"),
        ColSpec("Μέλος Υπομετρητή", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("UUID Υπομετρητή"),
        ColSpec("Ετικέτα Υπομετρητή"),
        ColSpec("Αρχική Ένδειξη", fmt="decimal4"),
    ),
    SHEET_LEASES: (
        ColSpec("Οδός Κτηρίου"),
        ColSpec("Διαμέρισμα"),
        ColSpec("Ένοικος"),
        ColSpec("Ημ/νία Έναρξης", fmt="date"),
        ColSpec("Ημ/νία Λήξης", fmt="date"),
        ColSpec("Μηνιαίο Ενοίκιο", fmt="money"),
        ColSpec("Νόμισμα"),
        ColSpec("Αρχικό Υπόλοιπο", fmt="money"),
        ColSpec("Εγγύηση", fmt="money"),
        ColSpec("Προσφώνηση (Φύλο)", dropdown="male,female,neutral"),
        ColSpec("Επιπλέον Κουδούνι"),
        ColSpec("Ιδιοκατοίκηση", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("Σημειώσεις"),
        ColSpec("UUID Μισθωτηρίου"),
    ),
    SHEET_EXPENSE_BILLS: (
        ColSpec("Οδός Κτηρίου"),
        ColSpec("Διαμέρισμα (Ειδική)"),
        ColSpec("Τίτλος Δαπάνης"),
        ColSpec("Έτος Χρέωσης", fmt="int"),
        ColSpec("Μήνας Χρέωσης", fmt="int"),
        ColSpec("Προφίλ Κατανομής"),
        ColSpec("Υπόχρεος", dropdown="tenant,owner,shared"),
        ColSpec("Στον Μηνιαίο Πίνακα", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("Παρακολούθηση Εξόφλησης", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("Ημ/νία Λογαριασμού", fmt="date"),
        ColSpec("Λήξη Πληρωμής", fmt="date"),
        ColSpec("Έναρξη Υπενθύμισης", fmt="date"),
        ColSpec("Πάροχος"),
        ColSpec("Ημ/νία Πληρωμής Παρόχου", fmt="date"),
        ColSpec("Νόμισμα Πρωτότυπο"),
        ColSpec("Ποσό Πρωτότυπο", fmt="money"),
        ColSpec("Ισοτιμία", fmt="decimal4"),
        ColSpec("Βασικό Νόμισμα"),
        ColSpec("Ποσό (Βάσης)", fmt="money"),
        ColSpec("Σημειώσεις"),
        ColSpec("UUID Δαπάνης"),
        ColSpec("Κατηγορία"),
        ColSpec("UUID Μίσθωσης"),
        ColSpec("Κατεύθυνση Εγγραφής", dropdown="charge,refund"),
        ColSpec("Προέλευση Δαπάνης", dropdown="manual,oil_purchase,oil_move_in,oil_move_out"),
        ColSpec("Χειροκίνητη Προσαρμογή", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("Τρόπος Είσπραξης", dropdown="common_charges,standalone"),
        ColSpec("Κατάσταση Δαπάνης", dropdown="draft,issued,void"),
        ColSpec("Τομέας", dropdown="building,ownership"),
        ColSpec("Τύπος Δικαιούχου", dropdown="building,unit_owner"),
        ColSpec("UUID Δικαιούχου Ιδιοκτήτη"),
        ColSpec("UUID Προφίλ"),
        ColSpec("UUID Διαμερίσματος"),
        ColSpec("Ποσά Χειροκίνητης Κατανομής", fmt="json"),
    ),
    SHEET_PAYMENTS: (
        ColSpec("Οδός Κτηρίου"),
        ColSpec("Διαμέρισμα"),
        ColSpec("Ημερομηνία Πληρωμής", fmt="date"),
        ColSpec("Πληρωτής"),
        ColSpec("Τύπος Πληρωτή", dropdown="tenant,co_tenant,third_party,owner"),
        ColSpec("Τρόπος Πληρωμής", dropdown="bank_transfer,cash,card,iris,check,other"),
        ColSpec(
            "Στόχος Κατανομής",
            dropdown="common_charge_assessment,specific_bill,rent,oil,oil_buy_in,reserve_fund,opening_balance",
        ),
        ColSpec("Έτος Χρέωσης", fmt="int"),
        ColSpec("Μήνας Χρέωσης", fmt="int"),
        ColSpec("Νόμισμα Πρωτότυπο"),
        ColSpec("Ποσό Πρωτότυπο", fmt="money"),
        ColSpec("Ισοτιμία", fmt="decimal4"),
        ColSpec("Βασικό Νόμισμα"),
        ColSpec("Ποσό (Βάσης)", fmt="money"),
        ColSpec("Παρακράτηση Φόρου", fmt="money"),
        ColSpec("Κατάσταση Επαλήθευσης", dropdown="verified,pending_review,rejected"),
        ColSpec("Κωδικός Αναφοράς"),
        ColSpec("Εκτυπώθηκε Απόδειξη", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("Σημειώσεις"),
        ColSpec("UUID Πληρωμής"),
        ColSpec("UUID Στόχου"),
        ColSpec("UUID Επιμερισμού Δαπάνης"),
        ColSpec("Τύπος Δικαιούχου", dropdown="building,unit_owner"),
        ColSpec("UUID Δικαιούχου Ιδιοκτήτη"),
    ),
    SHEET_CARRYOVERS: (
        ColSpec("Οδός Κτηρίου"),
        ColSpec("Διαμέρισμα"),
        ColSpec("Έτος Χρέωσης", fmt="int"),
        ColSpec("Μήνας Χρέωσης", fmt="int"),
        ColSpec("Ένοικος"),
        ColSpec("Μεταφερόμενο Υπόλοιπο", fmt="money"),
        ColSpec("Ημ/νία Έκδοσης", fmt="date"),
        ColSpec("Σημειώσεις"),
        ColSpec("UUID Μεταφοράς"),
        ColSpec("Ευθύνη Χρέωσης", dropdown="tenant,owner"),
        ColSpec("UUID Ιδιοκτήτη"),
    ),
    SHEET_OIL_PURCHASES: (
        ColSpec("Οδός Κτηρίου"),
        ColSpec("Ημ/νία Αγοράς", fmt="date"),
        ColSpec("Στάθμη Πριν (cm)", fmt="decimal4"),
        ColSpec("Στάθμη Μετά (cm)", fmt="decimal4"),
        ColSpec("Λίτρα", fmt="decimal4"),
        ColSpec("Τιμή / Λίτρο", fmt="decimal4"),
        ColSpec("Συνολικό Κόστος", fmt="money"),
        ColSpec("Προμηθευτής"),
        ColSpec("Αρ. Παραστατικού"),
        ColSpec("Έτος Χρέωσης", fmt="int"),
        ColSpec("Μήνας Χρέωσης", fmt="int"),
        ColSpec("Σημειώσεις"),
        ColSpec("UUID Αγοράς"),
    ),
    SHEET_OIL_MEASUREMENTS: (
        ColSpec("Οδός Κτηρίου"),
        ColSpec("Ημερομηνία / Ώρα", fmt="datetime"),
        ColSpec("Στάθμη (cm)", fmt="decimal4"),
        ColSpec("Λίτρα", fmt="decimal4"),
        ColSpec("Αξία Αποθέματος", fmt="money"),
        ColSpec("Σημειώσεις"),
        ColSpec("UUID Μέτρησης"),
        ColSpec("Τύπος Μέτρησης", dropdown="periodic,initial,purchase_before,purchase_after"),
        ColSpec("Τιμή / Λίτρο", fmt="decimal4"),
        ColSpec("UUID Αγοράς Αναφοράς"),
        ColSpec("UUID Πηγής Αγοράς"),
    ),
    SHEET_OIL_SETTLEMENTS: (
        ColSpec("Οδός Κτηρίου"),
        ColSpec("Διαμέρισμα"),
        ColSpec("Ένοικος"),
        ColSpec("Τύπος Διακανονισμού", dropdown="move_out,move_in,handover"),
        ColSpec("Ημερομηνία", fmt="datetime"),
        ColSpec("Στάθμη (cm)", fmt="decimal4"),
        ColSpec("Λίτρα", fmt="decimal4"),
        ColSpec("Τιμή / Λίτρο", fmt="decimal4"),
        ColSpec("Ποσό", fmt="money"),
        ColSpec("Ημ/νία Αναφοράς Αγοράς", fmt="date"),
        ColSpec("Σημειώσεις"),
        ColSpec("UUID Διακανονισμού"),
        ColSpec("UUID Μίσθωσης"),
        ColSpec("UUID Αγοράς Αναφοράς"),
    ),
}


def _ledger_columns(sheet: str, row_type: type) -> tuple[ColSpec, ...]:
    types = get_type_hints(row_type)
    fields = tuple(types)
    formats = {date: "date", datetime: "datetime", Decimal: "money", int: "int", bool: "bool"}
    columns = []
    for field, header in zip(fields, SHEET_HEADERS_EL[sheet], strict=True):
        annotation = types[field]
        kind = get_args(annotation)[0] if type(None) in get_args(annotation) else annotation
        fmt = formats.get(kind, "text")
        if field in {"snapshot", "valuation_snapshot", "offset_details"}:
            fmt = "json"
        elif field in {"share_percentage", "share_pct", "split_pct", "remaining_liters",
                       "effective_unit_price", "allocated_liters", "reading_value"}:
            fmt = "decimal4"
        elif field == "exchange_rate_to_base":
            fmt = "decimal6"
        currency = "currency_original" if field == "amount_original" else "currency"
        split_type = {"split_value": "split_type", "allocation_value": "allocation_type"}.get(field)
        columns.append(ColSpec(
            header=header, fmt=fmt,
            dropdown=_BOOL_DROPDOWN if fmt == "bool" else None,
            currency_index=fields.index(currency) if fmt == "money" and currency in fields else None,
            split_type_index=fields.index(split_type) if split_type else None,
        ))
    return tuple(columns)


_ALL_TYPED_SHEETS = {**TYPED_LEDGER_SHEETS, **FINANCE_LEDGER_SHEETS}
SHEET_COLUMNS.update({sheet: _ledger_columns(sheet, row_type) for sheet, (_, row_type) in _ALL_TYPED_SHEETS.items()})

for _sheet, _currencies in {
    SHEET_BUILDINGS: {7: 4},
    SHEET_LEASES: {5: 6, 7: 6, 8: 6},
    SHEET_EXPENSE_BILLS: {15: 14, 18: 17},
    SHEET_PAYMENTS: {10: 9, 13: 12, 14: 12},
}.items():
    SHEET_COLUMNS[_sheet] = tuple(
        replace(column, currency_index=_currencies.get(index))
        for index, column in enumerate(SHEET_COLUMNS[_sheet])
    )


def _numeric_scale(col: ColSpec, row: list[Any]) -> int | None:
    if col.fmt == "decimal4" or (
        col.split_type_index is not None and row[col.split_type_index] == "percentage"
    ):
        return 4
    if col.fmt == "decimal6":
        return 6
    if col.fmt == "money":
        currency = row[col.currency_index] if col.currency_index is not None else None
        return currency_minor_units(currency) if currency else 2
    return None


def format_cell_value(value: Any, fmt: str, *, lang: str = "el") -> Any:
    """Format a Python domain value for safe, human-readable openpyxl cell storage."""
    if value is None:
        return None
    if fmt == "bool":
        if lang == "en":
            return "Yes" if bool(value) else "No"
        return "Ναι" if bool(value) else "Όχι"

    if fmt == "literal_text":
        return str(value) or None
    if fmt == "json":
        if not value:
            return None
        return sanitize_formula_cell(json.dumps(value, ensure_ascii=False, sort_keys=True))
    if fmt == "datetime":
        if isinstance(value, datetime) and value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value
    if fmt == "date":
        return value.date() if isinstance(value, datetime) else value
    if fmt in ("money", "decimal4", "decimal6", "int"):
        return value
    return sanitize_formula_cell(str(value))


def _display_width(value: Any, fmt: str, scale: int | None) -> int:
    if value is None:
        return 0
    if fmt == "date":
        return 10
    if fmt == "datetime":
        return 16
    if fmt == "bool":
        return 4
    if scale is not None:
        return max(len(f"{value:,.{scale}f}"), 8)
    return len(str(value))


def build_sheet_rows(bundle: WorkbookBundle, *, lang: str = "el") -> dict[str, list[list[Any]]]:
    """Flatten a `WorkbookBundle` into 2D row lists keyed by canonical sheet name."""
    owners_by_apt: dict[tuple[str, str], list[OwnerRow]] = {}
    for owner in bundle.owners:
        owners_by_apt.setdefault((owner.building_address, owner.apartment_name), []).append(owner)

    apt_owner_rows: list[list[Any]] = []
    for apt in bundle.apartments:
        apt_prefix = [
            apt.building_address, apt.name, apt.floor, apt.sqm,
            apt.unit_mode, apt.occupant_count, apt.str_night_cap,
            apt.str_license_number, apt.ical_import_url,
            apt.property_identifiers,
            apt.is_active, apt.public_uuid,
        ]
        apt_owners = owners_by_apt.get((apt.building_address, apt.name), [])
        if not apt_owners:
            apt_owner_rows.append(apt_prefix + [None] * (len(SHEET_COLUMNS[SHEET_APARTMENTS_OWNERS]) - len(apt_prefix)))
        else:
            for owner in apt_owners:
                apt_owner_rows.append(
                    apt_prefix
                    + [
                        owner.owner_name, owner.ownership_share_pct, owner.ownership_type,
                        owner.valid_from, owner.valid_to,
                        owner.deed_reference, owner.preferred_currency,
                        owner.payout_iban_masked, owner.is_active, owner.public_uuid,
                        owner.contact_email, owner.contact_phone, owner.postal_address, owner.preferred_delivery,
                    ]
                )

    measurement_rows = [
        ot for ot in bundle.oil_tank_balances
        if ot.measurement_type in ("periodic", "initial", "purchase_before", "purchase_after")
        and ot.apartment_name is None
    ]
    settlement_rows = [
        ot for ot in bundle.oil_tank_balances
        if ot.measurement_type in ("move_out", "move_in", "handover") or ot.apartment_name is not None
    ]
    ledger_rows = {}
    for sheet, (field, row_type) in _ALL_TYPED_SHEETS.items():
        column_names = tuple(column.name for column in fields(row_type))
        ledger_rows[sheet] = [[getattr(row, name) for name in column_names] for row in getattr(bundle, field)]

    return {
        SHEET_BUILDINGS: [
            [
                b.name, b.address, b.city, b.country_code, b.base_currency,
                b.billing_model, b.has_oil_tank, b.initial_reserve_fund,
                b.oil_tank_length_cm, b.oil_tank_width_cm, b.oil_tank_height_cm,
                b.is_active, b.public_uuid, b.oil_cm_to_liters, b.rent_period_type, b.includes_utilities,
                b.post_issue_correction_mode,
            ]
            for b in bundle.buildings
        ],
        SHEET_APARTMENTS_OWNERS: apt_owner_rows,
        SHEET_OCCUPANCY_PERIODS: [
            [
                p.building_address, p.apartment_name, p.valid_from, p.status, p.valid_to,
                p.occupant_display_name, p.contact_email, p.contact_phone, p.postal_address,
                p.preferred_delivery, p.notes, p.public_uuid,
            ]
            for p in bundle.occupancy_periods
        ],
        SHEET_ALLOCATION_PROFILES: [
            [
                s.building_address, s.profile_name, s.profile_code,
                s.allocation_method, s.closed_unit_owner_pct, s.is_default,
                s.apartment_name, s.share_value, s.profile_public_uuid,
                s.default_collection_mode, s.is_submeter_participant,
                s.submeter_uuid, s.submeter_label, s.initial_reading,
            ]
            for s in bundle.allocation_shares
        ],
        SHEET_LEASES: [
            [
                l.building_address, l.apartment_name, l.tenant_name,
                l.start_date, l.end_date, l.monthly_rent, l.currency,
                l.opening_balance, l.deposit_amount, l.salutation_gender,
                l.extra_doorbell_name, l.is_owner_occupied,
                l.notes, l.public_uuid,
            ]
            for l in bundle.leases
        ],
        SHEET_EXPENSE_BILLS: [
            [
                eb.building_address, eb.apartment_name, eb.title,
                eb.billing_year, eb.billing_month, eb.allocation_profile_name,
                eb.payer_responsibility, eb.include_in_monthly_sheet,
                eb.track_settlement, eb.bill_date, eb.due_date,
                eb.reminder_start_date, eb.provider_name, eb.provider_paid_date,
                eb.currency_original, eb.amount_original, eb.exchange_rate_to_base,
                eb.base_currency, eb.amount_base, eb.notes, eb.public_uuid, eb.category,
                eb.lease_uuid, eb.entry_direction, eb.origin_type, eb.manual_override,
                eb.collection_mode, eb.status, eb.silo,
                eb.beneficiary_type, eb.beneficiary_unit_owner_uuid,
                eb.allocation_profile_uuid, eb.apartment_uuid, eb.manual_amounts,
            ]
            for eb in bundle.expense_bills
        ],
        SHEET_PAYMENTS: [
            [
                p.building_address, p.apartment_name, p.payment_date,
                p.payer_name, p.payer_type, p.payment_method, p.target_type,
                p.billing_year, p.billing_month,
                p.currency_original, p.amount_original, p.exchange_rate_to_base,
                p.base_currency, p.amount_base, p.withholding_tax_amount,
                p.verification_status, p.reference_code, p.receipt_printed,
                p.notes, p.public_uuid,
                p.allocation_target_uuid, p.expense_allocation_uuid,
                p.beneficiary_type, p.beneficiary_unit_owner_uuid,
            ]
            for p in bundle.payments
        ],
        SHEET_CARRYOVERS: [
            [
                c.building_address, c.apartment_name, c.billing_year,
                c.billing_month, c.tenant_name, c.carryover_balance,
                c.issued_date, c.notes, c.public_uuid, c.payer_responsibility, c.unit_owner_uuid,
            ]
            for c in bundle.carryovers
        ],
        SHEET_OIL_PURCHASES: [
            [
                op.building_address, op.purchase_date,
                op.level_before_cm, op.level_after_cm, op.liters,
                op.price_per_liter, op.total_cost, op.supplier_name,
                op.invoice_number, op.billing_year, op.billing_month,
                op.notes, op.public_uuid,
            ]
            for op in bundle.oil_purchases
        ],
        SHEET_OIL_MEASUREMENTS: [
            [
                ot.building_address, ot.measured_at, ot.level_cm,
                ot.liters, ot.estimated_value, ot.notes, ot.public_uuid,
                ot.measurement_type, ot.unit_price, ot.reference_purchase_uuid,
                ot.source_purchase_uuid,
            ]
            for ot in measurement_rows
        ],
        SHEET_OIL_SETTLEMENTS: [
            [
                ot.building_address, ot.apartment_name, ot.tenant_name,
                ot.measurement_type,
                ot.measured_at,
                ot.level_cm, ot.liters, ot.unit_price, ot.estimated_value,
                ot.reference_purchase_date, ot.notes, ot.public_uuid,
                ot.lease_uuid, ot.reference_purchase_uuid,
            ]
            for ot in settlement_rows
        ],
        **ledger_rows,
    }


def populate_worksheet(
    ws: Worksheet,
    sheet_name: str,
    columns: tuple[ColSpec, ...],
    raw_rows: list[list[Any]],
    styles: WorkbookStyles,
    *,
    display_title: str | None = None,
    lang: str = "el",
) -> None:
    """Populate a single openpyxl worksheet with styling, AutoFilter, Freeze Panes, Print Setup, and DataValidation."""
    ws.title = display_title or sheet_name
    ws.sheet_properties.tabColor = hex_to_openpyxl_rgb(styles.theme.tab_color_for_sheet(sheet_name))
    ws.views.sheetView[0].showGridLines = True
    ws.freeze_panes = "A2"

    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.print_title_rows = "1:1"

    col_widths = [max(len(line) for line in col.header.splitlines()) for col in columns]
    ws.row_dimensions[1].height = 28

    for c_idx, col in enumerate(columns, start=1):
        cell = ws.cell(row=1, column=c_idx, value=col.header)
        cell.font = styles.header_font
        cell.fill = styles.header_fill
        cell.border = styles.header_border
        cell.alignment = styles.header_alignment

    for r_idx, row_vals in enumerate(raw_rows, start=2):
        row_fill = styles.even_fill if r_idx % 2 == 0 else styles.odd_fill
        ws.row_dimensions[r_idx].height = 20
        for c_idx, (col, raw_val) in enumerate(zip(columns, row_vals), start=1):
            formatted_val = format_cell_value(raw_val, col.fmt, lang=lang)
            scale = _numeric_scale(col, row_vals)
            cell = ws.cell(row=r_idx, column=c_idx, value=formatted_val)
            if col.fmt == "literal_text" and formatted_val is not None:
                # Keep contact values such as +30 phone numbers byte-for-byte as Excel text.
                cell.data_type = "s"
            cell.font = styles.body_font
            cell.fill = row_fill
            cell.border = styles.cell_border

            if scale is not None:
                cell.number_format = "#,##0" + ("." + "0" * scale if scale else "")
                cell.alignment = styles.align_right
            elif col.fmt == "int":
                cell.number_format = "0"
                cell.alignment = styles.align_center
            elif col.fmt == "date":
                cell.number_format = "dd/mm/yyyy"
                cell.alignment = styles.align_center
            elif col.fmt == "datetime":
                cell.number_format = "dd/mm/yyyy hh:mm"
                cell.alignment = styles.align_center
            elif col.fmt == "bool":
                cell.alignment = styles.align_center
            else:
                cell.alignment = styles.align_left

            col_widths[c_idx - 1] = max(col_widths[c_idx - 1], _display_width(formatted_val, col.fmt, scale))

    last_col_letter = get_column_letter(len(columns))
    last_row_num = max(1, len(raw_rows) + 1)
    ws.auto_filter.ref = f"A1:{last_col_letter}{last_row_num}"

    val_end_row = max(len(raw_rows) + 50, 200)
    for c_idx, col in enumerate(columns, start=1):
        col_letter = get_column_letter(c_idx)
        ws.column_dimensions[col_letter].width = min(42, max(12, col_widths[c_idx - 1] + 3))
        if col.dropdown:
            dv = DataValidation(type="list", formula1=f'"{col.dropdown}"', allow_blank=True)
            ws.add_data_validation(dv)
            dv.add(f"{col_letter}2:{col_letter}{val_end_row}")
