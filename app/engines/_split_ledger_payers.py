"""Pure payer-splitting, FX conversion, and payment-verification helpers for split_ledger_engine.

Zero framework, database, or repository dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from math import lcm
from typing import Literal

from app.domain.building import IssuedRentSplit, LeasePayerRecord, LeaseRecord, UnitOwnerRecord
from app.domain.ledger import PaymentRecord
from app.engines._common import (
    EngineValidationError,
    MONEY_CALCULATION_PRECISION,
    allocate_with_largest_remainder,
    currency_minor_units,
    money_calculation_context,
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
_ZERO_PERCENT = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class PayerLiabilityShare:
    """Resolved share for a responsible payer, denominated in the liability currency."""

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
    *,
    base_currency: str = "EUR",
) -> Decimal:
    """Convert an original-currency monetary amount to base currency using ROUND_HALF_UP."""
    orig = to_decimal(amount_original, field_name="amount_original")
    rate = to_decimal(exchange_rate_to_base, field_name="exchange_rate_to_base")
    if orig < 0:
        raise EngineValidationError("amount_original must not be negative")
    if rate <= 0:
        raise EngineValidationError("exchange_rate_to_base must be positive")
    with money_calculation_context():
        return quantize_money(orig * rate, currency=base_currency)


def resolve_payment_credit(payment: PaymentRecord) -> PaymentCreditBreakdown:
    """Evaluate a payment's effective debt-reducing credit in base currency.

    Strict verification guard:
    - Only ``verification_status == "verified"`` reduces debt.
    - ``pending_review`` and ``rejected`` payments yield zero effective credit.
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

    currency = payment.base_currency
    decimals = currency_minor_units(currency)
    zero = quantize_money(0, decimals=decimals)
    if raw_base == 0 and payment.amount_original is not None:
        cash_base = convert_currency_to_base(payment.amount_original, rate, base_currency=currency)
    else:
        cash_base = quantize_money(raw_base, decimals=decimals)

    wht_raw = to_decimal(payment.withholding_tax_amount, field_name="withholding_tax_amount")
    if wht_raw < 0:
        raise EngineValidationError("Payment withholding_tax_amount must not be negative")
    wht_base = quantize_money(wht_raw, decimals=decimals)

    with money_calculation_context():
        gross_credit = cash_base + wht_base
    is_verified = payment.verification_status == "verified"

    return PaymentCreditBreakdown(
        payment_id=payment.id,
        verification_status=payment.verification_status,
        is_verified=is_verified,
        cash_base=cash_base if is_verified else zero,
        withholding_tax_base=wht_base if is_verified else zero,
        total_credit_base=gross_credit if is_verified else zero,
        pending_review_base=gross_credit if payment.verification_status == "pending_review" else zero,
        base_currency=payment.base_currency,
    )


def _is_owner_active_on(owner: UnitOwnerRecord, on_date: date) -> bool:
    if not owner.is_active and owner.valid_to is None:
        return False
    if owner.valid_from is not None and owner.valid_from > on_date:
        return False
    if owner.valid_to is not None and owner.valid_to < on_date:
        return False
    return True


