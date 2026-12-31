"""Pure stateless receipt allocation engine (installments, FIFO, manual & combined targets).

Implements §9.4 receipt invariants:
- Installments (partial settlement of a single target).
- Chronological FIFO within one eligible ``FinancialRelationshipKey``, payment domain,
  common collector, and ISO 4217 currency.
- Explicit manual selection across one or multiple domains/silos when all selected
  targets belong to one obligor, one apartment, one eligible common collector, and
  one currency.
- Overpayment / surplus credit emitted at most once per receipt with exact reconciliation:
  ``total_allocated + surplus_credit == payment_amount`` and ``remaining_balance >= 0``.

Zero framework, database, repository, or service dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from app.domain.ledger import FinancialRelationshipKey
from app.engines._common import (
    EngineValidationError,
    currency_minor_units,
    money_calculation_context,
    quantize_money,
    to_decimal,
)

VALID_RECEIPT_DOMAINS: frozenset[str] = frozenset(
    {"common_charges", "private_bill", "rent", "advance"}
)
VALID_RECEIPT_TARGET_TYPES: frozenset[str] = frozenset(
    {
        "common_charge_assessment",
        "expense_allocation",
        "specific_bill",
        "rent",
        "rent_charge_payer",
        "advance_request_payer",
    }
)


def _exact_amount(
    value: Decimal | int | str | float,
    *,
    decimals: int,
    currency: str,
    field_name: str,
) -> Decimal:
    raw = to_decimal(value, field_name=field_name)
    quantized = quantize_money(raw, decimals=decimals)
    if quantized != raw:
        raise EngineValidationError(f"{field_name} exceeds the precision of {currency}.")
    return quantized


def _obligor_scope(rel: FinancialRelationshipKey) -> tuple[int, int, int, str, int | None, int | None, int | None]:
    return (
        rel.organization_id,
        rel.building_id,
        rel.apartment_id,
        rel.payer_responsibility,
        rel.lease_id,
        rel.lease_payer_id,
        rel.unit_owner_id,
    )


def _default_collector_key(rel: FinancialRelationshipKey) -> str:
    return f"{rel.beneficiary_type}:{rel.beneficiary_id}"


@dataclass(frozen=True, slots=True)
class ReceiptTarget:
    """One issued, eligible receivable target for receipt allocation."""

    target_uuid: str
    period_start: date
    open_balance: Decimal
    currency: str
    payment_domain: str
    relationship: FinancialRelationshipKey
    collector_key: str = ""
    due_date: date | None = None
    target_type: str = "common_charge_assessment"

    def __post_init__(self) -> None:
        cleaned_uuid = self.target_uuid.strip() if isinstance(self.target_uuid, str) else ""
        if not cleaned_uuid:
            raise EngineValidationError("target_uuid must be a non-empty string.")
        object.__setattr__(self, "target_uuid", cleaned_uuid)

        if self.payment_domain not in VALID_RECEIPT_DOMAINS:
            raise EngineValidationError(
                f"Unsupported payment_domain {self.payment_domain!r}; "
                f"expected one of {sorted(VALID_RECEIPT_DOMAINS)}."
            )
        if self.target_type not in VALID_RECEIPT_TARGET_TYPES:
            raise EngineValidationError(
                f"Unsupported target_type {self.target_type!r}; "
                f"expected one of {sorted(VALID_RECEIPT_TARGET_TYPES)}."
            )

        decimals = currency_minor_units(self.currency)
        norm_currency = self.currency.strip().upper()
        object.__setattr__(self, "currency", norm_currency)
        if self.relationship.currency != norm_currency:
            raise EngineValidationError("Target currency must match relationship currency.")

        bal = _exact_amount(
            self.open_balance, decimals=decimals, currency=norm_currency, field_name="open_balance"
        )
        if bal < Decimal(0):
            raise EngineValidationError("open_balance must not be negative.")
        object.__setattr__(self, "open_balance", bal)

        collector = self.collector_key.strip() if isinstance(self.collector_key, str) else ""
        if not collector:
            collector = _default_collector_key(self.relationship)
        object.__setattr__(self, "collector_key", collector)


@dataclass(frozen=True, slots=True)
class ReceiptAllocationLine:
    """Single allocated target line on a planned receipt."""

    target: ReceiptTarget
    allocated_amount: Decimal
    remaining_balance: Decimal
    is_fully_settled: bool
    is_installment: bool


@dataclass(frozen=True, slots=True)
class ReceiptAllocationResult:
    """Reconciled allocation plan for one real incoming receipt."""

    payment_amount: Decimal
    currency: str
    payment_domain: str
    collector_key: str
    lines: tuple[ReceiptAllocationLine, ...]
    total_allocated: Decimal
    surplus_credit: Decimal
    surplus_relationship: FinancialRelationshipKey | None
    allocation_mode: Literal["fifo", "manual", "prepayment"]

    @property
    def amounts_by_uuid(self) -> dict[str, Decimal]:
        """Return allocated amounts keyed by ``target_uuid``."""
        return {line.target.target_uuid: line.allocated_amount for line in self.lines}


def _resolve_prepayment_result(
    *,
    amount_q: Decimal,
    zero: Decimal,
    norm_currency: str,
    targets: Sequence[ReceiptTarget],
    surplus_relationship: FinancialRelationshipKey | None,
    default_domain: str | None,
) -> ReceiptAllocationResult:
    if surplus_relationship is not None:
        if surplus_relationship.currency != norm_currency:
            raise EngineValidationError("Surplus relationship currency must match payment currency.")
        resolved_rel = surplus_relationship
    else:
        rels = {t.relationship for t in targets}
        if len(rels) != 1:
            raise EngineValidationError(
                "Prepayment credit requires a single unambiguous financial relationship."
            )
        resolved_rel = next(iter(rels))

    collectors = {t.collector_key for t in targets}
    if len(collectors) > 1:
        raise EngineValidationError("All targets in a receipt must share one eligible collector.")
    collector = next(iter(collectors)) if collectors else _default_collector_key(resolved_rel)

    if default_domain is not None:
        if default_domain not in VALID_RECEIPT_DOMAINS:
            raise EngineValidationError(f"Unsupported default_domain {default_domain!r}.")
        domain = default_domain
    else:
        domains = {t.payment_domain for t in targets}
        if len(domains) == 1:
            domain = next(iter(domains))
        else:
            domain = "common_charges" if resolved_rel.silo == "building" else "private_bill"

    return ReceiptAllocationResult(
        payment_amount=amount_q,
        currency=norm_currency,
        payment_domain=domain,
        collector_key=collector,
        lines=(),
        total_allocated=zero,
        surplus_credit=amount_q,
        surplus_relationship=resolved_rel,
        allocation_mode="prepayment",
    )


def plan_receipt_allocations(
    payment_amount: Decimal | int | str | float,
    targets: Sequence[ReceiptTarget],
    *,
    currency: str,
    selected_amounts: Mapping[str, Decimal | int | str | float] | None = None,
    credit_amount: Decimal | int | str | float = Decimal(0),
    allow_overpayment: bool = False,
    surplus_relationship: FinancialRelationshipKey | None = None,
    default_domain: str | None = None,
) -> ReceiptAllocationResult:
    """Plan installments, FIFO, manual or combined allocations with at-most-once surplus credit.

    Invariants enforced:
    1. All amounts obey ISO 4217 minor units for ``currency`` without silent rounding.
    2. All active targets share one currency, one obligor/apartment, and one eligible collector.
    3. Automatic FIFO (``selected_amounts is None``) stays strictly inside one
       ``FinancialRelationshipKey`` and one ``payment_domain`` ordered by
       ``(period_start, due_date, target_uuid)``.
    4. Manual selection (``selected_amounts`` provided) may span multiple domains/silos
       (yielding ``payment_domain="combined"``) under the same obligor, apartment,
       collector, and currency.
    5. No target is ever over-allocated (``remaining_balance >= 0``). Any overpayment
       becomes a single ``surplus_credit`` so ``total_allocated + surplus_credit == payment_amount``.
    """
    decimals = currency_minor_units(currency)
    norm_currency = currency.strip().upper()
    zero = quantize_money(0, decimals=decimals)

    with money_calculation_context():
        amount_q = _exact_amount(
            payment_amount, decimals=decimals, currency=norm_currency, field_name="payment_amount"
        )
        if amount_q <= zero:
            raise EngineValidationError("payment_amount must be greater than zero.")

        explicit_credit_q = _exact_amount(
            credit_amount, decimals=decimals, currency=norm_currency, field_name="credit_amount"
        )
        if explicit_credit_q < zero or explicit_credit_q > amount_q:
            raise EngineValidationError("credit_amount must be between 0 and payment_amount.")

        if explicit_credit_q == amount_q:
            if selected_amounts is not None:
                raise EngineValidationError("Cannot select targets when entire payment is reserved as credit.")
            return _resolve_prepayment_result(
                amount_q=amount_q,
                zero=zero,
                norm_currency=norm_currency,
                targets=targets,
                surplus_relationship=surplus_relationship,
                default_domain=default_domain,
            )

        if not targets:
            if allow_overpayment and selected_amounts is None and explicit_credit_q == zero:
                return _resolve_prepayment_result(
                    amount_q=amount_q,
                    zero=zero,
                    norm_currency=norm_currency,
                    targets=targets,
                    surplus_relationship=surplus_relationship,
                    default_domain=default_domain,
                )
            raise EngineValidationError("No eligible payment target.")

        by_uuid: dict[str, ReceiptTarget] = {}
        for target in targets:
            if target.target_uuid in by_uuid:
                raise EngineValidationError(f"Duplicate payment target {target.target_uuid!r}.")
            by_uuid[target.target_uuid] = target

        if selected_amounts is not None:
            if not selected_amounts:
                raise EngineValidationError("selected_amounts must not be empty.")
            unknown = set(selected_amounts.keys()) - set(by_uuid.keys())
            if unknown:
                raise EngineValidationError("Invalid payment target selection.")
            active_targets = [by_uuid[key] for key in selected_amounts]
        else:
            active_targets = list(targets)

        if any(t.currency != norm_currency or t.relationship.currency != norm_currency for t in active_targets):
            raise EngineValidationError("Payment and target currencies must match.")

        collectors = {t.collector_key for t in active_targets}
        if len(collectors) != 1:
            raise EngineValidationError("All targets in a receipt must share one eligible collector.")
        collector_key = next(iter(collectors))

        obligors = {_obligor_scope(t.relationship) for t in active_targets}
        if selected_amounts is not None and len(obligors) > 1:
            apartment_obligors = {
                _obligor_scope(target.relationship)
                for target in active_targets
                if target.target_type == "common_charge_assessment"
                and target.relationship.payer_responsibility == "tenant"
                and target.relationship.lease_payer_id is None
            }
            person_obligors = obligors - apartment_obligors
            if len(person_obligors) == 1 and len({obligor[:4] for obligor in obligors}) == 1:
                # The same tenant may pay the apartment's common charges in a
                # selected receipt while their rent and standalone shares keep their payer.
                obligors = person_obligors
        if len(obligors) != 1:
            raise EngineValidationError("All targets in a receipt must belong to one obligor and apartment.")
        obligor_scope = next(iter(obligors))

        if selected_amounts is None:
            relationships = {t.relationship for t in active_targets}
            domains = {t.payment_domain for t in active_targets}
            if len(relationships) != 1 or len(domains) != 1:
                raise EngineValidationError(
                    "Automatic FIFO requires one financial relationship and payment domain."
                )

        ordered_targets = sorted(
            active_targets,
            key=lambda t: (t.period_start, t.due_date or date.max, t.target_uuid),
        )

        remaining = amount_q - explicit_credit_q
        lines: list[ReceiptAllocationLine] = []
        for target in ordered_targets:
            bal = target.open_balance
            if selected_amounts is None:
                if bal <= zero or remaining <= zero:
                    continue
                allocated = min(remaining, bal)
            else:
                allocated = _exact_amount(
                    selected_amounts[target.target_uuid],
                    decimals=decimals,
                    currency=norm_currency,
                    field_name=f"selected_amounts[{target.target_uuid}]",
                )
                if allocated <= zero or allocated > bal:
                    raise EngineValidationError(
                        "Allocation must be positive and within the open balance."
                    )
            rem_bal = bal - allocated
            lines.append(
                ReceiptAllocationLine(
                    target=target,
                    allocated_amount=allocated,
                    remaining_balance=rem_bal,
                    is_fully_settled=(rem_bal == zero),
                    is_installment=(allocated < bal),
                )
            )
            remaining -= allocated

        if remaining < zero:
            raise EngineValidationError("Selected allocations exceed the available payment amount.")

        if remaining > zero:
            if allow_overpayment and explicit_credit_q == zero:
                surplus_q = remaining
            else:
                raise EngineValidationError("Allocations plus explicit credit must equal the payment.")
        else:
            surplus_q = explicit_credit_q

        total_allocated = sum((line.allocated_amount for line in lines), zero)
        if total_allocated + surplus_q != amount_q:
            raise EngineValidationError("Receipt reconciliation failed: allocations + surplus != payment.")

        if not lines and surplus_q == zero:
            raise EngineValidationError("No eligible open balance to allocate.")

        resolved_surplus_rel: FinancialRelationshipKey | None = None
        if surplus_q > zero:
            active_rels = {t.relationship for t in active_targets}
            if surplus_relationship is not None:
                if surplus_relationship.currency != norm_currency:
                    raise EngineValidationError(
                        "Surplus relationship currency must match payment currency."
                    )
                if _obligor_scope(surplus_relationship) != obligor_scope:
                    raise EngineValidationError(
                        "Surplus relationship must belong to the same obligor and apartment."
                    )
                if len(active_rels) > 1 and surplus_relationship not in active_rels:
                    raise EngineValidationError(
                        "Surplus relationship on a combined receipt must match one of the target relationships."
                    )
                resolved_surplus_rel = surplus_relationship
            elif len(active_rels) == 1:
                resolved_surplus_rel = next(iter(active_rels))
            else:
                raise EngineValidationError(
                    "Surplus credit on a combined receipt requires an explicit surplus_relationship."
                )

        used_domains = {line.target.payment_domain for line in lines}
        if len(used_domains) == 1:
            result_domain = next(iter(used_domains))
        elif len(used_domains) > 1:
            result_domain = "combined"
        else:
            result_domain = default_domain or active_targets[0].payment_domain

        allocation_mode: Literal["fifo", "manual", "prepayment"]
        if not lines:
            allocation_mode = "prepayment"
        elif selected_amounts is not None:
            allocation_mode = "manual"
        else:
            allocation_mode = "fifo"

        return ReceiptAllocationResult(
            payment_amount=amount_q,
            currency=norm_currency,
            payment_domain=result_domain,
            collector_key=collector_key,
            lines=tuple(lines),
            total_allocated=total_allocated,
            surplus_credit=surplus_q,
            surplus_relationship=resolved_surplus_rel,
            allocation_mode=allocation_mode,
        )


__all__ = [
    "VALID_RECEIPT_DOMAINS",
    "VALID_RECEIPT_TARGET_TYPES",
    "ReceiptAllocationLine",
    "ReceiptAllocationResult",
    "ReceiptTarget",
    "plan_receipt_allocations",
]
