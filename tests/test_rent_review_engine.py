"""Contractual rules, exact indicator inputs, and currency rounding for rent reviews."""

from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext

import pytest

from app.countries.rental_policy import IndicatorMetric
from app.countries.registry import CountryRegistry
from app.domain.rent import IndicatorObservationRecord, LeaseRentTermRecord
from app.engines.rent_review_engine import RentReviewClause, calculate_rent_review


JULY = date(2025, 7, 1)
AUGUST = date(2025, 8, 1)
PREVIOUS_JULY = date(2024, 7, 1)
TERM = LeaseRentTermRecord(
    organization_id=1, lease_id=2, monthly_amount=Decimal("600"),
    valid_from=PREVIOUS_JULY, clause_code="annual-review",
)
GREEK_METRICS = {
    metric.value_kind: metric
    for profile in CountryRegistry.load("GR").indicator_source_profiles
    for metric in profile.mapping.metrics
}
INDEX_LEVEL = IndicatorMetric("CONSUMER_PRICE_LEVEL", "index_level", "index_points", "cpi")


def _policy(kind, *, metric=None, **limits):
    rules = {"mode": "proposal", "approval": "explicit", "input": kind, **limits}
    if metric is not None:
        rules["source_series"] = metric.series_code
    return rules


def _clause(strategy, **parameters):
    return RentReviewClause(TERM.clause_code, strategy, **parameters)


def _observation(metric, value, *, month=JULY):
    return IndicatorObservationRecord(
        series_code=metric.series_code, value=Decimal(value), unit=metric.unit,
        reference_year=month.year, reference_month=month.month, version=1,
        published_on=date(month.year, 8, 8), application_year=month.year,
        application_month=AUGUST.month, source_url="https://example.test/indicator",
        document_hash="test-document", parser_version="test",
        validated_at=datetime(month.year, 8, 9, tzinfo=timezone.utc),
    )


def _indexed(strategy, *, metric, observation, policy_input=None, **parameters):
    return calculate_rent_review(
        TERM, _clause(strategy, source_series=metric.series_code, **parameters),
        review_policy=_policy(policy_input or strategy, metric=metric),
        metric=metric, observation=observation, reference_month=JULY,
    )


@pytest.mark.parametrize(
    ("strategy", "value", "expected", "difference"),
    [("index_change", "3.1", "618.60", "18.60"), ("published_rate", "2.3", "613.80", "13.80")],
)
def test_greek_example_uses_distinct_series(strategy, value, expected, difference):
    metric = GREEK_METRICS[strategy]
    observation = _observation(metric, value)
    result = _indexed(strategy, metric=metric, observation=observation)

    assert result.proposed_amount == Decimal(expected)
    assert result.difference == Decimal(difference)
    assert result.base_amount == TERM.monthly_amount == Decimal("600")
    assert result.clause_code == TERM.clause_code
    assert result.observations == (observation,)
    assert result.reminder_reason is None


def test_weighted_raw_index_change_and_already_weighted_publication():
    raw_metric = GREEK_METRICS["index_change"]
    weighted = _indexed(
        "indexed_percentage", metric=raw_metric, observation=_observation(raw_metric, "3.1"),
        policy_input="index_change", factor_pct=Decimal("75"),
    )
    assert weighted.proposed_amount == Decimal("613.95")

    final_metric = GREEK_METRICS["published_rate"]
    result = _indexed(
        "published_rate", metric=final_metric, observation=_observation(final_metric, "2.3"),
        factor_pct=Decimal("75"),
    )
    assert result.proposed_amount is None
    assert result.reminder_reason == "invalid_clause_parameters"


@pytest.mark.parametrize(
    ("strategy", "policy_input", "parameters", "expected"),
    [
        ("fixed_amount", "fixed_amount", {"fixed_change": Decimal("12.34")}, "612.34"),
        ("fixed_amount", "fixed_amount", {"fixed_change": Decimal("-12.34"), "allow_decrease": True}, "587.66"),
        ("fixed_percentage", "fixed_pct", {"percentage": Decimal("2.50")}, "615.00"),
        ("fixed_percentage", "fixed_pct", {"percentage": Decimal("-2.50"), "allow_decrease": True}, "585.00"),
        ("fixed_percentage", "fixed_pct", {"percentage": Decimal("-2.50")}, "600.00"),
        ("fixed_percentage", "fixed_pct", {"percentage": Decimal(0)}, "600.00"),
    ],
)
def test_fixed_clauses_and_decrease_permissions(strategy, policy_input, parameters, expected):
    result = calculate_rent_review(TERM, _clause(strategy, **parameters), review_policy=_policy(policy_input))

    assert result.proposed_amount == Decimal(expected)
    assert result.difference == Decimal(expected) - TERM.monthly_amount
    assert result.reminder_reason is None


def test_index_ratio_uses_both_validated_levels():
    current = _observation(INDEX_LEVEL, "125")
    previous = _observation(INDEX_LEVEL, "120", month=PREVIOUS_JULY)
    result = calculate_rent_review(
        TERM, _clause("index_ratio", source_series=INDEX_LEVEL.series_code),
        review_policy=_policy("index_ratio", metric=INDEX_LEVEL),
        metric=INDEX_LEVEL, observation=current, reference_month=JULY,
        base_observation=previous, base_reference_month=PREVIOUS_JULY,
    )
    assert result.proposed_amount == Decimal("625.00")
    assert result.observations == (current, previous)


