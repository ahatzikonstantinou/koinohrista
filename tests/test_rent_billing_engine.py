"""Canonical rent cycles, historical terms and local payment deadlines."""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from uuid import uuid4

import pytest

from app.countries.registry import CountryRegistry
from app.db.models.building import Apartment, Building, Lease, LeaseChargeRule, LeaseChargeRuleMember, LeasePayer, UnitOwner
from app.domain.building import IssuedRentSplit, IssuedRentSplitMember, LeasePayerRecord, LeaseRecord, UnitOwnerRecord
from app.domain.rent import LeaseRentTermRecord
from app.engines._common import EngineValidationError
from app.engines.rent_billing_engine import (
    RentPeriod,
    allocate_rent_charge,
    calculate_rent_charges,
    rent_periods,
)
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository
from app.services.lease_service import LeaseService
from app.services.rent_backfill_service import RentBackfillService
from app.services.rent_billing_service import RentBillingService


JUNE = date(2026, 6, 1)
MID = date(2026, 6, 16)
JULY = date(2026, 7, 1)
LEASE = LeaseRecord(
    organization_id=7, apartment_id=8, id=9, tenant_name="Tenant",
    start_date=JUNE, monthly_rent=Decimal("9999"), is_active=False,
)
TERM = LeaseRentTermRecord(
    organization_id=7, lease_id=9, id=10, valid_from=JUNE, monthly_amount=Decimal("600"),
)


def _settings(**overrides):
    config = CountryRegistry.resolve("GR", contract_category="residential", reference_date=JUNE)
    return {**config.rental_settings, **overrides}


def _cycle(day=1, interval=1, unit="month"):
    return {"unit": unit, "interval": interval, "anchor_day": day}


def _charges(lease=LEASE, terms=(TERM,), start=JUNE, end=JULY, **rules):
    return calculate_rent_charges(
        lease, terms, rental_settings=_settings(**rules), window_start=start, window_end=end,
    )


@pytest.mark.parametrize("strategy, expected", [("actual_days", "300.00"), ("full_period", "600.00")])
def test_partial_first_cycle_uses_historical_amount_and_strategy(strategy, expected):
    lease = replace(LEASE, start_date=MID)
    term = replace(TERM, valid_from=MID, proration_strategy=strategy)
    charge, = _charges(lease, [term])
    assert (charge.period_start, charge.period_end) == (JUNE, JULY)
    assert (charge.coverage_from, charge.coverage_to) == (MID, JULY)
    assert charge.contractual_amount == Decimal("600.00")
    assert charge.amount_due == Decimal(expected)
    assert charge.segments[0].term_uuid == term.public_uuid


def test_inclusive_termination_covers_last_day_once_and_stops():
    lease = replace(LEASE, start_date=MID, end_date=MID)
    charge, = _charges(lease, end=date(2026, 9, 1))
    assert (charge.coverage_from, charge.coverage_to) == (MID, date(2026, 6, 17))
    assert charge.amount_due == Decimal("20")
    assert _charges(lease, [], start=date(2026, 6, 17)) == ()
    assert _charges(lease, [], end=MID) == ()


def test_15_to_15_excludes_second_anchor_and_query_never_truncates_charge():
    june15, july15 = date(2026, 6, 15), date(2026, 7, 15)
    settings = CountryRegistry.resolve(
        "GR", contract_category="residential", reference_date=JUNE,
        lease_overrides={"rental_overrides": {"cycle": _cycle(15)}},
    ).rental_settings
    before, after = _charges(**settings)
    assert (before.period_start, before.period_end) == (date(2026, 5, 15), june15)
    assert before.amount_due == Decimal("270.97")  # 14 of 31 days
    assert (after.period_start, after.period_end) == (june15, july15)
    assert after.amount_due == Decimal("600")
    assert _charges(end=june15, **settings) == (before,)
    assert _charges(start=june15, end=MID, **settings) == (after,)
    assert _charges(start=JULY, end=july15, **settings) == (after,)


