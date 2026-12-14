"""Pure stateless security-deposit escrow & building reserve-fund engine.

Implements:
- Pure security-deposit account dataclasses (`landlord | escrow_bank | government_scheme`).
- Simple & compound interest accrual (`Mietkaution` / escrow accounts) in exact Decimal arithmetic.
- Statutory compliance deadline evaluation (DPS/TDS/escrow registration deadlines).
- End-of-lease deposit return settlement with itemized deductions (rent, utilities, damages).
- Building reserve-fund balance calculation (`initial_reserve_fund + contributions - withdrawals`)
  with owner vs tenant responsibility tracking and optional minimum-target replenishment.

Zero framework, database, repository, or IAM dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from types import MappingProxyType
from typing import Literal

from app.engines._common import (
    EngineValidationError,
    quantize_money,
    to_decimal,
    zero_if_dust,
)

VALID_DEPOSIT_HOLDER_TYPES: frozenset[str] = frozenset(
    {"landlord", "escrow_bank", "government_scheme"}
)
VALID_INTEREST_METHODS: frozenset[str] = frozenset({"simple", "compound"})
VALID_COMPOUNDING_FREQUENCIES: Mapping[str, int] = MappingProxyType(
    {"annual": 1, "quarterly": 4, "monthly": 12}
)
VALID_DEDUCTION_CATEGORIES: frozenset[str] = frozenset(
    {"unpaid_rent", "unpaid_utilities", "damages", "cleaning", "other"}
)
VALID_RESERVE_ENTRY_TYPES: frozenset[str] = frozenset(
    {"contribution", "withdrawal", "replenishment"}
)
VALID_RESERVE_PARTY_TYPES: frozenset[str] = frozenset({"building", "owner", "tenant"})

_ZERO_MONEY = Decimal("0.00")
_HUNDRED = Decimal("100")


@dataclass(frozen=True, slots=True)
class LeaseDepositAccountRecord:
    """Pure domain representation of a lease security-deposit escrow account."""

    lease_id: int
    holder_type: str  # "landlord" | "escrow_bank" | "government_scheme"
    principal_amount: Decimal
    currency: str = "EUR"
    deposit_date: date | None = None
    scheme_name: str | None = None
    scheme_reference: str | None = None
    annual_interest_rate_pct: Decimal = Decimal("0.0000")
    accrued_interest: Decimal = _ZERO_MONEY
    compliance_deadline: date | None = None
    registered_at: date | None = None
    is_returned: bool = False
    notes: str | None = None

    def __post_init__(self) -> None:
        if self.holder_type not in VALID_DEPOSIT_HOLDER_TYPES:
            raise EngineValidationError(
                f"Invalid holder_type {self.holder_type!r}; expected one of {sorted(VALID_DEPOSIT_HOLDER_TYPES)}"
            )
        principal = to_decimal(self.principal_amount, field_name="principal_amount")
        if principal < 0:
            raise EngineValidationError(f"principal_amount must be non-negative, got {principal}")
        rate = to_decimal(self.annual_interest_rate_pct, field_name="annual_interest_rate_pct")
        if rate < 0:
            raise EngineValidationError(f"annual_interest_rate_pct must be non-negative, got {rate}")
        accrued = to_decimal(self.accrued_interest, field_name="accrued_interest")
        if accrued < 0:
            raise EngineValidationError(f"accrued_interest must be non-negative, got {accrued}")


@dataclass(frozen=True, slots=True)
class DepositInterestResult:
    """Result of calculating simple or compound interest on a security deposit."""

    principal_amount: Decimal
    annual_rate_pct: Decimal
    start_date: date
    end_date: date
    days_elapsed: int
    method: str
    compounding: str
    accrued_interest: Decimal
    total_balance: Decimal


@dataclass(frozen=True, slots=True)
class DepositComplianceStatus:
    """Statutory deposit-protection compliance evaluation."""

    lease_id: int
    holder_type: str
    status: Literal["not_applicable", "compliant", "registered_late", "pending", "due_soon", "overdue"]
    is_compliant: bool
    compliance_deadline: date | None
    registered_at: date | None
    days_until_deadline: int | None
    days_overdue: int
    requires_scheme_reference: bool


@dataclass(frozen=True, slots=True)
class DepositDeduction:
    """Itemized deduction applied against a security deposit at lease end."""

    category: str
    description: str
    amount: Decimal


@dataclass(frozen=True, slots=True)
class DepositSettlementResult:
    """End-of-lease security deposit return settlement."""

    lease_id: int
    currency: str
    principal_amount: Decimal
    total_accrued_interest: Decimal
    gross_available: Decimal
    total_deductions: Decimal
    applied_deductions: Decimal
    refund_to_tenant: Decimal
    additional_owed_by_tenant: Decimal
    deductions_by_category: Mapping[str, Decimal]
    deductions: tuple[DepositDeduction, ...]


@dataclass(frozen=True, slots=True)
class ReserveFundEntry:
    """Single movement in a building's reserve fund ledger."""

    entry_date: date
    entry_type: str  # "contribution" | "withdrawal" | "replenishment"
    amount: Decimal
    party_type: str = "building"  # "building" | "owner" | "tenant"
    apartment_id: int | None = None
    description: str = ""


