"""Pure calculation of a proposed rent from an explicitly selected lease clause."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Literal

from app.countries.rental_policy import IndicatorMetric
from app.domain.rent import IndicatorObservationRecord, LeaseRentTermRecord

from ._common import money_calculation_context, quantize_money, to_decimal


_ZERO = Decimal(0)
_HUNDRED = Decimal(100)

# The resolved policy selects the input. The agreed clause may weight or cap
# an index change without changing the kind of observation it consumes.
_POLICY_INPUT = {
    "fixed_amount": "fixed_amount",
    "fixed_percentage": "fixed_pct",
    "published_rate": "published_rate",
    "index_change": "index_change",
    "index_ratio": "index_ratio",
    "indexed_percentage": "index_change",
    "capped_index": "index_change",
}
_METRIC_KIND = {
    "published_rate": ("published_rate", "percent"),
    "index_change": ("index_change", "percent"),
    "index_ratio": ("index_level", "index_points"),
}
_REQUIRED_PARAMETERS = {
    "fixed_amount": frozenset({"fixed_change"}),
    "fixed_pct": frozenset({"percentage"}),
    "index_change": frozenset(),
    "index_ratio": frozenset(),
    "published_rate": frozenset(),
}


@dataclass(frozen=True, slots=True)
class RentReviewClause:
    """Agreed terms identified by the versioned rent term's clause code.

    Fixed amounts are signed changes in the term currency. Percentages are in
    percentage points. A factor of 75 applies 75% of a raw index change.
    """

    code: str
    strategy: Literal[
        "none", "manual", "fixed_amount", "fixed_percentage", "published_rate",
        "index_change", "index_ratio", "indexed_percentage", "capped_index",
    ]
    fixed_change: Decimal | None = None
    percentage: Decimal | None = None
    source_series: str | None = None
    factor_pct: Decimal | None = None
    minimum_pct: Decimal | None = None
    maximum_pct: Decimal | None = None
    allow_decrease: bool = False


@dataclass(frozen=True, slots=True)
class RentReviewCalculation:
    """Calculation details for a proposal, or a reminder with no amount."""

    base_amount: Decimal
    currency: str
    clause_code: str | None
    strategy: str | None = None
    reminder_reason: str | None = None
    raw_change: Decimal | None = None
    minimum_pct: Decimal | None = None
    maximum_pct: Decimal | None = None
    difference: Decimal | None = None
    proposed_amount: Decimal | None = None
    observations: tuple[IndicatorObservationRecord, ...] = ()


def _clause_parameters_valid(clause: RentReviewClause, policy_input: str) -> bool:
    parameters = {
        name: getattr(clause, name)
        for name in ("fixed_change", "percentage", "factor_pct")
        if getattr(clause, name) is not None
    }
    if any(not isinstance(value, Decimal) or not value.is_finite() for value in parameters.values()):
        return False
    expected = _REQUIRED_PARAMETERS[policy_input]
    if clause.strategy == "indexed_percentage" or (
        clause.strategy == "capped_index" and clause.factor_pct is not None
    ):
        expected = expected | {"factor_pct"}
    return (
        parameters.keys() == expected
        and (clause.factor_pct is None or clause.factor_pct >= _ZERO)
        and type(clause.allow_decrease) is bool
    )


def _matches_observation(
    observation: IndicatorObservationRecord | None,
    metric: IndicatorMetric,
    reference_month: date | None,
) -> bool:
    return (
        observation is not None
        and reference_month is not None
        and reference_month.day == 1
        and (observation.reference_year, observation.reference_month) == (
            reference_month.year, reference_month.month,
        )
        and observation.series_code == metric.series_code
        and observation.unit == metric.unit
        and observation.validated_at is not None
        and (metric.value_kind != "index_level" or observation.value > _ZERO)
    )


def _indicator_inputs(
    clause: RentReviewClause,
    policy_input: str,
    review_policy: Mapping[str, object],
    metric: IndicatorMetric | None,
    reference_month: date | None,
    observation: IndicatorObservationRecord | None,
    base_reference_month: date | None,
    base_observation: IndicatorObservationRecord | None,
) -> tuple[IndicatorObservationRecord, ...]:
    if (
        not clause.source_series
        or review_policy.get("source_series") != clause.source_series
        or metric is None
        or metric.series_code != clause.source_series
        or (metric.value_kind, metric.unit) != _METRIC_KIND[policy_input]
        or observation is None
        or not _matches_observation(observation, metric, reference_month)
    ):
        return ()
    if policy_input == "index_ratio":
        if (
            base_observation is None
            or base_reference_month is None
            or reference_month is None
            or base_reference_month >= reference_month
            or not _matches_observation(base_observation, metric, base_reference_month)
        ):
            return ()
        return (observation, base_observation)
    return (observation,)


def _raw_change(
    base: Decimal, clause: RentReviewClause, observations: tuple[IndicatorObservationRecord, ...],
) -> Decimal:
    if clause.fixed_change is not None:
        return clause.fixed_change
    if clause.percentage is not None:
        return base * clause.percentage / _HUNDRED
    current = observations[0].value
    if len(observations) == 2:
        comparison = observations[1].value
        return base * (current - comparison) / comparison
    multiplier = clause.factor_pct / _HUNDRED if clause.factor_pct is not None else Decimal(1)
    return base * current * multiplier / _HUNDRED


def calculate_rent_review(
    term: LeaseRentTermRecord,
    clause: RentReviewClause | None,
    *,
    review_policy: Mapping[str, object],
    metric: IndicatorMetric | None = None,
    reference_month: date | None = None,
    observation: IndicatorObservationRecord | None = None,
    base_reference_month: date | None = None,
    base_observation: IndicatorObservationRecord | None = None,
) -> RentReviewCalculation:
    """Calculate a review using validated observations for the agreed reference months.

    Supply the resolved Country Pack review setting and the contract's clause.
    Reference months are first-of-month dates selected by the contractual rule.
    Limits apply to the total percentage change before accounting rounding.
    """
    base = to_decimal(term.monthly_amount, field_name="monthly_amount")
    result = RentReviewCalculation(base, term.currency, term.clause_code)
    if review_policy.get("mode") != "proposal" or review_policy.get("approval") != "explicit":
        return replace(result, reminder_reason="policy_reminder")
    if clause is None or not term.clause_code or term.clause_code != clause.code:
        return replace(result, reminder_reason="unresolved_clause")
    result = replace(result, strategy=clause.strategy)
    if clause.strategy in ("none", "manual"):
        return replace(result, reminder_reason="manual_review")
    policy_input = _POLICY_INPUT.get(clause.strategy)
    if policy_input is None or review_policy.get("input") != policy_input:
        return replace(result, reminder_reason="unresolved_clause")
    if not _clause_parameters_valid(clause, policy_input):
        return replace(result, reminder_reason="invalid_clause_parameters")

    observations = ()
    if policy_input in _METRIC_KIND:
        observations = _indicator_inputs(
            clause, policy_input, review_policy, metric, reference_month, observation,
            base_reference_month, base_observation,
        )
        if not observations:
            return replace(result, reminder_reason="unresolved_observation")

    floors = [clause.minimum_pct, review_policy.get("minimum_pct")]
    caps = [clause.maximum_pct, review_policy.get("maximum_pct")]
    if any(
        not isinstance(value, Decimal) or not value.is_finite()
        for value in (*floors, *caps) if value is not None
    ):
        return replace(result, reminder_reason="invalid_limits")
    minimum = max((value for value in floors if value is not None), default=None)
    maximum = min((value for value in caps if value is not None), default=None)
    has_percentage_limits = minimum is not None or maximum is not None
    if not clause.allow_decrease:
        minimum = max(minimum, _ZERO) if minimum is not None else _ZERO
    if (
        (minimum is not None and maximum is not None and minimum > maximum)
        or (clause.strategy == "capped_index" and maximum is None)
    ):
        return replace(result, reminder_reason="invalid_limits")

    with money_calculation_context():
        raw_change = _raw_change(base, clause, observations)
        # A nonzero fixed change on a zero base has no equivalent percentage.
        if not base and raw_change and has_percentage_limits:
            return replace(result, reminder_reason="undefined_percentage")
        change = raw_change
        if base:
            if minimum is not None:
                change = max(change, base * minimum / _HUNDRED)
            if maximum is not None:
                change = min(change, base * maximum / _HUNDRED)
        elif not clause.allow_decrease:
            change = max(change, _ZERO)
        if base + change < _ZERO:
            return replace(result, reminder_reason="negative_rent")
        proposed = quantize_money(base + change, currency=term.currency)
        difference = proposed - quantize_money(base, currency=term.currency)

    return replace(
        result, raw_change=raw_change, minimum_pct=minimum, maximum_pct=maximum,
        difference=difference, proposed_amount=proposed, observations=observations,
    )
