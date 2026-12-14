"""Declarative column specifications and styled openpyxl worksheet writer for canonical `.xlsx`."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet

from app.exporter._styles import WorkbookStyles, hex_to_openpyxl_rgb
from app.importer.schema import (
    SHEET_ALLOCATION_PROFILES,
    SHEET_APARTMENTS_OWNERS,
    SHEET_BUILDINGS,
    SHEET_CARRYOVERS,
    SHEET_EXPENSE_BILLS,
    SHEET_LEASES,
    SHEET_OIL,
    SHEET_PAYMENTS,
    OwnerRow,
    WorkbookBundle,
)

FORMULA_INJECTION_PREFIXES: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r")
_FORMULA_LEAD_CHARS: tuple[str, ...] = ("=", "+", "-", "@")
_BOOL_DROPDOWN = "Ναι,Όχι"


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
    fmt: str = "text"  # text | money | decimal4 | int | date | datetime | bool | json
    dropdown: str | None = None


SHEET_COLUMNS: dict[str, tuple[ColSpec, ...]] = {
    SHEET_BUILDINGS: (
        ColSpec("Όνομα Κτηρίου"),
        ColSpec("Οδός"),
        ColSpec("Πόλη"),
        ColSpec("Χώρα"),
        ColSpec("Βασικό Νόμισμα"),
        ColSpec("Μοντέλο Χρέωσης", dropdown="monthly_actual,annual_budget_advance"),
        ColSpec("Τύπος Περιόδου Ενοικίου", dropdown="calendar_month,weekly,daily"),
        ColSpec("Περιλαμβάνει Κοινόχρηστα", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("Δεξαμενή Πετρελαίου", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("Αρχικό Αποθεματικό", fmt="money"),
        ColSpec("Μήκος Δεξαμενής (cm)", fmt="decimal4"),
        ColSpec("Πλάτος Δεξαμενής (cm)", fmt="decimal4"),
        ColSpec("Ύψος Δεξαμενής (cm)", fmt="decimal4"),
        ColSpec("Συντελεστής (L/cm)", fmt="decimal4"),
        ColSpec("Δικαιούχος"),
        ColSpec("IBAN (Masked)"),
        ColSpec("Ενεργό", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("UUID Κτηρίου"),
    ),
    SHEET_APARTMENTS_OWNERS: (
        ColSpec("Οδός Κτηρίου"),
        ColSpec("Διαμέρισμα"),
        ColSpec("Όροφος"),
        ColSpec("Τ.Μ.", fmt="money"),
        ColSpec("Χιλιοστά Γενικά", fmt="decimal4"),
        ColSpec("Χιλιοστά Θέρμανσης", fmt="decimal4"),
        ColSpec("Χιλιοστά Ανελκυστήρα", fmt="decimal4"),
        ColSpec("Τύπος Μονάδας", dropdown="long_term,short_term,hybrid"),
        ColSpec("Ένοικοι (Άτομα)", fmt="int"),
        ColSpec("Όριο Διανυκτερεύσεων STR", fmt="int"),
        ColSpec("Αριθμός Μητρώου ΑΜΑ/STR"),
        ColSpec("iCal URL"),
        ColSpec("Κωδικοί Ακινήτου (JSON)", fmt="json"),
        ColSpec("Μετρητές Παροχών (JSON)", fmt="json"),
        ColSpec("Ενεργό Διαμέρισμα", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("UUID Διαμερίσματος"),
        ColSpec("Ιδιοκτήτης"),
        ColSpec("Ποσοστό Κυριότητας (%)", fmt="decimal4"),
        ColSpec("Τύπος Κυριότητας", dropdown="full_ownership,bare_ownership,usufruct"),
        ColSpec("Ισχύς Από", fmt="date"),
        ColSpec("Ισχύς Έως", fmt="date"),
        ColSpec("Αιτία Κτήσης", dropdown="initial,purchase,inheritance,gift_grant,other"),
        ColSpec("Αρ. Συμβολαίου"),
        ColSpec("Προτιμώμενο Νόμισμα"),
        ColSpec("IBAN Πληρωμής (Masked)"),
        ColSpec("Ενεργός Ιδιοκτήτης", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("UUID Ιδιοκτήτη"),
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
        ColSpec("Ενεργό", fmt="bool", dropdown=_BOOL_DROPDOWN),
        ColSpec("Σημειώσεις"),
        ColSpec("UUID Μισθωτηρίου"),
    ),
    SHEET_EXPENSE_BILLS: (
        ColSpec("Οδός Κτηρίου"),
        ColSpec("Διαμέρισμα (Ειδική)"),
        ColSpec("Τίτλος Δαπάνης"),
        ColSpec("Κατηγορία"),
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
        ColSpec("UUID Λογαριασμού"),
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
        ColSpec("Ημ/νία Αναφοράς Αγοράς", fmt="date"),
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
    ),
    SHEET_OIL: (
        ColSpec("Τύπος Εγγραφής", dropdown="Αγορά,Μέτρηση"),
        ColSpec("Οδός Κτηρίου"),
        ColSpec("Ημερομηνία / Ώρα", fmt="datetime"),
        ColSpec("Λίτρα", fmt="decimal4"),
        ColSpec("Τιμή / Λίτρο", fmt="decimal4"),
        ColSpec("Συνολικό Κόστος / Αξία", fmt="money"),
        ColSpec("Στάθμη (cm)", fmt="decimal4"),
        ColSpec("Τύπος Μέτρησης", dropdown="periodic,move_out,move_in,handover,initial"),
        ColSpec("Προμηθευτής"),
        ColSpec("Αρ. Παραστατικού"),
        ColSpec("Έτος Χρέωσης", fmt="int"),
        ColSpec("Μήνας Χρέωσης", fmt="int"),
        ColSpec("Υπόλοιπο Λίτρα (FIFO)", fmt="decimal4"),
        ColSpec("Ημ/νία Πληρωμής Παρόχου", fmt="date"),
        ColSpec("Διαμέρισμα"),
        ColSpec("Ένοικος"),
        ColSpec("Ημ/νία Αναφοράς Αγοράς", fmt="date"),
        ColSpec("Ημ/νία Εξόφλησης", fmt="date"),
        ColSpec("Σημειώσεις"),
        ColSpec("UUID Εγγραφής"),
    ),
}


def format_cell_value(value: Any, fmt: str) -> Any:
    """Format a Python domain value for safe, human-readable openpyxl cell storage."""
    if value is None:
        return None
    if fmt == "bool":
        return "Ναι" if bool(value) else "Όχι"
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
    if fmt in ("money", "decimal4", "int"):
        return value
    return sanitize_formula_cell(str(value))


def _display_width(value: Any, fmt: str) -> int:
    if value is None:
        return 0
    if fmt == "date":
        return 10
    if fmt == "datetime":
        return 16
    if fmt == "bool":
        return 4
    if fmt == "money":
        return max(len(f"{value:,.2f}"), 8)
    if fmt == "decimal4":
        return max(len(f"{value:,.4f}"), 8)
    return len(str(value))


def build_sheet_rows(bundle: WorkbookBundle) -> dict[str, list[list[Any]]]:
    """Flatten a `WorkbookBundle` into 2D row lists keyed by canonical sheet name."""
    owners_by_apt: dict[tuple[str, str], list[OwnerRow]] = {}
    for owner in bundle.owners:
        owners_by_apt.setdefault((owner.building_address, owner.apartment_name), []).append(owner)

    apt_owner_rows: list[list[Any]] = []
    for apt in bundle.apartments:
        apt_prefix = [
            apt.building_address, apt.name, apt.floor, apt.sqm,
            apt.general_mills, apt.heating_mills, apt.elevator_mills,
            apt.unit_mode, apt.occupant_count, apt.str_night_cap,
            apt.str_license_number, apt.ical_import_url,
            apt.property_identifiers, apt.utility_meters,
            apt.is_active, apt.public_uuid,
        ]
        apt_owners = owners_by_apt.get((apt.building_address, apt.name), [])
        if not apt_owners:
            apt_owner_rows.append(apt_prefix + [None] * 11)
        else:
            for owner in apt_owners:
                apt_owner_rows.append(
                    apt_prefix
                    + [
                        owner.owner_name, owner.ownership_share_pct, owner.ownership_type,
                        owner.valid_from, owner.valid_to, owner.acquisition_reason,
                        owner.deed_reference, owner.preferred_currency,
                        owner.payout_iban_masked, owner.is_active, owner.public_uuid,
                    ]
                )

    oil_rows: list[list[Any]] = []
    for op in bundle.oil_purchases:
        oil_rows.append([
            "Αγορά", op.building_address, op.purchase_date, op.liters,
            op.price_per_liter, op.total_cost, None, None,
            op.supplier_name, op.invoice_number, op.billing_year, op.billing_month,
            op.remaining_liters, op.provider_paid_date, None, None, None, None,
            op.notes, op.public_uuid,
        ])
    for ot in bundle.oil_tank_balances:
        oil_rows.append([
            "Μέτρηση", ot.building_address, ot.measured_at, ot.liters,
            ot.unit_price, ot.estimated_value, ot.level_cm, ot.measurement_type,
            None, None, None, None, None, None,
            ot.apartment_name, ot.tenant_name, ot.reference_purchase_date, ot.settled_date,
            ot.notes, ot.public_uuid,
        ])

    return {
        SHEET_BUILDINGS: [
            [
                b.name, b.address, b.city, b.country_code, b.base_currency,
                b.billing_model, b.rent_period_type, b.includes_utilities,
                b.has_oil_tank, b.initial_reserve_fund, b.oil_tank_length_cm,
                b.oil_tank_width_cm, b.oil_tank_height_cm, b.oil_cm_to_liters,
                b.beneficiary_name, b.iban_masked, b.is_active, b.public_uuid,
            ]
            for b in bundle.buildings
        ],
        SHEET_APARTMENTS_OWNERS: apt_owner_rows,
        SHEET_ALLOCATION_PROFILES: [
            [
                s.building_address, s.profile_name, s.profile_code,
                s.allocation_method, s.closed_unit_owner_pct, s.is_default,
                s.apartment_name, s.share_value, s.profile_public_uuid,
            ]
            for s in bundle.allocation_shares
        ],
        SHEET_LEASES: [
            [
                l.building_address, l.apartment_name, l.tenant_name,
                l.start_date, l.end_date, l.monthly_rent, l.currency,
                l.opening_balance, l.deposit_amount, l.salutation_gender,
                l.extra_doorbell_name, l.is_owner_occupied, l.is_active,
                l.notes, l.public_uuid,
            ]
            for l in bundle.leases
        ],
        SHEET_EXPENSE_BILLS: [
            [
                eb.building_address, eb.apartment_name, eb.title, eb.category,
                eb.billing_year, eb.billing_month, eb.allocation_profile_name,
                eb.payer_responsibility, eb.include_in_monthly_sheet,
                eb.track_settlement, eb.bill_date, eb.due_date,
                eb.reminder_start_date, eb.provider_name, eb.provider_paid_date,
                eb.currency_original, eb.amount_original, eb.exchange_rate_to_base,
                eb.base_currency, eb.amount_base, eb.notes, eb.public_uuid,
            ]
            for eb in bundle.expense_bills
        ],
        SHEET_PAYMENTS: [
            [
                p.building_address, p.apartment_name, p.payment_date,
                p.payer_name, p.payer_type, p.payment_method, p.target_type,
                p.billing_year, p.billing_month, p.reference_purchase_date,
                p.currency_original, p.amount_original, p.exchange_rate_to_base,
                p.base_currency, p.amount_base, p.withholding_tax_amount,
                p.verification_status, p.reference_code, p.receipt_printed,
                p.notes, p.public_uuid,
            ]
            for p in bundle.payments
        ],
        SHEET_CARRYOVERS: [
            [
                c.building_address, c.apartment_name, c.billing_year,
                c.billing_month, c.tenant_name, c.carryover_balance,
                c.issued_date, c.notes, c.public_uuid,
            ]
            for c in bundle.carryovers
        ],
        SHEET_OIL: oil_rows,
    }


def populate_worksheet(
    ws: Worksheet,
    sheet_name: str,
    columns: tuple[ColSpec, ...],
    raw_rows: list[list[Any]],
    styles: WorkbookStyles,
) -> None:
    """Populate a single openpyxl worksheet with styling, AutoFilter, Freeze Panes, Print Setup, and DataValidation."""
    ws.title = sheet_name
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
            formatted_val = format_cell_value(raw_val, col.fmt)
            cell = ws.cell(row=r_idx, column=c_idx, value=formatted_val)
            cell.font = styles.body_font
            cell.fill = row_fill
            cell.border = styles.cell_border

            if col.fmt == "money":
                cell.number_format = "#,##0.00"
                cell.alignment = styles.align_right
            elif col.fmt == "decimal4":
                cell.number_format = "#,##0.0000"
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

            col_widths[c_idx - 1] = max(col_widths[c_idx - 1], _display_width(formatted_val, col.fmt))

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
