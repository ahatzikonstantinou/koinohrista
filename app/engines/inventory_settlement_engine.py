"""Pure stateless heating-oil inventory, valuation, and tank settlement engine.

Implements:
- Mandatory `has_oil_tank` guard (`ModuleDisabledError`, HTTP 400).
- Bidirectional oil purchase calculation (any 2 of liters / price_per_liter / total_cost).
- Pure What-If per-apartment allocation preview without side effects.
- Tank level conversion `cm -> liters` (`oil_cm_to_liters`, `L * W / 1000`, or default 20 L/cm).
- FIFO & Weighted-Average fuel inventory valuation.
- Independent Move-Out (credit/refund) and Move-In (lump-sum buy-in) tank settlements (§2.4.3).
- Unused oil advance matching against new oil purchase charges (§2.4.2).

Zero framework, database, repository, or IAM dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from app.countries.registry import EffectiveConfig
from app.domain.building import (
    AllocationProfileRecord,
    ApartmentOccupancyPeriodRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilPurchaseAllocationRecord,
    OilPurchaseRecord,
)
from app.engines._common import (
    EngineValidationError,
    ModuleDisabledError,
    money_calculation_context,
    quantize_money,
    to_decimal,
    zero_if_dust,
)
from app.engines._oil_tank_settlements import (
    OIL_ORIGIN_TYPES,
    VALID_OIL_OFFSET_TARGET_TYPES,
    BuildingSiloDebtItem,
    OilDebtOffsetApplication,
    OilSettlementPayerPlan,
    OilSettlementPlanResult,
    PlannedReserveFundMovement,
    TenantOilLayerValuationResult,
    TenantOilValuationLayer,
    _resolve_currency,
    _validate_share_pct,
    plan_oil_settlement_payers_and_offsets,
    valuate_oil_layers_for_tenant,
)
from app.engines.allocation_engine import (
    ExpenseAllocationResult,
    allocate_expense,
    resolve_apartment_occupancy,
)

DEFAULT_OIL_CM_TO_LITERS = Decimal("20.0000")
SUPPORTED_VALUATION_METHODS: frozenset[str] = frozenset({"fifo", "weighted_average"})
_ZERO_MONEY = Decimal("0.00")
_ZERO_PRICE = Decimal("0.0000")
_HUNDRED = Decimal("100")
_THOUSAND = Decimal("1000")


@dataclass(frozen=True, slots=True)
class OilPurchaseCalculation:
    """Result of bidirectional oil purchase calculation."""

    liters: Decimal
    price_per_liter: Decimal
    total_cost: Decimal
    computed_field: Literal["liters", "price_per_liter", "total_cost", "none"]


@dataclass(frozen=True, slots=True)
class OilPurchasePreviewResult:
    """Pure What-If preview of an oil purchase and its per-apartment allocation."""

    calculation: OilPurchaseCalculation
    allocation: ExpenseAllocationResult
    used_manual_overrides: bool = False
    is_what_if: bool = True


@dataclass(frozen=True, slots=True)
class TankLevelConversionResult:
    """Result of converting a measured tank level (cm) into liters."""

    level_cm: Decimal
    liters_per_cm: Decimal
    liters: Decimal
    factor_source: Literal["override", "building_factor", "tank_dimensions", "default"]
    capacity_liters: Decimal | None = None
    fill_pct: Decimal | None = None


@dataclass(frozen=True, slots=True)
class OilValuationLayer:
    """Single purchase layer contributing to remaining tank valuation."""

    purchase_id: int | None
    purchase_date: date
    liters_used: Decimal
    unit_price: Decimal
    layer_value: Decimal


@dataclass(frozen=True, slots=True)
class OilInventoryValuationResult:
    """Result of valuing remaining tank fuel via FIFO or Weighted-Average."""

    method: str
    remaining_liters: Decimal
    effective_unit_price: Decimal
    estimated_value: Decimal
    reference_purchase_id: int | None
    layers: tuple[OilValuationLayer, ...]


@dataclass(frozen=True, slots=True)
class OilTankSettlementResult:
    """Independent Move-Out (credit/refund) or Move-In (buy-in charge) tank settlement."""

    settlement_type: Literal["move_out", "move_in"]
    direction: Literal["credit", "charge"]
    apartment_id: int
    lease_id: int | None
    measured_at: datetime | None
    level_cm: Decimal | None
    remaining_liters: Decimal
    unit_price: Decimal
    tank_total_value: Decimal
    share_pct: Decimal
    settlement_amount: Decimal
    credit_amount: Decimal
    charge_amount: Decimal
    reference_purchase_id: int | None
    is_lump_sum: bool = True


@dataclass(frozen=True, slots=True)
class OilAdvanceRecord:
    """Pure input record representing an unused oil advance payment for an apartment."""

    apartment_id: int
    amount: Decimal
    payment_date: date
    advance_id: int | None = None
    lease_id: int | None = None


@dataclass(frozen=True, slots=True)
class OilAdvanceApplication:
    """Application of a single unused oil advance toward an apartment's purchase charge."""

    advance_id: int | None
    apartment_id: int
    payment_date: date
    original_amount: Decimal
    applied_amount: Decimal
    remaining_unapplied: Decimal


@dataclass(frozen=True, slots=True)
class ApartmentOilAdvanceSummary:
    """Per-apartment summary after matching unused oil advances against a purchase charge."""

    apartment_id: int
    purchase_charge: Decimal
    advances_applied: Decimal
    remaining_due: Decimal
    remaining_unapplied_advance: Decimal
    applications: tuple[OilAdvanceApplication, ...]