@dataclass(frozen=True, slots=True)
class ReserveFundBalanceResult:
    """Calculated balance and party/apartment breakdown of a building reserve fund."""

    initial_reserve_fund: Decimal
    total_contributions: Decimal
    total_withdrawals: Decimal
    closing_balance: Decimal
    owner_portion_balance: Decimal
    tenant_portion_balance: Decimal
    building_portion_balance: Decimal
    balance_by_apartment: Mapping[int, Decimal]
    target_minimum_balance: Decimal | None
    replenishment_needed: Decimal
    entries_processed: int


def calculate_deposit_interest(
    principal_amount: Decimal | int | str | float,
    annual_rate_pct: Decimal | int | str | float,
    start_date: date,
    end_date: date,
    *,
    method: str = "simple",
    compounding: str = "annual",
    day_count_basis: int = 365,
) -> DepositInterestResult:
    """Calculate simple or compound interest on a security deposit (e.g. Mietkaution)."""
    if method not in VALID_INTEREST_METHODS:
        raise EngineValidationError(
            f"Unsupported interest method {method!r}; expected one of {sorted(VALID_INTEREST_METHODS)}"
        )
    if compounding not in VALID_COMPOUNDING_FREQUENCIES:
        raise EngineValidationError(
            f"Unsupported compounding frequency {compounding!r}; expected one of {sorted(VALID_COMPOUNDING_FREQUENCIES)}"
        )
    if day_count_basis not in (360, 365, 366):
        raise EngineValidationError(f"day_count_basis must be 360, 365, or 366, got {day_count_basis}")
    if end_date < start_date:
        raise EngineValidationError(f"end_date ({end_date}) cannot be before start_date ({start_date})")

    principal = quantize_money(to_decimal(principal_amount, field_name="principal_amount"), decimals=2)
    rate_pct = to_decimal(annual_rate_pct, field_name="annual_rate_pct")
    if principal < 0:
        raise EngineValidationError(f"principal_amount must be non-negative, got {principal}")
    if rate_pct < 0:
        raise EngineValidationError(f"annual_rate_pct must be non-negative, got {rate_pct}")

    days_elapsed = (end_date - start_date).days
    if days_elapsed == 0 or principal == 0 or rate_pct == 0:
        return DepositInterestResult(
            principal_amount=principal,
            annual_rate_pct=quantize_money(rate_pct, decimals=4),
            start_date=start_date,
            end_date=end_date,
            days_elapsed=days_elapsed,
            method=method,
            compounding=compounding,
            accrued_interest=_ZERO_MONEY,
            total_balance=principal,
        )

    rate_dec = rate_pct / _HUNDRED
    years = Decimal(days_elapsed) / Decimal(day_count_basis)

    if method == "simple":
        raw_interest = principal * rate_dec * years
    else:
        periods_per_year = VALID_COMPOUNDING_FREQUENCIES[compounding]
        total_periods = years * Decimal(periods_per_year)
        whole_periods = int(total_periods)
        fractional_period = total_periods - Decimal(whole_periods)
        periodic_rate = rate_dec / Decimal(periods_per_year)
        growth_factor = (Decimal("1") + periodic_rate) ** whole_periods
        if fractional_period > 0:
            growth_factor *= Decimal("1") + periodic_rate * fractional_period
        raw_interest = principal * (growth_factor - Decimal("1"))

    accrued = quantize_money(raw_interest, decimals=2)
    total_balance = quantize_money(principal + accrued, decimals=2)
    return DepositInterestResult(
        principal_amount=principal,
        annual_rate_pct=quantize_money(rate_pct, decimals=4),
        start_date=start_date,
        end_date=end_date,
        days_elapsed=days_elapsed,
        method=method,
        compounding=compounding,
        accrued_interest=accrued,
        total_balance=total_balance,
    )


