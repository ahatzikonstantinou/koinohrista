"""Pure stateless calculation engine for earmarked advance requests, settlements, and cancellations.

Zero framework or database dependencies (no SQLAlchemy, no FastAPI, no Pydantic).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from app.domain.ledger import ADVANCE_REQUEST_STATUSES, ExpenseBillRecord, FinancialRelationshipKey
from app.engines._common import EngineValidationError, quantize_money, to_decimal

ADVANCE_ALLOWED_TRANSITIONS: Mapping[str, frozenset[str]] = {
    "draft": frozenset({"issued", "cancelled"}),
    "issued": frozenset({"settled", "cancelled"}),
    "settled": frozenset(),
    "cancelled": frozenset(),
}

SETTLEMENT_OUTCOMES: frozenset[str] = frozenset({"credit", "receivable", "settled_exact"})


def is_future_advance_bill(bill: ExpenseBillRecord, *, currency: str) -> bool:
    """Check bill fields only. Callers verify access, allocations and profile eligibility."""
    return (
        bill.status == "draft" and bill.bill_date is None
        and bill.silo == "building" and bill.collection_mode == "standalone"
        and bill.entry_direction == "charge" and bill.beneficiary_type == "building"
        and bill.base_currency == bill.currency_original == currency
        and sum(target is not None for target in (
            bill.allocation_profile_id, bill.apartment_id, bill.manual_amounts,
        )) == 1
    )


@dataclass(frozen=True, slots=True)
class AdvanceCommitmentInput:
    """Input row representing one payer's earmarked commitment on an advance request."""

    relationship: FinancialRelationshipKey
    requested_amount: Decimal
    collected_amount: Decimal
    commitment_id: int | None = None
    payer_name: str = ""


@dataclass(frozen=True, slots=True)
class ActualShareInput:
    """Input row representing one payer's actual share of the finalized purchase."""

    relationship: FinancialRelationshipKey
    actual_share_amount: Decimal
    payer_name: str = ""


@dataclass(frozen=True, slots=True)
class AdvanceSettlementLine:
    """Deterministic settlement delta for one financial relationship."""

    commitment_id: int | None
    relationship: FinancialRelationshipKey
    payer_name: str
    requested_amount: Decimal
    collected_amount: Decimal
    actual_share_amount: Decimal
    delta: Decimal
    outcome: str
    credit_amount: Decimal
    receivable_amount: Decimal


@dataclass(frozen=True, slots=True)
class AdvanceSettlementPlan:
    """Reconciled settlement plan linking collected advances to one actual purchase."""

    currency: str
    total_requested: Decimal
    total_collected: Decimal
    actual_total_amount: Decimal
    total_credits: Decimal
    total_receivables: Decimal
    net_difference: Decimal
    lines: tuple[AdvanceSettlementLine, ...]


@dataclass(frozen=True, slots=True)
class AdvanceCancellationLine:
    """Per-relationship earmarked collection release when an advance request is cancelled."""

    commitment_id: int | None
    relationship: FinancialRelationshipKey
    payer_name: str
    requested_amount: Decimal
    collected_amount: Decimal
    release_credit_amount: Decimal


@dataclass(frozen=True, slots=True)
class AdvanceCancellationPlan:
    """Reconciled cancellation plan releasing any collected earmarked funds."""

    currency: str
    total_requested: Decimal
    total_collected: Decimal
    total_release_credits: Decimal
    lines: tuple[AdvanceCancellationLine, ...]


def can_transition_advance_status(current: str, target: str) -> bool:
    """Return True iff ``current -> target`` is an allowed advance lifecycle transition."""
    if current not in ADVANCE_REQUEST_STATUSES or target not in ADVANCE_REQUEST_STATUSES:
        return False
    return target in ADVANCE_ALLOWED_TRANSITIONS[current]


def require_advance_transition(current: str, target: str) -> None:
    """Validate an advance request state transition or raise ``EngineValidationError``."""
    if current not in ADVANCE_REQUEST_STATUSES:
        raise EngineValidationError(f"Unsupported current advance status: {current!r}.")
    if target not in ADVANCE_REQUEST_STATUSES:
        raise EngineValidationError(f"Unsupported target advance status: {target!r}.")
    if not can_transition_advance_status(current, target):
        raise EngineValidationError(
            f"Invalid advance status transition from {current!r} to {target!r}."
        )