@dataclass(frozen=True, slots=True)
class OilAdvanceMatchingResult:
    """Aggregated result of matching unused oil advances across apartments."""

    total_charges: Decimal
    total_advances_applied: Decimal
    total_remaining_due: Decimal
    total_unapplied_advances: Decimal
    apartment_summaries: tuple[ApartmentOilAdvanceSummary, ...]
    applications: tuple[OilAdvanceApplication, ...]

    def by_apartment(self) -> dict[int, ApartmentOilAdvanceSummary]:
        return {summary.apartment_id: summary for summary in self.apartment_summaries}


def require_oil_tank_enabled(
    *,
    config: EffectiveConfig | None = None,
    building: BuildingRecord | None = None,
) -> None:
    """Enforce the `has_oil_tank` guard, raising `ModuleDisabledError` (HTTP 400) if disabled."""
    if config is not None and not config.has_oil_tank:
        raise ModuleDisabledError("has_oil_tank", country_code=config.country_code)
    if building is not None and not building.has_oil_tank:
        raise ModuleDisabledError("has_oil_tank", country_code=building.country_code)


def calculate_oil_purchase_fields(
    *,
    liters: Decimal | int | str | float | None = None,
    price_per_liter: Decimal | int | str | float | None = None,
    total_cost: Decimal | int | str | float | None = None,
    liters_decimals: int = 2,
    price_decimals: int = 4,
) -> OilPurchaseCalculation:
    """Bidirectional calculation: given any 2 of (liters, price_per_liter, total_cost), compute the 3rd."""
    l_val = to_decimal(liters, field_name="liters") if liters is not None else None
    p_val = to_decimal(price_per_liter, field_name="price_per_liter") if price_per_liter is not None else None
    t_val = to_decimal(total_cost, field_name="total_cost") if total_cost is not None else None

    for name, val in (("liters", l_val), ("price_per_liter", p_val), ("total_cost", t_val)):
        if val is not None and val <= 0:
            raise EngineValidationError(f"'{name}' must be strictly positive, got {val}")

    provided_count = sum(v is not None for v in (l_val, p_val, t_val))
    if provided_count < 2:
        raise EngineValidationError(
            "At least two of 'liters', 'price_per_liter', and 'total_cost' must be provided"
        )

    if provided_count == 3:
        assert l_val is not None and p_val is not None and t_val is not None
        expected_total = quantize_money(l_val * p_val, decimals=2)
        actual_total = quantize_money(t_val, decimals=2)
        if abs(expected_total - actual_total) > Decimal("0.02"):
            raise EngineValidationError(
                f"Inconsistent oil purchase values: {l_val} * {p_val} = {expected_total}, got total_cost={actual_total}"
            )
        return OilPurchaseCalculation(
            liters=quantize_money(l_val, decimals=liters_decimals),
            price_per_liter=quantize_money(p_val, decimals=price_decimals),
            total_cost=actual_total,
            computed_field="none",
        )

    if t_val is None:
        assert l_val is not None and p_val is not None
        computed_total = quantize_money(l_val * p_val, decimals=2)
        return OilPurchaseCalculation(
            liters=quantize_money(l_val, decimals=liters_decimals),
            price_per_liter=quantize_money(p_val, decimals=price_decimals),
            total_cost=computed_total,
            computed_field="total_cost",
        )

    if p_val is None:
        assert l_val is not None and t_val is not None
        computed_price = quantize_money(t_val / l_val, decimals=price_decimals)
        return OilPurchaseCalculation(
            liters=quantize_money(l_val, decimals=liters_decimals),
            price_per_liter=computed_price,
            total_cost=quantize_money(t_val, decimals=2),
            computed_field="price_per_liter",
        )

    assert p_val is not None and t_val is not None
    computed_liters = quantize_money(t_val / p_val, decimals=liters_decimals)
    return OilPurchaseCalculation(
        liters=computed_liters,
        price_per_liter=quantize_money(p_val, decimals=price_decimals),
        total_cost=quantize_money(t_val, decimals=2),
        computed_field="liters",
    )


def preview_oil_purchase_allocation(
    apartments: Sequence[ApartmentRecord],
    occupancy_periods: Sequence[ApartmentOccupancyPeriodRecord],
    *,
    year: int,
    month: int,
    liters: Decimal | int | str | float | None = None,
    price_per_liter: Decimal | int | str | float | None = None,
    total_cost: Decimal | int | str | float | None = None,
    profile: AllocationProfileRecord | None = None,
    building: BuildingRecord | None = None,
    config: EffectiveConfig | None = None,
    closed_unit_owner_pct: Decimal | int | str | float | None = None,
    manual_share_overrides: Mapping[int, Decimal | int | str | float] | None = None,
) -> OilPurchasePreviewResult:
    """Pure What-If preview of an oil purchase allocation across apartments."""
    require_oil_tank_enabled(config=config, building=building)
    calc = calculate_oil_purchase_fields(
        liters=liters,
        price_per_liter=price_per_liter,
        total_cost=total_cost,
    )

    occupancies = resolve_apartment_occupancy(apartments, occupancy_periods, year, month)

    if manual_share_overrides is not None:
        allocation = allocate_expense(
            total_amount=calc.total_cost,
            apartments=apartments,
            occupancies=occupancies,
            allocation_method="per_mill",
            custom_weights=manual_share_overrides,
            apply_closed_unit_rule=False,
        )
        return OilPurchasePreviewResult(
            calculation=calc,
            allocation=allocation,
            used_manual_overrides=True,
            is_what_if=True,
        )

    if profile is None:
        raise EngineValidationError(
            "Oil purchase What-If requires an allocation profile or explicit manual share overrides."
        )

    allocation = allocate_expense(
        total_amount=calc.total_cost,
        apartments=apartments,
        occupancies=occupancies,
        profile=profile,
        allocation_method=profile.allocation_method,
        closed_unit_owner_pct=closed_unit_owner_pct,
    )
    return OilPurchasePreviewResult(
        calculation=calc,
        allocation=allocation,
        used_manual_overrides=False,
        is_what_if=True,
    )


