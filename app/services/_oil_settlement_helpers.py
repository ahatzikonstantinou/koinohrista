"""Pure DTOs, views, fingerprinting, and audit snapshots for ``OilSettlementService``.

Zero SQLAlchemy, zero FastAPI, zero Starlette, and zero Pydantic imports.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from hashlib import sha256
from typing import Any, Literal

from app.domain.building import (
    AllocationProfileRecord,
    ApartmentRecord,
    OilTankSettlementPayerRecord,
    OilTankSettlementRecord,
    ReserveFundEntryRecord,
)
from app.engines._common import EngineValidationError, quantize_money
from app.engines.allocation_engine import ApartmentOccupancy, allocate_expense
from app.engines.escrow_deposit_engine import ReserveFundBalanceResult
from app.engines.inventory_settlement_engine import (
    OilDebtOffsetApplication,
    PlannedReserveFundMovement,
    TenantOilValuationLayer,
)
from app.services._oil_helpers import select_default_oil_profile


OIL_SETTLEMENT_DESYNC_WARNING = "manual_override_desynced"


@dataclass(frozen=True, slots=True)
class OilSettlementEligibleDebtView:
    """Open BUILDING_SILO debt eligible for Move-Out offset (public UUIDs only)."""

    target_type: Literal["expense_allocation", "common_charge_assessment", "specific_bill"]
    target_uuid: str
    expense_bill_uuid: str | None
    lease_payer_uuid: str | None
    payer_name: str
    origin_type: str
    due_date: date
    outstanding_amount: Decimal
    currency: str
    description: str


@dataclass(frozen=True, slots=True)
class OilSettlementPreviewPayer:
    """Per-payer split and offset breakdown in a settlement preview."""

    lease_payer_uuid: str | None
    payer_name: str
    split_pct: Decimal
    gross_amount: Decimal
    offset_amount: Decimal
    net_amount: Decimal
    currency: str
    due_date: date | None
    offsets: tuple[OilDebtOffsetApplication, ...] = ()


@dataclass(frozen=True, slots=True)
class OilSettlementPreview:
    """Read-only Move-In or Move-Out oil tank settlement preview with fingerprint."""

    building_uuid: str
    apartment_uuid: str
    lease_uuid: str
    settlement_type: Literal["move_in", "move_out"]
    direction: Literal["charge", "refund"]
    settlement_date: date
    currency: str
    level_cm: Decimal | None
    remaining_liters: Decimal
    valuation_method: str
    effective_unit_price: Decimal
    tank_total_value: Decimal
    effective_share_pct: Decimal
    gross_amount: Decimal
    offset_amount: Decimal
    net_amount: Decimal
    reference_purchase_id: int | None
    layers: tuple[TenantOilValuationLayer, ...]
    payers: tuple[OilSettlementPreviewPayer, ...]
    reserve_movements: tuple[PlannedReserveFundMovement, ...]
    eligible_debts: tuple[OilSettlementEligibleDebtView, ...]
    fingerprint: str


@dataclass(frozen=True, slots=True)
class OilSettlementPayerView:
    """Persisted per-payer breakdown with resolved lease_payer_uuid."""

    payer: OilTankSettlementPayerRecord
    lease_payer_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class OilSettlementView:
    """Persisted oil tank settlement projection with linked balance, bill, payers & reserve entries."""

    settlement: OilTankSettlementRecord
    building_uuid: str
    apartment_uuid: str
    lease_uuid: str
    balance_uuid: str | None = None
    expense_bill_uuid: str | None = None
    payers: tuple[OilSettlementPayerView, ...] = ()
    reserve_entries: tuple[ReserveFundEntryRecord, ...] = ()
    desync_warning: str | None = None


@dataclass(frozen=True, slots=True)
class ReserveFundEntryView:
    """Reserve fund entry projection with public UUIDs."""

    entry: ReserveFundEntryRecord
    building_uuid: str
    apartment_uuid: str | None = None
    lease_uuid: str | None = None
    lease_payer_uuid: str | None = None
    settlement_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class ReserveFundSummaryView:
    """Building reserve-fund ledger balance and entries."""

    building_uuid: str
    currency: str
    balance: ReserveFundBalanceResult
    entries: tuple[ReserveFundEntryView, ...] = ()


def compute_fingerprint(*values: object) -> str:
    """Produce a deterministic SHA-256 hex digest for preview/confirm concurrency checks."""
    payload = json.dumps(values, default=str, sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()


def resolve_apartment_heating_share_pct(
    *,
    apartments: Sequence[ApartmentRecord],
    apartment_id: int,
    profiles: Sequence[AllocationProfileRecord],
    profile: AllocationProfileRecord | None = None,
    settlement_date: date,
) -> Decimal | None:
    """Resolve an apartment's nominal heating share percentage from an allocation profile."""
    chosen = profile or select_default_oil_profile(profiles)
    if chosen is None or not apartments:
        return None
    open_occupancies = {
        apt.id: ApartmentOccupancy(
            apartment_id=apt.id,
            apartment_name=apt.name,
            display_name=apt.name,
            status="Α",
            reference_date=settlement_date,
            active_lease=None,
            tenant_name=None,
            monthly_rent=Decimal("0.00"),
            is_owner_occupied=False,
            is_first_month=False,
        )
        for apt in apartments
        if apt.id is not None
    }
    try:
        res = allocate_expense(Decimal("100.00"), apartments, open_occupancies, profile=chosen)
    except EngineValidationError:
        return None
    line = res.by_apartment().get(apartment_id)
    if line is None:
        return None
    return quantize_money(line.effective_share_pct, decimals=4)


def settlement_audit_snapshot(rec: OilTankSettlementRecord, *, building_uuid: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "settlement_type": rec.settlement_type,
        "settlement_date": rec.settlement_date.isoformat(),
        "remaining_liters": str(rec.remaining_liters),
        "share_pct": str(rec.share_pct),
        "gross_amount": str(rec.gross_amount),
        "offset_amount": str(rec.offset_amount),
        "net_amount": str(rec.net_amount),
        "status": rec.status,
        "manual_override": rec.manual_override,
    }
    if building_uuid is not None:
        data["building_uuid"] = building_uuid
    return data


def reserve_entry_audit_snapshot(rec: ReserveFundEntryRecord, *, building_uuid: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "entry_date": rec.entry_date.isoformat(),
        "entry_type": rec.entry_type,
        "party_type": rec.party_type,
        "source_type": rec.source_type,
        "amount": str(rec.amount),
        "currency": rec.currency,
        "manual_override": rec.manual_override,
    }
    if building_uuid is not None:
        data["building_uuid"] = building_uuid
    return data