def evaluate_deposit_compliance(
    account: LeaseDepositAccountRecord,
    as_of_date: date,
    *,
    warning_window_days: int = 7,
) -> DepositComplianceStatus:
    """Evaluate statutory registration deadline compliance for a deposit account."""
    if warning_window_days < 0:
        raise EngineValidationError("warning_window_days must be non-negative")

    requires_ref = account.holder_type in ("escrow_bank", "government_scheme") and not (
        account.scheme_reference and account.scheme_reference.strip()
    )

    deadline = account.compliance_deadline
    if deadline is None:
        return DepositComplianceStatus(
            lease_id=account.lease_id,
            holder_type=account.holder_type,
            status="not_applicable",
            is_compliant=not requires_ref,
            compliance_deadline=None,
            registered_at=account.registered_at,
            days_until_deadline=None,
            days_overdue=0,
            requires_scheme_reference=requires_ref,
        )

    if account.registered_at is not None:
        if account.registered_at <= deadline:
            return DepositComplianceStatus(
                lease_id=account.lease_id,
                holder_type=account.holder_type,
                status="compliant",
                is_compliant=not requires_ref,
                compliance_deadline=deadline,
                registered_at=account.registered_at,
                days_until_deadline=0,
                days_overdue=0,
                requires_scheme_reference=requires_ref,
            )
        days_late = (account.registered_at - deadline).days
        return DepositComplianceStatus(
            lease_id=account.lease_id,
            holder_type=account.holder_type,
            status="registered_late",
            is_compliant=False,
            compliance_deadline=deadline,
            registered_at=account.registered_at,
            days_until_deadline=0,
            days_overdue=days_late,
            requires_scheme_reference=requires_ref,
        )

    delta_days = (deadline - as_of_date).days
    if delta_days < 0:
        return DepositComplianceStatus(
            lease_id=account.lease_id,
            holder_type=account.holder_type,
            status="overdue",
            is_compliant=False,
            compliance_deadline=deadline,
            registered_at=None,
            days_until_deadline=0,
            days_overdue=abs(delta_days),
            requires_scheme_reference=requires_ref,
        )

    status: Literal["due_soon", "pending"] = "due_soon" if delta_days <= warning_window_days else "pending"
    return DepositComplianceStatus(
        lease_id=account.lease_id,
        holder_type=account.holder_type,
        status=status,
        is_compliant=False,
        compliance_deadline=deadline,
        registered_at=None,
        days_until_deadline=delta_days,
        days_overdue=0,
        requires_scheme_reference=requires_ref,
    )


def settle_deposit_return(
    account: LeaseDepositAccountRecord,
    deductions: Sequence[DepositDeduction] = (),
    *,
    additional_accrued_interest: Decimal | int | str | float = _ZERO_MONEY,
) -> DepositSettlementResult:
    """Settle a security deposit return at lease end with itemized deductions."""
    extra_interest = quantize_money(
        to_decimal(additional_accrued_interest, field_name="additional_accrued_interest"),
        decimals=2,
    )
    if extra_interest < 0:
        raise EngineValidationError(
            f"additional_accrued_interest must be non-negative, got {extra_interest}"
        )

    principal = quantize_money(account.principal_amount, decimals=2)
    total_interest = quantize_money(account.accrued_interest + extra_interest, decimals=2)
    gross_available = quantize_money(principal + total_interest, decimals=2)

    by_category: dict[str, Decimal] = {}
    normalized_deductions: list[DepositDeduction] = []
    total_deductions = _ZERO_MONEY

    for item in deductions:
        if item.category not in VALID_DEDUCTION_CATEGORIES:
            raise EngineValidationError(
                f"Invalid deduction category {item.category!r}; expected one of {sorted(VALID_DEDUCTION_CATEGORIES)}"
            )
        amt = quantize_money(to_decimal(item.amount, field_name="deduction.amount"), decimals=2)
        if amt < 0:
            raise EngineValidationError(f"Deduction amount must be non-negative, got {amt}")
        total_deductions = quantize_money(total_deductions + amt, decimals=2)
        by_category[item.category] = quantize_money(by_category.get(item.category, _ZERO_MONEY) + amt, decimals=2)
        normalized_deductions.append(
            DepositDeduction(category=item.category, description=item.description, amount=amt)
        )

    net_balance = zero_if_dust(gross_available - total_deductions)
    if net_balance >= 0:
        refund_to_tenant = net_balance
        additional_owed = _ZERO_MONEY
        applied_deductions = total_deductions
    else:
        refund_to_tenant = _ZERO_MONEY
        additional_owed = abs(net_balance)
        applied_deductions = gross_available

    return DepositSettlementResult(
        lease_id=account.lease_id,
        currency=account.currency,
        principal_amount=principal,
        total_accrued_interest=total_interest,
        gross_available=gross_available,
        total_deductions=total_deductions,
        applied_deductions=applied_deductions,
        refund_to_tenant=refund_to_tenant,
        additional_owed_by_tenant=additional_owed,
        deductions_by_category=MappingProxyType(by_category),
        deductions=tuple(normalized_deductions),
    )