def convert_tank_cm_to_liters(
    level_cm: Decimal | int | str | float,
    *,
    building: BuildingRecord | None = None,
    config: EffectiveConfig | None = None,
    cm_to_liters_override: Decimal | int | str | float | None = None,
) -> TankLevelConversionResult:
    """Convert tank dipstick level in cm into liters.

    Factor resolution priority:
    1. `cm_to_liters_override`
    2. `building.oil_cm_to_liters`
    3. Rectangular tank dimensions: `oil_tank_length_cm * oil_tank_width_cm / 1000`
    4. Default `20 L/cm` (§2.4.3).
    """
    require_oil_tank_enabled(config=config, building=building)
    cm_val = to_decimal(level_cm, field_name="level_cm")
    if cm_val < 0:
        raise EngineValidationError(f"level_cm must be non-negative, got {cm_val}")

    height_cm: Decimal | None = None
    if building is not None and building.oil_tank_height_cm is not None:
        height_cm = to_decimal(building.oil_tank_height_cm, field_name="oil_tank_height_cm")
        if height_cm <= 0:
            raise EngineValidationError("building.oil_tank_height_cm must be positive")
        if cm_val > height_cm:
            raise EngineValidationError(
                f"Measured level_cm ({cm_val}) exceeds tank height ({height_cm} cm)"
            )

    factor_source: Literal["override", "building_factor", "tank_dimensions", "default"]
    if cm_to_liters_override is not None:
        liters_per_cm = to_decimal(cm_to_liters_override, field_name="cm_to_liters_override")
        if liters_per_cm <= 0:
            raise EngineValidationError("cm_to_liters_override must be strictly positive")
        factor_source = "override"
    elif building is not None and building.oil_cm_to_liters is not None:
        liters_per_cm = to_decimal(building.oil_cm_to_liters, field_name="oil_cm_to_liters")
        if liters_per_cm <= 0:
            raise EngineValidationError("building.oil_cm_to_liters must be strictly positive")
        factor_source = "building_factor"
    elif (
        building is not None
        and building.oil_tank_length_cm is not None
        and building.oil_tank_width_cm is not None
    ):
        length = to_decimal(building.oil_tank_length_cm, field_name="oil_tank_length_cm")
        width = to_decimal(building.oil_tank_width_cm, field_name="oil_tank_width_cm")
        if length <= 0 or width <= 0:
            raise EngineValidationError("Tank length and width must be strictly positive")
        liters_per_cm = (length * width) / _THOUSAND
        factor_source = "tank_dimensions"
    else:
        liters_per_cm = DEFAULT_OIL_CM_TO_LITERS
        factor_source = "default"

    liters = quantize_money(cm_val * liters_per_cm, decimals=2)
    capacity_liters: Decimal | None = None
    fill_pct: Decimal | None = None
    if height_cm is not None:
        capacity_liters = quantize_money(height_cm * liters_per_cm, decimals=2)
        if capacity_liters > 0:
            fill_pct = quantize_money((liters / capacity_liters) * _HUNDRED, decimals=2)

    return TankLevelConversionResult(
        level_cm=quantize_money(cm_val, decimals=2),
        liters_per_cm=quantize_money(liters_per_cm, decimals=4),
        liters=liters,
        factor_source=factor_source,
        capacity_liters=capacity_liters,
        fill_pct=fill_pct,
    )