@pytest.mark.parametrize("year, days", [(2024, 29), (2025, 28)])
def test_31st_anchor_recovers_after_february_and_last_day_is_billable(year, days):
    jan31, feb_end, mar31 = date(year, 1, 31), date(year, 2, days), date(year, 3, 31)
    lease = replace(LEASE, start_date=jan31, end_date=feb_end)
    term = replace(TERM, valid_from=jan31, due_day=31)
    first, last = _charges(lease, [term], jan31, mar31, cycle=_cycle(31))
    assert (first.period_start, first.period_end) == (jan31, feb_end)
    assert (last.period_start, last.period_end) == (feb_end, mar31)
    assert last.due_date == feb_end
    assert last.amount_due == Decimal("19.35")  # 1 of 31 days


def test_leap_february_and_rejected_short_month():
    feb, mar = date(2024, 2, 1), date(2024, 3, 1)
    lease = replace(LEASE, start_date=date(2024, 2, 15))
    term = replace(TERM, valid_from=lease.start_date, due_day=31)
    charge, = _charges(lease, [term], feb, mar)
    assert charge.due_date == date(2024, 2, 29)
    assert charge.amount_due == Decimal("310.34")  # 15 of 29 days
    with pytest.raises(EngineValidationError, match="billing_day"):
        _charges(lease, [term], feb, mar, due={"billing_day": 31, "short_month": "reject"})


def test_two_fortnightly_cycles_in_one_month_and_stable_iso_anchor():
    lease = replace(LEASE, end_date=date(2026, 6, 28))
    term = replace(TERM, billing_cycle="weekly", monthly_amount=Decimal("250"))
    rules = {"cycle": _cycle(1, interval=2, unit="week")}
    first, second = _charges(lease, [term], **rules)
    assert (first.period_start, first.period_end) == (JUNE, date(2026, 6, 15))
    assert (second.period_start, second.period_end) == (first.period_end, date(2026, 6, 29))
    assert first.amount_due == second.amount_due == Decimal("250")
    assert _charges(lease, [term], start=MID, **rules) == (second,)


def test_multi_month_phase_uses_original_lease_even_for_a_later_window():
    lease = replace(LEASE, start_date=date(2025, 12, 8))
    periods = tuple(rent_periods(
        lease, cycle=_cycle(15, interval=3), window_start=JUNE, window_end=JULY,
    ))
    assert periods == (RentPeriod(date(2026, 5, 15), date(2026, 8, 15),
                                  date(2026, 5, 15), date(2026, 8, 15)),)


def test_advance_issue_and_business_day_adjustment_then_calendar_grace():
    charge, = _charges(
        terms=[replace(TERM, due_day=6)],
        issue={"relative_to": "period_start", "offset_days": -3},
        calendar={"working_weekdays": (1, 2, 3, 4, 5), "holidays": (date(2026, 6, 8),),
                  "adjustment": "following"},
        grace_days=3,
    )
    assert charge.issue_date == date(2026, 5, 29)
    assert charge.due_date == date(2026, 6, 9)
    assert charge.grace_days == 3
    assert charge.overdue_from == date(2026, 6, 13)


def test_arrears_issue_uses_exclusive_end_and_rolls_billing_day_over_new_year():
    dec, jan = date(2026, 12, 1), date(2027, 1, 1)
    charge, = _charges(
        start=dec, end=jan, terms=[replace(TERM, due_day=5)],
        issue={"relative_to": "period_end", "offset_days": 1},
    )
    assert charge.issue_date == date(2027, 1, 2)
    assert charge.due_date == date(2027, 1, 5)
    assert charge.overdue_from == date(2027, 1, 6)


def test_billing_day_before_coverage_or_issue_moves_to_next_month():
    partial, = _charges(replace(LEASE, start_date=MID))
    late_issue, = _charges(issue={"relative_to": "period_start", "offset_days": 1})
    assert partial.due_date == late_issue.due_date == JULY