def _normalize_currency(currency: str) -> str:
    code = currency.strip().upper()
    if len(code) != 3 or not code.isalpha():
        raise EngineValidationError("currency must be a 3-letter ISO 4217 code.")
    return code


def _parse_money(
    value: Decimal | int | str,
    *,
    currency: str,
    field_name: str,
    allow_zero: bool = True,
) -> Decimal:
    if isinstance(value, bool):
        raise EngineValidationError(f"{field_name} must be numeric, not bool.")
    raw = to_decimal(value, field_name=field_name)
    if not raw.is_finite():
        raise EngineValidationError(f"{field_name} must be finite.")
    if allow_zero:
        if raw < 0:
            raise EngineValidationError(f"{field_name} must not be negative.")
    elif raw <= 0:
        raise EngineValidationError(f"{field_name} must be positive.")
    quantized = quantize_money(raw, currency=currency)
    if quantized != raw:
        raise EngineValidationError(
            f"{field_name} exceeds allowed decimal precision for {currency}."
        )
    return quantized


def _relationship_sort_key(rel: FinancialRelationshipKey) -> tuple[int, str, int, int]:
    return (
        rel.apartment_id,
        rel.payer_responsibility,
        rel.lease_payer_id or 0,
        rel.unit_owner_id or 0,
    )


def plan_advance_settlement(
    *,
    commitments: Sequence[AdvanceCommitmentInput],
    actual_shares: Sequence[ActualShareInput],
    actual_total_amount: Decimal | int | str,
    currency: str = "EUR",
) -> AdvanceSettlementPlan:
    """Compute exact per-relationship settlement deltas from actual collections vs actual shares.

    For each relationship:
        ``delta = actual_share_amount - collected_amount``
        - ``delta < 0`` -> free credit of ``abs(delta)`` (``outcome='credit'``)
        - ``delta > 0`` -> open receivable of ``delta`` (``outcome='receivable'``)
        - ``delta == 0`` -> settled exact (``outcome='settled_exact'``)

    Strictly uses ``collected_amount`` (actual receipts), never ``requested_amount``.
    """
    curr = _normalize_currency(currency)
    zero = quantize_money(Decimal("0"), currency=curr)
    actual_total = _parse_money(
        actual_total_amount, currency=curr, field_name="actual_total_amount", allow_zero=False
    )

    if not actual_shares:
        raise EngineValidationError("actual_shares must not be empty.")

    expected_org_id: int | None = None
    expected_building_id: int | None = None

    def _check_scope(rel: FinancialRelationshipKey) -> None:
        nonlocal expected_org_id, expected_building_id
        if rel.currency != curr:
            raise EngineValidationError(
                f"Relationship currency {rel.currency!r} does not match settlement currency {curr!r}."
            )
        if expected_org_id is None:
            expected_org_id = rel.organization_id
            expected_building_id = rel.building_id
        elif rel.organization_id != expected_org_id or rel.building_id != expected_building_id:
            raise EngineValidationError(
                "All commitments and actual shares must belong to the same organization and building."
            )

    commit_by_rel: dict[FinancialRelationshipKey, tuple[int | None, Decimal, Decimal, str]] = {}
    for item in commitments:
        _check_scope(item.relationship)
        if item.relationship in commit_by_rel:
            raise EngineValidationError("Duplicate financial relationship in advance commitments.")
        req_amt = _parse_money(
            item.requested_amount, currency=curr, field_name="requested_amount", allow_zero=True
        )
        col_amt = _parse_money(
            item.collected_amount, currency=curr, field_name="collected_amount", allow_zero=True
        )
        commit_by_rel[item.relationship] = (
            item.commitment_id,
            req_amt,
            col_amt,
            item.payer_name.strip(),
        )

    actual_by_rel: dict[FinancialRelationshipKey, tuple[Decimal, str]] = {}
    actual_sum = zero
    for share in actual_shares:
        _check_scope(share.relationship)
        if share.relationship in actual_by_rel:
            raise EngineValidationError("Duplicate financial relationship in actual_shares.")
        share_amt = _parse_money(
            share.actual_share_amount,
            currency=curr,
            field_name="actual_share_amount",
            allow_zero=True,
        )
        actual_by_rel[share.relationship] = (share_amt, share.payer_name.strip())
        actual_sum += share_amt

    if actual_sum != actual_total:
        raise EngineValidationError(
            f"Sum of actual_shares ({actual_sum}) must equal actual_total_amount ({actual_total})."
        )

    all_rels = sorted(
        set(commit_by_rel.keys()) | set(actual_by_rel.keys()),
        key=_relationship_sort_key,
    )

    lines: list[AdvanceSettlementLine] = []
    total_requested = zero
    total_collected = zero
    total_credits = zero
    total_receivables = zero

    for rel in all_rels:
        commit_id, req_amt, col_amt, commit_name = commit_by_rel.get(
            rel, (None, zero, zero, "")
        )
        act_amt, share_name = actual_by_rel.get(rel, (zero, ""))
        payer_name = share_name or commit_name
        delta = quantize_money(act_amt - col_amt, currency=curr)
        if delta < zero:
            outcome = "credit"
            credit_amt = quantize_money(-delta, currency=curr)
            receivable_amt = zero
        elif delta > zero:
            outcome = "receivable"
            credit_amt = zero
            receivable_amt = delta
        else:
            outcome = "settled_exact"
            credit_amt = zero
            receivable_amt = zero

        total_requested += req_amt
        total_collected += col_amt
        total_credits += credit_amt
        total_receivables += receivable_amt

        lines.append(
            AdvanceSettlementLine(
                commitment_id=commit_id,
                relationship=rel,
                payer_name=payer_name,
                requested_amount=req_amt,
                collected_amount=col_amt,
                actual_share_amount=act_amt,
                delta=delta,
                outcome=outcome,
                credit_amount=credit_amt,
                receivable_amount=receivable_amt,
            )
        )

    net_difference = quantize_money(actual_total - total_collected, currency=curr)
    if net_difference != quantize_money(total_receivables - total_credits, currency=curr):
        raise EngineValidationError("Settlement reconciliation identity failed.")

    return AdvanceSettlementPlan(
        currency=curr,
        total_requested=quantize_money(total_requested, currency=curr),
        total_collected=quantize_money(total_collected, currency=curr),
        actual_total_amount=actual_total,
        total_credits=quantize_money(total_credits, currency=curr),
        total_receivables=quantize_money(total_receivables, currency=curr),
        net_difference=net_difference,
        lines=tuple(lines),
    )