def valuate_oil_inventory(
    remaining_liters: Decimal | int | str | float,
    purchases: Sequence[OilPurchaseRecord],
    *,
    method: str = "fifo",
    building: BuildingRecord | None = None,
    config: EffectiveConfig | None = None,
) -> OilInventoryValuationResult:
    """Valuate remaining tank oil using FIFO or Weighted-Average cost method."""
    require_oil_tank_enabled(config=config, building=building)
    if method not in SUPPORTED_VALUATION_METHODS:
        raise EngineValidationError(
            f"Unsupported valuation method {method!r}; expected one of {sorted(SUPPORTED_VALUATION_METHODS)}"
        )

    rem_l = quantize_money(to_decimal(remaining_liters, field_name="remaining_liters"), decimals=2)
    if rem_l < 0:
        raise EngineValidationError(f"remaining_liters must be non-negative, got {rem_l}")

    if rem_l == 0:
        return OilInventoryValuationResult(
            method=method,
            remaining_liters=_ZERO_MONEY,
            effective_unit_price=_ZERO_PRICE,
            estimated_value=_ZERO_MONEY,
            reference_purchase_id=None,
            layers=(),
        )

    if not purchases:
        raise EngineValidationError("At least one oil purchase is required to valuate non-zero inventory")

    ordered = sorted(purchases, key=lambda p: (p.purchase_date, p.id if p.id is not None else 0))
    for p in ordered:
        if p.liters <= 0 or p.price_per_liter <= 0:
            raise EngineValidationError(
                f"Oil purchase (id={p.id}) must have strictly positive liters and price_per_liter"
            )

    total_purchased_liters = sum((p.liters for p in ordered), Decimal("0"))

    if method == "weighted_average":
        total_purchased_cost = sum((p.total_cost for p in ordered), Decimal("0"))
        avg_price_exact = total_purchased_cost / total_purchased_liters
        estimated_value = quantize_money(rem_l * avg_price_exact, decimals=2)
        effective_unit_price = quantize_money(avg_price_exact, decimals=4)
        latest = ordered[-1]
        layers = (
            OilValuationLayer(
                purchase_id=latest.id,
                purchase_date=latest.purchase_date,
                liters_used=rem_l,
                unit_price=effective_unit_price,
                layer_value=estimated_value,
            ),
        )
        return OilInventoryValuationResult(
            method=method,
            remaining_liters=rem_l,
            effective_unit_price=effective_unit_price,
            estimated_value=estimated_value,
            reference_purchase_id=latest.id,
            layers=layers,
        )

    # FIFO: oldest deliveries are consumed first, so remaining inventory comes from newest deliveries.
    if rem_l > total_purchased_liters:
        raise EngineValidationError(
            f"remaining_liters ({rem_l}) exceeds total purchased liters ({total_purchased_liters}) for FIFO valuation"
        )

    needed = rem_l
    fifo_layers: list[OilValuationLayer] = []
    raw_value_total = Decimal("0")
    for p in reversed(ordered):
        if needed <= 0:
            break
        take = min(needed, p.liters)
        layer_val_raw = take * p.price_per_liter
        raw_value_total += layer_val_raw
        fifo_layers.append(
            OilValuationLayer(
                purchase_id=p.id,
                purchase_date=p.purchase_date,
                liters_used=quantize_money(take, decimals=2),
                unit_price=quantize_money(p.price_per_liter, decimals=4),
                layer_value=quantize_money(layer_val_raw, decimals=2),
            )
        )
        needed -= take

    estimated_value = quantize_money(raw_value_total, decimals=2)
    effective_unit_price = quantize_money(raw_value_total / rem_l, decimals=4)
    return OilInventoryValuationResult(
        method=method,
        remaining_liters=rem_l,
        effective_unit_price=effective_unit_price,
        estimated_value=estimated_value,
        reference_purchase_id=fifo_layers[0].purchase_id if fifo_layers else None,
        layers=tuple(fifo_layers),
    )


def _calculate_tank_settlement(
    *,
    settlement_type: Literal["move_out", "move_in"],
    apartment_id: int,
    share_pct: Decimal | int | str | float,
    level_cm: Decimal | int | str | float | None = None,
    remaining_liters: Decimal | int | str | float | None = None,
    unit_price: Decimal | int | str | float | None = None,
    purchases: Sequence[OilPurchaseRecord] | None = None,
    valuation_method: str = "fifo",
    building: BuildingRecord | None = None,
    config: EffectiveConfig | None = None,
    cm_to_liters_override: Decimal | int | str | float | None = None,
    lease_id: int | None = None,
    measured_at: datetime | None = None,
    reference_purchase_id: int | None = None,
) -> OilTankSettlementResult:
    """Shared pure core for independent Move-Out (credit) and Move-In (charge) tank settlements."""
    require_oil_tank_enabled(config=config, building=building)

    pct = to_decimal(share_pct, field_name="share_pct")
    if pct < 0 or pct > _HUNDRED:
        raise EngineValidationError(f"share_pct must be between 0 and 100, got {pct}")

    resolved_cm: Decimal | None = None
    if remaining_liters is not None:
        liters = quantize_money(to_decimal(remaining_liters, field_name="remaining_liters"), decimals=2)
        if liters < 0:
            raise EngineValidationError(f"remaining_liters must be non-negative, got {liters}")
        if level_cm is not None:
            resolved_cm = quantize_money(to_decimal(level_cm, field_name="level_cm"), decimals=2)
    elif level_cm is not None:
        conv = convert_tank_cm_to_liters(
            level_cm,
            building=building,
            config=config,
            cm_to_liters_override=cm_to_liters_override,
        )
        resolved_cm = conv.level_cm
        liters = conv.liters
    else:
        raise EngineValidationError("Either 'level_cm' or 'remaining_liters' must be provided")

    resolved_ref_id = reference_purchase_id
    if unit_price is not None:
        u_price = quantize_money(to_decimal(unit_price, field_name="unit_price"), decimals=4)
        if u_price < 0:
            raise EngineValidationError(f"unit_price must be non-negative, got {u_price}")
        tank_total_value = quantize_money(liters * u_price, decimals=2)
    elif purchases is not None:
        val_result = valuate_oil_inventory(
            liters,
            purchases,
            method=valuation_method,
            building=building,
            config=config,
        )
        u_price = val_result.effective_unit_price
        tank_total_value = val_result.estimated_value
        if resolved_ref_id is None:
            resolved_ref_id = val_result.reference_purchase_id
    else:
        raise EngineValidationError("Either 'unit_price' or 'purchases' must be provided")

    # §2.4.3: TankCharge = V_rem * S_pct / 100
    settlement_amount = quantize_money(tank_total_value * (pct / _HUNDRED), decimals=2)
    if settlement_type == "move_out":
        direction: Literal["credit", "charge"] = "credit"
        credit_amount = settlement_amount
        charge_amount = _ZERO_MONEY
    else:
        direction = "charge"
        credit_amount = _ZERO_MONEY
        charge_amount = settlement_amount

    return OilTankSettlementResult(
        settlement_type=settlement_type,
        direction=direction,
        apartment_id=apartment_id,
        lease_id=lease_id,
        measured_at=measured_at,
        level_cm=resolved_cm,
        remaining_liters=liters,
        unit_price=u_price,
        tank_total_value=tank_total_value,
        share_pct=quantize_money(pct, decimals=4),
        settlement_amount=settlement_amount,
        credit_amount=credit_amount,
        charge_amount=charge_amount,
        reference_purchase_id=resolved_ref_id,
        is_lump_sum=True,
    )


