"""Typed parsing of ledger worksheets and validation of rent references."""

from __future__ import annotations

import json
from dataclasses import fields
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import TYPE_CHECKING, get_args, get_origin, get_type_hints
from uuid import UUID

from app.engines._common import currency_minor_units
from app.importer import schema
from app.importer._cell_parsers import is_spreadsheet_error

if TYPE_CHECKING:
    from app.importer.canonical_adapter import _RowCursor


_COLUMN_TYPES = {
    sheet: tuple(
        (field.name, header, get_type_hints(row_type)[field.name])
        for field, header in zip(fields(row_type), schema.SHEET_HEADERS_EL[sheet], strict=True)
    )
    for sheet, (_, row_type) in schema.TYPED_LEDGER_SHEETS.items()
}
_SPLIT_TYPES = {"percentage", "fixed_amount"}
_CHOICES = {
    "billing_cycle": {"monthly", "weekly"},
    "proration_strategy": {"actual_days", "full_period"},
    "split_type": _SPLIT_TYPES,
    "allocation_type": _SPLIT_TYPES,
    "settlement_type": {"historical", "deposit_offset", "correction"},
    "movement_type": {"receipt", "interest", "deduction", "refund", "deposit_offset"},
    "payer_type": {"tenant", "co_tenant", "third_party", "owner"},
    "verification_status": {"verified", "pending_review", "rejected"},
}
_POSITIVE_FIELDS = {"allocated_amount", "exchange_rate_to_base"}


def _read_cell(cursor: _RowCursor, field: str, column: str, kind: type):
    kind = get_origin(kind) or kind
    if kind is date:
        return cursor.dt_date(column)
    if kind is datetime:
        value = cursor.dt_utc(column)
        return value and value.astimezone(timezone.utc)
    if kind is Decimal:
        return cursor.dec(column)
    if kind is int:
        return cursor.integer(column)
    if kind is bool:
        return cursor.flag(column)
    text = cursor.text(column)
    if kind in (dict, list):
        if text is None:
            return kind()
        try:
            snapshot = json.loads(text)
            json.dumps(snapshot, allow_nan=False)
            if isinstance(snapshot, kind) and not _contains_bank_data(snapshot):
                return snapshot
        except (ValueError, RecursionError):
            pass
        cursor.warn("invalid_snapshot", "Μη έγκυρο στιγμιότυπο.", col=column)
        return None
    if text is None:
        return None
    if field.endswith("_uuid"):
        try:
            return str(UUID(text))
        except ValueError:
            cursor.warn("invalid_uuid", "Απαιτείται έγκυρο UUID εγγραφής.", col=column)
            return None
    if field in {"currency", "currency_original"}:
        return text.upper()
    return text


def _contains_bank_data(value: object) -> bool:
    if isinstance(value, dict):
        for key, child in value.items():
            if schema.is_payment_profile_key(key):
                return True
            if _contains_bank_data(child):
                return True
    if isinstance(value, list):
        return any(_contains_bank_data(child) for child in value)
    return False