def ownership_weight(owner: UnitOwnerRecord) -> Decimal:
    weight = to_decimal(owner.ownership_share_pct, field_name="ownership_share_pct")
    if weight < 0:
        raise EngineValidationError(f"Negative ownership_share_pct for owner '{owner.owner_name}'")
    return weight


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
      mixed full_ownership + usufruct) with exact minor-unit reconciliation.
    - Raises ``EngineValidationError`` if no active operational owner exists
      or their combined ``ownership_share_pct <= 0``.
    """
    decimals = currency_minor_units(currency)
    total_q = quantize_money(total_amount, decimals=decimals)
    if total_q < 0:
        raise EngineValidationError("Owner liability total_amount must not be negative")

    operational: list[UnitOwnerRecord] = []
    weights: list[Decimal] = []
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
        share = ownership_weight(owner)
        if share > 0:
            operational.append(owner)
            weights.append(share)

    if not operational:
        raise EngineValidationError(
            f"No active operational owner (full_ownership/usufruct) found for "
            f"apartment {apartment_id} on {on_date.isoformat()}"
        )

    total_weight = sum(weights, Decimal("0"))
    if total_weight <= 0:
        raise EngineValidationError(
            f"Total operational ownership_share_pct must be positive for apartment {apartment_id}"
        )

    with money_calculation_context():
        allocated = allocate_with_largest_remainder(total_q, weights, decimals=decimals)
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
                currency=currency,
                lease_id=None,
                lease_payer_id=None,
                unit_owner_id=owner.id,
                ownership_type=owner.ownership_type,
                due_date=base_due_date,
                grace_days=0,
            )
        )
    return tuple(shares)


def matches_charge_category(payer_category: str, target_category: str) -> bool:
    allowed = _CATEGORY_ALIASES.get(target_category, frozenset({"all", target_category}))
    return payer_category in allowed


def tenant_split_amounts(
    total: Fraction,
    payers: Sequence[LeasePayerRecord],
    *,
    fixed_fraction: Fraction = Fraction(1),
    fixed_decimals: int | None = None,
) -> list[Fraction]:
    """Apply fixed amounts first and divide the remainder by percentage weights."""
    fixed, percentages = [], []
    for payer in payers:
        if payer.split_type not in VALID_SPLIT_TYPES:
            raise EngineValidationError(f"Unsupported split_type {payer.split_type!r}")
        if type(payer.grace_days) is not int or payer.grace_days < 0:
            raise EngineValidationError("Invalid lease payer grace_days")
        value = to_decimal(payer.split_value, field_name="split_value")
        if value < 0:
            raise EngineValidationError("Negative lease payer split_value")
        if payer.split_type == "fixed_amount":
            if fixed_decimals is not None:
                value = quantize_money(value, decimals=fixed_decimals)
            fixed.append(Fraction(value) * fixed_fraction)
            percentages.append(Fraction(0))
        else:
            fixed.append(Fraction(0))
            percentages.append(Fraction(value))

    fixed_total = sum(fixed, Fraction(0))
    if fixed_total > total:
        return [total * value / fixed_total for value in fixed]
    remainder = total - fixed_total
    if not remainder:
        return fixed
    weight = sum(percentages, Fraction(0))
    if not weight:
        raise EngineValidationError("Unallocated tenant liability with no positive percentage weight")
    return [value + remainder * pct / weight for value, pct in zip(fixed, percentages)]


def rent_rule_amounts(
    total: Fraction, rule: IssuedRentSplit, *, fixed_fraction: Fraction,
) -> list[Fraction]:
    """Apply a complete rent rule to the portion of a charge it covers."""
    payer_ids = [member.lease_payer_id for member in rule.members]
    values = [Fraction(to_decimal(member.split_value)) for member in rule.members]
    if not values or len(set(payer_ids)) != len(values) or any(value < 0 for value in values):
        raise EngineValidationError("Invalid rent split rule members")
    if rule.split_type == "percentage":
        if sum(values) != 100:
            raise EngineValidationError("Rent split percentages must total 100")
        return [total * value / 100 for value in values]
    if rule.split_type != "fixed_amount":
        raise EngineValidationError("Invalid rent split rule type")
    if rule.remainder_payer_id not in payer_ids:
        raise EngineValidationError("Rent fixed amounts require a remainder payer")
    amounts = [value * fixed_fraction for value in values]
    remainder = total - sum(amounts)
    if remainder < 0:
        raise EngineValidationError("Rent fixed amounts exceed the charge for their coverage")
    amounts[payer_ids.index(rule.remainder_payer_id)] += remainder
    return amounts


def reconcile_fractional_shares(
    total: Decimal, shares: Sequence[Fraction], *, decimals: int,
) -> list[Decimal]:
    """Reconcile unrounded shares in stable input order at the charge currency scale."""
    denominator = lcm(*(share.denominator for share in shares))
    integers = [share.numerator * (denominator // share.denominator) for share in shares]
    weights = [Decimal(weight) for weight in integers]
    precision = max(
        MONEY_CALCULATION_PRECISION, Decimal(sum(integers)).adjusted() + 1,
        total.adjusted() + decimals + 1,
    )
    with money_calculation_context(precision=precision):
        return allocate_with_largest_remainder(total, weights, decimals=decimals)


def split_tenant_liability(
    total_amount: Decimal | int | str | float,
    lease: LeaseRecord,
    lease_payers: Sequence[LeasePayerRecord],
    *,
    charge_category: str = "common_charges",
    currency: str | None = None,
    base_due_date: date | None = None,
    on_date: date | None = None,
) -> tuple[PayerLiabilityShare, ...]:
    """Split a tenant liability across active ``LeasePayerRecord`` rows for a lease.

    - Matches payers active on ``on_date`` (or the current version when omitted).
      The payer category is ``"all"`` or matches
      ``charge_category`` (treating ``"utilities"`` and ``"common_charges"`` as aliases).
    - Applies ``fixed_amount`` splits first (capping proportionally if fixed sum exceeds total),
      then allocates the remainder across ``percentage`` payers using largest-remainder.
    - Applies each payer's ``grace_days`` offset to ``base_due_date``.
    - Falls back to a single 100% share on ``lease`` if no active matching ``LeasePayerRecord`` exists.
    """
    effective_currency = lease.currency if currency is None else currency
    decimals = currency_minor_units(effective_currency)
    total_q = quantize_money(total_amount, decimals=decimals)
    if total_q < 0:
        raise EngineValidationError("Tenant liability total_amount must not be negative")

    matching = [
        payer for payer in lease_payers
        if payer.lease_id == lease.id
        and (payer.is_active if on_date is None else (
            (payer.is_active or payer.valid_to is not None) and payer.is_valid_on(on_date)
        ))
        and matches_charge_category(payer.charge_category, charge_category)
    ]

    if not matching:
        return (
            PayerLiabilityShare(
                payer_responsibility="tenant",
                apartment_id=lease.apartment_id,
                payer_name=lease.tenant_name,
                amount_due=total_q,
                share_pct=Decimal("100.00") if total_q > 0 else _ZERO_PERCENT,
                currency=effective_currency,
                lease_id=lease.id,
                lease_payer_id=None,
                unit_owner_id=None,
                ownership_type=None,
                due_date=base_due_date,
                grace_days=0,
            ),
        )

    unrounded = tenant_split_amounts(Fraction(total_q), matching, fixed_decimals=decimals)
    amounts = reconcile_fractional_shares(total_q, unrounded, decimals=decimals)

    shares: list[PayerLiabilityShare] = []
    for payer, amt in zip(matching, amounts):
        share_pct = (
            quantize_money((amt / total_q) * Decimal("100"), decimals=2)
            if total_q > 0
            else _ZERO_PERCENT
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
                currency=effective_currency,
                lease_id=lease.id,
                lease_payer_id=payer.id,
                unit_owner_id=None,
                ownership_type=None,
                due_date=effective_due,
                grace_days=payer.grace_days,
            )
        )
    return tuple(shares)


def select_period_lease(
    leases: Sequence[LeaseRecord],
    apartment_id: int,
    on_date: date,
    *,
    exclude_owner_occupied: bool = True,
) -> LeaseRecord | None:
    """Return the unique lease covering ``apartment_id`` on ``on_date``, or raise if ambiguous."""
    matches = [
        ls
        for ls in leases
        if ls.apartment_id == apartment_id
        and (ls.is_active or ls.end_date is not None)
        and (not exclude_owner_occupied or not ls.is_owner_occupied)
        and ls.start_date <= on_date
        and (ls.end_date is None or ls.end_date >= on_date)
    ]
    if len(matches) > 1:
        raise EngineValidationError(
            f"Multiple leases cover apartment {apartment_id} on {on_date.isoformat()}; specify lease explicitly"
        )
    return matches[0] if matches else None


def resolve_multi_unit_payer_shares(
    amount_by_apartment: Mapping[int, Decimal | int | str | float],
    *,
    payer_responsibility: str,
    on_date: date,
    currency: str = "EUR",
    unit_owners: Sequence[UnitOwnerRecord] = (),
    leases_by_apartment: Mapping[int, LeaseRecord] | None = None,
    lease_payers_by_lease: Mapping[int, Sequence[LeasePayerRecord]] | None = None,
    base_due_date: date | None = None,
    owner_share_pct: Decimal | int | str = Decimal("50"),
    fallback_closed_to_owner: bool = False,
    charge_category: str = "specific_bill",
) -> tuple[PayerLiabilityShare, ...]:
    """Resolve per-apartment period owners, tenants, or 50/50 shared payers across multiple units.

    Each positive apartment amount is reconciled at ``currency`` minor units so that the sum
    of returned shares per apartment equals that apartment's quantized amount. Zero-amount
    apartments produce no shares; negative amounts raise ``EngineValidationError``.
    """
    if payer_responsibility not in ("owner", "tenant", "shared"):
        raise EngineValidationError(
            f"Unsupported payer_responsibility {payer_responsibility!r}; expected 'owner', 'tenant', or 'shared'"
        )
    currency_code = currency.strip().upper()
    decimals = currency_minor_units(currency_code)
    zero = quantize_money(0, decimals=decimals)
    owner_pct = to_decimal(owner_share_pct, field_name="owner_share_pct")
    if payer_responsibility == "shared" and (owner_pct < 0 or owner_pct > Decimal("100")):
        raise EngineValidationError("owner_share_pct must be between 0 and 100")

    leases_map = leases_by_apartment or {}
    payers_map = lease_payers_by_lease or {}
    shares: list[PayerLiabilityShare] = []

    for apartment_id, raw_amount in amount_by_apartment.items():
        apt_total = quantize_money(raw_amount, decimals=decimals)
        if apt_total < zero:
            raise EngineValidationError(
                f"Standalone apartment amount must not be negative for apartment {apartment_id}"
            )
        if apt_total == zero:
            continue

        if payer_responsibility == "owner":
            shares.extend(
                split_owner_liability(
                    apt_total,
                    unit_owners,
                    apartment_id,
                    on_date,
                    currency=currency_code,
                    base_due_date=base_due_date,
                )
            )
            continue

        lease = leases_map.get(apartment_id)
        if lease is not None and lease.apartment_id != apartment_id:
            raise EngineValidationError(
                f"Lease {lease.id} belongs to apartment {lease.apartment_id}, expected {apartment_id}"
            )

        if payer_responsibility == "tenant":
            if lease is None:
                if fallback_closed_to_owner:
                    shares.extend(
                        split_owner_liability(
                            apt_total,
                            unit_owners,
                            apartment_id,
                            on_date,
                            currency=currency_code,
                            base_due_date=base_due_date,
                        )
                    )
                    continue
                raise EngineValidationError(
                    f"Tenant standalone liability for apartment {apartment_id} on {on_date.isoformat()} requires an active lease"
                )
            payers = payers_map.get(lease.id, ()) if lease.id is not None else ()
            shares.extend(
                split_tenant_liability(
                    apt_total,
                    lease,
                    payers,
                    charge_category=charge_category,
                    currency=currency_code,
                    base_due_date=base_due_date,
                    on_date=on_date,
                )
            )
            continue

        # shared: split owner/tenant (default 50/50) with largest-remainder reconciliation
        if lease is None:
            shares.extend(
                split_owner_liability(
                    apt_total,
                    unit_owners,
                    apartment_id,
                    on_date,
                    currency=currency_code,
                    base_due_date=base_due_date,
                )
            )
            continue
        with money_calculation_context():
            owner_amt, tenant_amt = allocate_with_largest_remainder(
                apt_total, [owner_pct, Decimal("100") - owner_pct], decimals=decimals
            )
        if owner_amt > zero:
            shares.extend(
                split_owner_liability(
                    owner_amt,
                    unit_owners,
                    apartment_id,
                    on_date,
                    currency=currency_code,
                    base_due_date=base_due_date,
                )
            )
        if tenant_amt > zero:
            payers = payers_map.get(lease.id, ()) if lease.id is not None else ()
            shares.extend(
                split_tenant_liability(
                    tenant_amt,
                    lease,
                    payers,
                    charge_category=charge_category,
                    currency=currency_code,
                    base_due_date=base_due_date,
                    on_date=on_date,
                )
            )

    return tuple(shares)