def test_preceding_business_date_uses_historical_billing_day():
    charge, = _charges(
        terms=[replace(TERM, due_day=7)],
        calendar={"working_weekdays": (1, 2, 3, 4, 5), "holidays": (), "adjustment": "preceding"},
    )
    assert charge.billing_day == 7
    assert charge.due_date == date(2026, 6, 5)
    assert charge.overdue_from == date(2026, 6, 6)


def test_term_change_at_exclusive_boundary_never_blends_the_two_currencies():
    opening = replace(TERM, valid_to=JULY)
    later = replace(TERM, valid_from=JULY, id=11, public_uuid="later", currency="JPY")
    june, july = _charges(terms=[opening, later], end=date(2026, 8, 1))
    assert (june.currency, str(june.amount_due)) == ("EUR", "600.00")
    assert (july.currency, str(july.amount_due)) == ("JPY", "600")
    assert june.segments[0].end == july.segments[0].start == JULY


@pytest.mark.parametrize("strategy, due", [("actual_days", "500"), ("full_period", "750")])
def test_unsorted_term_change_is_one_weighted_charge_and_next_cycle_uses_new_term(strategy, due):
    lease = replace(LEASE, start_date=date(2026, 6, 11))
    opening = replace(TERM, valid_to=MID, proration_strategy=strategy)
    later = replace(
        opening, id=11, public_uuid="later", valid_from=MID, valid_to=None,
        monthly_amount=Decimal("800"), due_day=20,
    )
    june, july = _charges(lease, [later, opening], end=date(2026, 8, 1))
    assert [(s.term_id, s.start, s.end) for s in june.segments] == [
        (10, lease.start_date, MID), (11, MID, JULY),
    ]
    assert june.contractual_amount == Decimal("750")
    assert june.amount_due == Decimal(due)
    assert june.due_date == JULY
    assert july.amount_due == Decimal("800")
    assert july.due_date == date(2026, 7, 20)


@pytest.mark.parametrize("currency, expected", [("JPY", "1"), ("EUR", "0.51"), ("KWD", "0.505")])
def test_currency_rounding_once_after_summing_all_segments(currency, expected):
    first = replace(TERM, currency=currency, monthly_amount=Decimal("0.01"), valid_to=MID)
    second = replace(TERM, currency=currency, monthly_amount=Decimal("1"), valid_from=MID)
    with localcontext() as ctx:
        ctx.prec = 2
        charge, = _charges(terms=[first, second])
    assert str(charge.amount_due) == expected


def test_no_intermediate_rounding_of_fractional_cents():
    first = replace(TERM, monthly_amount=Decimal("0.01"), valid_to=MID)
    second = replace(TERM, monthly_amount=Decimal("0.03"), valid_from=MID)
    charge, = _charges(terms=[first, second])
    assert charge.amount_due == Decimal("0.02")


@pytest.mark.parametrize("terms", [
    [], [replace(TERM, valid_from=MID)], [replace(TERM, valid_to=MID)],
    [replace(TERM, valid_to=JUNE)], [TERM, replace(TERM, valid_from=MID)],
    [replace(TERM, valid_to=MID), replace(TERM, valid_from=MID + timedelta(days=1))],
    [replace(TERM, coverage_from=MID)], [replace(TERM, coverage_to=MID)],
    [replace(TERM, organization_id=8)], [replace(TERM, lease_id=8)],
    [replace(TERM, valid_to=MID), replace(TERM, valid_from=MID, currency="JPY")],
    [replace(TERM, valid_to=MID), replace(TERM, valid_from=MID, proration_strategy="full_period")],
    [replace(TERM, proration_strategy="unknown")], [replace(TERM, billing_cycle="weekly")],
])
def test_reject_incomplete_ambiguous_or_unrelated_history(terms):
    with pytest.raises(EngineValidationError):
        _charges(terms=terms)


