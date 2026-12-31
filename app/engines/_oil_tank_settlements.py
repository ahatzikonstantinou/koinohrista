"""Pure stateless layered oil tank settlement (N -> N-1), roommate splitting,
BUILDING_SILO debt offsetting, and coupled reserve-fund movement planning.

Zero framework, database, repository, or IAM dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from app.countries.registry import EffectiveConfig
from app.domain.building import (
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilPurchaseAllocationRecord,
    OilPurchaseRecord,
)
from app.engines._common import (
    EngineValidationError,
    ModuleDisabledError,
    allocate_with_largest_remainder,
    currency_minor_units,
    money_calculation_context,
    quantize_money,
    to_decimal,
)
from app.engines._split_ledger_payers import split_tenant_liability

VALID_OIL_OFFSET_TARGET_TYPES: frozenset[str] = frozenset(
    {"expense_allocation", "common_charge_assessment", "specific_bill"}
)
OIL_ORIGIN_TYPES: frozenset[str] = frozenset({"oil_purchase", "oil_move_in"})

_HUNDRED = Decimal("100")
_ZERO_PRICE = Decimal("0.0000")
_ZERO_PCT = Decimal("0.0000")


@dataclass(frozen=True, slots=True)
class TenantOilValuationLayer:
    """Single purchase layer (N -> N-1) with historical participation share."""

    purchase_id: int | None
    purchase_date: date | None
    liters_used: Decimal
    unit_price: Decimal
    layer_tank_value: Decimal
    share_pct: Decimal
    share_source: Literal[
        "oil_purchase_allocation",
        "move_in_fallback",
        "move_in_share",
        "default_fallback",
        "closed_unit_excluded",
    ]
    tenant_liters: Decimal
    tenant_amount: Decimal
    purchase_allocation_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "purchase_id": self.purchase_id,
            "purchase_date": self.purchase_date.isoformat() if self.purchase_date is not None else None,
            "liters_used": str(self.liters_used),
            "unit_price": str(self.unit_price),
            "layer_tank_value": str(self.layer_tank_value),
            "share_pct": str(self.share_pct),
            "share_source": self.share_source,
            "tenant_liters": str(self.tenant_liters),
            "tenant_amount": str(self.tenant_amount),
            "purchase_allocation_id": self.purchase_allocation_id,
        }


@dataclass(frozen=True, slots=True)
class TenantOilLayerValuationResult:
    """Result of valuing remaining tank fuel layer-by-layer (N -> N-1) for one apartment/lease."""

    settlement_type: Literal["move_in", "move_out"]
    valuation_method: Literal["fifo_layers", "weighted_average", "manual"]
    currency: str
    remaining_liters: Decimal
    effective_unit_price: Decimal
    tank_total_value: Decimal
    effective_share_pct: Decimal
    gross_amount: Decimal
    reference_purchase_id: int | None
    layers: tuple[TenantOilValuationLayer, ...]


@dataclass(frozen=True, slots=True)
class BuildingSiloDebtItem:
    """Open BUILDING_SILO obligation eligible for per-payer Move-Out oil refund offset."""

    target_type: Literal["expense_allocation", "common_charge_assessment", "specific_bill"]
    target_id: int
    lease_id: int
    lease_payer_id: int | None
    due_date: date
    outstanding_amount: Decimal
    currency: str = "EUR"
    target_uuid: str | None = None
    expense_bill_id: int | None = None
    origin_type: str = "manual"
    description: str = ""
    collection_mode: str | None = None
    entry_direction: str = "charge"


@dataclass(frozen=True, slots=True)
class OilDebtOffsetApplication:
    """Applied portion of a Move-Out refund against one open BUILDING_SILO obligation."""

    target_type: Literal["expense_allocation", "common_charge_assessment", "specific_bill"]
    target_id: int
    target_uuid: str | None
    expense_bill_id: int | None
    origin_type: str
    due_date: date
    original_outstanding: Decimal
    applied_amount: Decimal
    remaining_outstanding: Decimal
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_type": self.target_type,
            "target_id": self.target_id,
            "target_uuid": self.target_uuid,
            "expense_bill_id": self.expense_bill_id,
            "origin_type": self.origin_type,
            "due_date": self.due_date.isoformat(),
            "original_outstanding": str(self.original_outstanding),
            "applied_amount": str(self.applied_amount),
            "remaining_outstanding": str(self.remaining_outstanding),
            "description": self.description,
        }


@dataclass(frozen=True, slots=True)
class OilSettlementPayerPlan:
    """Per-lease-payer split and BUILDING_SILO offset plan for an oil tank settlement."""

    lease_id: int
    lease_payer_id: int | None
    payer_name: str
    split_pct: Decimal
    gross_amount: Decimal
    offset_amount: Decimal
    net_amount: Decimal
    currency: str = "EUR"
    due_date: date | None = None
    offsets: tuple[OilDebtOffsetApplication, ...] = ()


@dataclass(frozen=True, slots=True)
class PlannedReserveFundMovement:
    """Coupled reserve-fund ledger movement planned for a Move-Out settlement."""

    entry_date: date
    entry_type: Literal["withdrawal", "offset_recovery"]
    source_type: Literal["oil_move_out", "oil_move_out_offset"]
    party_type: Literal["tenant", "building", "owner"]
    amount: Decimal
    currency: str
    apartment_id: int
    lease_id: int
    lease_payer_id: int | None
    description: str = ""


@dataclass(frozen=True, slots=True)
class OilSettlementPlanResult:
    """Complete Move-In or Move-Out oil tank settlement plan with layers, payers, offsets & reserve entries."""

    settlement_type: Literal["move_in", "move_out"]
    direction: Literal["charge", "refund"]
    apartment_id: int
    lease_id: int
    settlement_date: date
    measured_at: datetime | None
    currency: str
    level_cm: Decimal | None
    remaining_liters: Decimal
    valuation_method: Literal["fifo_layers", "weighted_average", "manual"]
    effective_unit_price: Decimal
    tank_total_value: Decimal
    effective_share_pct: Decimal
    gross_amount: Decimal
    offset_amount: Decimal
    net_amount: Decimal
    reference_purchase_id: int | None
    layers: tuple[TenantOilValuationLayer, ...]
    payers: tuple[OilSettlementPayerPlan, ...]
    reserve_movements: tuple[PlannedReserveFundMovement, ...]

    def to_valuation_snapshot(self) -> dict[str, Any]:
        return {
            "settlement_type": self.settlement_type,
            "valuation_method": self.valuation_method,
            "currency": self.currency,
            "level_cm": str(self.level_cm) if self.level_cm is not None else None,
            "remaining_liters": str(self.remaining_liters),
            "effective_unit_price": str(self.effective_unit_price),
            "tank_total_value": str(self.tank_total_value),
            "effective_share_pct": str(self.effective_share_pct),
            "gross_amount": str(self.gross_amount),
            "offset_amount": str(self.offset_amount),
            "net_amount": str(self.net_amount),
            "reference_purchase_id": self.reference_purchase_id,
            "layers": [layer.to_dict() for layer in self.layers],
        }


def _require_oil_tank_enabled(
    *,
    config: EffectiveConfig | None = None,
    building: BuildingRecord | None = None,
) -> None:
    if config is not None and not config.has_oil_tank:
        raise ModuleDisabledError("has_oil_tank", country_code=config.country_code)
    if building is not None and not building.has_oil_tank:
        raise ModuleDisabledError("has_oil_tank", country_code=building.country_code)


def _validate_share_pct(value: Decimal | int | str | float, field_name: str) -> Decimal:
    pct = to_decimal(value, field_name=field_name)
    if pct < 0 or pct > _HUNDRED:
        raise EngineValidationError(f"{field_name} must be between 0 and 100, got {pct}")
    return pct


def _resolve_currency(
    currency: str | None,
    *,
    building: BuildingRecord | None = None,
    lease: LeaseRecord | None = None,
) -> tuple[str, int]:
    code = (
        currency
        if currency is not None
        else (building.base_currency if building is not None else (lease.currency if lease is not None else "EUR"))
    )
    normalized = code.strip().upper()
    return normalized, currency_minor_units(normalized)


def _resolve_fallback_share(
    move_in_pct: Decimal | None,
    default_pct: Decimal | None,
    *,
    context: str,
) -> tuple[Decimal, Literal["move_in_fallback", "default_fallback"]]:
    if move_in_pct is not None:
        return move_in_pct, "move_in_fallback"
    if default_pct is not None:
        return default_pct, "default_fallback"
    raise EngineValidationError(
        f"Missing historical oil purchase allocation and no move_in_share_pct/default_share_pct fallback ({context})"
    )


def _resolve_layer_share_for_move_out(
    purchase: OilPurchaseRecord,
    alloc: OilPurchaseAllocationRecord | None,
    *,
    lease_id: int | None,
    entry_date: date | None,
    move_in_pct: Decimal | None,
    default_pct: Decimal | None,
) -> tuple[
    Decimal,
    Literal[
        "oil_purchase_allocation",
        "move_in_fallback",
        "default_fallback",
        "closed_unit_excluded",
    ],
    int | None,
]:
    """Resolve apartment/lease share for one purchase layer, isolated from payment status."""
    # 1. Explicit historical allocation belonging to this exact lease: always honored
    #    regardless of whether the corresponding purchase bill has been paid or remains unpaid.
    if alloc is not None and lease_id is not None and alloc.lease_id == lease_id:
        return _validate_share_pct(alloc.share_pct, "allocation.share_pct"), "oil_purchase_allocation", alloc.id

    # 2. Purchase occurred strictly before this tenant's entry: never inherit a previous
    #    tenant's or closed-unit owner's share; fall back to this tenant's Move-In share.
    if entry_date is not None and purchase.purchase_date < entry_date:
        pct, source = _resolve_fallback_share(
            move_in_pct,
            default_pct,
            context=f"purchase_id={purchase.id}, date={purchase.purchase_date.isoformat()}",
        )
        return pct, source, None

    # 3. Purchase occurred on/after entry date and has an allocation record.
    if alloc is not None:
        if alloc.lease_id is not None and lease_id is not None and alloc.lease_id != lease_id:
            # Same-day handover where outgoing lease took the purchase -> incoming tenant bought in.
            if entry_date is not None and purchase.purchase_date <= entry_date:
                pct, source = _resolve_fallback_share(
                    move_in_pct,
                    default_pct,
                    context=f"purchase_id={purchase.id}, handover_lease={alloc.lease_id}",
                )
                return pct, source, None
            return _ZERO_PCT, "closed_unit_excluded", None
        if alloc.is_closed_unit or alloc.payer_responsibility == "owner":
            return _ZERO_PCT, "closed_unit_excluded", alloc.id
        return _validate_share_pct(alloc.share_pct, "allocation.share_pct"), "oil_purchase_allocation", alloc.id

    if entry_date is not None:
        raise EngineValidationError(
            f"Missing historical oil purchase allocation (purchase_id={purchase.id}, "
            f"date={purchase.purchase_date.isoformat()})"
        )

    pct, source = _resolve_fallback_share(
        move_in_pct,
        default_pct,
        context=f"purchase_id={purchase.id}, date={purchase.purchase_date.isoformat()}",
    )
    return pct, source, None


def valuate_oil_layers_for_tenant(
    remaining_liters: Decimal | int | str | float,
    purchases: Sequence[OilPurchaseRecord],
    *,
    apartment_id: int,
    settlement_type: Literal["move_in", "move_out"] = "move_out",
    lease_id: int | None = None,
    lease_start_date: date | None = None,
    settlement_date: date | None = None,
    purchase_allocations: Sequence[OilPurchaseAllocationRecord] = (),
    move_in_share_pct: Decimal | int | str | float | None = None,
    move_in_date: date | None = None,
    default_share_pct: Decimal | int | str | float | None = None,
    fallback_unit_price: Decimal | int | str | float | None = None,
    currency: str | None = None,
    building: BuildingRecord | None = None,
    config: EffectiveConfig | None = None,
) -> TenantOilLayerValuationResult:
    """Valuate remaining tank oil layer-by-layer from newest purchase N down to N-1.

    - For ``move_out``: uses each purchase's historical ``OilPurchaseAllocationRecord.share_pct``
      (explicitly ignoring whether that purchase's bill was paid or unpaid), and falls back to
      ``move_in_share_pct`` for layers purchased prior to the tenant's entry.
    - For ``move_in``: applies ``move_in_share_pct`` (or ``default_share_pct``) across all N..N-1 layers.
    - Reconciles per-layer tank values and tenant amounts to exact currency minor units so the
      displayed layers always sum identically to ``tank_total_value`` and ``gross_amount``.
    """
    _require_oil_tank_enabled(config=config, building=building)
    if settlement_type not in ("move_in", "move_out"):
        raise EngineValidationError(f"Unsupported settlement_type {settlement_type!r}")

    eff_currency, decimals = _resolve_currency(currency, building=building)
    zero_money = quantize_money(0, decimals=decimals)
    rem_l = quantize_money(to_decimal(remaining_liters, field_name="remaining_liters"), decimals=2)
    if rem_l < 0:
        raise EngineValidationError(f"remaining_liters must be non-negative, got {rem_l}")

    move_in_pct = (
        _validate_share_pct(move_in_share_pct, "move_in_share_pct")
        if move_in_share_pct is not None
        else None
    )
    default_pct = (
        _validate_share_pct(default_share_pct, "default_share_pct")
        if default_share_pct is not None
        else None
    )
    fallback_price = (
        quantize_money(to_decimal(fallback_unit_price, field_name="fallback_unit_price"), decimals=4)
        if fallback_unit_price is not None
        else None
    )
    if fallback_price is not None and fallback_price <= 0:
        raise EngineValidationError(f"fallback_unit_price must be strictly positive, got {fallback_price}")

    if settlement_type == "move_in" and move_in_pct is None and default_pct is None:
        raise EngineValidationError("Move-In valuation requires move_in_share_pct or default_share_pct")

    if rem_l == 0:
        eff_pct = quantize_money(
            move_in_pct if move_in_pct is not None else (default_pct if default_pct is not None else Decimal("0")),
            decimals=4,
        )
        return TenantOilLayerValuationResult(
            settlement_type=settlement_type,
            valuation_method="fifo_layers",
            currency=eff_currency,
            remaining_liters=Decimal("0.00"),
            effective_unit_price=_ZERO_PRICE,
            tank_total_value=zero_money,
            effective_share_pct=eff_pct,
            gross_amount=zero_money,
            reference_purchase_id=None,
            layers=(),
        )

    eligible_purchases = [
        p for p in purchases if settlement_date is None or p.purchase_date <= settlement_date
    ]
    ordered = sorted(
        eligible_purchases,
        key=lambda p: (p.purchase_date, p.id if p.id is not None else 0),
    )
    for p in ordered:
        if p.liters <= 0 or p.price_per_liter <= 0:
            raise EngineValidationError(
                f"Oil purchase (id={p.id}) must have strictly positive liters and price_per_liter"
            )

    alloc_by_purchase: dict[int, OilPurchaseAllocationRecord] = {}
    for alloc in purchase_allocations:
        if alloc.apartment_id != apartment_id:
            continue
        if alloc.oil_purchase_id in alloc_by_purchase:
            raise EngineValidationError(
                f"Duplicate OilPurchaseAllocationRecord for purchase {alloc.oil_purchase_id}, "
                f"apartment {apartment_id}"
            )
        alloc_by_purchase[alloc.oil_purchase_id] = alloc

    entry_date = move_in_date if move_in_date is not None else lease_start_date
    needed = rem_l
    raw_entries: list[
        tuple[
            int | None,
            date | None,
            Decimal,
            Decimal,
            Decimal,
            Decimal,
            Literal[
                "oil_purchase_allocation",
                "move_in_fallback",
                "move_in_share",
                "default_fallback",
                "closed_unit_excluded",
            ],
            Decimal,
            int | None,
        ]
    ] = []

    with money_calculation_context():
        for p in reversed(ordered):
            if needed <= 0:
                break
            take = min(needed, p.liters)
            raw_tank_val = take * p.price_per_liter
            if settlement_type == "move_in":
                layer_pct = move_in_pct if move_in_pct is not None else default_pct
                assert layer_pct is not None
                share_source: Literal[
                    "oil_purchase_allocation",
                    "move_in_fallback",
                    "move_in_share",
                    "default_fallback",
                    "closed_unit_excluded",
                ] = "move_in_share"
                alloc_id: int | None = None
            else:
                alloc = alloc_by_purchase.get(p.id) if p.id is not None else None
                layer_pct, share_source, alloc_id = _resolve_layer_share_for_move_out(
                    p,
                    alloc,
                    lease_id=lease_id,
                    entry_date=entry_date,
                    move_in_pct=move_in_pct,
                    default_pct=default_pct,
                )
            raw_tenant_val = raw_tank_val * (layer_pct / _HUNDRED)
            raw_entries.append(
                (
                    p.id,
                    p.purchase_date,
                    take,
                    p.price_per_liter,
                    raw_tank_val,
                    layer_pct,
                    share_source,
                    raw_tenant_val,
                    alloc_id,
                )
            )
            needed -= take

        if needed > 0:
            if fallback_price is None:
                total_purchased = sum((p.liters for p in ordered), Decimal("0"))
                raise EngineValidationError(
                    f"remaining_liters ({rem_l}) exceeds eligible purchased liters ({total_purchased}) "
                    "and no fallback_unit_price was provided"
                )
            if settlement_type == "move_in":
                fb_pct = move_in_pct if move_in_pct is not None else default_pct
                assert fb_pct is not None
                fb_source: Literal[
                    "oil_purchase_allocation",
                    "move_in_fallback",
                    "move_in_share",
                    "default_fallback",
                    "closed_unit_excluded",
                ] = "move_in_share"
            else:
                fb_pct, fb_source = _resolve_fallback_share(
                    move_in_pct,
                    default_pct,
                    context="pre-purchase uncovered tank balance",
                )
            raw_tank_val = needed * fallback_price
            raw_tenant_val = raw_tank_val * (fb_pct / _HUNDRED)
            raw_entries.append(
                (
                    None,
                    entry_date or settlement_date,
                    needed,
                    fallback_price,
                    raw_tank_val,
                    fb_pct,
                    fb_source,
                    raw_tenant_val,
                    None,
                )
            )

        raw_tank_total = sum((item[4] for item in raw_entries), Decimal("0"))
        raw_tenant_total = sum((item[7] for item in raw_entries), Decimal("0"))

        tank_total_value = quantize_money(raw_tank_total, decimals=decimals)
        gross_amount = quantize_money(raw_tenant_total, decimals=decimals)
        effective_unit_price = quantize_money(raw_tank_total / rem_l, decimals=4)
        effective_share_pct = (
            quantize_money((raw_tenant_total / raw_tank_total) * _HUNDRED, decimals=4)
            if raw_tank_total > 0
            else _ZERO_PCT
        )

        tank_allocs = allocate_with_largest_remainder(
            tank_total_value, [item[4] for item in raw_entries], decimals=decimals
        )
        tenant_allocs = (
            allocate_with_largest_remainder(
                gross_amount, [item[7] for item in raw_entries], decimals=decimals
            )
            if gross_amount > 0
            else [zero_money for _ in raw_entries]
        )

    layers = tuple(
        TenantOilValuationLayer(
            purchase_id=item[0],
            purchase_date=item[1],
            liters_used=quantize_money(item[2], decimals=2),
            unit_price=quantize_money(item[3], decimals=4),
            layer_tank_value=tank_val,
            share_pct=quantize_money(item[5], decimals=4),
            share_source=item[6],
            tenant_liters=quantize_money(item[2] * (item[5] / _HUNDRED), decimals=2),
            tenant_amount=tenant_val,
            purchase_allocation_id=item[8],
        )
        for item, tank_val, tenant_val in zip(raw_entries, tank_allocs, tenant_allocs)
    )

    ref_purchase_id = next((layer.purchase_id for layer in layers if layer.purchase_id is not None), None)
    return TenantOilLayerValuationResult(
        settlement_type=settlement_type,
        valuation_method="fifo_layers",
        currency=eff_currency,
        remaining_liters=rem_l,
        effective_unit_price=effective_unit_price,
        tank_total_value=tank_total_value,
        effective_share_pct=effective_share_pct,
        gross_amount=gross_amount,
        reference_purchase_id=ref_purchase_id,
        layers=layers,
    )


def plan_oil_settlement_payers_and_offsets(
    *,
    settlement_type: Literal["move_in", "move_out"],
    gross_amount: Decimal | int | str | float,
    lease: LeaseRecord,
    lease_payers: Sequence[LeasePayerRecord],
    settlement_date: date,
    currency: str | None = None,
    charge_category: str = "oil",
    base_due_date: date | None = None,
    open_debts: Sequence[BuildingSiloDebtItem] = (),
    allow_offset: bool = True,
    prioritize_oil_debts: bool = True,
    selected_offsets: Mapping[tuple[str, int], Decimal | int | str | float] | None = None,
) -> tuple[tuple[OilSettlementPayerPlan, ...], tuple[PlannedReserveFundMovement, ...]]:
    """Split a Move-In/Move-Out oil amount across roommates and plan BUILDING_SILO offsets & reserve entries.

    Strict invariants:
    - Roommate splitting uses ``split_tenant_liability(..., charge_category=charge_category, on_date=settlement_date)``.
    - Move-Out offsets are restricted to ``VALID_OIL_OFFSET_TARGET_TYPES`` (BUILDING_SILO only — never rent)
      and isolated strictly to each individual ``lease_payer_id`` so one roommate's refund can never be
      used to settle another roommate's debt.
    - Move-Out emits coupled positive reserve-fund movements per payer:
      ``withdrawal`` (gross refund) + ``offset_recovery`` (offset withheld back into reserve fund).
    """
    if settlement_type not in ("move_in", "move_out"):
        raise EngineValidationError(f"Unsupported settlement_type {settlement_type!r}")
    if lease.id is None:
        raise EngineValidationError("lease.id must be set to plan oil settlement payers")

    eff_currency, decimals = _resolve_currency(currency, lease=lease)
    zero = quantize_money(0, decimals=decimals)
    gross_q = quantize_money(to_decimal(gross_amount, field_name="gross_amount"), decimals=decimals)
    if gross_q < zero:
        raise EngineValidationError(f"gross_amount must be non-negative, got {gross_q}")

    shares = split_tenant_liability(
        gross_q,
        lease,
        lease_payers,
        charge_category=charge_category,
        currency=eff_currency,
        base_due_date=base_due_date,
        on_date=settlement_date,
    )

    if settlement_type == "move_in":
        if open_debts or selected_offsets:
            raise EngineValidationError("Move-In oil settlements do not support debt offsets")
        payer_plans = tuple(
            OilSettlementPayerPlan(
                lease_id=lease.id,
                lease_payer_id=share.lease_payer_id,
                payer_name=share.payer_name,
                split_pct=quantize_money(share.share_pct, decimals=4),
                gross_amount=share.amount_due,
                offset_amount=zero,
                net_amount=share.amount_due,
                currency=eff_currency,
                due_date=share.due_date,
                offsets=(),
            )
            for share in shares
        )
        return payer_plans, ()

    # Validate BUILDING_SILO debt items (strict silo, lease, currency, uniqueness guards).
    debts_by_key: dict[tuple[str, int], tuple[BuildingSiloDebtItem, Decimal]] = {}
    debts_by_payer: dict[int | None, list[tuple[BuildingSiloDebtItem, Decimal]]] = {}
    for debt in open_debts:
        if debt.target_type not in VALID_OIL_OFFSET_TARGET_TYPES:
            raise EngineValidationError(
                f"Invalid BUILDING_SILO offset target_type {debt.target_type!r}; "
                f"only {sorted(VALID_OIL_OFFSET_TARGET_TYPES)} are permitted (rent/OWNERSHIP_SILO forbidden)"
            )
        if debt.target_type == "expense_allocation" and debt.collection_mode == "common_charges":
            raise EngineValidationError(
                "Monthly common_charges cost-breakdown allocation cannot be offset as a standalone debt"
            )
        if debt.entry_direction == "refund":
            raise EngineValidationError(
                "Refund/correction credit entry cannot be offset as an open payable debt"
            )
        if debt.lease_id != lease.id:
            raise EngineValidationError(
                f"Debt target ({debt.target_type}, {debt.target_id}) belongs to lease {debt.lease_id}, "
                f"expected lease {lease.id}"
            )
        if debt.currency.strip().upper() != eff_currency:
            raise EngineValidationError(
                f"Debt currency {debt.currency!r} must match settlement currency {eff_currency!r}"
            )
        outstanding_raw = to_decimal(debt.outstanding_amount, field_name="outstanding_amount")
        if outstanding_raw < 0:
            raise EngineValidationError(
                f"Debt outstanding_amount must be non-negative, got {outstanding_raw}"
            )
        outstanding_q = quantize_money(outstanding_raw, decimals=decimals)
        key = (debt.target_type, debt.target_id)
        if key in debts_by_key:
            raise EngineValidationError(f"Duplicate BUILDING_SILO debt target {key}")
        if outstanding_q == zero:
            continue
        debts_by_key[key] = (debt, outstanding_q)
        debts_by_payer.setdefault(debt.lease_payer_id, []).append((debt, outstanding_q))

    parsed_selected: dict[tuple[str, int], Decimal] | None = None
    if selected_offsets is not None:
        if not allow_offset and selected_offsets:
            raise EngineValidationError("selected_offsets cannot be provided when allow_offset=False")
        parsed_selected = {}
        for key, raw_amt in selected_offsets.items():
            if key not in debts_by_key:
                raise EngineValidationError(
                    f"Selected offset target {key} is not in the eligible BUILDING_SILO open debts"
                )
            req_raw = to_decimal(raw_amt, field_name=f"selected_offsets[{key}]")
            req_q = quantize_money(req_raw, decimals=decimals)
            if req_q != req_raw:
                raise EngineValidationError(
                    f"Selected offset for {key} exceeds precision of {eff_currency}"
                )
            _, outstanding_q = debts_by_key[key]
            if req_q <= zero or req_q > outstanding_q:
                raise EngineValidationError(
                    f"Selected offset for {key} ({req_q}) must be positive and <= outstanding ({outstanding_q})"
                )
            parsed_selected[key] = req_q

    consumed_selected: set[tuple[str, int]] = set()
    payer_plans_list: list[OilSettlementPayerPlan] = []
    reserve_movements_list: list[PlannedReserveFundMovement] = []

    with money_calculation_context():
        for share in shares:
            payer_debts = list(debts_by_payer.get(share.lease_payer_id, ()))
            payer_debts.sort(
                key=lambda item: (
                    0 if (prioritize_oil_debts and item[0].origin_type in OIL_ORIGIN_TYPES) else 1,
                    item[0].due_date,
                    item[0].target_type,
                    item[0].target_id,
                )
            )
            remaining_credit = share.amount_due
            payer_offsets: list[OilDebtOffsetApplication] = []
            payer_offset_total = zero

            if allow_offset:
                for debt, outstanding_q in payer_debts:
                    key = (debt.target_type, debt.target_id)
                    if parsed_selected is not None:
                        if key not in parsed_selected:
                            continue
                        applied = parsed_selected[key]
                        if applied > remaining_credit:
                            raise EngineValidationError(
                                f"Selected offsets for payer '{share.payer_name}' exceed their "
                                f"Move-Out credit ({share.amount_due} {eff_currency})"
                            )
                        consumed_selected.add(key)
                    else:
                        if remaining_credit <= zero:
                            break
                        applied = min(remaining_credit, outstanding_q)
                        if applied <= zero:
                            continue

                    remaining_credit -= applied
                    payer_offset_total += applied
                    payer_offsets.append(
                        OilDebtOffsetApplication(
                            target_type=debt.target_type,
                            target_id=debt.target_id,
                            target_uuid=debt.target_uuid,
                            expense_bill_id=debt.expense_bill_id,
                            origin_type=debt.origin_type,
                            due_date=debt.due_date,
                            original_outstanding=outstanding_q,
                            applied_amount=applied,
                            remaining_outstanding=outstanding_q - applied,
                            description=debt.description,
                        )
                    )

            net_amt = share.amount_due - payer_offset_total
            payer_plans_list.append(
                OilSettlementPayerPlan(
                    lease_id=lease.id,
                    lease_payer_id=share.lease_payer_id,
                    payer_name=share.payer_name,
                    split_pct=quantize_money(share.share_pct, decimals=4),
                    gross_amount=share.amount_due,
                    offset_amount=payer_offset_total,
                    net_amount=net_amt,
                    currency=eff_currency,
                    due_date=share.due_date,
                    offsets=tuple(payer_offsets),
                )
            )

            # Coupled reserve-fund entries (-withdrawal / +offset_recovery) with strictly positive amounts.
            if share.amount_due > zero:
                reserve_movements_list.append(
                    PlannedReserveFundMovement(
                        entry_date=settlement_date,
                        entry_type="withdrawal",
                        source_type="oil_move_out",
                        party_type="tenant",
                        amount=share.amount_due,
                        currency=eff_currency,
                        apartment_id=lease.apartment_id,
                        lease_id=lease.id,
                        lease_payer_id=share.lease_payer_id,
                        description=f"Oil Move-Out refund ({share.payer_name})",
                    )
                )
            if payer_offset_total > zero:
                reserve_movements_list.append(
                    PlannedReserveFundMovement(
                        entry_date=settlement_date,
                        entry_type="offset_recovery",
                        source_type="oil_move_out_offset",
                        party_type="tenant",
                        amount=payer_offset_total,
                        currency=eff_currency,
                        apartment_id=lease.apartment_id,
                        lease_id=lease.id,
                        lease_payer_id=share.lease_payer_id,
                        description=f"Oil Move-Out BUILDING_SILO debt offset recovery ({share.payer_name})",
                    )
                )

    if parsed_selected is not None and consumed_selected != set(parsed_selected.keys()):
        unmatched = sorted(set(parsed_selected.keys()) - consumed_selected)
        raise EngineValidationError(
            f"Selected offset target(s) {unmatched} do not match any active lease payer on {settlement_date.isoformat()}"
        )

    return tuple(payer_plans_list), tuple(reserve_movements_list)

