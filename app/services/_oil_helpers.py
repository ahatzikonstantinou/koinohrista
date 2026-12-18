"""Pure calculation, valuation, and error types for ``OilService`` (zero framework imports)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.domain.building import BuildingRecord, OilPurchaseRecord, OilTankBalanceRecord
from app.engines._common import EngineValidationError, quantize_money, to_decimal
from app.engines.inventory_settlement_engine import (
    calculate_oil_purchase_fields,
    convert_tank_cm_to_liters,
    valuate_oil_inventory,
)
from app.services._property_helpers import UNSET

ZERO_MONEY = Decimal("0.00")


class OilError(Exception):
    """Base application error for heating-oil purchases and tank balances."""

    http_status: int = 400
    error_key: str = "errors.oil_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class OilValidationError(OilError):
    """Raised when oil purchase or tank balance inputs violate domain rules (HTTP 422)."""

    http_status: int = 422
    error_key: str = "errors.oil_validation_failed"


@dataclass(frozen=True, slots=True)
class OilPurchaseView:
    """OilPurchase projection with parent building public UUID."""

    purchase: OilPurchaseRecord
    building_uuid: str


@dataclass(frozen=True, slots=True)
class OilTankBalanceView:
    """OilTankBalance projection with parent building public UUID."""

    balance: OilTankBalanceRecord
    building_uuid: str


def clean_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def resolve_updated_purchase_amounts(
    existing: OilPurchaseRecord,
    *,
    liters: Any,
    price_per_liter: Any,
    total_cost: Any,
) -> tuple[Decimal, Decimal, Decimal]:
    """Recalculate purchase (liters, price_per_liter, total_cost) on partial update."""
    provided_numeric = [
        name
        for name, val in (("liters", liters), ("price_per_liter", price_per_liter), ("total_cost", total_cost))
        if val is not UNSET and val is not None
    ]
    if not provided_numeric:
        return existing.liters, existing.price_per_liter, existing.total_cost

    l_arg = liters if liters is not UNSET else None
    p_arg = price_per_liter if price_per_liter is not UNSET else None
    t_arg = total_cost if total_cost is not UNSET else None
    if len(provided_numeric) == 1:
        if "liters" in provided_numeric:
            p_arg = existing.price_per_liter
        else:
            l_arg = existing.liters
    calc = calculate_oil_purchase_fields(liters=l_arg, price_per_liter=p_arg, total_cost=t_arg)
    return calc.liters, calc.price_per_liter, calc.total_cost


def compute_tank_balance_metrics(
    *,
    bld: BuildingRecord,
    config: Any,
    purchases: list[OilPurchaseRecord],
    height_cm: Decimal | int | str | float | None,
    liters: Decimal | int | str | float | None,
) -> tuple[Decimal | None, Decimal, Decimal | None, Decimal, int | None]:
    """Convert tank ``cm -> liters`` (if given) and compute FIFO inventory valuation."""
    if height_cm is None and liters is None:
        raise EngineValidationError("Either 'height_cm' or 'liters' must be provided.")

    level_cm_val: Decimal | None = None
    if height_cm is not None:
        conv = convert_tank_cm_to_liters(height_cm, building=bld, config=config)
        level_cm_val = conv.level_cm
        effective_liters = conv.liters
    else:
        effective_liters = ZERO_MONEY

    if liters is not None:
        liters_dec = quantize_money(to_decimal(liters, field_name="liters"), decimals=2)
        if liters_dec < 0:
            raise EngineValidationError("liters must be non-negative.")
        effective_liters = liters_dec

    unit_price: Decimal | None = None
    estimated_value = ZERO_MONEY
    ref_purchase_id: int | None = None
    if effective_liters > 0 and purchases:
        total_purchased = sum((p.liters for p in purchases), Decimal("0"))
        if effective_liters <= total_purchased:
            val_res = valuate_oil_inventory(
                effective_liters, purchases, method="fifo", building=bld, config=config
            )
            unit_price = val_res.effective_unit_price
            estimated_value = val_res.estimated_value
            ref_purchase_id = val_res.reference_purchase_id
    return level_cm_val, effective_liters, unit_price, estimated_value, ref_purchase_id


def purchase_audit_snapshot(rec: OilPurchaseRecord, *, building_uuid: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "purchase_date": rec.purchase_date.isoformat(),
        "liters": str(rec.liters),
        "price_per_liter": str(rec.price_per_liter),
        "total_cost": str(rec.total_cost),
    }
    if building_uuid is not None:
        data["building_uuid"] = building_uuid
    return data


def balance_audit_snapshot(rec: OilTankBalanceRecord, *, building_uuid: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "measurement_date": rec.measured_at.date().isoformat(),
        "level_cm": str(rec.level_cm) if rec.level_cm is not None else None,
        "liters": str(rec.liters),
        "estimated_value": str(rec.estimated_value),
    }
    if building_uuid is not None:
        data["building_uuid"] = building_uuid
    return data