@pytest.mark.parametrize("rules", [
    {"cycle": {}}, {"due": {}}, {"issue": {}},
    {"cycle": _cycle(interval=1000000)}, {"grace_days": 10**10},
    {"cycle": _cycle(0)}, {"cycle": _cycle(32)}, {"cycle": _cycle(8, unit="week")},
    {"cycle": _cycle(interval=0)}, {"cycle": _cycle(unit="day")}, {"grace_days": -1},
    {"issue": {"relative_to": "today", "offset_days": 0}},
    {"due": {"billing_day": 1, "short_month": "skip"}},
])
def test_reject_unknown_or_invalid_rules(rules):
    with pytest.raises(EngineValidationError):
        _charges(**rules)


def test_reject_empty_window_and_reversed_lease():
    with pytest.raises(EngineValidationError, match="window"):
        _charges(end=JUNE)
    with pytest.raises(EngineValidationError, match="Lease"):
        _charges(replace(LEASE, end_date=JUNE - timedelta(days=1)))


def _payer(payer_id, value, **fields):
    return replace(LeasePayerRecord(
        id=payer_id, lease_id=LEASE.id, organization_id=LEASE.organization_id,
        payer_name=f"Payer {payer_id}", split_value=Decimal(value),
    ), **fields)


def _owner(owner_id, weight, **fields):
    return replace(UnitOwnerRecord(
        id=owner_id, apartment_id=LEASE.apartment_id, organization_id=LEASE.organization_id,
        owner_name=f"Owner {owner_id}", ownership_share_pct=Decimal(weight),
    ), **fields)


def _payer_amounts(allocations):
    return {entry.payer.id if entry.payer else None: entry.amount_responsible
            for entry in allocations.payers}


def _owner_amounts(allocations):
    return {entry.owner.id: entry.amount_expected for entry in allocations.beneficiaries}


def _rent_rule(start, stop, shares, *, split_type="percentage", remainder_payer_id=None):
    return IssuedRentSplit(
        split_type, start, stop,
        tuple(IssuedRentSplitMember(payer_id, Decimal(value)) for payer_id, value in shares),
        remainder_payer_id=remainder_payer_id,
    )


def test_rent_rules_change_midcycle_and_share_the_actual_weighted_charge():
    next_term = replace(TERM, valid_from=MID, public_uuid=str(uuid4()), monthly_amount=Decimal("900"))
    charge, = _charges(terms=[replace(TERM, valid_to=MID, monthly_amount=Decimal("300")), next_term])
    payers = [_payer(1, 100), _payer(2, 0, charge_category="common_charges")]
    first = _rent_rule(JUNE, MID, [(1, 60), (2, 40)])
    second = _rent_rule(MID, None, [(1, 20), (2, 80)])
    result = allocate_rent_charge(
        LEASE, charge, payers, [_owner(11, 100)], rental_settings=_settings(),
        issued_rules=[first, second],
    )

    assert charge.amount_due == Decimal("600")
    assert _payer_amounts(result) == {1: Decimal("180"), 2: Decimal("420")}
    assert _owner_amounts(result) == {11: Decimal("600")}
    assert [row.coverage for row in result.payers] == [((JUNE, MID), (MID, JULY))] * 2
    assert [row.allocation_value for row in result.payers] == [Decimal("30"), Decimal("70")]


def test_rent_rule_uses_existing_split_on_uncovered_days():
    charge, = _charges()
    result = allocate_rent_charge(
        LEASE, charge, [_payer(1, 100), _payer(2, 0, charge_category="common_charges")],
        [_owner(11, 100)], rental_settings=_settings(),
        issued_rules=[_rent_rule(MID, None, [(1, 60), (2, 40)])],
    )
    assert _payer_amounts(result) == {1: Decimal("480"), 2: Decimal("120")}
    assert result.payers[1].coverage == ((MID, JULY),)


