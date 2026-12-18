#!/usr/bin/env python3
"""Standalone one-off CLI utility for migrating personal `single_file.ods` to Koinohrista v2.

Lives intentionally outside `app/` so it can be removed after one-time personal migration
without leaving any legacy code or technical debt in the core application.

Supported modes:
  - `--to-xlsx <out.xlsx>`: Convert `single_file.ods` to a Canonical Human-Readable `.xlsx`
    via `ExcelExporter`.
  - `--import-direct`: Import `single_file.ods` directly into a v2 database via
    `WorkbookImportService` (Repositories + Pure Engines).
  - `--verify-parity`: Execute both pipelines (Direct DB Import vs. ODS -> Canonical `.xlsx`
    -> Standard Import) in isolated temporary Alembic-migrated SQLite databases and verify
    100% database state parity.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import unicodedata
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

# Ensure repository root is importable when executed directly as `python3.10.exe scripts/convert_personal_ods.py`
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.database import DATABASE_URL, _run_alembic_upgrade_head, create_db_engine
from app.db.models.iam import IamOrganization
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.exporter import ExcelExporter
from app.iam.interfaces import ActorContext
from app.importer import (
    AllocationShareRow,
    ApartmentRow,
    BuildingRow,
    CanonicalExcelAdapter,
    CarryoverRow,
    ExpenseBillRow,
    ImportCommitResult,
    ImportScope,
    LeaseRow,
    OilPurchaseRow,
    OilTankBalanceRow,
    OwnerRow,
    PaymentRow,
    RawSheet,
    RawWorkbook,
    WorkbookBundle,
    WorkbookImportService,
    read_spreadsheet,
)
from app.importer._cell_parsers import (
    clean_cell_value,
    parse_bool_cell,
    parse_date_cell,
    parse_decimal_cell,
)
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository

_ZERO = Decimal("0.0000")
_ONE_FX = Decimal("1.000000")
_HUNDRED = Decimal("100.0000")
_OIL_CM_TO_LITERS_DEFAULT = Decimal("20.0000")

DEFAULT_PRIMARY_BUILDING = "Ευδόξου 26"

# Explicitly excluded legacy / helper sheets (never imported)
IGNORED_SHEETS: frozenset[str] = frozenset(
    {
        "sheet1",
        "sheet2",
        "επισκοπηση",
        "οδηγιες χρησης",
        "αποδειξη",
        "πινακας κοινοχρηστων ευδοξου",
    }
)

# Nominal mills from docs/02_business_logic_and_formulas.md §2.1.2 (originally in excluded Sheet1)
_EUDOXOU_NOMINAL_MILLS: dict[str, tuple[Decimal, Decimal, str]] = {
    "ισογειο": (Decimal("8.0000"), Decimal("10.0000"), "Χατζηκωνσταντίνου Αντώνης"),
    "γκαραζ 1": (Decimal("4.5000"), Decimal("0.0000"), "Χατζηκωνσταντίνου Αντώνης"),
    "γκαραζ 2": (Decimal("4.5000"), Decimal("0.0000"), "Χατζηκωνσταντίνου Αντώνης"),
    "1ος εξωτερικο": (Decimal("9.0000"), Decimal("14.0000"), "Χατζηκωνσταντίνου Αχιλλέας"),
    "1ος εσωτερικο": (Decimal("9.0000"), Decimal("14.0000"), "Χατζηκωνσταντίνου Αχιλλέας"),
    "2ος εξωτερικο": (Decimal("9.0000"), Decimal("14.0000"), "Χατζηκωνσταντίνου Αχιλλέας"),
    "2ος εσωτερικο": (Decimal("9.0000"), Decimal("14.0000"), "Χατζηκωνσταντίνου Αχιλλέας"),
    "3ος εξωτερικο": (Decimal("11.0000"), Decimal("17.0000"), "Χατζηκωνσταντίνου Αντώνης"),
    "3ος εσωτερικο": (Decimal("11.0000"), Decimal("17.0000"), "Χατζηκωνσταντίνου Αντώνης"),
    "4ος": (Decimal("18.0000"), Decimal("0.0000"), "Χατζηκωνσταντίνου Αντώνης"),
    "γκαρσονιερα": (Decimal("7.0000"), Decimal("0.0000"), "Χατζηκωνσταντίνου Αντώνης"),
}

_GREEK_MONTHS: dict[str, int] = {
    "ιανουαριος": 1,
    "ιανουαριου": 1,
    "ιανουαριο": 1,
    "φεβρουαριος": 2,
    "φεβρουαριου": 2,
    "φεβρουαριο": 2,
    "μαρτιος": 3,
    "μαρτιου": 3,
    "μαρτιο": 3,
    "απριλιος": 4,
    "απριλιου": 4,
    "απριλιο": 4,
    "μαιος": 5,
    "μαιου": 5,
    "μαιο": 5,
    "ιουνιος": 6,
    "ιουνιου": 6,
    "ιουνιο": 6,
    "ιουλιος": 7,
    "ιουλιου": 7,
    "ιουλιο": 7,
    "αυγουστος": 8,
    "αυγουστου": 8,
    "αυγουστο": 8,
    "σεπτεμβριος": 9,
    "σεπτεμβριου": 9,
    "σεπτεμβριο": 9,
    "οκτωβριος": 10,
    "οκτωβριου": 10,
    "οκτωβριο": 10,
    "νοεμβριος": 11,
    "νοεμβριου": 11,
    "νοεμβριο": 11,
    "δεκεμβριος": 12,
    "δεκεμβριου": 12,
    "δεκεμβριο": 12,
}


@dataclass(frozen=True, slots=True)
class ConversionResult:
    """Result of parsing `single_file.ods` into a normalized `WorkbookBundle`."""

    bundle: WorkbookBundle
    processed_sheets: tuple[str, ...]
    ignored_sheets: tuple[str, ...]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ParityReport:
    """Result of comparing Direct DB Import vs. Canonical `.xlsx` Roundtrip Import."""

    is_identical: bool
    differences: tuple[str, ...]
    direct_counts: dict[str, int]
    roundtrip_counts: dict[str, int]


def _norm(value: Any) -> str:
    """Lowercase, strip Greek tonos/diacritics, and collapse whitespace."""
    cleaned = clean_cell_value(value)
    if cleaned is None:
        return ""
    text = unicodedata.normalize("NFD", str(cleaned).strip().lower())
    stripped = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return " ".join(stripped.split())


def _clean_apt_name(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    normed = _norm(cleaned)
    for suffix in (" (κλειστο)", "(κλειστο)"):
        if normed.endswith(suffix):
            idx = cleaned.lower().rfind("(")
            cleaned = cleaned[:idx].strip() if idx > 0 else cleaned
            break
    return cleaned or None


def _extract_leading_date(raw: str | None) -> date | None:
    if not raw:
        return None
    first_token = raw.strip().split()[0]
    try:
        return parse_date_cell(first_token, default=None)
    except ValueError:
        return None


def _text(row: tuple[Any, ...], idx: int | None) -> str | None:
    if idx is None or idx < 0 or idx >= len(row):
        return None
    val = clean_cell_value(row[idx])
    if val is None:
        return None
    s = str(val).strip()
    return s if s else None


def _dec(row: tuple[Any, ...], idx: int | None, default: Decimal | None = None) -> Decimal | None:
    if idx is None or idx < 0 or idx >= len(row):
        return default
    try:
        return parse_decimal_cell(row[idx], default=default)
    except ValueError:
        return default


def _dt(row: tuple[Any, ...], idx: int | None) -> date | None:
    if idx is None or idx < 0 or idx >= len(row):
        return None
    try:
        return parse_date_cell(row[idx], default=None)
    except ValueError:
        return None


def _flag(row: tuple[Any, ...], idx: int | None, default: bool = False) -> bool:
    if idx is None or idx < 0 or idx >= len(row):
        return default
    try:
        val = parse_bool_cell(row[idx], default=default)
        return default if val is None else val
    except ValueError:
        return default


def _parse_int(row: tuple[Any, ...], idx: int | None) -> int | None:
    d = _dec(row, idx)
    if d is None:
        return None
    return int(d)


def _parse_month(row: tuple[Any, ...], idx: int | None) -> int | None:
    num = _parse_int(row, idx)
    if num is not None and 1 <= num <= 12:
        return num
    t = _norm(_text(row, idx))
    return _GREEK_MONTHS.get(t)


def _normalize_mill_units(values: list[Decimal]) -> list[Decimal]:
    """Normalize legacy mill ratios to an exact 1000.0000‰ total."""
    units = [int(value * Decimal("10000")) for value in values]
    total = sum(units)
    if total <= 0:
        if not values:
            return []
        base_units = 10_000_000 // len(values)
        remainder_units = 10_000_000 % len(values)
        normalized_units = [base_units for _ in values]
        for index in range(remainder_units):
            normalized_units[index] += 1
        return [Decimal(unit) / Decimal("10000") for unit in normalized_units]

    base: list[int] = []
    remainders: list[int] = []
    for value_units in units:
        numerator = value_units * 10_000_000
        base.append(numerator // total)
        remainders.append(numerator % total)

    missing = 10_000_000 - sum(base)
    for index in sorted(range(len(base)), key=lambda i: (-remainders[i], i))[:missing]:
        base[index] += 1
    return [Decimal(unit) / Decimal("10000") for unit in base]


def _is_helper_header(header_norm: str) -> bool:
    return (
        "helper" in header_norm
        or "λεκτικο" in header_norm
        or header_norm in ("1η του μηνα", "συμβατικο ενοικιο", "υπολοιπο (παλιο)")
    )


def _is_summary_row(row: tuple[Any, ...]) -> bool:
    for cell in row[:4]:
        n = _norm(cell)
        if n in ("συνολο", "συνολα", "total", "totals", "μερικο συνολο"):
            return True
    return False


def _find_header_row(
    rows: tuple[tuple[Any, ...], ...],
    required_keywords: tuple[str, ...],
    *,
    start_idx: int = 0,
    max_scan: int = 40,
) -> int | None:
    end = min(len(rows), start_idx + max_scan)
    for r_idx in range(start_idx, end):
        norms = [_norm(c) for c in rows[r_idx]]
        if all(any(kw in cell for cell in norms) for kw in required_keywords):
            return r_idx
    return None


def _col_map(header_row: tuple[Any, ...]) -> dict[str, int]:
    """Map normalized non-helper header strings to column indices."""
    mapping: dict[str, int] = {}
    for idx, cell in enumerate(header_row):
        n = _norm(cell)
        if not n or _is_helper_header(n):
            continue
        if n not in mapping:
            mapping[n] = idx
    return mapping


def _find_col(col_map: dict[str, int], *candidates: str) -> int | None:
    for cand in candidates:
        if cand in col_map:
            return col_map[cand]
    for cand in candidates:
        for key, idx in col_map.items():
            if cand in key:
                return idx
    return None


def _normalize_gender(raw: str | None) -> str | None:
    n = _norm(raw)
    if n in ("κυριος", "κ.", "κ", "male", "m", "ανδρας"):
        return "male"
    if n in ("κυρια", "κα.", "κα", "female", "f", "γυναικα"):
        return "female"
    if n in ("neutral", "ουδετερο"):
        return "neutral"
    return None


def _parse_doorbells(sheet: RawSheet | None) -> dict[str, str]:
    """Extract extra doorbell names keyed by normalized apartment or tenant name."""
    if sheet is None:
        return {}
    h_idx = _find_header_row(sheet.rows, ("ονομα",))
    if h_idx is None:
        return {}
    cmap = _col_map(sheet.rows[h_idx])
    c_name = _find_col(cmap, "ονομα")
    c_extra = _find_col(cmap, "επιπλεον ονομα", "επιπλεον")
    c_floor = _find_col(cmap, "οροφος", "διαμερισμα")
    extras: dict[str, str] = {}
    for row in sheet.rows[h_idx + 1 :]:
        if not row or _is_summary_row(row):
            continue
        extra = _text(row, c_extra)
        if not extra:
            continue
        apt = _clean_apt_name(_text(row, c_floor))
        name = _text(row, c_name)
        if apt:
            extras[_norm(apt)] = extra
        if name:
            extras[_norm(name)] = extra
    return extras


def _parse_tenants_sheet(
    sheet: RawSheet | None,
    doorbell_extras: dict[str, str],
) -> tuple[list[BuildingRow], list[ApartmentRow], list[OwnerRow], list[LeaseRow], list[AllocationShareRow]]:
    """Parse `Ενοικιαστές`: building settings, current unit/owner table, and lease history."""
    buildings_by_addr: dict[str, BuildingRow] = {}
    apartments_by_key: dict[tuple[str, str], ApartmentRow] = {}
    owners_by_key: dict[tuple[str, str], OwnerRow] = {}
    leases: list[LeaseRow] = []
    legacy_weights: dict[tuple[str, str], tuple[Decimal, Decimal, Decimal]] = {}

    if sheet is None:
        return [], [], [], [], []

    rows = sheet.rows

    # 1. Building settings block (top rows before current status table)
    settings_h = _find_header_row(rows, ("οδος",), start_idx=0, max_scan=6)
    status_h = _find_header_row(rows, ("οδος", "διαμερισμα"), start_idx=0, max_scan=20)
    if settings_h is not None and (status_h is None or settings_h < status_h):
        cmap = _col_map(rows[settings_h])
        c_addr = _find_col(cmap, "οδος", "κτηριο")
        c_city = _find_col(cmap, "πολη")
        c_util = _find_col(cmap, "κοινοχρηστα", "περιλαμβανει")
        c_period = _find_col(cmap, "περιοδος", "κανονας")
        c_oil = _find_col(cmap, "δεξαμενη", "πετρελαιο")
        stop = status_h if status_h is not None else min(len(rows), settings_h + 6)
        for row in rows[settings_h + 1 : stop]:
            addr = _text(row, c_addr)
            if not addr or _norm(addr) in ("οδος", "τρεχουσα κατασταση", "ιστορικο μισθωτηριων"):
                continue
            inc_util = _flag(row, c_util, default=("ευδοξου" in _norm(addr)))
            raw_period = _norm(_text(row, c_period))
            rent_period = "mid_month_15" if ("15" in raw_period or "mid" in raw_period) else "calendar_month"
            has_oil = _flag(row, c_oil, default=inc_util)
            buildings_by_addr[addr] = BuildingRow(
                name=addr,
                address=addr,
                city=_text(row, c_city) or "Αθήνα",
                country_code="GR",
                base_currency="EUR",
                billing_model="monthly_actual",
                rent_period_type=rent_period,
                includes_utilities=inc_util,
                has_oil_tank=has_oil,
                oil_cm_to_liters=_OIL_CM_TO_LITERS_DEFAULT if has_oil else None,
            )

    # 2. Find lease history header (usually below status table, has start date / rent)
    history_h = _find_header_row(
        rows,
        ("οδος", "διαμερισμα", "εναρξη"),
        start_idx=(status_h + 1) if status_h is not None else 0,
        max_scan=len(rows),
    )

    # 3. Current status / Apartments & Owners block
    if status_h is not None and status_h != history_h:
        cmap = _col_map(rows[status_h])
        c_addr = _find_col(cmap, "οδος")
        c_apt = _find_col(cmap, "διαμερισμα")
        c_owner = _find_col(cmap, "ιδιοκτητης")
        c_floor = _find_col(cmap, "οροφος")
        c_gen = _find_col(cmap, "χιλιοστα γεν", "γενικα")
        c_heat = _find_col(cmap, "χιλιοστα θερμ", "χιλιοστα πετρ", "πετρελαιου")
        stop = history_h if history_h is not None else len(rows)
        for row in rows[status_h + 1 : stop]:
            if not row or _is_summary_row(row):
                continue
            addr = _text(row, c_addr)
            apt = _clean_apt_name(_text(row, c_apt))
            if not addr or not apt:
                continue
            if _norm(addr) in ("ιστορικο μισθωτηριων", "οδος"):
                break
            _ensure_building(buildings_by_addr, addr)
            nominal = _EUDOXOU_NOMINAL_MILLS.get(_norm(apt)) if "ευδοξου" in _norm(addr) else None
            gen_mills = _dec(row, c_gen)
            if gen_mills is None:
                gen_mills = nominal[0] if nominal else _ZERO
            heat_mills = _dec(row, c_heat)
            if heat_mills is None:
                heat_mills = nominal[1] if nominal else _ZERO
            apartments_by_key[(addr, apt)] = ApartmentRow(
                building_address=addr,
                name=apt,
                floor=_text(row, c_floor),
            )
            legacy_weights[(addr, apt)] = (gen_mills, heat_mills, gen_mills)
            owner_name = _text(row, c_owner) or (nominal[2] if nominal else None)
            if owner_name:
                owners_by_key[(addr, apt)] = OwnerRow(
                    building_address=addr,
                    apartment_name=apt,
                    owner_name=owner_name,
                    ownership_share_pct=_HUNDRED,
                    ownership_type="full_ownership",
                )

    # 4. Lease History block (`Ιστορικό Μισθωτηρίων`)
    if history_h is not None:
        cmap = _col_map(rows[history_h])
        c_addr = _find_col(cmap, "οδος")
        c_apt = _find_col(cmap, "διαμερισμα")
        c_tenant = _find_col(cmap, "ενοικιαστης", "ενοικος", "ονομα")
        c_start = _find_col(cmap, "ημ/νια εναρξης", "εναρξη")
        c_end = _find_col(cmap, "ημ/νια ληξης", "ληξη")
        c_rent = _find_col(cmap, "ενοικιο")
        c_gender = _find_col(cmap, "προσφωνηση", "φυλο")
        c_owner_occ = _find_col(cmap, "ιδιοκατοικηση", "ιδιοχρηση")
        c_notes = _find_col(cmap, "σημειωσεις")
        for row in rows[history_h + 1 :]:
            if not row or _is_summary_row(row):
                continue
            addr = _text(row, c_addr)
            apt = _clean_apt_name(_text(row, c_apt))
            tenant = _text(row, c_tenant)
            start_d = _dt(row, c_start)
            if not addr or not apt or not tenant or start_d is None:
                continue
            _ensure_building(buildings_by_addr, addr)
            if (addr, apt) not in apartments_by_key:
                nominal = _EUDOXOU_NOMINAL_MILLS.get(_norm(apt)) if "ευδοξου" in _norm(addr) else None
                apartments_by_key[(addr, apt)] = ApartmentRow(
                    building_address=addr,
                    name=apt,
                )
                legacy_weights[(addr, apt)] = (
                    nominal[0] if nominal else _ZERO,
                    nominal[1] if nominal else _ZERO,
                    nominal[0] if nominal else _ZERO,
                )
            end_d = _dt(row, c_end)
            is_active = end_d is None
            extra_bell = None
            notes_val = _text(row, c_notes)
            notes_norm = _norm(notes_val)
            owner_occ = _flag(row, c_owner_occ, default=False) or (
                "ιδιοκατοικ" in notes_norm or "ιδιοχρησ" in notes_norm
            )
            if is_active:
                extra_bell = doorbell_extras.get(_norm(apt)) or doorbell_extras.get(_norm(tenant))
            leases.append(
                LeaseRow(
                    building_address=addr,
                    apartment_name=apt,
                    tenant_name=tenant,
                    start_date=start_d,
                    end_date=end_d,
                    monthly_rent=_dec(row, c_rent, default=_ZERO) or _ZERO,
                    currency="EUR",
                    salutation_gender=_normalize_gender(_text(row, c_gender)),
                    extra_doorbell_name=extra_bell,
                    is_owner_occupied=owner_occ,
                    is_active=is_active,
                    notes=notes_val,
                )
            )

    allocation_shares: list[AllocationShareRow] = []
    apartments_by_building: dict[str, list[str]] = {}
    for building_address, apartment_name in sorted(apartments_by_key):
        apartments_by_building.setdefault(building_address, []).append(apartment_name)
        if (building_address, apartment_name) not in legacy_weights:
            nominal = _EUDOXOU_NOMINAL_MILLS.get(_norm(apartment_name)) if "ευδοξου" in _norm(building_address) else None
            legacy_weights[(building_address, apartment_name)] = (
                nominal[0] if nominal else _ZERO,
                nominal[1] if nominal else _ZERO,
                nominal[0] if nominal else _ZERO,
            )

    for building_address, apartment_names in apartments_by_building.items():
        profile_specs = (
            ("general", "General", 0),
            ("heating", "Heating", 1),
            ("elevator", "Elevator", 2),
        )
        for profile_code, profile_name, weight_index in profile_specs:
            values = [legacy_weights[(building_address, apartment_name)][weight_index] for apartment_name in apartment_names]
            normalized = _normalize_mill_units(values)
            for apartment_name, share_value in zip(apartment_names, normalized):
                allocation_shares.append(
                    AllocationShareRow(
                        building_address=building_address,
                        profile_name=profile_name,
                        apartment_name=apartment_name,
                        share_value=share_value,
                        profile_code=profile_code,
                        allocation_method="per_mill",
                        closed_unit_owner_pct=Decimal("100.0000"),
                        is_default=False,
                    )
                )

    return (
        list(buildings_by_addr.values()),
        list(apartments_by_key.values()),
        list(owners_by_key.values()),
        leases,
        allocation_shares,
    )


def _ensure_building(buildings_by_addr: dict[str, BuildingRow], addr: str) -> None:
    if addr in buildings_by_addr:
        return
    is_eudoxou = "ευδοξου" in _norm(addr)
    is_poseidonos = "ποσειδωνος" in _norm(addr)
    buildings_by_addr[addr] = BuildingRow(
        name=addr,
        address=addr,
        city="Αθήνα",
        country_code="GR",
        base_currency="EUR",
        billing_model="monthly_actual",
        rent_period_type="mid_month_15" if is_poseidonos else "calendar_month",
        includes_utilities=not is_poseidonos,
        has_oil_tank=is_eudoxou,
        oil_cm_to_liters=_OIL_CM_TO_LITERS_DEFAULT if is_eudoxou else None,
    )


def _parse_expense_bills(sheet: RawSheet | None, default_building: str) -> list[ExpenseBillRow]:
    """Parse `Λογαριασμοί κοινοχρήστων` (excluding Helper columns and summary rows)."""
    if sheet is None:
        return []
    h_idx = _find_header_row(sheet.rows, ("ετος", "μηνας", "ποσο"))
    if h_idx is None:
        return []
    cmap = _col_map(sheet.rows[h_idx])
    c_year = _find_col(cmap, "ετος")
    c_month = _find_col(cmap, "μηνας")
    c_addr = _find_col(cmap, "οδος")
    c_title = _find_col(cmap, "περιγραφη", "τιτλος")
    c_type = _find_col(cmap, "τυπος", "κατηγορια")
    c_date = _find_col(cmap, "ημ/νια", "ημερομηνια")
    c_amount = _find_col(cmap, "ποσο")

    bills: list[ExpenseBillRow] = []
    for row in sheet.rows[h_idx + 1 :]:
        if not row or _is_summary_row(row):
            continue
        year = _parse_int(row, c_year)
        month = _parse_month(row, c_month)
        title = _text(row, c_title)
        amount = _dec(row, c_amount)
        if year is None or month is None or not title or amount is None or amount <= _ZERO:
            continue
        raw_type = _norm(_text(row, c_type))
        category = "heating_oil" if "πετρελ" in raw_type else "general"
        addr = _text(row, c_addr) or default_building
        bills.append(
            ExpenseBillRow(
                building_address=addr,
                title=title,
                billing_year=year,
                billing_month=month,
                amount_base=amount,
                amount_original=amount,
                category=category,
                payer_responsibility="tenant",
                include_in_monthly_sheet=True,
                bill_date=_dt(row, c_date),
                currency_original="EUR",
                exchange_rate_to_base=_ONE_FX,
                base_currency="EUR",
            )
        )
    return bills


def _parse_tenant_payments(sheet: RawSheet | None) -> list[PaymentRow]:
    """Parse `Πληρωμές Ενοικιαστών` with 2-row grouped headers (Ενοίκιο / Κοινόχρηστα)."""
    if sheet is None:
        return []
    h_idx = _find_header_row(sheet.rows, ("ετος", "μηνας", "οδος", "διαμερισμα"))
    if h_idx is None:
        return []

    top_row = sheet.rows[h_idx]
    sub_row = sheet.rows[h_idx + 1] if (h_idx + 1) < len(sheet.rows) else ()
    has_sub_header = any(
        _norm(c) in ("ημ/νια", "ημερομηνια", "ποσο") for c in sub_row
    )
    data_start = h_idx + 2 if has_sub_header else h_idx + 1

    c_year = c_month = c_addr = c_apt = c_printed = c_notes = None
    c_rent_date = c_rent_amt = c_util_date = c_util_amt = None

    active_group = ""
    max_cols = max(len(top_row), len(sub_row))
    for idx in range(max_cols):
        t_norm = _norm(top_row[idx]) if idx < len(top_row) else ""
        s_norm = _norm(sub_row[idx]) if (has_sub_header and idx < len(sub_row)) else ""
        if t_norm:
            if "ενοικ" in t_norm and "ποσο" not in t_norm and "ημ" not in t_norm and "διαμερ" not in t_norm:
                active_group = "rent"
            elif "κοινοχρ" in t_norm and "ποσο" not in t_norm and "ημ" not in t_norm:
                active_group = "util"
            elif not _is_helper_header(t_norm):
                active_group = ""

        combined = f"{t_norm} {s_norm}".strip()
        if not combined or _is_helper_header(t_norm) or _is_helper_header(s_norm):
            continue

        if c_year is None and t_norm == "ετος":
            c_year = idx
        elif c_month is None and t_norm == "μηνας":
            c_month = idx
        elif c_addr is None and "οδος" in t_norm:
            c_addr = idx
        elif c_apt is None and "διαμερισμα" in t_norm:
            c_apt = idx
        elif c_printed is None and ("αποδειξη" in t_norm or "εκτυπωθ" in t_norm):
            c_printed = idx
        elif c_notes is None and "παρατηρησ" in t_norm:
            c_notes = idx
        elif active_group == "rent":
            if "ημ" in s_norm and c_rent_date is None:
                c_rent_date = idx
            elif ("πληρωμη" in s_norm or "ποσο" in s_norm) and c_rent_amt is None:
                c_rent_amt = idx
        elif active_group == "util":
            if "ημ" in s_norm and c_util_date is None:
                c_util_date = idx
            elif "πληρωμη" in s_norm:
                c_util_amt = idx
            elif "ποσο" in s_norm and c_util_amt is None:
                c_util_amt = idx

    payments: list[PaymentRow] = []
    for row in sheet.rows[data_start:]:
        if not row or _is_summary_row(row):
            continue
        year = _parse_int(row, c_year)
        month = _parse_month(row, c_month)
        addr = _text(row, c_addr)
        apt = _clean_apt_name(_text(row, c_apt))
        if not addr or not apt:
            continue
        printed = _flag(row, c_printed, default=False)
        notes=_text(row, c_notes)
        rent_amt = _dec(row, c_rent_amt)
        rent_dt = _dt(row, c_rent_date)
        if rent_amt is not None and rent_amt > _ZERO and rent_dt is not None:
            payments.append(
                PaymentRow(
                    building_address=addr,
                    apartment_name=apt,
                    payment_date=rent_dt,
                    amount_base=rent_amt,
                    amount_original=rent_amt,
                    payer_type="tenant",
                    payment_method="bank_transfer",
                    target_type="rent",
                    billing_year=year or rent_dt.year,
                    billing_month=month or rent_dt.month,
                    currency_original="EUR",
                    exchange_rate_to_base=_ONE_FX,
                    base_currency="EUR",
                    receipt_printed=printed,
                    notes=notes,
                )
            )

        util_amt = _dec(row, c_util_amt)
        util_dt = _dt(row, c_util_date)
        if util_amt is not None and util_amt > _ZERO and util_dt is not None:
            payments.append(
                PaymentRow(
                    building_address=addr,
                    apartment_name=apt,
                    payment_date=util_dt,
                    amount_base=util_amt,
                    amount_original=util_amt,
                    payer_type="tenant",
                    payment_method="bank_transfer",
                    target_type="common_charge_assessment",
                    billing_year=year or util_dt.year,
                    billing_month=month or util_dt.month,
                    currency_original="EUR",
                    exchange_rate_to_base=_ONE_FX,
                    base_currency="EUR",
                    receipt_printed=printed,
                    notes=notes,
                )
            )
    return payments


def _parse_receipts_carryovers(sheet: RawSheet | None) -> list[CarryoverRow]:
    """Parse `Αποδείξεις` into `CarryoverRow` records."""
    if sheet is None:
        return []
    h_idx = _find_header_row(sheet.rows, ("ετος", "μηνας", "οδος", "διαμερισμα"))
    if h_idx is None:
        return []
    cmap = _col_map(sheet.rows[h_idx])
    c_year = _find_col(cmap, "ετος")
    c_month = _find_col(cmap, "μηνας")
    c_addr = _find_col(cmap, "οδος")
    c_apt = _find_col(cmap, "διαμερισμα")
    c_tenant = _find_col(cmap, "ενοικος", "ενοικιαστης")
    c_date = _find_col(cmap, "ημ/νια", "ημερομηνια")
    c_bal = _find_col(cmap, "υπολοιπο")

    carryovers: list[CarryoverRow] = []
    for row in sheet.rows[h_idx + 1 :]:
        if not row or _is_summary_row(row):
            continue
        year = _parse_int(row, c_year)
        month = _parse_month(row, c_month)
        addr = _text(row, c_addr)
        apt = _clean_apt_name(_text(row, c_apt))
        tenant = _text(row, c_tenant)
        if year is None or month is None or not addr or not apt or not tenant:
            continue
        bal = _dec(row, c_bal, default=_ZERO)
        if bal is None:
            bal = _ZERO
        carryovers.append(
            CarryoverRow(
                building_address=addr,
                apartment_name=apt,
                billing_year=year,
                billing_month=month,
                tenant_name=tenant,
                carryover_balance=bal,
                issued_date=_dt(row, c_date),
            )
        )
    return carryovers


def _parse_oil_purchases(sheet: RawSheet | None, default_building: str) -> list[OilPurchaseRow]:
    """Parse `Αγορές πετρελαίου` left table (A:I), skipping Helper columns J:K."""
    if sheet is None:
        return []
    h_idx = _find_header_row(sheet.rows, ("λιτρα",))
    if h_idx is None:
        return []
    # Restrict header scan to left purchase table (columns before M / col 11)
    left_header = sheet.rows[h_idx][:11]
    cmap = _col_map(left_header)
    c_date = _find_col(cmap, "ημ/νια αγορας", "ημ/νια", "ημερομηνια")
    c_addr = _find_col(cmap, "οδος")
    c_liters = _find_col(cmap, "λιτρα")
    c_price = _find_col(cmap, "τιμη")
    c_total = _find_col(cmap, "συνολο", "συνολικο", "κοστος", "ποσο")
    c_supplier = _find_col(cmap, "προμηθευτης")
    c_invoice = _find_col(cmap, "τιμολογιο", "αρ.")
    c_paid = _find_col(cmap, "εξοφληση", "πληρωμη παροχου")

    purchases: list[OilPurchaseRow] = []
    for row in sheet.rows[h_idx + 1 :]:
        if not row or _is_summary_row(row):
            continue
        p_date = _dt(row, c_date)
        liters = _dec(row, c_liters)
        price = _dec(row, c_price)
        if p_date is None or liters is None or liters <= _ZERO or price is None or price <= _ZERO:
            continue
        total = _dec(row, c_total)
        if total is None or total <= _ZERO:
            total = (liters * price).quantize(Decimal("0.01"))
        purchases.append(
            OilPurchaseRow(
                building_address=_text(row, c_addr) or default_building,
                purchase_date=p_date,
                liters=liters,
                price_per_liter=price,
                total_cost=total,
                supplier_name=_text(row, c_supplier),
                invoice_number=_text(row, c_invoice),
                billing_year=p_date.year,
                billing_month=p_date.month,
                provider_paid_date=_dt(row, c_paid),
            )
        )
    return purchases


def _parse_oil_payments(sheet: RawSheet | None, default_building: str) -> list[PaymentRow]:
    """Parse `Πληρωμές πετρελαίου` (`Προκαταβολή` / `Πληρωμή`)."""
    if sheet is None:
        return []
    h_idx = _find_header_row(sheet.rows, ("διαμερισμα", "ποσο"))
    if h_idx is None:
        return []
    cmap = _col_map(sheet.rows[h_idx])
    c_type = _find_col(cmap, "τυπος")
    c_addr = _find_col(cmap, "οδος")
    c_apt = _find_col(cmap, "διαμερισμα")
    c_payer = _find_col(cmap, "ενοικος", "ενοικιαστης", "πληρωτης")
    c_date = _find_col(cmap, "ημ/νια πληρωμης", "ημ/νια", "ημερομηνια")
    c_amt = _find_col(cmap, "ποσο")
    c_ref = _find_col(cmap, "αγορα", "αφορα")

    payments: list[PaymentRow] = []
    for row in sheet.rows[h_idx + 1 :]:
        if not row or _is_summary_row(row):
            continue
        apt = _clean_apt_name(_text(row, c_apt))
        p_date = _dt(row, c_date)
        amt = _dec(row, c_amt)
        if not apt or p_date is None or amt is None or amt <= _ZERO:
            continue
        p_type = _norm(_text(row, c_type))
        notes = "Προκαταβολή πετρελαίου" if "προκαταβολ" in p_type else None
        payments.append(
            PaymentRow(
                building_address=_text(row, c_addr) or default_building,
                apartment_name=apt,
                payment_date=p_date,
                amount_base=amt,
                amount_original=amt,
                payer_name=_text(row, c_payer),
                payer_type="tenant",
                payment_method="bank_transfer",
                target_type="oil",
                billing_year=p_date.year,
                billing_month=p_date.month,
                reference_purchase_date=_dt(row, c_ref) or _extract_leading_date(_text(row, c_ref)),
                currency_original="EUR",
                exchange_rate_to_base=_ONE_FX,
                base_currency="EUR",
                notes=notes,
            )
        )
    return payments


def _parse_oil_tank_balances(sheet: RawSheet | None, default_building: str) -> list[OilTankBalanceRow]:
    """Parse `Υπόλοιπο πετρελαίου` (A:E measurement + H:N tenant charge, ignoring Helper col F)."""
    if sheet is None:
        return []
    h_idx = _find_header_row(sheet.rows, ("λιτρα",))
    if h_idx is None:
        return []
    header = sheet.rows[h_idx]
    left_map = _col_map(header[:6])
    right_map = {
        _norm(cell): idx
        for idx, cell in enumerate(header)
        if idx >= 6 and _norm(cell) and not _is_helper_header(_norm(cell))
    }

    c_ref = _find_col(left_map, "αγορα")
    c_date = _find_col(left_map, "ημ/νια", "ημερομηνια")
    c_cm = _find_col(left_map, "εκατοστα", "cm", "σταθμη")
    c_liters = _find_col(left_map, "λιτρα")
    c_val = _find_col(left_map, "αξια", "ποσο")

    c_addr = _find_col(right_map, "οδος")
    c_apt = _find_col(right_map, "διαμερισμα")
    c_tenant = _find_col(right_map, "ενοικος", "ενοικιαστης")
    c_settled = _find_col(right_map, "εξοφληση")

    balances: list[OilTankBalanceRow] = []
    for row in sheet.rows[h_idx + 1 :]:
        if not row or _is_summary_row(row):
            continue
        m_date = _dt(row, c_date)
        cm = _dec(row, c_cm)
        liters = _dec(row, c_liters)
        if m_date is None and cm is None and liters is None:
            continue
        if m_date is None:
            continue
        if liters is None and cm is not None:
            liters = cm * _OIL_CM_TO_LITERS_DEFAULT
        if liters is None:
            liters = _ZERO
        est_val = _dec(row, c_val, default=_ZERO) or _ZERO
        apt = _clean_apt_name(_text(row, c_apt))
        tenant = _text(row, c_tenant)
        unit_price = (est_val / liters).quantize(Decimal("0.0001")) if liters > _ZERO and est_val > _ZERO else None
        balances.append(
            OilTankBalanceRow(
                building_address=_text(row, c_addr) or default_building,
                measured_at=datetime(m_date.year, m_date.month, m_date.day, tzinfo=timezone.utc),
                level_cm=cm,
                liters=liters,
                unit_price=unit_price,
                estimated_value=est_val,
                measurement_type="move_in" if (apt or tenant) else "periodic",
                apartment_name=apt,
                tenant_name=tenant,
                reference_purchase_date=_dt(row, c_ref),
                settled_date=_dt(row, c_settled),
            )
        )
    return balances


def _parse_natural_gas(
    sheet: RawSheet | None,
    default_building: str,
) -> tuple[list[ExpenseBillRow], dict[str, dict[str, Any]]]:
    """Parse `Φυσικό αέριο` (multi-row grouped headers: Γκαρσονιέρα & 4ος hour-meters)."""
    if sheet is None:
        return [], {}
    h_idx = _find_header_row(sheet.rows, ("τυπος", "ημερομηνια"))
    if h_idx is None:
        h_idx = _find_header_row(sheet.rows, ("τυπος", "ημ/νια"))
    if h_idx is None:
        return [], {}

    top_row = sheet.rows[h_idx]
    sub_row = sheet.rows[h_idx + 1] if (h_idx + 1) < len(sheet.rows) else ()
    has_sub_header = any(
        _norm(c) in ("απο", "εως", "γκαρσονιερα", "4ος", "5ος") for c in sub_row
    )
    data_start = h_idx + 2 if has_sub_header else h_idx + 1

    c_type = c_date = c_from = c_to = c_period = None
    c_meter_studio = c_meter_4th = c_meter_5th = c_paid = c_amt = None

    active_group = ""
    max_cols = max(len(top_row), len(sub_row))
    for idx in range(max_cols):
        t_norm = _norm(top_row[idx]) if idx < len(top_row) else ""
        s_norm = _norm(sub_row[idx]) if (has_sub_header and idx < len(sub_row)) else ""
        if t_norm and not _is_helper_header(t_norm):
            if "περιοδ" in t_norm:
                active_group = "period"
            elif "ωρομετρ" in t_norm or "ωρωμετρ" in t_norm:
                active_group = "meter"
            elif "απο προηγ" in t_norm or "%" in t_norm or "€" in t_norm or "πληρωμη" == t_norm:
                active_group = "derived"
            else:
                active_group = ""

        if c_type is None and t_norm == "τυπος":
            c_type = idx
        elif c_date is None and ("ημερομηνια" in t_norm or "ημ/νια" in t_norm):
            c_date = idx
        elif active_group == "period":
            if s_norm == "απο" and c_from is None:
                c_from = idx
            elif s_norm == "εως" and c_to is None:
                c_to = idx
            elif not has_sub_header and c_period is None:
                c_period = idx
        elif active_group == "meter":
            meter_label = s_norm if has_sub_header else t_norm
            if "γκαρσονιερ" in meter_label and c_meter_studio is None:
                c_meter_studio = idx
            elif "4ος" in meter_label and c_meter_4th is None:
                c_meter_4th = idx
            elif "5ος" in meter_label and c_meter_5th is None:
                c_meter_5th = idx
        elif t_norm == "πληρωμη" and c_paid is None:
            c_paid = idx
        elif t_norm == "ποσο" and c_amt is None:
            c_amt = idx

    bills: list[ExpenseBillRow] = []
    for row in sheet.rows[data_start:]:
        if not row or _is_summary_row(row):
            continue
        b_type = _text(row, c_type)
        b_date = _dt(row, c_date)
        if not b_type or b_date is None:
            continue

        m_studio = _dec(row, c_meter_studio)
        m_4th = _dec(row, c_meter_4th)
        m_5th = _dec(row, c_meter_5th)

        amt = _dec(row, c_amt)
        if amt is None or amt <= _ZERO:
            continue

        d_from = _dt(row, c_from)
        d_to = _dt(row, c_to)
        if d_from and d_to:
            period = f"{d_from.strftime('%d/%m/%Y')} - {d_to.strftime('%d/%m/%Y')}"
        else:
            period = _text(row, c_period) or f"{b_date.month:02d}/{b_date.year}"

        notes_parts = []
        if m_studio is not None:
            notes_parts.append(f"Γκαρσονιέρα={m_studio}h")
        if m_4th is not None:
            notes_parts.append(f"4ος={m_4th}h")
        if m_5th is not None:
            notes_parts.append(f"5ος={m_5th}h")

        bills.append(
            ExpenseBillRow(
                building_address=default_building,
                title=f"Φυσικό αέριο ({b_type}) {period}",
                billing_year=b_date.year,
                billing_month=b_date.month,
                amount_base=amt,
                amount_original=amt,
                category="natural_gas",
                payer_responsibility="owner",
                include_in_monthly_sheet=False,
                bill_date=b_date,
                provider_paid_date=_dt(row, c_paid),
                currency_original="EUR",
                exchange_rate_to_base=_ONE_FX,
                base_currency="EUR",
                notes=" | ".join(notes_parts) if notes_parts else None,
            )
        )
    return bills


def parse_personal_ods(
    source: Path | str | bytes,
    *,
    filename: str | None = None,
) -> ConversionResult:
    """Parse `single_file.ods` into a v2 `WorkbookBundle`, excluding all Helper sheets/columns."""
    raw_wb: RawWorkbook = read_spreadsheet(source, filename=filename)
    by_norm_name: dict[str, RawSheet] = {}
    ignored: list[str] = []
    processed: list[str] = []

    for sheet in raw_wb.sheets:
        n = _norm(sheet.name)
        if n in IGNORED_SHEETS:
            ignored.append(sheet.name)
        else:
            by_norm_name[n] = sheet

    def _pick(*names: str) -> RawSheet | None:
        for name in names:
            s = by_norm_name.get(name)
            if s is not None:
                processed.append(s.name)
                return s
        return None

    doorbells_sheet = _pick("κουδουνια")
    tenants_sheet = _pick("ενοικιαστες")
    bills_sheet = _pick("λογαριασμοι κοινοχρηστων")
    payments_sheet = _pick("πληρωμες ενοικιαστων")
    receipts_sheet = _pick("αποδειξεις")
    oil_purchases_sheet = _pick("αγορες πετρελαιου")
    oil_payments_sheet = _pick("πληρωμες πετρελαιου")
    oil_balance_sheet = _pick("υπολοιπο πετρελαιου")
    gas_sheet = _pick("φυσικο αεριο")

    doorbell_extras = _parse_doorbells(doorbells_sheet)
    buildings, apartments, owners, leases, allocation_shares = _parse_tenants_sheet(
        tenants_sheet,
        doorbell_extras,
    )

    primary_building = (
        next((b.address for b in buildings if b.includes_utilities), None)
        or (buildings[0].address if buildings else DEFAULT_PRIMARY_BUILDING)
    )

    expense_bills = _parse_expense_bills(bills_sheet, primary_building)
    gas_bills = _parse_natural_gas(gas_sheet, primary_building)
    expense_bills.extend(gas_bills)

    payments = _parse_tenant_payments(payments_sheet)
    payments.extend(_parse_oil_payments(oil_payments_sheet, primary_building))
    carryovers = _parse_receipts_carryovers(receipts_sheet)
    oil_purchases = _parse_oil_purchases(oil_purchases_sheet, primary_building)
    oil_balances = _parse_oil_tank_balances(oil_balance_sheet, primary_building)

    # Ensure any building referenced by bills/payments/oil exists in `buildings`
    b_map = {b.address: b for b in buildings}
    for addr in (
        [b.building_address for b in expense_bills]
        + [p.building_address for p in payments]
        + [c.building_address for c in carryovers]
        + [op.building_address for op in oil_purchases]
        + [ob.building_address for ob in oil_balances]
    ):
        _ensure_building(b_map, addr)
    buildings = list(b_map.values())

    bundle = WorkbookBundle(
        source_format="personal_ods",
        exported_at=datetime.now(timezone.utc).isoformat(),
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
    return ConversionResult(
        bundle=bundle,
        processed_sheets=tuple(processed),
        ignored_sheets=tuple(ignored),
    )


def _bootstrap_cli_actor(
    session: Session,
    *,
    organization_name: str = "Default Organization",
    actor_email: str = "cli-migrator@koinohrista.local",
) -> tuple[IamOrganization, ActorContext]:
    """Ensure target organization and an Org_Admin actor exist for CLI import."""
    org = session.execute(
        select(IamOrganization).where(IamOrganization.name == organization_name)
    ).scalar_one_or_none()
    if org is None:
        org = IamOrganization(name=organization_name, subscription_tier="pro")
        session.add(org)
        session.flush()

    iam_repo = SQLAlchemyIAMRepository(session)
    user = iam_repo.get_user_by_email(actor_email)
    if user is None:
        user = iam_repo.create_user(
            IamUserRecord(
                email=actor_email,
                password_hash="cli-one-off-migrator-disabled-login",
                is_active=True,
            )
        )
    assert user.id is not None and org.id is not None
    existing_roles = iam_repo.list_active_user_roles(user.id, organization_id=org.id)
    if not any(r.role == "building_admin" and r.scope_type == "organization" for r in existing_roles):
        iam_repo.grant_user_role(
            IamUserRoleRecord(
                user_id=user.id,
                organization_id=org.id,
                role="building_admin",
                scope_type="organization",
            )
        )
    session.commit()
    actor = ActorContext(
        user_uuid=user.public_uuid,
        organization_uuid=org.public_uuid,
        active_role="building_admin",
    )
    return org, actor


def _snapshot_database_state(session: Session, organization_id: int) -> dict[str, Any]:
    """Capture a canonical, ID/UUID-independent snapshot of all persisted v2 domain records."""
    b_repo = SQLAlchemyBuildingRepository(session)
    l_repo = SQLAlchemyLedgerRepository(session)

    buildings = sorted(
        b_repo.list_buildings(organization_id=organization_id, active_only=False),
        key=lambda b: (b.address, b.name),
    )
    snap: dict[str, Any] = {
        "buildings": [],
        "apartments": [],
        "owners": [],
        "allocation_shares": [],
        "leases": [],
        "expense_bills": [],
        "payments": [],
        "oil_purchases": [],
        "oil_tank_balances": [],
        "statements": [],
        "assessments": [],
    }

    for b in buildings:
        assert b.id is not None
        b_key = b.address or b.name
        snap["buildings"].append(
            {
                "name": b.name,
                "address": b.address,
                "city": b.city,
                "country_code": b.country_code,
                "base_currency": b.base_currency,
                "billing_model": b.billing_model,
                "rent_period_type": b.rent_period_type,
                "includes_utilities": b.includes_utilities,
                "has_oil_tank": b.has_oil_tank,
                "oil_cm_to_liters": str(b.oil_cm_to_liters) if b.oil_cm_to_liters is not None else None,
            }
        )
        apts = sorted(
            b_repo.list_apartments_for_building(b.id, organization_id=organization_id, active_only=False),
            key=lambda a: a.name,
        )
        apts_by_id = {a.id: a.name for a in apts if a.id is not None}

        for a in apts:
            assert a.id is not None
            snap["apartments"].append(
                {
                    "building": b_key,
                    "name": a.name,
                    "floor": a.floor,
                }
            )
            for o in sorted(
                b_repo.list_unit_owners_for_apartment(a.id, organization_id=organization_id, active_only=False),
                key=lambda x: x.owner_name,
            ):
                snap["owners"].append(
                    {
                        "building": b_key,
                        "apartment": a.name,
                        "owner_name": o.owner_name,
                        "share_pct": str(o.ownership_share_pct),
                        "ownership_type": o.ownership_type,
                    }
                )
            for lease in sorted(
                b_repo.list_leases_for_apartment(a.id, organization_id=organization_id),
                key=lambda x: (x.start_date.isoformat(), x.tenant_name),
            ):
                snap["leases"].append(
                    {
                        "building": b_key,
                        "apartment": a.name,
                        "tenant_name": lease.tenant_name,
                        "start_date": lease.start_date.isoformat(),
                        "end_date": lease.end_date.isoformat() if lease.end_date else None,
                        "monthly_rent": str(lease.monthly_rent),
                        "salutation_gender": lease.salutation_gender,
                        "extra_doorbell_name": lease.extra_doorbell_name,
                        "is_owner_occupied": lease.is_owner_occupied,
                        "is_active": lease.is_active,
                    }
                )

        for profile in sorted(
            b_repo.list_allocation_profiles_for_building(b.id, organization_id=organization_id),
            key=lambda p: (p.code, p.name),
        ):
            for share in sorted(profile.shares, key=lambda s: apts_by_id.get(s.apartment_id, "")):
                snap["allocation_shares"].append(
                    {
                        "building": b_key,
                        "profile_name": profile.name,
                        "profile_code": profile.code,
                        "apartment": apts_by_id.get(share.apartment_id),
                        "share_value": str(Decimal(str(share.share_value)).normalize()),
                        "allocation_method": profile.allocation_method,
                        "closed_unit_owner_pct": str(Decimal(str(profile.closed_unit_owner_pct)).normalize()),
                        "is_default": profile.is_default,
                    }
                )

        for bill in sorted(
            l_repo.list_expense_bills(b.id, organization_id=organization_id),
            key=lambda x: (x.billing_year, x.billing_month, x.category, x.title, str(x.amount_base)),
        ):
            snap["expense_bills"].append(
                {
                    "building": b_key,
                    "title": bill.title,
                    "category": bill.category,
                    "year": bill.billing_year,
                    "month": bill.billing_month,
                    "amount_base": str(bill.amount_base),
                    "bill_date": bill.bill_date.isoformat() if bill.bill_date else None,
                    "include_in_monthly_sheet": bill.include_in_monthly_sheet,
                    "notes": bill.notes,
                }
            )

        pmt_entries: list[dict[str, Any]] = []
        for pmt in l_repo.list_payments(b.id, organization_id=organization_id):
            assert pmt.id is not None
            allocs = l_repo.list_allocations_for_payment(pmt.id, organization_id=organization_id)
            alloc_summary = sorted(
                (al.target_type, al.billing_year, al.billing_month, str(al.allocated_amount))
                for al in allocs
            )
            pmt_entries.append(
                {
                    "building": b_key,
                    "apartment": apts_by_id.get(pmt.apartment_id),
                    "payment_date": pmt.payment_date.isoformat(),
                    "amount_base": str(pmt.amount_base),
                    "payer_type": pmt.payer_type,
                    "receipt_flag": pmt.receipt_file_metadata_flag,
                    "notes": pmt.notes,
                    "allocations": alloc_summary,
                }
            )
        snap["payments"].extend(
            sorted(
                pmt_entries,
                key=lambda x: (
                    x["building"],
                    x["apartment"] or "",
                    x["payment_date"],
                    x["amount_base"],
                    json.dumps(x["allocations"]),
                ),
            )
        )

        for op in sorted(
            b_repo.list_oil_purchases(b.id, organization_id=organization_id),
            key=lambda x: (x.purchase_date.isoformat(), str(x.liters), str(x.total_cost)),
        ):
            snap["oil_purchases"].append(
                {
                    "building": b_key,
                    "purchase_date": op.purchase_date.isoformat(),
                    "liters": str(op.liters),
                    "price_per_liter": str(op.price_per_liter),
                    "total_cost": str(op.total_cost),
                    "supplier_name": op.supplier_name,
                    "invoice_number": op.invoice_number,
                }
            )

        for ob in sorted(
            b_repo.list_oil_tank_balances(b.id, organization_id=organization_id),
            key=lambda x: (x.measured_at.isoformat(), x.measurement_type, str(x.liters)),
        ):
            snap["oil_tank_balances"].append(
                {
                    "building": b_key,
                    "measured_at": ob.measured_at.isoformat(),
                    "level_cm": str(ob.level_cm) if ob.level_cm is not None else None,
                    "liters": str(ob.liters),
                    "estimated_value": str(ob.estimated_value),
                    "measurement_type": ob.measurement_type,
                    "apartment": apts_by_id.get(ob.apartment_id) if ob.apartment_id else None,
                }
            )

        for stmt in sorted(
            l_repo.list_statements_for_building(b.id, organization_id=organization_id),
            key=lambda x: (x.year, x.month),
        ):
            assert stmt.id is not None
            snap["statements"].append(
                {
                    "building": b_key,
                    "year": stmt.year,
                    "month": stmt.month,
                    "status": stmt.status,
                    "currency": stmt.currency,
                    "total_amount": str(stmt.total_amount),
                }
            )
            for assess in sorted(
                l_repo.list_assessments_for_statement(stmt.id, organization_id=organization_id),
                key=lambda x: (apts_by_id.get(x.apartment_id, ""), x.payer_responsibility),
            ):
                snap["assessments"].append(
                    {
                        "building": b_key,
                        "year": stmt.year,
                        "month": stmt.month,
                        "apartment": apts_by_id.get(assess.apartment_id),
                        "payer_responsibility": assess.payer_responsibility,
                        "amount_due": str(assess.amount_due),
                        "amount_paid": str(assess.amount_paid),
                        "balance_due": str(assess.balance_due),
                        "status": assess.status,
                    }
                )

    return snap


def verify_parity(bundle: WorkbookBundle) -> ParityReport:
    """Verify 100% DB state parity between Direct DB Import and Canonical `.xlsx` Roundtrip Import."""
    with tempfile.TemporaryDirectory(prefix="koinohrista_parity_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        db_direct_path = tmp_path / "direct.db"
        db_roundtrip_path = tmp_path / "roundtrip.db"

        eng_direct = create_db_engine(f"sqlite:///{db_direct_path.as_posix()}")
        eng_roundtrip = create_db_engine(f"sqlite:///{db_roundtrip_path.as_posix()}")
        try:
            _run_alembic_upgrade_head(eng_direct)
            _run_alembic_upgrade_head(eng_roundtrip)

            SessionDirect = sessionmaker(bind=eng_direct, autoflush=False, autocommit=False, expire_on_commit=False)
            SessionRoundtrip = sessionmaker(
                bind=eng_roundtrip, autoflush=False, autocommit=False, expire_on_commit=False
            )

            # Path A: Direct DB Import
            with SessionDirect() as sess_a:
                org_a, actor_a = _bootstrap_cli_actor(sess_a)
                assert org_a.id is not None
                WorkbookImportService(sess_a).commit(
                    bundle,
                    actor_a,
                    scope=ImportScope(import_strategy="append_upsert"),
                    mode="personal_ods_direct",
                    skip_preview_token=True,
                )
                snap_direct = _snapshot_database_state(sess_a, org_a.id)

            # Path B: ODS -> Canonical .xlsx -> Standard Import
            xlsx_bytes = ExcelExporter().export_bundle_to_xlsx(bundle)
            parsed = CanonicalExcelAdapter().parse_file(xlsx_bytes, filename="personal_canonical.xlsx")
            if parsed.has_errors:
                err_msgs = tuple(
                    f"Canonical parse error ({w.sheet_name} row {w.row_number}): {w.message}"
                    for w in parsed.warnings
                    if w.severity == "error"
                )
                return ParityReport(
                    is_identical=False,
                    differences=err_msgs,
                    direct_counts={k: len(v) for k, v in snap_direct.items()},
                    roundtrip_counts={},
                )

            with SessionRoundtrip() as sess_b:
                org_b, actor_b = _bootstrap_cli_actor(sess_b)
                assert org_b.id is not None
                WorkbookImportService(sess_b).commit(
                    parsed.bundle,
                    actor_b,
                    scope=ImportScope(import_strategy="append_upsert"),
                    mode="standard",
                    skip_preview_token=True,
                )
                snap_roundtrip = _snapshot_database_state(sess_b, org_b.id)
        finally:
            eng_direct.dispose()
            eng_roundtrip.dispose()

    diffs: list[str] = []
    for section in snap_direct:
        if snap_direct[section] != snap_roundtrip[section]:
            diffs.append(
                f"Section '{section}' differs: direct={len(snap_direct[section])} vs "
                f"roundtrip={len(snap_roundtrip[section])}"
            )
            for idx, (a_item, b_item) in enumerate(zip(snap_direct[section], snap_roundtrip[section])):
                if a_item != b_item:
                    diffs.append(f"  [{section}#{idx}] direct={a_item} != roundtrip={b_item}")
                    break

    return ParityReport(
        is_identical=len(diffs) == 0,
        differences=tuple(diffs),
        direct_counts={k: len(v) for k, v in snap_direct.items()},
        roundtrip_counts={k: len(v) for k, v in snap_roundtrip.items()},
    )


def import_bundle_direct(
    bundle: WorkbookBundle,
    *,
    database_url: str | None = None,
    organization_name: str = "Default Organization",
    actor_email: str = "cli-migrator@koinohrista.local",
    strategy: str = "append_upsert",
) -> ImportCommitResult:
    """Import a `WorkbookBundle` directly into the configured v2 database."""
    target_url = (database_url or "").strip() or DATABASE_URL
    eng = create_db_engine(target_url)
    try:
        _run_alembic_upgrade_head(eng)
        SessionMaker = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)
        with SessionMaker() as session:
            _, actor = _bootstrap_cli_actor(
                session, organization_name=organization_name, actor_email=actor_email
            )
            return WorkbookImportService(session).commit(
                bundle,
                actor,
                scope=ImportScope(import_strategy=strategy),
                mode="personal_ods_direct",
                skip_preview_token=True,
            )
    finally:
        eng.dispose()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="One-off CLI converter & migrator for personal `single_file.ods` -> Koinohrista v2."
    )
    parser.add_argument("input_ods", type=Path, help="Path to personal `.ods` workbook (e.g. single_file.ods)")
    parser.add_argument("--to-xlsx", type=Path, default=None, help="Output path for Canonical `.xlsx` workbook")
    parser.add_argument("--theme", type=str, default="corporate_navy", help="ExcelTheme preset name")
    parser.add_argument("--import-direct", action="store_true", help="Import bundle directly into v2 database")
    parser.add_argument("--verify-parity", action="store_true", help="Verify 100%% Direct vs. Canonical .xlsx parity")
    parser.add_argument("--database-url", type=str, default=None, help="Target SQLAlchemy DATABASE_URL")
    parser.add_argument("--organization", type=str, default="Default Organization", help="Target organization name")
    parser.add_argument("--strategy", choices=("append_upsert", "replace_scope"), default="append_upsert")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if not args.to_xlsx and not args.import_direct and not args.verify_parity:
        parser.error("Specify at least one action: --to-xlsx, --import-direct, or --verify-parity.")

    conv = parse_personal_ods(args.input_ods)
    print(
        f"[convert_personal_ods] Parsed '{args.input_ods.name}': "
        f"{conv.bundle.total_rows} rows across {len(conv.processed_sheets)} sheets "
        f"(ignored {len(conv.ignored_sheets)} helper/legacy sheets)."
    )

    if args.verify_parity:
        report = verify_parity(conv.bundle)
        if not report.is_identical:
            print("[verify-parity] FAILED — differences detected:", file=sys.stderr)
            for diff in report.differences:
                print(f"  - {diff}", file=sys.stderr)
            return 1
        print(f"[verify-parity] PASSED — 100% DB state parity verified ({report.direct_counts}).")

    if args.to_xlsx:
        xlsx_bytes = ExcelExporter(theme=args.theme).export_bundle_to_xlsx(conv.bundle)
        args.to_xlsx.parent.mkdir(parents=True, exist_ok=True)
        args.to_xlsx.write_bytes(xlsx_bytes)
        print(f"[to-xlsx] Wrote canonical workbook to '{args.to_xlsx}' ({len(xlsx_bytes)} bytes).")

    if args.import_direct:
        result = import_bundle_direct(
            conv.bundle,
            database_url=args.database_url,
            organization_name=args.organization,
            strategy=args.strategy,
        )
        print(
            f"[import-direct] Committed ({result.import_strategy}): "
            f"buildings=+{result.buildings_created}/~{result.buildings_updated}, "
            f"apartments=+{result.apartments_created}/~{result.apartments_updated}, "
            f"leases=+{result.leases_created}/~{result.leases_updated}, "
            f"bills=+{result.expense_bills_created}/~{result.expense_bills_updated}, "
            f"payments=+{result.payments_created}/~{result.payments_updated}, "
            f"oil_purchases=+{result.oil_purchases_created}, "
            f"statements={result.statements_recalculated}."
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