def calculate_move_out_oil_settlement(
    *,
    apartment_id: int,
    share_pct: Decimal | int | str | float,
    level_cm: Decimal | int | str | float | None = None,
    remaining_liters: Decimal | int | str | float | None = None,
    unit_price: Decimal | int | str | float | None = None,
    purchases: Sequence[OilPurchaseRecord] | None = None,
    valuation_method: str = "fifo",
    building: BuildingRecord | None = None,
    config: EffectiveConfig | None = None,
    cm_to_liters_override: Decimal | int | str | float | None = None,
    lease_id: int | None = None,
    measured_at: datetime | None = None,
    reference_purchase_id: int | None = None,
) -> OilTankSettlementResult:
    """Calculate independent Move-Out fuel credit/refund for an outgoing tenant."""
    return _calculate_tank_settlement(
        settlement_type="move_out",
        apartment_id=apartment_id,
        share_pct=share_pct,
        level_cm=level_cm,
        remaining_liters=remaining_liters,
        unit_price=unit_price,
        purchases=purchases,
        valuation_method=valuation_method,
        building=building,
        config=config,
        cm_to_liters_override=cm_to_liters_override,
        lease_id=lease_id,
        measured_at=measured_at,
        reference_purchase_id=reference_purchase_id,
    )


def calculate_move_in_oil_settlement(
    *,
    apartment_id: int,
    share_pct: Decimal | int | str | float,
    level_cm: Decimal | int | str | float | None = None,
    remaining_liters: Decimal | int | str | float | None = None,
    unit_price: Decimal | int | str | float | None = None,
    purchases: Sequence[OilPurchaseRecord] | None = None,
    valuation_method: str = "fifo",
    building: BuildingRecord | None = None,
    config: EffectiveConfig | None = None,
    cm_to_liters_override: Decimal | int | str | float | None = None,
    lease_id: int | None = None,
    measured_at: datetime | None = None,
    reference_purchase_id: int | None = None,
) -> OilTankSettlementResult:
    """Calculate independent Move-In fuel lump-sum buy-in charge for an incoming tenant (§2.4.3)."""
    return _calculate_tank_settlement(
        settlement_type="move_in",
        apartment_id=apartment_id,
        share_pct=share_pct,
        level_cm=level_cm,
        remaining_liters=remaining_liters,
        unit_price=unit_price,
        purchases=purchases,
        valuation_method=valuation_method,
        building=building,
        config=config,
        cm_to_liters_override=cm_to_liters_override,
        lease_id=lease_id,
        measured_at=measured_at,
        reference_purchase_id=reference_purchase_id,
    )


def apply_unused_oil_advances(
    apartment_charges: Mapping[int, Decimal | int | str | float],
    unused_advances: Sequence[OilAdvanceRecord],
    *,
    building: BuildingRecord | None = None,
    config: EffectiveConfig | None = None,
) -> OilAdvanceMatchingResult:
    """Match unused oil advances (FIFO by payment_date) against new oil purchase charges (§2.4.2)."""
    require_oil_tank_enabled(config=config, building=building)

    advances_by_apt: dict[int, list[OilAdvanceRecord]] = {}
    for adv in unused_advances:
        amt = quantize_money(to_decimal(adv.amount, field_name="advance.amount"), decimals=2)
        if amt < 0:
            raise EngineValidationError(f"Advance amount must be non-negative, got {amt}")
        if amt == 0:
            continue
        advances_by_apt.setdefault(adv.apartment_id, []).append(adv)

    for apt_advances in advances_by_apt.values():
        apt_advances.sort(key=lambda a: (a.payment_date, a.advance_id if a.advance_id is not None else 0))

    all_apt_ids = list(dict.fromkeys([*apartment_charges.keys(), *advances_by_apt.keys()]))
    summaries: list[ApartmentOilAdvanceSummary] = []
    all_apps: list[OilAdvanceApplication] = []
    total_charges = _ZERO_MONEY
    total_applied = _ZERO_MONEY
    total_remaining_due = _ZERO_MONEY
    total_unapplied = _ZERO_MONEY

    for apt_id in all_apt_ids:
        raw_charge = apartment_charges.get(apt_id, _ZERO_MONEY)
        charge = quantize_money(to_decimal(raw_charge, field_name=f"apartment_charges[{apt_id}]"), decimals=2)
        if charge < 0:
            raise EngineValidationError(f"Apartment charge must be non-negative, got {charge}")

        remaining_charge = charge
        apt_applied = _ZERO_MONEY
        apt_unapplied = _ZERO_MONEY
        apt_apps: list[OilAdvanceApplication] = []

        for adv in advances_by_apt.get(apt_id, ()):
            adv_amt = quantize_money(adv.amount, decimals=2)
            applied = min(remaining_charge, adv_amt)
            leftover = quantize_money(adv_amt - applied, decimals=2)
            remaining_charge = quantize_money(remaining_charge - applied, decimals=2)
            apt_applied = quantize_money(apt_applied + applied, decimals=2)
            apt_unapplied = quantize_money(apt_unapplied + leftover, decimals=2)

            app = OilAdvanceApplication(
                advance_id=adv.advance_id,
                apartment_id=apt_id,
                payment_date=adv.payment_date,
                original_amount=adv_amt,
                applied_amount=applied,
                remaining_unapplied=leftover,
            )
            apt_apps.append(app)
            all_apps.append(app)

        rem_due = zero_if_dust(remaining_charge)
        total_charges = quantize_money(total_charges + charge, decimals=2)
        total_applied = quantize_money(total_applied + apt_applied, decimals=2)
        total_remaining_due = quantize_money(total_remaining_due + rem_due, decimals=2)
        total_unapplied = quantize_money(total_unapplied + apt_unapplied, decimals=2)

        summaries.append(
            ApartmentOilAdvanceSummary(
                apartment_id=apt_id,
                purchase_charge=charge,
                advances_applied=apt_applied,
                remaining_due=rem_due,
                remaining_unapplied_advance=apt_unapplied,
                applications=tuple(apt_apps),
            )
        )

    return OilAdvanceMatchingResult(
        total_charges=total_charges,
        total_advances_applied=total_applied,
        total_remaining_due=total_remaining_due,
        total_unapplied_advances=total_unapplied,
        apartment_summaries=tuple(summaries),
        applications=tuple(all_apps),
    )