def test_fixed_rent_rule_routes_remainder_and_rejects_excess():
    charge, = _charges()
    rule = _rent_rule(JUNE, None, [(1, 200), (2, 100)], split_type="fixed_amount", remainder_payer_id=2)
    args = (LEASE, charge, [_payer(1, 100), _payer(2, 0)], [_owner(11, 100)])
    result = allocate_rent_charge(*args, rental_settings=_settings(), issued_rules=[rule])
    assert _payer_amounts(result) == {1: Decimal("200"), 2: Decimal("400")}
    assert [row.allocation_value for row in result.payers] == [Decimal("200"), Decimal("100")]

    excess = replace(rule, members=(IssuedRentSplitMember(2, Decimal("601")),))
    with pytest.raises(EngineValidationError, match="exceed the charge"):
        allocate_rent_charge(*args, rental_settings=_settings(), issued_rules=[excess])


def test_rent_rule_requires_complete_scoped_payer_coverage():
    charge, = _charges()
    rule = _rent_rule(JUNE, None, [(1, 60), (2, 40)])
    for ineligible in (_payer(2, 40, lease_id=100), _payer(2, 40, valid_to=MID)):
        with pytest.raises(EngineValidationError, match="Gap in rent rule payer coverage"):
            allocate_rent_charge(
                LEASE, charge, [_payer(1, 60), ineligible], [_owner(11, 100)],
                rental_settings=_settings(), issued_rules=[rule],
            )