def calculate_reserve_fund_balance(
    initial_reserve_fund: Decimal | int | str | float,
    entries: Sequence[ReserveFundEntry] = (),
    *,
    as_of_date: date | None = None,
    target_minimum_balance: Decimal | int | str | float | None = None,
) -> ReserveFundBalanceResult:
    """Calculate building reserve-fund balance (`initial + contributions - withdrawals`)."""
    initial = quantize_money(to_decimal(initial_reserve_fund, field_name="initial_reserve_fund"), decimals=2)
    if initial < 0:
        raise EngineValidationError(f"initial_reserve_fund must be non-negative, got {initial}")

    target: Decimal | None = None
    if target_minimum_balance is not None:
        target = quantize_money(
            to_decimal(target_minimum_balance, field_name="target_minimum_balance"),
            decimals=2,
        )
        if target < 0:
            raise EngineValidationError(f"target_minimum_balance must be non-negative, got {target}")

    total_contributions = _ZERO_MONEY
    total_withdrawals = _ZERO_MONEY
    party_totals: dict[str, Decimal] = {
        "building": initial,
        "owner": _ZERO_MONEY,
        "tenant": _ZERO_MONEY,
    }
    by_apartment: dict[int, Decimal] = {}
    processed = 0

    for entry in entries:
        if entry.entry_type not in VALID_RESERVE_ENTRY_TYPES:
            raise EngineValidationError(
                f"Invalid reserve entry_type {entry.entry_type!r}; expected one of {sorted(VALID_RESERVE_ENTRY_TYPES)}"
            )
        if entry.party_type not in VALID_RESERVE_PARTY_TYPES:
            raise EngineValidationError(
                f"Invalid reserve party_type {entry.party_type!r}; expected one of {sorted(VALID_RESERVE_PARTY_TYPES)}"
            )
        if as_of_date is not None and entry.entry_date > as_of_date:
            continue

        amt = quantize_money(to_decimal(entry.amount, field_name="entry.amount"), decimals=2)
        if amt < 0:
            raise EngineValidationError(f"Reserve fund entry amount must be non-negative, got {amt}")

        processed += 1
        if entry.entry_type in ("contribution", "replenishment"):
            total_contributions = quantize_money(total_contributions + amt, decimals=2)
            signed = amt
        else:
            total_withdrawals = quantize_money(total_withdrawals + amt, decimals=2)
            signed = -amt

        party_totals[entry.party_type] = quantize_money(party_totals[entry.party_type] + signed, decimals=2)
        if entry.apartment_id is not None:
            by_apartment[entry.apartment_id] = quantize_money(
                by_apartment.get(entry.apartment_id, _ZERO_MONEY) + signed,
                decimals=2,
            )

    closing_balance = zero_if_dust(initial + total_contributions - total_withdrawals)
    replenishment_needed = _ZERO_MONEY
    if target is not None and closing_balance < target:
        replenishment_needed = quantize_money(target - closing_balance, decimals=2)

    return ReserveFundBalanceResult(
        initial_reserve_fund=initial,
        total_contributions=total_contributions,
        total_withdrawals=total_withdrawals,
        closing_balance=closing_balance,
        owner_portion_balance=zero_if_dust(party_totals["owner"]),
        tenant_portion_balance=zero_if_dust(party_totals["tenant"]),
        building_portion_balance=zero_if_dust(party_totals["building"]),
        balance_by_apartment=MappingProxyType(by_apartment),
        target_minimum_balance=target,
        replenishment_needed=replenishment_needed,
        entries_processed=processed,
    )