def _calculate_oil_settlement_plan(
    *,
    settlement_type: Literal["move_in", "move_out"],
    lease: LeaseRecord,
    lease_payers: Sequence[LeasePayerRecord],
    settlement_date: date,
    level_cm: Decimal | int | str | float | None = None,
    remaining_liters: Decimal | int | str | float | None = None,
    purchases: Sequence[OilPurchaseRecord] | None = None,
    purchase_allocations: Sequence[OilPurchaseAllocationRecord] = (),
    move_in_share_pct: Decimal | int | str | float | None = None,
    move_in_date: date | None = None,
    default_share_pct: Decimal | int | str | float | None = None,
    unit_price: Decimal | int | str | float | None = None,
    fallback_unit_price: Decimal | int | str | float | None = None,
    valuation_method: Literal["fifo_layers", "weighted_average", "manual"] = "fifo_layers",
    override_gross_amount: Decimal | int | str | float | None = None,
    currency: str | None = None,
    building: BuildingRecord | None = None,
    config: EffectiveConfig | None = None,
    cm_to_liters_override: Decimal | int | str | float | None = None,
    measured_at: datetime | None = None,
    reference_purchase_id: int | None = None,
    charge_category: str = "oil",
    base_due_date: date | None = None,
    open_debts: Sequence[BuildingSiloDebtItem] = (),
    allow_offset: bool = True,
    prioritize_oil_debts: bool = True,
    selected_offsets: Mapping[tuple[str, int], Decimal | int | str | float] | None = None,
) -> OilSettlementPlanResult:
    require_oil_tank_enabled(config=config, building=building)
    if lease.id is None:
        raise EngineValidationError("lease.id must be set to calculate an oil tank settlement plan")

    eff_currency, decimals = _resolve_currency(currency, building=building, lease=lease)
    zero_money = quantize_money(0, decimals=decimals)

    resolved_cm: Decimal | None = None
    if remaining_liters is not None:
        liters = quantize_money(to_decimal(remaining_liters, field_name="remaining_liters"), decimals=2)
        if liters < 0:
            raise EngineValidationError(f"remaining_liters must be non-negative, got {liters}")
        if level_cm is not None:
            resolved_cm = quantize_money(to_decimal(level_cm, field_name="level_cm"), decimals=2)
    elif level_cm is not None:
        conv = convert_tank_cm_to_liters(
            level_cm,
            building=building,
            config=config,
            cm_to_liters_override=cm_to_liters_override,
        )
        resolved_cm = conv.level_cm
        liters = conv.liters
    else:
        raise EngineValidationError("Either 'level_cm' or 'remaining_liters' must be provided")

    resolved_method: Literal["fifo_layers", "weighted_average", "manual"]
    layers: tuple[TenantOilValuationLayer, ...]
    resolved_ref_id = reference_purchase_id

    if unit_price is not None or valuation_method == "manual":
        if unit_price is None:
            raise EngineValidationError("Manual valuation requires 'unit_price'")
        u_price = quantize_money(to_decimal(unit_price, field_name="unit_price"), decimals=4)
        if u_price < 0:
            raise EngineValidationError(f"unit_price must be non-negative, got {u_price}")
        share_source_pct = move_in_share_pct if move_in_share_pct is not None else default_share_pct
        if share_source_pct is None:
            raise EngineValidationError("Manual valuation requires move_in_share_pct or default_share_pct")
        pct = _validate_share_pct(share_source_pct, "share_pct")
        with money_calculation_context():
            tank_total_value = quantize_money(liters * u_price, decimals=decimals)
            gross_amount = quantize_money(tank_total_value * (pct / _HUNDRED), decimals=decimals)
        effective_unit_price = u_price
        effective_share_pct = quantize_money(pct, decimals=4)
        resolved_method = "manual"
        layers = (
            (
                TenantOilValuationLayer(
                    purchase_id=resolved_ref_id,
                    purchase_date=settlement_date,
                    liters_used=liters,
                    unit_price=u_price,
                    layer_tank_value=tank_total_value,
                    share_pct=effective_share_pct,
                    share_source="move_in_share" if settlement_type == "move_in" else "default_fallback",
                    tenant_liters=quantize_money(liters * (pct / _HUNDRED), decimals=2),
                    tenant_amount=gross_amount,
                    purchase_allocation_id=None,
                ),
            )
            if liters > 0
            else ()
        )
    elif valuation_method == "weighted_average":
        if purchases is None:
            raise EngineValidationError("weighted_average valuation requires 'purchases'")
        eligible = [p for p in purchases if p.purchase_date <= settlement_date]
        share_source_pct = move_in_share_pct if move_in_share_pct is not None else default_share_pct
        if share_source_pct is None:
            raise EngineValidationError("weighted_average valuation requires move_in_share_pct or default_share_pct")
        pct = _validate_share_pct(share_source_pct, "share_pct")
        inv = valuate_oil_inventory(
            liters, eligible, method="weighted_average", building=building, config=config
        )
        effective_unit_price = inv.effective_unit_price
        tank_total_value = quantize_money(inv.estimated_value, decimals=decimals)
        effective_share_pct = quantize_money(pct, decimals=4)
        gross_amount = quantize_money(tank_total_value * (pct / _HUNDRED), decimals=decimals)
        if resolved_ref_id is None:
            resolved_ref_id = inv.reference_purchase_id
        resolved_method = "weighted_average"
        layers = (
            (
                TenantOilValuationLayer(
                    purchase_id=resolved_ref_id,
                    purchase_date=inv.layers[0].purchase_date if inv.layers else settlement_date,
                    liters_used=liters,
                    unit_price=effective_unit_price,
                    layer_tank_value=tank_total_value,
                    share_pct=effective_share_pct,
                    share_source="move_in_share" if settlement_type == "move_in" else "default_fallback",
                    tenant_liters=quantize_money(liters * (pct / _HUNDRED), decimals=2),
                    tenant_amount=gross_amount,
                    purchase_allocation_id=None,
                ),
            )
            if liters > 0
            else ()
        )
    else:
        if purchases is None:
            raise EngineValidationError("fifo_layers valuation requires 'purchases'")
        layered = valuate_oil_layers_for_tenant(
            liters,
            purchases,
            apartment_id=lease.apartment_id,
            settlement_type=settlement_type,
            lease_id=lease.id,
            lease_start_date=lease.start_date,
            settlement_date=settlement_date,
            purchase_allocations=purchase_allocations,
            move_in_share_pct=move_in_share_pct,
            move_in_date=move_in_date,
            default_share_pct=default_share_pct,
            fallback_unit_price=fallback_unit_price,
            currency=eff_currency,
            building=building,
            config=config,
        )
        effective_unit_price = layered.effective_unit_price
        tank_total_value = layered.tank_total_value
        effective_share_pct = layered.effective_share_pct
        gross_amount = layered.gross_amount
        if resolved_ref_id is None:
            resolved_ref_id = layered.reference_purchase_id
        resolved_method = "fifo_layers"
        layers = layered.layers

    if override_gross_amount is not None:
        gross_amount = quantize_money(
            to_decimal(override_gross_amount, field_name="override_gross_amount"),
            decimals=decimals,
        )
        if gross_amount < zero_money:
            raise EngineValidationError(f"override_gross_amount must be non-negative, got {gross_amount}")

    payers, reserve_movements = plan_oil_settlement_payers_and_offsets(
        settlement_type=settlement_type,
        gross_amount=gross_amount,
        lease=lease,
        lease_payers=lease_payers,
        settlement_date=settlement_date,
        currency=eff_currency,
        charge_category=charge_category,
        base_due_date=base_due_date,
        open_debts=open_debts,
        allow_offset=allow_offset,
        prioritize_oil_debts=prioritize_oil_debts,
        selected_offsets=selected_offsets,
    )

    total_offset = sum((p.offset_amount for p in payers), zero_money)
    total_net = sum((p.net_amount for p in payers), zero_money)

    return OilSettlementPlanResult(
        settlement_type=settlement_type,
        direction="charge" if settlement_type == "move_in" else "refund",
        apartment_id=lease.apartment_id,
        lease_id=lease.id,
        settlement_date=settlement_date,
        measured_at=measured_at,
        currency=eff_currency,
        level_cm=resolved_cm,
        remaining_liters=liters,
        valuation_method=resolved_method,
        effective_unit_price=effective_unit_price,
        tank_total_value=tank_total_value,
        effective_share_pct=effective_share_pct,
        gross_amount=gross_amount,
        offset_amount=total_offset,
        net_amount=total_net,
        reference_purchase_id=resolved_ref_id,
        layers=layers,
        payers=payers,
        reserve_movements=reserve_movements,
    )