def test_contractual_percentages_drive_preview_issuance_and_backfill_despite_stored_rules(db_session, default_org):
    org_id = default_org.id
    building = Building(
        name="Building", organization_id=org_id, country_code="GR", time_zone="UTC",
        jurisdiction_source="organization", jurisdiction_effective_from=JUNE, policy_version="gr-residential-v1",
    )
    unit = Apartment(name="Unit", organization_id=org_id, building=building)
    lease = Lease(organization_id=org_id, apartment=unit, tenant_name="Tenant", start_date=JUNE)
    first = LeasePayer(organization_id=org_id, lease=lease, payer_name="Tenant", split_value=Decimal(60))
    second = LeasePayer(
        organization_id=org_id, lease=lease, payer_name="Roommate", payer_role="roommate",
        charge_category="rent", split_value=Decimal(40),
    )
    db_session.add_all([first, second])
    db_session.flush()
    db_session.add(UnitOwner(organization_id=org_id, apartment_id=unit.id, owner_name="Owner"))
    buildings = SQLAlchemyBuildingRepository(db_session)
    rent = SQLAlchemyRentRepository(db_session)
    term = rent.create_rent_term(replace(
        TERM, id=None, organization_id=org_id, lease_id=lease.id, coverage_from=JUNE, coverage_to=JULY,
    ))
    stored_rule = LeaseChargeRule(
        organization_id=org_id, lease_id=lease.id, category_key="rent", split_type="percentage", valid_from=JUNE,
    )
    db_session.add(stored_rule)
    db_session.flush()
    db_session.add_all([
        LeaseChargeRuleMember(organization_id=org_id, lease_id=lease.id, rule_id=stored_rule.id,
                              lease_payer_id=payer.id, split_value=Decimal(value))
        for payer, value in ((first, 20), (second, 80))
    ])
    db_session.commit()

    billing = RentBillingService(rent, buildings)
    historical = RentBackfillService(rent, buildings)
    scope = (org_id, lease.public_uuid)
    config = CountryRegistry.resolve("GR", contract_category="residential", reference_date=JUNE)
    august = date(2026, 8, 1)
    options = dict(config=config, window_end=august, now=datetime(2026, 8, 5, tzinfo=timezone.utc))
    preview = billing.generate_missing(*scope, **options, dry_run=True)
    assert not rent.list_rent_charges(org_id, lease_id=lease.id)
    assert [(row.period_start, row.reason) for row in preview.skipped] == [(JULY, "unconfirmed_coverage")]
    assert _payer_amounts(preview.drafts[0].allocations) == {first.id: Decimal(360), second.id: Decimal(240)}

    issued, = billing.generate_missing(*scope, **options).created
    original_rows = rent.list_charge_payers(issued.id, organization_id=org_id)
    assert {row.payer_id: row.allocation_value for row in original_rows} == {first.id: 60, second.id: 40}
    assert {row.payer_id: row.amount_responsible for row in original_rows} == {first.id: 360, second.id: 240}
    assert "rent_split_rules" not in issued.calculation_snapshot
    lease_service = LeaseService(building_repo=buildings, iam_repo=SQLAlchemyIAMRepository(db_session), rent_repo=rent)
    persisted_lease = buildings.get_lease_by_uuid(lease.public_uuid, organization_id=org_id)
    repriced_term = replace(term, monthly_amount=Decimal("500"))
    corrections = dict(lease_service._differences(persisted_lease, [repriced_term], [issued]))
    assert {row.payer_id: corrections[row.id].proposed for row in original_rows} == {first.id: 300, second.id: 200}
    # Charges issued by older versions replay the payer inputs frozen with that charge.
    frozen = replace(issued, calculation_snapshot={**issued.calculation_snapshot, "rent_split_rules": [{
        "valid_from": JUNE.isoformat(), "valid_to": None, "split_type": "percentage",
        "members": [{"payer_uuid": first.public_uuid, "split_value": "50"},
                    {"payer_uuid": second.public_uuid, "split_value": "50"}],
        "remainder_payer_uuid": None,
    }]})
    historic_corrections = dict(lease_service._differences(persisted_lease, [repriced_term], [frozen]))
    assert {row.payer_id: historic_corrections[row.id].proposed for row in original_rows} == {
        first.id: 250, second.id: 250,
    }
    assert not billing.generate_missing(*scope, **options).created
    backfill = historical.preview(*scope, **options)
    june, july = backfill.cycles
    assert june.issued.public_uuid == issued.public_uuid
    assert {row.payer_uuid: row.amount_due for row in june.payers} == {first.public_uuid: 360, second.public_uuid: 240}
    assert {row.payer_uuid: row.amount_due for row in july.payers} == {first.public_uuid: 360, second.public_uuid: 240}
    historical.commit(*scope, **options, window_start=JUNE, preview_fingerprint=backfill.fingerprint,
                      idempotency_key="rent-rule-history")
    assert rent.list_charge_payers(issued.id, organization_id=org_id) == original_rows
    july_charge = next(row for row in rent.list_rent_charges(org_id, lease_id=lease.id) if row.period_start == JULY)
    assert {row.payer_id: row.amount_responsible for row in rent.list_charge_payers(
        july_charge.id, organization_id=org_id,
    )} == {first.id: 360, second.id: 240}


def test_800_rent_allocates_liability_and_expected_income_independently():
    settings = _settings(grace_days=2, beneficiary_rights=["full_ownership", "usufruct"])
    charge, = _charges(terms=[replace(TERM, monthly_amount=Decimal("800"))], grace_days=2)
    payers = [
        _payer(2, 40, charge_category="all"), _payer(1, 60, charge_category="rent", grace_days=3),
        _payer(3, 100, charge_category="common_charges"), _payer(4, 100, organization_id=8),
        _payer(5, 100, lease_id=10), _payer(6, 100, is_active=False),
    ]
    owners = [_owner(11, 50), _owner(12, 50, ownership_type="usufruct"),
              _owner(13, 50, ownership_type="bare_ownership"),
              _owner(14, 100, organization_id=8), _owner(15, 100, apartment_id=9)]
    result = allocate_rent_charge(LEASE, charge, payers, owners, rental_settings=settings)
    assert _payer_amounts(result) == {1: Decimal("480"), 2: Decimal("320")}
    assert _owner_amounts(result) == {11: Decimal("400"), 12: Decimal("400")}
    assert [b.share_percentage for b in result.beneficiaries] == [Decimal(50), Decimal(50)]
    assert [(p.due_date, p.grace_days, p.overdue_from) for p in result.payers] == [
        (JUNE, 5, date(2026, 6, 7)), (JUNE, 2, date(2026, 6, 4)),
    ]
    assert result.collector_uuid is None

    collector = str(uuid4())
    with_collector = allocate_rent_charge(
        LEASE, charge, payers, owners, rental_settings=settings, approved_collector_uuid=collector,
    )
    assert with_collector == replace(result, collector_uuid=collector)
    all_rights = _settings(beneficiary_rights=["full_ownership", "usufruct", "bare_ownership"])
    opted_in = allocate_rent_charge(LEASE, charge, payers, owners, rental_settings=all_rights)
    assert _owner_amounts(opted_in) == {
        11: Decimal("266.67"), 12: Decimal("266.67"), 13: Decimal("266.66"),
    }