def parse_ledger_row(cursor: _RowCursor):
    """Return one ledger DTO, or preserve its physical row and column in diagnostics."""
    sheet = cursor.sheet
    values = {}
    columns = {field: column for field, column, _ in _COLUMN_TYPES[sheet]}
    warning_count = len(cursor.warnings)
    for field, column, annotation in _COLUMN_TYPES[sheet]:
        optional = type(None) in get_args(annotation)
        kind = get_args(annotation)[0] if optional else annotation
        previous = len(cursor.warnings)
        value = _read_cell(cursor, field, column, kind)
        if len(cursor.warnings) == previous:
            if is_spreadsheet_error(cursor.raw(column)):
                cursor.warn("invalid_cell", "Το κελί περιέχει σφάλμα υπολογιστικού φύλλου.", col=column)
            elif value is None and not optional:
                cursor.warn("missing_required_key", "Λείπει υποχρεωτικό πεδίο ενοικίου.", col=column)
        values[field] = value
    if len(cursor.warnings) != warning_count:
        return None

    if sheet in schema.OIL_LEDGER_SHEETS:
        for field, value in values.items():
            invalid_decimal = isinstance(value, Decimal) and (
                value < 0 or value >= 10**10
                or value != value.quantize(Decimal("0.000001" if field == "exchange_rate_to_base" else "0.0001"))
                or (field in {"share_pct", "split_pct"} and value > 100)
            )
            if invalid_decimal:
                cursor.warn("invalid_amount", "Μη έγκυρο ποσό ή ποσοστό.", col=columns[field])
            if field in {"currency", "currency_original"}:
                try:
                    currency_minor_units(value)
                except ValueError:
                    cursor.warn("invalid_currency", "Μη έγκυρος κωδικός νομίσματος ISO 4217.", col=columns[field])
        if len(cursor.warnings) == warning_count:
            return schema.OIL_LEDGER_SHEETS[sheet][1](**values)
        return None

    def reject(field: str, code: str, message: str) -> None:
        cursor.warn(code, message, col=columns[field])

    minor_units = {}
    for field in ("currency", "currency_original"):
        if field in values:
            try:
                minor_units[field] = currency_minor_units(values[field])
            except ValueError:
                reject(field, "invalid_currency", "Μη έγκυρος κωδικός νομίσματος ISO 4217.")

    for field, value in values.items():
        if field in _CHOICES and value not in _CHOICES[field]:
            reject(field, "invalid_choice", "Μη επιτρεπόμενη τιμή για το πεδίο ενοικίου.")
        if isinstance(value, Decimal):
            places = minor_units.get("currency", 4)
            integer_places = 10
            if field == "exchange_rate_to_base":
                places, integer_places = 6, 6
            elif field == "amount_original":
                places = minor_units.get("currency_original", 4)
            elif field in {"share_percentage", "split_value", "allocation_value"}:
                split = values.get("split_type", values.get("allocation_type"))
                if field == "share_percentage" or split == "percentage":
                    places = 4
                    if value > 100:
                        reject(field, "invalid_percentage", "Το ποσοστό υπερβαίνει το 100%.")
            if value.copy_abs() >= 10**integer_places or value != value.quantize(Decimal(1).scaleb(-places)):
                reject(field, "invalid_precision", "Το ποσό υπερβαίνει την επιτρεπόμενη ακρίβεια.")
            if sheet == schema.SHEET_RENT_SETTLEMENTS and field == "amount":
                invalid_sign = value == 0 or (value < 0 and values["settlement_type"] != "correction")
            else:
                positive = field in _POSITIVE_FIELDS or sheet == schema.SHEET_DEPOSIT_MOVEMENTS
                invalid_sign = value < 0 or (positive and value == 0)
            if invalid_sign:
                reject(field, "invalid_amount", "Το πρόσημο ή το μηδενικό ποσό δεν επιτρέπεται.")

    for start, end in (("valid_from", "valid_to"), ("coverage_from", "coverage_to"), ("period_start", "period_end")):
        left, right = values.get(start), values.get(end)
        if left is not None and right is not None and left >= right:
            reject(end, "invalid_date_range", "Το αποκλειστικό τέλος πρέπει να έπεται της έναρξης.")
    if sheet == schema.SHEET_RENT_CHARGES and not (
        values["period_start"] <= values["coverage_from"] < values["coverage_to"] <= values["period_end"]
    ):
        reject("coverage_to", "invalid_coverage", "Η κάλυψη πρέπει να βρίσκεται εντός της περιόδου χρέωσης.")
    if "due_day" in values and not 1 <= values["due_day"] <= (7 if values["billing_cycle"] == "weekly" else 31):
        reject("due_day", "invalid_due_day", "Η ημέρα οφειλής είναι εκτός του κύκλου χρέωσης.")
    if values.get("grace_days", 0) < 0:
        reject("grace_days", "invalid_grace_days", "Οι ημέρες χάριτος πρέπει να είναι μη αρνητικές.")
    if sheet == schema.SHEET_DEPOSIT_MOVEMENTS:
        targets = ("rent_charge_uuid", "rent_charge_payer_uuid", "rent_settlement_uuid")
        for field in targets:
            if (values[field] is not None) != (values["movement_type"] == "deposit_offset"):
                reject(field, "invalid_target", "Ο συμψηφισμός απαιτεί UUID χρέωσης, υποχρέου και τακτοποίησης.")
    if len(cursor.warnings) != warning_count:
        return None
    return schema.RENT_LEDGER_SHEETS[sheet][1](**values)


