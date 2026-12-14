"""Pure payer-splitting, FX conversion, and payment-verification helpers for split_ledger_engine.

Zero framework, database, or repository dependencies.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from app.domain.building import LeasePayerRecord, LeaseRecord, UnitOwnerRecord
from app.domain.ledger import PaymentRecord
from app.engines._common import (
    EngineValidationError,
    allocate_with_largest_remainder,
    quantize_money,
    to_decimal,
)

VALID_OWNERSHIP_TYPES: frozenset[str] = frozenset(
    {"full_ownership", "bare_ownership", "usufruct"}
)
OPERATIONAL_OWNERSHIP_TYPES: frozenset[str] = frozenset(
    {"full_ownership", "usufruct"}
)
VALID_SPLIT_TYPES: frozenset[str] = frozenset({"percentage", "fixed_amount"})
VALID_VERIFICATION_STATUSES: frozenset[str] = frozenset(
    {"verified", "pending_review", "rejected"}
)

_CATEGORY_ALIASES: dict[str, frozenset[str]] = {
    "common_charges": frozenset({"all", "common_charges", "utilities"}),
    "utilities": frozenset({"all", "utilities", "common_charges"}),
    "rent": frozenset({"all", "rent"}),
    "specific_bill": frozenset({"all", "specific_bill"}),
    "oil": frozenset({"all", "oil", "utilities", "common_charges"}),
}
_ZERO_MONEY = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class PayerLiabilityShare:
    """Resolved monetary share for a single responsible payer (tenant split or unit owner)."""

    payer_responsibility: Literal["tenant", "owner"]
    apartment_id: int
    payer_name: str
    amount_due: Decimal
    share_pct: Decimal
    currency: str = "EUR"
    lease_id: int | None = None
    lease_payer_id: int | None = None
    unit_owner_id: int | None = None
    ownership_type: str | None = None
    due_date: date | None = None
    grace_days: int = 0


@dataclass(frozen=True, slots=True)
class PaymentCreditBreakdown:
    """Effective debt-reducing credit of a PaymentRecord after FX and verification guard."""

    payment_id: int | None
    verification_status: str
    is_verified: bool
    cash_base: Decimal
    withholding_tax_base: Decimal
    total_credit_base: Decimal
    pending_review_base: Decimal
    base_currency: str


def convert_currency_to_base(
    amount_original: Decimal | int | str | float,
    exchange_rate_to_base: Decimal | int | str | float,
) -> Decimal:
    """Convert an original-currency monetary amount to base currency using ROUND_HALF_UP."""
    orig = to_decimal(amount_original, field_name="amount_original")
    rate = to_decimal(exchange_rate_to_base, field_name="exchange_rate_to_base")
    if orig < 0:
        raise EngineValidationError("amount_original must not be negative")
    if rate <= 0:
        raise EngineValidationError("exchange_rate_to_base must be positive")
    return quantize_money(orig * rate, decimals=2)


def resolve_payment_credit(payment: PaymentRecord) -> PaymentCreditBreakdown:
    """Evaluate a payment's effective debt-reducing credit in base currency.

    Strict verification guard:
    - Only ``verification_status == "verified"`` reduces debt.
    - ``pending_review`` and ``rejected`` payments yield ``0.00`` effective credit.
    - For verified payments, both ``amount_base`` (or FX-converted ``amount_original``)
      and ``withholding_tax_amount`` credit the payer's obligation.
    """
    if payment.verification_status not in VALID_VERIFICATION_STATUSES:
        raise EngineValidationError(
            f"Unsupported payment verification_status {payment.verification_status!r}; "
            f"expected one of {sorted(VALID_VERIFICATION_STATUSES)}"
        )

    rate = to_decimal(payment.exchange_rate_to_base, field_name="exchange_rate_to_base")
    if rate <= 0:
        raise EngineValidationError("Payment exchange_rate_to_base must be positive")

    raw_base = to_decimal(payment.amount_base, field_name="amount_base")
    if raw_base < 0:
        raise EngineValidationError("Payment amount_base must not be negative")

    if raw_base == 0 and payment.amount_original is not None:
        cash_base = convert_currency_to_base(payment.amount_original, rate)
    else:
        cash_base = quantize_money(raw_base, decimals=2)

    wht_raw = to_decimal(payment.withholding_tax_amount, field_name="withholding_tax_amount")
    if wht_raw < 0:
        raise EngineValidationError("Payment withholding_tax_amount must not be negative")
    wht_base = quantize_money(wht_raw, decimals=2)

    gross_credit = quantize_money(cash_base + wht_base, decimals=2)
    is_verified = payment.verification_status == "verified"

    return PaymentCreditBreakdown(
        payment_id=payment.id,
        verification_status=payment.verification_status,
        is_verified=is_verified,
        cash_base=cash_base if is_verified else _ZERO_MONEY,
        withholding_tax_base=wht_base if is_verified else _ZERO_MONEY,
        total_credit_base=gross_credit if is_verified else _ZERO_MONEY,
        pending_review_base=gross_credit if payment.verification_status == "pending_review" else _ZERO_MONEY,
        base_currency=payment.base_currency,
    )


def _is_owner_active_on(owner: UnitOwnerRecord, on_date: date) -> bool:
    if not owner.is_active:
        return False
    if owner.valid_from is not None and owner.valid_from > on_date:
        return False
    if owner.valid_to is not None and owner.valid_to < on_date:
        return False
    return True


def split_owner_liability(
    total_amount: Decimal | int | str | float,
    unit_owners: Sequence[UnitOwnerRecord],
    apartment_id: int,
    on_date: date,
    *,
    currency: str = "EUR",
    base_due_date: date | None = None,
) -> tuple[PayerLiabilityShare, ...]:
    """Split an owner liability proportionally across active operational unit owners.

    Rules:
    - Filters to ``owner.apartment_id == apartment_id`` active on ``on_date``.
    - Excludes ``bare_ownership`` (ψιλή κυριότητα).
    - Allocates proportionally by ``ownership_share_pct`` across all active
      ``full_ownership`` + ``usufruct`` records (handling 100% usufruct and
      mixed full_ownership + usufruct seamlessly) with exact cent reconciliation.
    - Raises ``EngineValidationError`` if no active operational owner exists
      or their combined ``ownership_share_pct <= 0``.
    """
    total_q = quantize_money(total_amount, decimals=2)
    if total_q < 0:
        raise EngineValidationError("Owner liability total_amount must not be negative")

    operational: list[UnitOwnerRecord] = []
    for owner in unit_owners:
        if owner.apartment_id != apartment_id:
            continue
        if owner.ownership_type not in VALID_OWNERSHIP_TYPES:
            raise EngineValidationError(
                f"Unsupported ownership_type {owner.ownership_type!r} for owner '{owner.owner_name}'"
            )
        if not _is_owner_active_on(owner, on_date):
            continue
        if owner.ownership_type not in OPERATIONAL_OWNERSHIP_TYPES:
            continue
        share = to_decimal(owner.ownership_share_pct, field_name="ownership_share_pct")
        if share < 0:
            raise EngineValidationError(
                f"Negative ownership_share_pct for owner '{owner.owner_name}'"
            )
        if share > 0:
            operational.append(owner)

    if not operational:
        raise EngineValidationError(
            f"No active operational owner (full_ownership/usufruct) found for "
            f"apartment {apartment_id} on {on_date.isoformat()}"
        )

    weights = [to_decimal(o.ownership_share_pct, field_name="ownership_share_pct") for o in operational]
    total_weight = sum(weights, Decimal("0"))
    if total_weight <= 0:
        raise EngineValidationError(
            f"Total operational ownership_share_pct must be positive for apartment {apartment_id}"
        )

    allocated = allocate_with_largest_remainder(total_q, weights, decimals=2)
    shares: list[PayerLiabilityShare] = []
    for owner, weight, amt in zip(operational, weights, allocated):
        effective_pct = quantize_money((weight / total_weight) * Decimal("100"), decimals=2)
        shares.append(
            PayerLiabilityShare(
                payer_responsibility="owner",
                apartment_id=apartment_id,
                payer_name=owner.owner_name,
                amount_due=amt,
                share_pct=effective_pct,
                currency=owner.preferred_currency or currency,
                lease_id=None,
                lease_payer_id=None,
                unit_owner_id=owner.id,
                ownership_type=owner.ownership_type,
                due_date=base_due_date,
                grace_days=0,
            )
        )
    return tuple(shares)


def _matches_charge_category(payer_category: str, target_category: str) -> bool:
    allowed = _CATEGORY_ALIASES.get(target_category, frozenset({"all", target_category}))
    return payer_category in allowed


def split_tenant_liability(
    total_amount: Decimal | int | str | float,
    lease: LeaseRecord,
    lease_payers: Sequence[LeasePayerRecord],
    *,
    charge_category: str = "common_charges",
    currency: str | None = None,
    base_due_date: date | None = None,
) -> tuple[PayerLiabilityShare, ...]:
    """Split a tenant liability across active ``LeasePayerRecord`` rows for a lease.

    - Matches active payers where ``charge_category`` is ``"all"`` or matches
      ``charge_category`` (treating ``"utilities"`` and ``"common_charges"`` as aliases).
    - Applies ``fixed_amount`` splits first (capping proportionally if fixed sum exceeds total),
      then allocates the remainder across ``percentage`` payers using largest-remainder.
    - Applies each payer's ``grace_days`` offset to ``base_due_date``.
    - Falls back to a single 100% share on ``lease`` if no active matching ``LeasePayerRecord`` exists.
    """
    total_q = quantize_money(total_amount, decimals=2)
    if total_q < 0:
        raise EngineValidationError("Tenant liability total_amount must not be negative")

    effective_currency = currency or lease.currency
    matching: list[LeasePayerRecord] = []
    for payer in lease_payers:
        if payer.lease_id != lease.id or not payer.is_active:
            continue
        if payer.split_type not in VALID_SPLIT_TYPES:
            raise EngineValidationError(
                f"Unsupported split_type {payer.split_type!r} for lease payer '{payer.payer_name}'"
            )
        if payer.grace_days < 0:
            raise EngineValidationError(
                f"Negative grace_days for lease payer '{payer.payer_name}'"
            )
        val = to_decimal(payer.split_value, field_name="split_value")
        if val < 0:
            raise EngineValidationError(
                f"Negative split_value for lease payer '{payer.payer_name}'"
            )
        if _matches_charge_category(payer.charge_category, charge_category):
            matching.append(payer)

    if not matching:
        return (
            PayerLiabilityShare(
                payer_responsibility="tenant",
                apartment_id=lease.apartment_id,
                payer_name=lease.tenant_name,
                amount_due=total_q,
                share_pct=Decimal("100.00") if total_q > 0 else _ZERO_MONEY,
                currency=effective_currency,
                lease_id=lease.id,
                lease_payer_id=None,
                unit_owner_id=None,
                ownership_type=None,
                due_date=base_due_date,
                grace_days=0,
            ),
        )

    fixed_payers = [p for p in matching if p.split_type == "fixed_amount"]
    pct_payers = [p for p in matching if p.split_type == "percentage"]

    amounts_by_idx: dict[int, Decimal] = {}
    idx_of = {id(p): i for i, p in enumerate(matching)}

    fixed_total_allocated = _ZERO_MONEY
    if fixed_payers:
        raw_fixed = [quantize_money(p.split_value, decimals=2) for p in fixed_payers]
        raw_fixed_sum = sum(raw_fixed, _ZERO_MONEY)
        if raw_fixed_sum <= total_q:
            fixed_allocs = raw_fixed
        elif raw_fixed_sum > 0:
            fixed_allocs = allocate_with_largest_remainder(total_q, raw_fixed, decimals=2)
        else:
            fixed_allocs = [_ZERO_MONEY for _ in fixed_payers]
        for p, amt in zip(fixed_payers, fixed_allocs):
            amounts_by_idx[idx_of[id(p)]] = amt
            fixed_total_allocated += amt

    remainder = quantize_money(total_q - fixed_total_allocated, decimals=2)

    if pct_payers:
        pct_weights = [to_decimal(p.split_value, field_name="split_value") for p in pct_payers]
        if remainder > 0 and sum(pct_weights, Decimal("0")) <= 0:
            raise EngineValidationError(
                f"Percentage lease payers for lease {lease.id} have non-positive total weight"
            )
        pct_allocs = (
            allocate_with_largest_remainder(remainder, pct_weights, decimals=2)
            if remainder > 0
            else [_ZERO_MONEY for _ in pct_payers]
        )
        for p, amt in zip(pct_payers, pct_allocs):
            amounts_by_idx[idx_of[id(p)]] = amt
    elif remainder > 0:
        raise EngineValidationError(
            f"Fixed-amount lease payers for lease {lease.id} cover {fixed_total_allocated}, "
            f"leaving unallocated remainder {remainder} with no percentage payer"
        )

    shares: list[PayerLiabilityShare] = []
    for i, payer in enumerate(matching):
        amt = amounts_by_idx.get(i, _ZERO_MONEY)
        share_pct = (
            quantize_money((amt / total_q) * Decimal("100"), decimals=2)
            if total_q > 0
            else _ZERO_MONEY
        )
        effective_due = (
            base_due_date + timedelta(days=payer.grace_days)
            if base_due_date is not None
            else None
        )
        shares.append(
            PayerLiabilityShare(
                payer_responsibility="tenant",
                apartment_id=lease.apartment_id,
                payer_name=payer.payer_name,
                amount_due=amt,
                share_pct=share_pct,
                currency=payer.preferred_currency or effective_currency,
                lease_id=lease.id,
                lease_payer_id=payer.id,
                unit_owner_id=None,
                ownership_type=None,
                due_date=effective_due,
                grace_days=payer.grace_days,
            )
        )
    return tuple(shares)