def test_single_contractual_tenant_and_beneficiary_when_no_rent_splits_apply():
    charge, = _charges()
    owner = _owner(11, 100)
    result = allocate_rent_charge(
        LEASE, charge, [_payer(2, 100, charge_category="common_charges")],
        [owner], rental_settings=_settings(),
    )
    assert result.lease_uuid == LEASE.public_uuid
    assert result.payers[0].coverage == ((JUNE, JULY),)
    assert _payer_amounts(result) == {None: charge.amount_due}
    assert result.collector_uuid == owner.public_uuid

    unnamed = replace(LEASE, tenant_name="—")
    with pytest.raises(EngineValidationError, match="contractual tenant"):
        allocate_rent_charge(unnamed, charge, (), [owner], rental_settings=_settings())
    with pytest.raises(EngineValidationError, match="another lease"):
        allocate_rent_charge(replace(LEASE, public_uuid=str(uuid4())), charge, (), [owner],
                             rental_settings=_settings())


def test_historical_party_changes_use_term_weights_and_different_end_boundaries():
    new_term = replace(TERM, valid_from=MID, public_uuid=str(uuid4()), monthly_amount=Decimal("900"))
    charge, = _charges(terms=[replace(TERM, valid_to=MID, monthly_amount=Decimal("300")), new_term])
    payers = [_payer(1, 100, valid_to=MID, is_active=False), _payer(2, 100, valid_from=MID)]
    owners = [_owner(11, 100, valid_to=MID - timedelta(days=1), is_active=False),
              _owner(12, 100, valid_from=MID)]
    result = allocate_rent_charge(LEASE, charge, payers, owners, rental_settings=_settings())
    assert charge.amount_due == Decimal("600")
    assert _payer_amounts(result) == {1: Decimal("150"), 2: Decimal("450")}
    assert _owner_amounts(result) == {11: Decimal("150"), 12: Decimal("450")}
    assert [b.coverage for b in result.beneficiaries] == [((JUNE, MID),), ((MID, JULY),)]
    assert [b.share_percentage for b in result.beneficiaries] == [Decimal(25), Decimal(75)]


def test_partial_cycle_fixed_amounts_scale_across_compositions_and_leave_percentage_remainder():
    lease = replace(LEASE, start_date=MID)
    change = date(2026, 6, 21)
    charge, = _charges(lease, terms=[replace(TERM, valid_from=MID)])
    result = allocate_rent_charge(
        lease, charge,
        [_payer(1, 120, split_type="fixed_amount", valid_to=change, is_active=False),
         _payer(2, 40), _payer(3, 60)],
        [_owner(11, 100, valid_from=MID)], rental_settings=_settings(),
    )
    assert charge.amount_due == Decimal("300")
    assert _payer_amounts(result) == {1: Decimal("40"), 2: Decimal("104"), 3: Decimal("156")}
    assert _owner_amounts(result) == {11: Decimal("300")}


