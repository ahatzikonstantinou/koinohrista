"""ExportScope filtering, Silo isolation, and IBAN/ΑΦΜ masking helpers."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol, runtime_checkable

from app.exporter._finance_rows import scoped_finance_rows
from app.exporter._oil_rows import scoped_oil_rows
from app.exporter._worksheet_writer import sanitize_formula_cell
from app.exporter._rent_rows import scoped_rent_rows
from app.importer.schema import (
    CANONICAL_SHEETS,
    FINANCE_LEDGER_SHEETS,
    OIL_LEDGER_SHEETS,
    RENT_LEDGER_SHEETS,
    SHEET_ADVANCE_REQUESTS,
    SHEET_ADVANCE_SETTLEMENTS,
    SHEET_ALLOCATION_PROFILES,
    SHEET_APARTMENTS_OWNERS,
    SHEET_BUILDINGS,
    SHEET_CARRYOVERS,
    SHEET_CREDIT_ENTRIES,
    SHEET_CREDIT_SOURCES,
    SHEET_EXPENSE_BILLS,
    SHEET_LEASES,
    SHEET_LEASE_PAYERS,
    SHEET_METER_READINGS,
    SHEET_OCCUPANCY_PERIODS,
    SHEET_OIL_MEASUREMENTS,
    SHEET_OIL_PURCHASES,
    SHEET_OIL_SETTLEMENTS,
    SHEET_PAYMENTS,
    SHEET_RENT_CHARGE_PAYERS,
    SHEET_RENT_PAYMENTS,
    SHEET_RENT_PAYMENT_ALLOCATIONS,
    SHEET_SUBMETER_PARTICIPANTS,
    SHEET_TITLES_EN,
    AllocationShareRow,
    CarryoverRow,
    ExpenseBillRow,
    LeaseRow,
    OilPurchaseRow,
    OilTankBalanceRow,
    OwnerRow,
    PaymentRow,
    WorkbookBundle,
)


@runtime_checkable
class IbanCryptoPort(Protocol):
    """Minimal protocol for decrypting encrypted IBAN tokens without coupling to app.iam."""

    def decrypt_iban(self, token: str) -> str: ...


_ALLOWED_SILOS: frozenset[str] = frozenset({"ALL", "BUILDING_SILO", "OWNERSHIP_SILO", "TENANCY_SILO"})
_SENSITIVE_TAX_KEYS: tuple[str, ...] = ("afm", "αφμ", "tax_id", "tin", "vat")
_IBAN_STRIP_RE = re.compile(r"[\s-]+")
EXPORT_SHEETS = (*CANONICAL_SHEETS, *RENT_LEDGER_SHEETS, *OIL_LEDGER_SHEETS, *FINANCE_LEDGER_SHEETS)


def mask_iban_text(iban: str) -> str:
    """Normalize and mask an IBAN preserving at most the first 4 and last 4 characters."""
    cleaned = _IBAN_STRIP_RE.sub("", iban).upper()
    if not cleaned or not cleaned.isalnum() or len(cleaned) < 5 or len(cleaned) > 34:
        raise ValueError("IBAN must be an alphanumeric string between 5 and 34 characters.")
    if len(cleaned) <= 8:
        visible_tail = cleaned[-4:]
        return f"{'*' * (len(cleaned) - len(visible_tail))}{visible_tail}"
    return f"{cleaned[:4]}{'*' * (len(cleaned) - 8)}{cleaned[-4:]}"


def mask_tax_id(tax_id: str | None) -> str | None:
    """Mask a tax identifier (ΑΦΜ/TIN), preserving at most the trailing 3 characters."""
    if tax_id is None:
        return None
    cleaned = tax_id.strip()
    if not cleaned:
        return None
    if "*" in cleaned:
        return sanitize_formula_cell(cleaned)
    if len(cleaned) <= 4:
        return "*" * len(cleaned)
    return f"{'*' * (len(cleaned) - 3)}{cleaned[-3:]}"


def sanitize_iban_value(raw_iban: str | None) -> str | None:
    """Ensure any exported IBAN string is masked and never leaks plain-text banking details."""
    if raw_iban is None:
        return None
    stripped = raw_iban.strip()
    if not stripped:
        return None
    if "*" in stripped:
        return sanitize_formula_cell(stripped)
    try:
        return mask_iban_text(stripped)
    except ValueError:
        if len(stripped) <= 4:
            return "****"
        return f"{'*' * max(4, len(stripped) - 4)}{stripped[-4:]}"


def sanitize_identifiers_dict(data: Mapping[str, Any] | None) -> dict[str, Any]:
    """Sanitize property/meter metadata dicts against IBAN/ΑΦΜ leakage and formula injection."""
    if not data:
        return {}
    sanitized: dict[str, Any] = {}
    for key, val in data.items():
        key_str = str(key)
        key_lower = key_str.lower()
        if val is None:
            sanitized[key_str] = None
        elif "iban" in key_lower:
            sanitized[key_str] = sanitize_iban_value(str(val))
        elif any(tok in key_lower for tok in _SENSITIVE_TAX_KEYS):
            sanitized[key_str] = mask_tax_id(str(val))
        elif isinstance(val, str):
            sanitized[key_str] = sanitize_formula_cell(val)
        else:
            sanitized[key_str] = val
    return sanitized


def decrypt_and_mask_iban(
    encrypted_token: str | None,
    crypto_service: IbanCryptoPort | None,
) -> str | None:
    """Decrypt an encrypted IBAN token via `IbanCryptoPort` and immediately mask it."""
    if not encrypted_token:
        return None
    if crypto_service is None:
        return "****"
    try:
        plaintext = crypto_service.decrypt_iban(encrypted_token)
        return mask_iban_text(plaintext)
    except Exception:
        return "****"


_SECTION_ALIASES = {
    "buildings": SHEET_BUILDINGS,
    "apartments_owners": SHEET_APARTMENTS_OWNERS,
    "occupancy_periods": SHEET_OCCUPANCY_PERIODS,
    "allocation_shares": SHEET_ALLOCATION_PROFILES,
    "leases": SHEET_LEASES,
    "expense_bills": SHEET_EXPENSE_BILLS,
    "payments": SHEET_PAYMENTS,
    "carryovers": SHEET_CARRYOVERS,
    "oil_purchases": SHEET_OIL_PURCHASES,
    "oil_measurements": SHEET_OIL_MEASUREMENTS,
    "oil_settlements": SHEET_OIL_SETTLEMENTS,
    **{
        field: sheet
        for sheet, (field, _) in {**RENT_LEDGER_SHEETS, **OIL_LEDGER_SHEETS, **FINANCE_LEDGER_SHEETS}.items()
    },
}
_SECTION_IDS = {sheet: key for key, sheet in _SECTION_ALIASES.items()}


@dataclass(frozen=True, slots=True)
class ExportScope:
    """Filtering scope for Silo-isolated, building/unit-scoped, and section-filtered `.xlsx` exports."""

    building_uuids: frozenset[str] | None = None
    apartment_uuids: frozenset[str] | None = None
    lease_uuids: frozenset[str] | None = None
    lease_payer_uuids: frozenset[str] | None = None
    silo: str | None = None
    sections: frozenset[str] | None = None
    include_inactive: bool = True
    year: int | None = None
    month: int | None = None

    def __post_init__(self) -> None:
        if self.silo is not None:
            normalized_silo = self.silo.strip().upper()
            if normalized_silo not in _ALLOWED_SILOS:
                raise ValueError(f"Unsupported ExportScope silo: {self.silo!r}")
            object.__setattr__(self, "silo", normalized_silo)

        if self.sections is not None:
            alias_map = {**_SECTION_ALIASES, **{title: sheet for sheet, title in SHEET_TITLES_EN.items()}}
            normalized_sections = {alias_map.get(s, s) for s in self.sections}
            unknown = normalized_sections - set(EXPORT_SHEETS)
            if unknown:
                raise ValueError(f"Unknown export sections: {sorted(unknown)}")
            object.__setattr__(self, "sections", frozenset(normalized_sections))

        for field_name in ("building_uuids", "apartment_uuids", "lease_uuids", "lease_payer_uuids"):
            val = getattr(self, field_name)
            if val is not None:
                object.__setattr__(self, field_name, frozenset(val))

        if self.month is not None and not (1 <= self.month <= 12):
            raise ValueError(f"ExportScope month must be between 1 and 12, got {self.month!r}")

    def effective_sheets(self) -> tuple[str, ...]:
        """Return ordered canonical sheets permitted under this scope's Silo and section filters."""
        if self.silo == "BUILDING_SILO":
            silo_allowed = (frozenset(CANONICAL_SHEETS) - {SHEET_LEASES}) | frozenset(
                {
                    SHEET_SUBMETER_PARTICIPANTS,
                    SHEET_METER_READINGS,
                    SHEET_CREDIT_SOURCES,
                    SHEET_CREDIT_ENTRIES,
                    SHEET_ADVANCE_REQUESTS,
                    SHEET_ADVANCE_SETTLEMENTS,
                }
            )
        elif self.silo == "OWNERSHIP_SILO":
            silo_allowed = (frozenset(EXPORT_SHEETS) - frozenset(FINANCE_LEDGER_SHEETS) - {SHEET_OCCUPANCY_PERIODS}) | frozenset(
                {SHEET_CREDIT_SOURCES, SHEET_CREDIT_ENTRIES}
            )
        elif self.silo == "TENANCY_SILO":
            silo_allowed = frozenset(
                {
                    SHEET_BUILDINGS,
                    SHEET_APARTMENTS_OWNERS,
                    SHEET_LEASES,
                    SHEET_EXPENSE_BILLS,
                    SHEET_PAYMENTS,
                    SHEET_CARRYOVERS,
                    SHEET_LEASE_PAYERS,
                    SHEET_RENT_CHARGE_PAYERS,
                    SHEET_RENT_PAYMENTS,
                    SHEET_RENT_PAYMENT_ALLOCATIONS,
                    SHEET_CREDIT_SOURCES,
                    SHEET_CREDIT_ENTRIES,
                }
            )
        else:
            silo_allowed = frozenset(EXPORT_SHEETS)
        if self.silo not in (None, "ALL"):
            silo_allowed = silo_allowed.difference(OIL_LEDGER_SHEETS)

        if self.sections is not None:
            silo_allowed = silo_allowed & self.sections
        return tuple(sheet for sheet in EXPORT_SHEETS if sheet in silo_allowed)

    def effective_section_ids(self) -> tuple[str, ...]:
        """Return the request identifiers for the effective workbook sheets."""
        return tuple(_SECTION_IDS[sheet] for sheet in self.effective_sheets())


