"""Shared pure primitives, rounding rules, and exceptions for domain engines.

Zero framework or database dependencies (no SQLAlchemy, no FastAPI).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from decimal import Context, Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import ContextManager, TypeVar, overload

from app.countries.registry import ModuleDisabledError as CountryModuleDisabledError

K = TypeVar("K")

MONEY_QUANT = Decimal("0.01")
DUST_THRESHOLD = Decimal("0.01")
MONEY_CALCULATION_PRECISION = 34


class EngineError(Exception):
    """Base exception for all pure domain calculation engines."""

    http_status: int = 400


class ModuleDisabledError(EngineError, CountryModuleDisabledError):
    """Raised when an engine operation targets a disabled module (HTTP 400)."""

    http_status: int = 400


class EngineValidationError(EngineError, ValueError):
    """Raised when engine inputs violate business or financial invariants (HTTP 422)."""

    http_status: int = 422


@lru_cache(maxsize=1)
def _currency_catalog() -> dict[str, int | None]:
    path = Path(__file__).resolve().parents[1] / "currencies.json"
    return json.loads(path.read_text(encoding="utf-8"))["minor_units"]


def currency_minor_units(currency: str) -> int:
    """Return the number of accounting decimal places defined by ISO 4217."""
    if not isinstance(currency, str):
        raise EngineValidationError(f"Unknown ISO 4217 currency: {currency!r}")
    code = currency.strip()
    normalized = code.upper()
    catalog = _currency_catalog()
    if not code.isascii() or normalized not in catalog:
        raise EngineValidationError(f"Unknown ISO 4217 currency: {currency!r}")
    places = catalog[normalized]
    if places is None:
        raise EngineValidationError(f"ISO 4217 currency {normalized} has no defined minor units")
    return places


def money_calculation_context(
    *, precision: int = MONEY_CALCULATION_PRECISION
) -> ContextManager[Context]:
    """Provide significant-digit precision for intermediate Decimal arithmetic."""
    if type(precision) is not int or precision < 1:
        raise EngineValidationError(f"precision must be a positive integer, got {precision!r}")
    return localcontext(Context(prec=precision, rounding=ROUND_HALF_UP))


def to_decimal(value: Decimal | int | str | float, *, field_name: str = "value") -> Decimal:
    """Convert numeric input to a finite Decimal, rejecting booleans and non-finite values."""
    if isinstance(value, bool):
        raise EngineValidationError(f"'{field_name}' must be a numeric value, got bool")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, (int, str, float)):
        try:
            result = Decimal(str(value))
        except (InvalidOperation, ValueError) as exc:
            raise EngineValidationError(f"Invalid numeric value for '{field_name}': {value!r}") from exc
    else:
        raise EngineValidationError(
            f"Unsupported type for '{field_name}': {type(value).__name__}"
        )

    if not result.is_finite():
        raise EngineValidationError(f"'{field_name}' must be finite, got {value!r}")
    return result


def quantize_money(
    amount: Decimal | int | str | float,
    *,
    decimals: int | None = None,
    currency: str | None = None,
) -> Decimal:
    """Round to an accounting scale using ROUND_HALF_UP and normalize signed zero."""
    if decimals is not None and currency is not None:
        raise EngineValidationError("Specify either currency or decimals")
    if decimals is None:
        decimals = currency_minor_units(currency) if currency is not None else 2
    if isinstance(decimals, bool) or not isinstance(decimals, int) or decimals < 0:
        raise EngineValidationError(f"decimals must be a non-negative integer, got {decimals!r}")
    value = to_decimal(amount, field_name="amount")
    quantum = Decimal((0, (1,), -decimals))
    # Reserve one extra digit for a carry across the whole-number boundary.
    whole_digits = 0 if value.is_zero() else value.adjusted() + 1
    precision = max(MONEY_CALCULATION_PRECISION, whole_digits + decimals + 1)
    with money_calculation_context(precision=precision):
        quantized = value.quantize(quantum)
    return quantized.copy_abs() if quantized.is_zero() else quantized


def quantize_cash(
    amount: Decimal | int | str | float,
    *,
    currency: str,
    cash_step: Decimal | int | str,
) -> Decimal:
    """Round once to a cash increment expressed in whole minor units."""
    decimals = currency_minor_units(currency)
    value = to_decimal(amount, field_name="amount")
    step = to_decimal(cash_step, field_name="cash_step")
    step_in_minor_units = Fraction(step) * 10**decimals
    if step_in_minor_units <= 0 or step_in_minor_units.denominator != 1:
        raise EngineValidationError("cash_step must be a positive multiple of the minor unit")

    # Use the exact ratio so precision limits cannot turn a near tie into a tie.
    steps = Fraction(value) / Fraction(step)
    nearest, remainder = divmod(abs(steps.numerator), steps.denominator)
    if remainder * 2 >= steps.denominator:
        nearest += 1
    minor_units = nearest * step_in_minor_units.numerator
    digits = Decimal(minor_units).as_tuple().digits
    sign = int(steps < 0 and minor_units != 0)
    return Decimal((sign, digits, -decimals))


def zero_if_dust(
    amount: Decimal | int | str | float,
    *,
    threshold: Decimal | int | str | float = DUST_THRESHOLD,
) -> Decimal:
    """Zero out rounding-dust balances where |amount| <= threshold (default 0.01)."""
    thresh = to_decimal(threshold, field_name="threshold")
    if thresh < 0:
        raise EngineValidationError("Dust threshold must be non-negative")
    quantized = quantize_money(amount, decimals=2)
    if abs(quantized) <= thresh:
        return Decimal("0.00")
    return quantized


@overload
def allocate_with_largest_remainder(
    total_amount: Decimal | int | str | float,
    weights: Mapping[K, Decimal | int | str | float],
    *,
    decimals: int = 2,
) -> dict[K, Decimal]: ...


@overload
def allocate_with_largest_remainder(
    total_amount: Decimal | int | str | float,
    weights: Sequence[Decimal | int | str | float],
    *,
    decimals: int = 2,
) -> list[Decimal]: ...


def allocate_with_largest_remainder(
    total_amount: Decimal | int | str | float,
    weights: Mapping[K, Decimal | int | str | float] | Sequence[Decimal | int | str | float],
    *,
    decimals: int = 2,
) -> dict[K, Decimal] | list[Decimal]:
    """Allocate `total_amount` proportionally using Hamilton's largest-remainder method.

    Guarantees exact cent-level reconciliation: the sum of returned shares equals
    `quantize_money(total_amount, decimals=decimals)`. Zero-weight entries always
    receive zero. Supports negative totals symmetrically (e.g. credit adjustments).
    """
    if isinstance(weights, (str, bytes)):
        raise EngineValidationError("Allocation weights must be a mapping or sequence of numbers")

    total_q = quantize_money(total_amount, decimals=decimals)

    if isinstance(weights, Mapping):
        if not weights:
            raise EngineValidationError("Allocation weights must not be empty")
        keys = list(weights.keys())
        raw_weights = [weights[k] for k in keys]
        is_mapping = True
    elif isinstance(weights, Sequence):
        if not weights:
            raise EngineValidationError("Allocation weights must not be empty")
        keys = []
        raw_weights = list(weights)
        is_mapping = False
    else:
        raise EngineValidationError("Allocation weights must be a mapping or sequence of numbers")

    parsed_weights: list[Decimal] = []
    for idx, raw_w in enumerate(raw_weights):
        w = to_decimal(raw_w, field_name=f"weights[{idx}]")
        if w < 0:
            raise EngineValidationError("Allocation weights must not be negative")
        parsed_weights.append(w)

    zero_val = quantize_money(0, decimals=decimals)
    if total_q == 0:
        allocated_list = [zero_val for _ in parsed_weights]
        return dict(zip(keys, allocated_list)) if is_mapping else allocated_list

    weight_sum = sum(parsed_weights, Decimal("0"))
    if weight_sum <= 0:
        raise EngineValidationError("Total allocation weight must be positive when total_amount is non-zero")

    sign = -1 if total_q < 0 else 1
    abs_total = abs(total_q)
    scale = 10**decimals
    total_units = int((abs_total * scale).to_integral_exact())
    total_weight_frac = Fraction(weight_sum)

    exact_units = [
        (Fraction(total_units) * Fraction(w) / total_weight_frac) if w > 0 else Fraction(0)
        for w in parsed_weights
    ]
    floors = [eu.numerator // eu.denominator for eu in exact_units]
    remainders = [eu - fl for eu, fl in zip(exact_units, floors)]

    leftover = total_units - sum(floors)
    if leftover > 0:
        ranked_indices = sorted(
            (idx for idx, w in enumerate(parsed_weights) if w > 0),
            key=lambda idx: (-remainders[idx], idx),
        )
        for idx in ranked_indices[:leftover]:
            floors[idx] += 1

    unit = Decimal("1").scaleb(-decimals)
    allocated_list = [
        quantize_money(Decimal(units * sign) * unit, decimals=decimals)
        for units in floors
    ]
    if is_mapping:
        return dict(zip(keys, allocated_list))
    return allocated_list