def calculate_move_in_oil_settlement_plan(
    *,
    lease: LeaseRecord,
    lease_payers: Sequence[LeasePayerRecord],
    settlement_date: date,
    share_pct: Decimal | int | str | float,
    level_cm: Decimal | int | str | float | None = None,
    remaining_liters: Decimal | int | str | float | None = None,
    purchases: Sequence[OilPurchaseRecord] | None = None,
    unit_price: Decimal | int | str | float | None = None,
    fallback_unit_price: Decimal | int | str | float | None = None,
    valuation_method: Literal["fifo_layers", "weighted_average", "manual"] = "fifo_layers",
    override_gross_amount: Decimal | int | str | float | None = None,
    currency: str | None = None,
    building: BuildingRecord | None = None,
    config: EffectiveConfig | None = None,
    cm_to_liters_override: Decimal | int | str | float | None = None,
    measured_at: datetime | None = None,
    reference_purchase_id: int | None = None,
    charge_category: str = "oil",
    base_due_date: date | None = None,
) -> OilSettlementPlanResult:
    """Calculate Move-In oil tank valuation and per-lease-payer charge split."""
    return _calculate_oil_settlement_plan(
        settlement_type="move_in",
        lease=lease,
        lease_payers=lease_payers,
        settlement_date=settlement_date,
        level_cm=level_cm,
        remaining_liters=remaining_liters,
        purchases=purchases,
        move_in_share_pct=share_pct,
        unit_price=unit_price,
        fallback_unit_price=fallback_unit_price,
        valuation_method=valuation_method,
        override_gross_amount=override_gross_amount,
        currency=currency,
        building=building,
        config=config,
        cm_to_liters_override=cm_to_liters_override,
        measured_at=measured_at,
        reference_purchase_id=reference_purchase_id,
        charge_category=charge_category,
        base_due_date=base_due_date,
    )