def plan_advance_cancellation(
    *,
    commitments: Sequence[AdvanceCommitmentInput],
    currency: str = "EUR",
) -> AdvanceCancellationPlan:
    """Plan release of all collected earmarked funds when an advance request is cancelled."""
    curr = _normalize_currency(currency)
    zero = quantize_money(Decimal("0"), currency=curr)

    seen: set[FinancialRelationshipKey] = set()
    lines: list[AdvanceCancellationLine] = []
    total_requested = zero
    total_collected = zero

    for item in sorted(commitments, key=lambda c: _relationship_sort_key(c.relationship)):
        if item.relationship.currency != curr:
            raise EngineValidationError(
                f"Relationship currency {item.relationship.currency!r} does not match {curr!r}."
            )
        if item.relationship in seen:
            raise EngineValidationError("Duplicate financial relationship in advance commitments.")
        seen.add(item.relationship)

        req_amt = _parse_money(
            item.requested_amount, currency=curr, field_name="requested_amount", allow_zero=True
        )
        col_amt = _parse_money(
            item.collected_amount, currency=curr, field_name="collected_amount", allow_zero=True
        )
        total_requested += req_amt
        total_collected += col_amt
        lines.append(
            AdvanceCancellationLine(
                commitment_id=item.commitment_id,
                relationship=item.relationship,
                payer_name=item.payer_name.strip(),
                requested_amount=req_amt,
                collected_amount=col_amt,
                release_credit_amount=col_amt,
            )
        )

    return AdvanceCancellationPlan(
        currency=curr,
        total_requested=quantize_money(total_requested, currency=curr),
        total_collected=quantize_money(total_collected, currency=curr),
        total_release_credits=quantize_money(total_collected, currency=curr),
        lines=tuple(lines),
    )
