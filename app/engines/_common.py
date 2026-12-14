"""Shared pure primitives, rounding rules, and exceptions for domain engines.

Zero framework or database dependencies (no SQLAlchemy, no FastAPI).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from fractions import Fraction
from typing import TypeVar, overload

from app.countries.registry import ModuleDisabledError as CountryModuleDisabledError

K = TypeVar("K")

MONEY_QUANT = Decimal("0.01")
DUST_THRESHOLD = Decimal("0.01")


class EngineError(Exception):
    """Base exception for all pure domain calculation engines."""

    http_status: int = 400


class ModuleDisabledError(EngineError, CountryModuleDisabledError):
    """Raised when an engine operation targets a disabled module (HTTP 400)."""

    http_status: int = 400


class EngineValidationError(EngineError, ValueError):
    """Raised when engine inputs violate business or financial invariants (HTTP 422)."""

    http_status: int = 422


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


def quantize_money(amount: Decimal | int | str | float, *, decimals: int = 2) -> Decimal:
    """Round a monetary amount using ROUND_HALF_UP and normalize -0.00 to 0.00."""
    if isinstance(decimals, bool) or not isinstance(decimals, int) or decimals < 0:
        raise EngineValidationError(f"decimals must be a non-negative integer, got {decimals!r}")
    value = to_decimal(amount, field_name="amount")
    quantum = Decimal("1").scaleb(-decimals)
    quantized = value.quantize(quantum, rounding=ROUND_HALF_UP)
    if quantized == 0:
        return Decimal("0").quantize(quantum)
    return quantized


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