def validate_rent_references(
    parsed: dict[str, list[tuple[_RowCursor, object]]],
    present: set[str],
    leases: tuple[schema.LeaseRow, ...],
    owners: tuple[schema.OwnerRow, ...],
) -> None:
    """Resolve references within supplied sheets. UUIDs in omitted sheets need DB lookup on commit."""
    indices = {
        sheet: {row.public_uuid: row for _, row in rows}
        for sheet, rows in parsed.items()
    }
    for sheet, rows in ((schema.SHEET_LEASES, leases), (schema.SHEET_APARTMENTS_OWNERS, owners)):
        index = {}
        for row in rows:
            if row.public_uuid:
                try:
                    key = str(UUID(row.public_uuid))
                except ValueError:
                    continue
                index[key] = row if key not in index else None
        indices[sheet] = index

    lease_sheet = schema.SHEET_LEASES
    charge_sheet = schema.SHEET_RENT_CHARGES
    payer_sheet = schema.SHEET_LEASE_PAYERS
    charge_payer_sheet = schema.SHEET_RENT_CHARGE_PAYERS
    settlement_sheet = schema.SHEET_RENT_SETTLEMENTS
    term_sheet = schema.SHEET_LEASE_RENT_TERMS
    targets = {
        "lease_uuid": lease_sheet,
        "rent_term_uuid": term_sheet,
        "rent_charge_uuid": charge_sheet,
        "lease_payer_uuid": payer_sheet,
        "rent_charge_payer_uuid": charge_payer_sheet,
        "beneficiary_uuid": schema.SHEET_APARTMENTS_OWNERS,
        "payment_uuid": schema.SHEET_RENT_PAYMENTS,
        "rent_settlement_uuid": settlement_sheet,
        "target_uuid": charge_sheet,
    }
    for sheet, rows in parsed.items():
        seen = set()
        cycles = set()
        for cursor, row in rows:
            columns = {field: label for field, label, _ in _COLUMN_TYPES[sheet]}

            def reject(field: str, code: str, message: str) -> None:
                cursor.warn(code, message, col=columns[field])

            def mismatch(field: str) -> None:
                reject(field, "inconsistent_target", "Το UUID στόχου δεν συμφωνεί με τη μίσθωση, τη χρέωση ή το νόμισμα.")

            if row.public_uuid in seen:
                reject("public_uuid", "duplicate_uuid", "Το UUID εμφανίζεται πάνω από μία φορά στο ίδιο φύλλο.")
            seen.add(row.public_uuid)
            if sheet == charge_sheet:
                cycle = (row.lease_uuid, row.period_start)
                if cycle in cycles:
                    reject("period_start", "duplicate_rent_cycle", "Η μίσθωση έχει ήδη χρέωση για αυτήν την περίοδο.")
                cycles.add(cycle)

            resolved = {}
            for field, target_sheet in targets.items():
                uuid = getattr(row, field, None)
                if uuid is None:
                    continue
                target = indices.get(target_sheet, {}).get(uuid)
                if target is None and target_sheet in present:
                    reject(field, "unresolved_uuid", "Το UUID δεν προσδιορίζει μοναδική εγγραφή στο φύλλο στόχου.")
                resolved[field] = target

            share = resolved.get("rent_charge_payer_uuid")
            charge = resolved.get("rent_charge_uuid")
            if share:
                if getattr(row, "rent_charge_uuid", share.rent_charge_uuid) != share.rent_charge_uuid:
                    mismatch("rent_charge_payer_uuid")
                charge = charge or indices.get(charge_sheet, {}).get(share.rent_charge_uuid)
                if share.currency != row.currency:
                    mismatch("rent_charge_payer_uuid")
            if charge and (
                charge.currency != row.currency or getattr(row, "lease_uuid", charge.lease_uuid) != charge.lease_uuid
            ):
                mismatch("rent_charge_uuid" if "rent_charge_uuid" in columns else "rent_charge_payer_uuid")
            payer = resolved.get("lease_payer_uuid")
            lease_uuid = getattr(row, "lease_uuid", None) or (charge and charge.lease_uuid)
            if payer and lease_uuid and payer.lease_uuid != lease_uuid:
                mismatch("lease_payer_uuid")
            term = resolved.get("rent_term_uuid")
            if term and (term.lease_uuid != row.lease_uuid or term.currency != row.currency):
                mismatch("rent_term_uuid")
            payment = resolved.get("payment_uuid")
            if payment and (
                payment.currency != row.currency or (charge and payment.lease_uuid != charge.lease_uuid)
            ):
                mismatch("payment_uuid")
            if share and getattr(row, "target_uuid", share.rent_charge_uuid) not in (None, share.rent_charge_uuid):
                mismatch("target_uuid")
            settlement = resolved.get("rent_settlement_uuid")
            if settlement and (
                settlement.settlement_type != "deposit_offset"
                or settlement.rent_charge_payer_uuid != row.rent_charge_payer_uuid
                or settlement.amount != row.amount or settlement.currency != row.currency
            ):
                mismatch("rent_settlement_uuid")