@pytest.mark.parametrize("base_value", [None, "0", "-120"])
def test_index_ratio_requires_positive_base_level(base_value):
    previous = None if base_value is None else _observation(INDEX_LEVEL, base_value, month=PREVIOUS_JULY)
    result = calculate_rent_review(
        TERM, _clause("index_ratio", source_series=INDEX_LEVEL.series_code),
        review_policy=_policy("index_ratio", metric=INDEX_LEVEL),
        metric=INDEX_LEVEL, observation=_observation(INDEX_LEVEL, "125"), reference_month=JULY,
        base_observation=previous, base_reference_month=PREVIOUS_JULY,
    )
    assert result.proposed_amount is None
    assert result.reminder_reason == "unresolved_observation"


@pytest.mark.parametrize(
    ("value", "raw_change", "expected"),
    [("6", "27", "618.00"), ("-8", "-36", "594.00")],
)
def test_cap_and_floor_combine_contract_and_policy_after_weighting(value, raw_change, expected):
    metric = GREEK_METRICS["index_change"]
    result = calculate_rent_review(
        TERM, _clause(
            "capped_index", source_series=metric.series_code, factor_pct=Decimal("75"),
            minimum_pct=Decimal("-1"), maximum_pct=Decimal("4"), allow_decrease=True,
        ),
        review_policy=_policy("index_change", metric=metric, minimum_pct=Decimal("-2"), maximum_pct=Decimal("3")),
        metric=metric, observation=_observation(metric, value), reference_month=JULY,
    )
    assert result.raw_change == Decimal(raw_change)
    assert (result.minimum_pct, result.maximum_pct) == (Decimal("-1"), Decimal("3"))
    assert result.proposed_amount == Decimal(expected)


@pytest.mark.parametrize(
    ("currency", "fixed_change", "expected", "difference"),
    [("JPY", "0.5", "601", "1"), ("EUR", "0.005", "600.01", "0.01"), ("KWD", "0.0005", "600.001", "0.001")],
)
def test_rounds_at_currency_scale_with_independent_decimal_context(currency, fixed_change, expected, difference):
    with localcontext() as context:
        context.prec = 3
        result = calculate_rent_review(
            replace(TERM, currency=currency), _clause("fixed_amount", fixed_change=Decimal(fixed_change)),
            review_policy=_policy("fixed_amount"),
        )
    assert result.raw_change == Decimal(fixed_change)
    assert str(result.proposed_amount) == expected
    assert str(result.difference) == difference


@pytest.mark.parametrize(
    ("clause", "reason"),
    [
        (None, "unresolved_clause"),
        (RentReviewClause("an-unrelated-clause", "fixed_amount", fixed_change=Decimal("25")), "unresolved_clause"),
        (_clause("none"), "manual_review"),
        (_clause("manual"), "manual_review"),
        (_clause("fixed_percentage", percentage=Decimal("25")), "unresolved_clause"),
        (_clause("fixed_amount"), "invalid_clause_parameters"),
        (_clause("fixed_amount", fixed_change=Decimal("NaN")), "invalid_clause_parameters"),
        (_clause("fixed_amount", fixed_change=Decimal("-601"), allow_decrease=True), "negative_rent"),
        (_clause("fixed_amount", fixed_change=Decimal("20"), minimum_pct=Decimal("10"),
                 maximum_pct=Decimal("3")), "invalid_limits"),
    ],
)
def test_unclear_or_invalid_clause_only_reminds(clause, reason):
    result = calculate_rent_review(TERM, clause, review_policy=_policy("fixed_amount"))

    assert result.reminder_reason == reason
    assert result.proposed_amount is None
    assert result.difference is None


def test_country_reminder_mode_blocks_an_amount_even_with_a_clause():
    settings = CountryRegistry.resolve("GR", contract_category="residential", reference_date=AUGUST).rental_settings
    result = calculate_rent_review(
        TERM, _clause("fixed_amount", fixed_change=Decimal("50")), review_policy=settings["review"],
    )
    assert result.reminder_reason == "policy_reminder"
    assert result.proposed_amount is None


@pytest.mark.parametrize(
    "changes", [None, {"reference_month": 6}, {"series_code": "UNRELATED"}, {"unit": "index_points"}, {"validated_at": None}],
)
def test_missing_or_mismatched_observations_only_remind(changes):
    metric = GREEK_METRICS["published_rate"]
    observation = None if changes is None else replace(_observation(metric, "2.3"), **changes)
    result = _indexed("published_rate", metric=metric, observation=observation)

    assert result.reminder_reason == "unresolved_observation"
    assert result.proposed_amount is None


def test_percentage_units_do_not_make_a_raw_index_change_a_published_rate():
    metric = GREEK_METRICS["index_change"]
    result = _indexed("published_rate", metric=metric, observation=_observation(metric, "3.1"))

    assert result.reminder_reason == "unresolved_observation"
    assert result.proposed_amount is None


def test_capped_index_requires_an_explicit_upper_limit():
    metric = GREEK_METRICS["index_change"]
    result = _indexed(
        "capped_index", metric=metric, observation=_observation(metric, "3.1"), policy_input="index_change",
    )
    assert result.reminder_reason == "invalid_limits"
    assert result.proposed_amount is None


def test_fixed_amount_on_zero_base_requires_no_percentage_limit():
    clause = _clause("fixed_amount", fixed_change=Decimal("20"))
    term = replace(TERM, monthly_amount=Decimal(0))
    result = calculate_rent_review(term, clause, review_policy=_policy("fixed_amount"))
    limited = calculate_rent_review(
        term, clause, review_policy=_policy("fixed_amount", maximum_pct=Decimal("10")),
    )
    assert result.proposed_amount == Decimal("20.00")
    assert limited.reminder_reason == "undefined_percentage"
    assert limited.proposed_amount is None