@pytest.mark.parametrize("currency, unit", [("JPY", "1"), ("EUR", "0.01"), ("KWD", "0.001")])
def test_currency_rounding_reconciles_once_after_aggregating_time_slices(currency, unit):
    with localcontext() as context:
        context.prec = 2
        minor = Decimal(unit)
        charge, = _charges(terms=[replace(TERM, currency=currency, monthly_amount=2 * minor)])
        payers = [_payer(1, 60), _payer(2, 40, valid_to=MID), _payer(3, 40, valid_from=MID)]
        owners = [_owner(11, 60), _owner(12, 40, valid_to=MID - timedelta(days=1)),
                  _owner(13, 40, valid_from=MID)]
        result = allocate_rent_charge(
            LEASE, charge, reversed(payers), reversed(owners), rental_settings=_settings(),
        )
    assert _payer_amounts(result) == {1: minor, 2: minor, 3: 0}
    assert _owner_amounts(result) == {11: minor, 12: minor, 13: 0}
    assert result == allocate_rent_charge(LEASE, charge, payers, owners, rental_settings=_settings())
    assert result.collector_uuid is None


def test_fixed_amounts_cap_proportionally_when_they_exceed_the_charge():
    charge, = _charges()
    result = allocate_rent_charge(
        LEASE, charge,
        [_payer(1, 600, split_type="fixed_amount"), _payer(2, 300, split_type="fixed_amount"),
         _payer(3, 100)], [_owner(11, 100)], rental_settings=_settings(),
    )
    assert _payer_amounts(result) == {1: Decimal("400"), 2: Decimal("200"), 3: 0}


@pytest.mark.parametrize("payers, error", [
    ([_payer(1, 100, valid_to=MID)], "Gap in rent payer coverage"),
    ([_payer(1, 100, split_type="fixed_amount")], "Unallocated tenant liability"),
    ([_payer(1, 100), _payer(1, 100)], "Duplicate rent allocation party"),
])
def test_incomplete_or_duplicate_rent_splits_require_review(payers, error):
    charge, = _charges()
    with pytest.raises(EngineValidationError, match=error):
        allocate_rent_charge(LEASE, charge, payers, [_owner(11, 100)], rental_settings=_settings())


@pytest.mark.parametrize("owners, error", [
    ([], "No eligible rent beneficiary"),
    ([_owner(11, 100, ownership_type="bare_ownership")], "No eligible rent beneficiary"),
    ([_owner(11, 100, valid_to=MID - timedelta(days=1))], "No eligible rent beneficiary"),
    ([_owner(11, 100, valid_to=MID), _owner(12, 100, valid_from=MID)], "Ambiguous rent beneficiary"),
    ([_owner(11, 50), _owner(11, 50)], "Duplicate rent allocation party"),
])
def test_missing_or_ambiguous_beneficiaries_require_review(owners, error):
    charge, = _charges()
    with pytest.raises(EngineValidationError, match=error):
        allocate_rent_charge(LEASE, charge, (), owners, rental_settings=_settings())


@pytest.mark.parametrize("rights", [[], "usufruct", ["unknown"], ["usufruct", {}]])
def test_invalid_beneficiary_policy_requires_review(rights):
    charge, = _charges()
    with pytest.raises(EngineValidationError, match="beneficiary_rights"):
        allocate_rent_charge(LEASE, charge, (), [_owner(11, 100)],
                             rental_settings=_settings(beneficiary_rights=rights))


def test_invalid_approved_collector_and_zero_amount():
    charge, = _charges()
    with pytest.raises(EngineValidationError, match="collector UUID"):
        allocate_rent_charge(LEASE, charge, (), [_owner(11, 100)], rental_settings=_settings(),
                             approved_collector_uuid="invalid")

    zero, = _charges(terms=[replace(TERM, monthly_amount=Decimal(0))])
    result = allocate_rent_charge(LEASE, zero, (), (), rental_settings=_settings())
    assert (result.payers, result.beneficiaries, result.collector_uuid) == ((), (), None)
