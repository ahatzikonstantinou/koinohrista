"""Read the personal building, owner and historical tenancy tables."""
from __future__ import annotations

from decimal import Decimal

from app.importer import AllocationShareRow, ApartmentRow, BuildingRow, LeaseRow, OwnerRow, RawSheet
from scripts._personal_cells import (
    _OIL_CM_TO_LITERS_DEFAULT, _ZERO, _clean_apt_name, _col_map, _dec, _dt, _find_col,
    _find_header_row, _flag, _is_summary_row, _norm, _text,
)

_HUNDRED = Decimal("100.0000")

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
        c_gender = _find_col(cmap, "προσφωνηση", "φυλο", "γενος")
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