def _matches_period(year: int | None, month: int | None, scope: ExportScope) -> bool:
    if scope.year is not None and year != scope.year:
        return False
    if scope.month is not None and month != scope.month:
        return False
    return True


def sanitize_bundle_for_export(bundle: WorkbookBundle) -> WorkbookBundle:
    """Mask all IBAN/ΑΦΜ fields on a `WorkbookBundle` before spreadsheet serialization."""
    return replace(
        bundle,
        buildings=tuple(
            replace(b, iban_masked=sanitize_iban_value(b.iban_masked)) for b in bundle.buildings
        ),
        apartments=tuple(
            replace(
                a,
                property_identifiers=sanitize_identifiers_dict(a.property_identifiers),
            )
            for a in bundle.apartments
        ),
        owners=tuple(
            replace(o, payout_iban_masked=sanitize_iban_value(o.payout_iban_masked))
            for o in bundle.owners
        ),
    )


def filter_bundle_by_scope(bundle: WorkbookBundle, scope: ExportScope | None) -> WorkbookBundle:
    """Apply `ExportScope` (Silo, buildings, apartments, leases, period, sections) to a bundle."""
    if scope is None:
        default_scope = ExportScope()
        all_sheets = frozenset(EXPORT_SHEETS)
        return sanitize_bundle_for_export(replace(
            bundle,
            payments=tuple(p for p in bundle.payments if p.target_type != "rent"),
            **scoped_rent_rows(bundle, default_scope, all_sheets, bundle.leases, bundle.owners),
            **scoped_finance_rows(
                bundle, default_scope, all_sheets, bundle.buildings, bundle.apartments,
                bundle.allocation_shares, bundle.leases, bundle.owners, bundle.expense_bills,
            ),
        ))

    buildings = bundle.buildings
    if not scope.include_inactive:
        buildings = tuple(b for b in buildings if b.is_active)
    if scope.building_uuids is not None:
        buildings = tuple(b for b in buildings if b.public_uuid in scope.building_uuids)
    allowed_bld_addrs = {(b.address.strip() or b.name.strip()) for b in buildings}

    apartments = tuple(
        a
        for a in bundle.apartments
        if (scope.include_inactive or a.is_active)
        and (scope.building_uuids is None and scope.include_inactive or a.building_address in allowed_bld_addrs)
        and (scope.apartment_uuids is None or a.public_uuid in scope.apartment_uuids)
    )
    allowed_apts = {(a.building_address, a.name) for a in apartments}

    if scope.apartment_uuids is not None and scope.building_uuids is None:
        parent_addrs = {a.building_address for a in apartments}
        buildings = tuple(b for b in buildings if (b.address.strip() or b.name.strip()) in parent_addrs)
        allowed_bld_addrs = parent_addrs

    silo = scope.silo or "ALL"
    effective = frozenset(scope.effective_sheets())

    if silo in ("BUILDING_SILO", "TENANCY_SILO"):
        owners: tuple[OwnerRow, ...] = ()
    else:
        owners = tuple(
            o
            for o in bundle.owners
            if (scope.include_inactive or o.is_active)
            and (o.building_address, o.apartment_name) in allowed_apts
        )

    if silo == "TENANCY_SILO" or SHEET_ALLOCATION_PROFILES not in effective:
        allocation_shares: tuple[AllocationShareRow, ...] = ()
    else:
        allocation_shares = tuple(
            s
            for s in bundle.allocation_shares
            if s.building_address in allowed_bld_addrs
            and (scope.apartment_uuids is None or (s.building_address, s.apartment_name) in allowed_apts)
        )

    if silo == "BUILDING_SILO":
        leases: tuple[LeaseRow, ...] = ()
    else:
        leases = tuple(
            l
            for l in bundle.leases
            if (scope.include_inactive or l.is_active)
            and (l.building_address, l.apartment_name) in allowed_apts
            and (scope.lease_uuids is None or l.public_uuid in scope.lease_uuids)
        )

    if scope.lease_uuids is not None:
        lease_apts = {(l.building_address, l.apartment_name) for l in leases}
        lease_tenants = {(l.building_address, l.apartment_name, l.tenant_name) for l in leases}
        lease_locations = {l.public_uuid: (l.building_address, l.apartment_name) for l in leases}
        lease_tenants.update(
            (*lease_locations[payer.lease_uuid], payer.payer_name)
            for payer in bundle.lease_payers if payer.lease_uuid in lease_locations
            and (scope.lease_payer_uuids is None or payer.public_uuid in scope.lease_payer_uuids)
        )
        if scope.apartment_uuids is None:
            apartments = tuple(a for a in apartments if (a.building_address, a.name) in lease_apts)
            allowed_apts = lease_apts
            if scope.building_uuids is None:
                allowed_bld_addrs = {a.building_address for a in apartments}
                buildings = tuple(b for b in buildings if (b.address.strip() or b.name.strip()) in allowed_bld_addrs)
    else:
        lease_tenants = None

    if not effective.intersection({SHEET_EXPENSE_BILLS, SHEET_ADVANCE_REQUESTS, SHEET_ADVANCE_SETTLEMENTS}):
        expense_bills: tuple[ExpenseBillRow, ...] = ()
    else:
        allowed_lease_uuids = {l.public_uuid for l in leases if l.public_uuid}
        allowed_apartment_uuids = {apt.public_uuid for apt in apartments}
        expense_bills = tuple(
            replace(
                eb,
                lease_uuid=(None if silo == "BUILDING_SILO" else eb.lease_uuid),
                beneficiary_unit_owner_uuid=(
                    None if silo in ("BUILDING_SILO", "TENANCY_SILO") else eb.beneficiary_unit_owner_uuid
                ),
            )
            for eb in bundle.expense_bills
            if eb.building_address in allowed_bld_addrs
            and (not eb.manual_amounts or (silo != "TENANCY_SILO" and not eb.manual_amounts.keys() - allowed_apartment_uuids))
            and (eb.apartment_name is None or (eb.building_address, eb.apartment_name) in allowed_apts)
            and not (
                silo in ("BUILDING_SILO", "TENANCY_SILO")
                and (
                    eb.silo == "ownership"
                    or (
                        (
                            eb.collection_mode == "standalone"
                            or (eb.collection_mode is None and not eb.include_in_monthly_sheet)
                        )
                        and eb.payer_responsibility == "owner"
                    )
                )
            )
            and (
                scope.lease_uuids is None
                or eb.lease_uuid is None
                or eb.lease_uuid in allowed_lease_uuids
            )
        )

    if SHEET_PAYMENTS not in effective:
        payments: tuple[PaymentRow, ...] = ()
    else:
        payments = tuple(
            p
            for p in bundle.payments
            if (p.building_address, p.apartment_name) in allowed_apts
            and _matches_period(p.billing_year or p.payment_date.year, p.billing_month or p.payment_date.month, scope)
            and p.target_type != "rent"
            and (
                lease_tenants is None
                or p.payer_name is None
                or (p.building_address, p.apartment_name, p.payer_name) in lease_tenants
            )
        )

    if SHEET_CARRYOVERS not in effective:
        carryovers: tuple[CarryoverRow, ...] = ()
    else:
        carryovers = tuple(
            replace(c, unit_owner_uuid=None) if silo == "BUILDING_SILO" else c
            for c in bundle.carryovers
            if (c.building_address, c.apartment_name) in allowed_apts
            and (silo != "TENANCY_SILO" or c.payer_responsibility == "tenant")
            and _matches_period(c.billing_year, c.billing_month, scope)
            and (lease_tenants is None or (c.building_address, c.apartment_name, c.tenant_name) in lease_tenants)
        )

    if silo == "TENANCY_SILO" or SHEET_OIL_PURCHASES not in effective:
        oil_purchases: tuple[OilPurchaseRow, ...] = ()
    else:
        oil_purchases = tuple(
            op
            for op in bundle.oil_purchases
            if op.building_address in allowed_bld_addrs
            and _matches_period(op.billing_year or op.purchase_date.year, op.billing_month or op.purchase_date.month, scope)
        )

    oil_sheets = {SHEET_OIL_MEASUREMENTS, SHEET_OIL_SETTLEMENTS}
    if silo == "TENANCY_SILO" or not (effective & oil_sheets):
        oil_tank_balances: tuple[OilTankBalanceRow, ...] = ()
    else:
        oil_tank_balances = tuple(
            ot
            for ot in bundle.oil_tank_balances
            if ot.building_address in allowed_bld_addrs
            and _matches_period(ot.measured_at.year, ot.measured_at.month, scope)
            and (ot.apartment_name is None or (ot.building_address, ot.apartment_name) in allowed_apts)
            and (
                (SHEET_OIL_MEASUREMENTS in effective and ot.measurement_type in ("periodic", "initial", "purchase_before", "purchase_after") and ot.apartment_name is None)
                or (SHEET_OIL_SETTLEMENTS in effective and (ot.measurement_type in ("move_out", "move_in", "handover") or ot.apartment_name is not None))
            )
        )

    return sanitize_bundle_for_export(
        replace(
            bundle,
            buildings=buildings if SHEET_BUILDINGS in effective else (),
            apartments=apartments if SHEET_APARTMENTS_OWNERS in effective else (),
            owners=owners if SHEET_APARTMENTS_OWNERS in effective else (),
            occupancy_periods=tuple(
                period for period in bundle.occupancy_periods
                if SHEET_OCCUPANCY_PERIODS in effective
                and (period.building_address, period.apartment_name) in allowed_apts
            ),
            allocation_shares=allocation_shares,
            leases=leases if SHEET_LEASES in effective else (),
            expense_bills=tuple(
                eb for eb in expense_bills if _matches_period(eb.billing_year, eb.billing_month, scope)
            ) if SHEET_EXPENSE_BILLS in effective else (),
            payments=payments,
            oil_purchases=oil_purchases,
            oil_tank_balances=oil_tank_balances,
            carryovers=carryovers,
            **scoped_rent_rows(bundle, scope, effective, leases, owners),
            **scoped_oil_rows(bundle, scope, effective, buildings, apartments, leases),
            **scoped_finance_rows(
                bundle, scope, effective, buildings, apartments,
                allocation_shares, leases, owners, expense_bills,
            ),
        )
    )