def calculate_move_out_oil_settlement_plan(
    *,
    lease: LeaseRecord,
    lease_payers: Sequence[LeasePayerRecord],
    settlement_date: date,
    level_cm: Decimal | int | str | float | None = None,
    remaining_liters: Decimal | int | str | float | None = None,
    purchases: Sequence[OilPurchaseRecord] | None = None,
    purchase_allocations: Sequence[OilPurchaseAllocationRecord] = (),
    move_in_share_pct: Decimal | int | str | float | None = None,
    move_in_date: date | None = None,
    default_share_pct: Decimal | int | str | float | None = None,
    unit_price: Decimal | int | str | float | None = None,
    fallback_unit_price: Decimal | int | str | float | None = None,
    valuation_method: Literal["fifo_layers", "weighted_average", "manual"] = "fifo_layers",
    override_gross_amount: Decimal | int | str | float | None = None,
    currency: str | None = None,
    building: BuildingRecord | None = None,
    config: EffectiveConfig | None = None,
    cm_to_liters_override: Decimal | int | str | float | None = None,
    measured_at: datetime | None = None,
    reference_purchase_id: int | None = None,
    charge_category: str = "oil",
    base_due_date: date | None = None,
    open_debts: Sequence[BuildingSiloDebtItem] = (),
    allow_offset: bool = True,
    prioritize_oil_debts: bool = True,
    selected_offsets: Mapping[tuple[str, int], Decimal | int | str | float] | None = None,
) -> OilSettlementPlanResult:
    """Calculate Move-Out N -> N-1 layered valuation, per-payer split, BUILDING_SILO offsets & reserve entries."""
    return _calculate_oil_settlement_plan(
        settlement_type="move_out",
        lease=lease,
        lease_payers=lease_payers,
        settlement_date=settlement_date,
        level_cm=level_cm,
        remaining_liters=remaining_liters,
        purchases=purchases,
        purchase_allocations=purchase_allocations,
        move_in_share_pct=move_in_share_pct,
        move_in_date=move_in_date,
        default_share_pct=default_share_pct,
        unit_price=unit_price,
        fallback_unit_price=fallback_unit_price,
        valuation_method=valuation_method,
        override_gross_amount=override_gross_amount,
        currency=currency,
        building=building,
        config=config,
        cm_to_liters_override=cm_to_liters_override,
        measured_at=measured_at,
        reference_purchase_id=reference_purchase_id,
        charge_category=charge_category,
        base_due_date=base_due_date,
        open_debts=open_debts,
        allow_offset=allow_offset,
        prioritize_oil_debts=prioritize_oil_debts,
        selected_offsets=selected_offsets,
    )


__all__ = [
    "DEFAULT_OIL_CM_TO_LITERS",
    "OIL_ORIGIN_TYPES",
    "SUPPORTED_VALUATION_METHODS",
    "VALID_OIL_OFFSET_TARGET_TYPES",
    "ApartmentOilAdvanceSummary",
    "BuildingSiloDebtItem",
    "OilAdvanceApplication",
    "OilAdvanceMatchingResult",
    "OilAdvanceRecord",
    "OilDebtOffsetApplication",
    "OilInventoryValuationResult",
    "OilPurchaseCalculation",
    "OilPurchasePreviewResult",
    "OilSettlementPayerPlan",
    "OilSettlementPlanResult",
    "OilTankSettlementResult",
    "OilValuationLayer",
    "PlannedReserveFundMovement",
    "TankLevelConversionResult",
    "TenantOilLayerValuationResult",
    "TenantOilValuationLayer",
    "apply_unused_oil_advances",
    "calculate_move_in_oil_settlement",
    "calculate_move_in_oil_settlement_plan",
    "calculate_move_out_oil_settlement",
    "calculate_move_out_oil_settlement_plan",
    "calculate_oil_purchase_fields",
    "convert_tank_cm_to_liters",
    "plan_oil_settlement_payers_and_offsets",
    "preview_oil_purchase_allocation",
    "require_oil_tank_enabled",
    "valuate_oil_inventory",
    "valuate_oil_layers_for_tenant",
]
