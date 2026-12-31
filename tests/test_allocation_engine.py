"""Unit tests for app.engines.allocation_engine (occupancy, expense allocation, gas submeter)."""

from __future__ import annotations

import ast
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentOccupancyPeriodRecord,
    ApartmentRecord,
)
from app.engines import (
    OCCUPANCY_CLOSED,
    OCCUPANCY_OPEN,
    EngineValidationError,
    MeteredUtilityReading,
    MeterReplacement,
    allocate_expense,
    allocate_metered_utility,
    resolve_apartment_occupancy,
)


def _evdoxou_26_apartments() -> list[ApartmentRecord]:
    """Build the 11 apartments of Ευδόξου 26 from docs/02_business_logic_and_formulas.md §2.1.2."""
    specs = [
        (1, "Ισόγειο", "8.00", "10.00", "55.00", 2),
        (2, "Γκαράζ 1", "4.50", "0.00", "25.00", 1),
        (3, "Γκαράζ 2", "4.50", "0.00", "25.00", 1),
        (4, "1ος εξωτερικό", "9.00", "14.00", "65.00", 2),
        (5, "1ος εσωτερικό", "9.00", "14.00", "65.00", 1),
        (6, "2ος εξωτερικό", "9.00", "14.00", "65.00", 2),
        (7, "2ος εσωτερικό", "9.00", "14.00", "65.00", 3),
        (8, "3ος εξωτερικό", "11.00", "17.00", "75.00", 2),
        (9, "3ος εσωτερικό", "11.00", "17.00", "75.00", 2),
        (10, "4ος", "18.00", "0.00", "120.00", 4),
        (11, "Γκαρσονιέρα", "7.00", "0.00", "40.00", 1),
    ]
    return [
        ApartmentRecord(
            id=apt_id,
            organization_id=1,
            building_id=1,
            name=name,
            sqm=Decimal(sqm),
            occupant_count=occ_cnt,
        )
        for apt_id, name, gen, heat, sqm, occ_cnt in specs
    ]


def _evdoxou_26_occupancy_periods(
    closed_ids: set[int] | None = None,
    *,
    explicit_vacant_ids: set[int] | None = None,
) -> list[ApartmentOccupancyPeriodRecord]:
    """Build building-silo occupancy periods for Ευδόξου 26 without any leases (§10.1)."""
    closed = closed_ids or set()
    explicit_vacant = explicit_vacant_ids or set()
    periods: list[ApartmentOccupancyPeriodRecord] = []
    for apt_id in range(1, 12):
        if apt_id in closed:
            if apt_id in explicit_vacant:
                periods.append(
                    ApartmentOccupancyPeriodRecord(
                        id=100 + apt_id,
                        organization_id=1,
                        building_id=1,
                        apartment_id=apt_id,
                        status="vacant",
                        valid_from=date(2024, 1, 1),
                        valid_to=None,
                    )
                )
            continue
        is_owner_occ = apt_id in (2, 3, 10)
        periods.append(
            ApartmentOccupancyPeriodRecord(
                id=100 + apt_id,
                organization_id=1,
                building_id=1,
                apartment_id=apt_id,
                status="owner_occupied" if is_owner_occ else "occupied",
                valid_from=date(2024, 1, 1),
                valid_to=None,
                occupant_display_name=(
                    "Χατζηκωνσταντίνου Αντώνης" if is_owner_occ else f"Ένοικος {apt_id}"
                ),
            )
        )
    return periods


# ---------------------------------------------------------------------------
# 1. Occupancy resolution (§10.1)
# ---------------------------------------------------------------------------


def test_resolve_occupancy_open_closed_and_display_name() -> None:
    apts = _evdoxou_26_apartments()
    # 2ος εξωτερικό (6): explicit vacant period; 3ος εξωτερικό (8): no active period
    periods = _evdoxou_26_occupancy_periods(closed_ids={6, 8}, explicit_vacant_ids={6})

    occ = resolve_apartment_occupancy(apts, periods, year=2025, month=11)

    assert len(occ) == 11
    assert occ[1].status == OCCUPANCY_OPEN
    assert occ[1].occupancy_status == "occupied"
    assert occ[1].is_open is True
    assert occ[1].display_name == "Ισόγειο"
    assert occ[1].occupant_display_name == "Ένοικος 1"
    assert occ[1].is_owner_occupied is False
    assert occ[1].is_first_month is False
    assert occ[1].occupancy_period is not None

    assert occ[6].status == OCCUPANCY_CLOSED
    assert occ[6].occupancy_status == "vacant"
    assert occ[6].is_closed is True
    assert occ[6].display_name == "2ος εξωτερικό (κλειστό)"
    assert occ[6].occupant_display_name is None
    assert occ[6].occupancy_period is not None
    assert occ[6].occupancy_period.status == "vacant"

    assert occ[8].status == OCCUPANCY_CLOSED
    assert occ[8].occupancy_status == "vacant"
    assert occ[8].display_name == "3ος εξωτερικό (κλειστό)"
    assert occ[8].occupancy_period is None

    assert occ[10].status == OCCUPANCY_OPEN
    assert occ[10].occupancy_status == "owner_occupied"
    assert occ[10].is_owner_occupied is True
    assert occ[10].occupant_display_name == "Χατζηκωνσταντίνου Αντώνης"


def test_resolve_occupancy_is_first_month_rules() -> None:
    apts = [
        ApartmentRecord(id=1, organization_id=1, building_id=1, name="Α1"),
        ApartmentRecord(id=2, organization_id=1, building_id=1, name="Α2"),
        ApartmentRecord(id=3, organization_id=1, building_id=1, name="Α3"),
        ApartmentRecord(id=4, organization_id=1, building_id=1, name="Α4"),
    ]
    periods = [
        # New occupant starting on 2025-11-01, open-ended -> is_first_month = True
        ApartmentOccupancyPeriodRecord(
            id=1,
            organization_id=1,
            building_id=1,
            apartment_id=1,
            status="occupied",
            valid_from=date(2025, 11, 1),
            valid_to=None,
            occupant_display_name="Νέος Ένοικος",
        ),
        # Fixed-term period with valid_to set -> is_first_month = False
        ApartmentOccupancyPeriodRecord(
            id=2,
            organization_id=1,
            building_id=1,
            apartment_id=2,
            status="occupied",
            valid_from=date(2025, 11, 1),
            valid_to=date(2026, 11, 1),
            occupant_display_name="Βραχυχρόνιος",
        ),
        # Owner-occupied starting same month -> is_first_month = False
        ApartmentOccupancyPeriodRecord(
            id=3,
            organization_id=1,
            building_id=1,
            apartment_id=3,
            status="owner_occupied",
            valid_from=date(2025, 11, 1),
            valid_to=None,
            occupant_display_name="Ιδιοκτήτης",
        ),
        # Vacant starting same month -> closed, is_first_month = False
        ApartmentOccupancyPeriodRecord(
            id=4,
            organization_id=1,
            building_id=1,
            apartment_id=4,
            status="vacant",
            valid_from=date(2025, 11, 1),
            valid_to=None,
        ),
    ]

    occ = resolve_apartment_occupancy(apts, periods, year=2025, month=11)
    assert occ[1].is_first_month is True
    assert occ[2].is_first_month is False
    assert occ[3].is_first_month is False
    assert occ[4].is_closed is True
    assert occ[4].is_first_month is False


def test_resolve_occupancy_latest_valid_from_and_date_boundaries() -> None:
    apts = [
        ApartmentRecord(id=1, organization_id=1, building_id=1, name="Α1"),
        ApartmentRecord(id=2, organization_id=1, building_id=1, name="Α2"),
    ]
    periods = [
        ApartmentOccupancyPeriodRecord(
            id=1,
            organization_id=1,
            building_id=1,
            apartment_id=1,
            status="occupied",
            valid_from=date(2023, 1, 1),
            valid_to=date(2025, 11, 1),
            occupant_display_name="Παλαιός",
        ),
        ApartmentOccupancyPeriodRecord(
            id=2,
            organization_id=1,
            building_id=1,
            apartment_id=1,
            status="occupied",
            valid_from=date(2025, 11, 1),
            valid_to=None,
            occupant_display_name="Νεότερος",
        ),
        # Future period must not match 2025-11-01
        ApartmentOccupancyPeriodRecord(
            id=3,
            organization_id=1,
            building_id=1,
            apartment_id=1,
            status="vacant",
            valid_from=date(2025, 12, 1),
            valid_to=None,
        ),
        # Apt 2 transitioned from occupied to vacant on 2025-11-01
        ApartmentOccupancyPeriodRecord(
            id=4,
            organization_id=1,
            building_id=1,
            apartment_id=2,
            status="occupied",
            valid_from=date(2024, 1, 1),
            valid_to=date(2025, 11, 1),
            occupant_display_name="Αποχωρήσας",
        ),
        ApartmentOccupancyPeriodRecord(
            id=5,
            organization_id=1,
            building_id=1,
            apartment_id=2,
            status="vacant",
            valid_from=date(2025, 11, 1),
            valid_to=None,
        ),
    ]
    occ = resolve_apartment_occupancy(apts, periods, year=2025, month=11)
    assert occ[1].is_open is True
    assert occ[1].occupant_display_name == "Νεότερος"
    assert occ[2].is_closed is True
    assert occ[2].occupancy_status == "vacant"
    assert occ[2].occupant_display_name is None


def test_resolve_occupancy_validation_errors() -> None:
    apt_no_id = ApartmentRecord(id=None, organization_id=1, building_id=1, name="NoID")
    with pytest.raises(EngineValidationError):
        resolve_apartment_occupancy([apt_no_id], [], year=2025, month=11)

    dup = [
        ApartmentRecord(id=1, organization_id=1, building_id=1, name="A"),
        ApartmentRecord(id=1, organization_id=1, building_id=1, name="B"),
    ]
    with pytest.raises(EngineValidationError):
        resolve_apartment_occupancy(dup, [], year=2025, month=11)

    with pytest.raises(EngineValidationError):
        resolve_apartment_occupancy([], [], year=2025, month=13)

    with pytest.raises(EngineValidationError):
        resolve_apartment_occupancy([], [], year=True, month=1)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 2. Expense allocation — Ευδόξου 26 (30%/70% rule) & all methods
# ---------------------------------------------------------------------------


def test_allocate_evdoxou_26_general_with_two_closed_apartments() -> None:
    """Ευδόξου 26 general expenses with 2ος εξωτερικό (9%) & 3ος εξωτερικό (11%) closed."""
    apts = _evdoxou_26_apartments()
    periods = _evdoxou_26_occupancy_periods(closed_ids={6, 8}, explicit_vacant_ids={6})
    occ = resolve_apartment_occupancy(apts, periods, year=2025, month=11)

    profile = AllocationProfileRecord(
        id=1,
        organization_id=1,
        building_id=1,
        name="Γενικά Κοινόχρηστα",
        code="general",
        allocation_method="per_mill",
        closed_unit_owner_pct=Decimal("30.0000"),
        shares=tuple(
            AllocationProfileShareRecord(
                apartment_id=apt_id,
                share_value=Decimal(share),
            )
            for apt_id, share in enumerate(
                ("8", "4.50", "4.50", "9", "9", "9", "9", "11", "11", "18", "7"),
                start=1,
            )
        ),
    )

    # S_closed = 9 + 11 = 20%, S_open = 80%
    # Closed: 2ος εξ -> 0.30 * 9 = 2.70%, 3ος εξ -> 0.30 * 11 = 3.30%
    # Open multiplier: 1 + (0.70 * 20 / 80) = 1.175
    res = allocate_expense(Decimal("1000.00"), apts, occ, profile=profile)
    by_apt = res.by_apartment()

    assert res.closed_unit_rule_applied is True
    assert res.total_amount == Decimal("1000.00")
    assert res.total_allocated == Decimal("1000.00")
    assert res.total_tenant_charge + res.total_owner_charge == Decimal("1000.00")

    # Closed units -> owner_charge only
    assert by_apt[6].effective_share_pct == Decimal("2.7000")
    assert by_apt[6].owner_charge == Decimal("27.00")
    assert by_apt[6].tenant_charge == Decimal("0.00")

    assert by_apt[8].effective_share_pct == Decimal("3.3000")
    assert by_apt[8].owner_charge == Decimal("33.00")
    assert by_apt[8].tenant_charge == Decimal("0.00")
    assert res.total_owner_charge == Decimal("60.00")

    # Open units -> tenant_charge only
    # Ισόγειο: 8 * 1.175 = 9.40% -> 94.00 €
    assert by_apt[1].effective_share_pct == Decimal("9.4000")
    assert by_apt[1].tenant_charge == Decimal("94.00")
    assert by_apt[1].owner_charge == Decimal("0.00")

    # 4ος: 18 * 1.175 = 21.15% -> 211.50 €
    assert by_apt[10].effective_share_pct == Decimal("21.1500")
    assert by_apt[10].tenant_charge == Decimal("211.50")

    assert res.total_tenant_charge == Decimal("940.00")


def test_allocate_evdoxou_26_heating_with_zero_mill_and_closed_apartments() -> None:
    """Ευδόξου 26 oil/heating expenses with 2 closed units & 4 zero-mill units (§2.3.2)."""
    apts = _evdoxou_26_apartments()
    periods = _evdoxou_26_occupancy_periods(closed_ids={6, 8}, explicit_vacant_ids={6, 8})
    occ = resolve_apartment_occupancy(apts, periods, year=2025, month=11)

    heating_profile = AllocationProfileRecord(
        id=2,
        organization_id=1,
        building_id=1,
        name="Πετρέλαιο / Θέρμανση",
        code="heating",
        allocation_method="per_mill",
        closed_unit_owner_pct=Decimal("30.0000"),
        shares=tuple(
            AllocationProfileShareRecord(
                apartment_id=apt_id,
                share_value=Decimal(share),
            )
            for apt_id, share in enumerate(
                ("10", "0", "0", "14", "14", "14", "14", "17", "17", "0", "0"),
                start=1,
            )
        ),
    )

    # P_closed = 14 + 17 = 31%, P_open = 69%
    res = allocate_expense(Decimal("333.33"), apts, occ, profile=heating_profile)
    by_apt = res.by_apartment()

    # Exact cent reconciliation even with repeating decimals (31/69)
    assert res.total_allocated == Decimal("333.33")
    assert sum(line.total_charge for line in res.lines) == Decimal("333.33")
    assert res.total_tenant_charge + res.total_owner_charge == Decimal("333.33")

    # Zero-mill units (Γκαράζ 1, Γκαράζ 2, 4ος, Γκαρσονιέρα) must receive 0.00
    for zero_id in (2, 3, 10, 11):
        assert by_apt[zero_id].effective_share_pct == Decimal("0.0000")
        assert by_apt[zero_id].total_charge == Decimal("0.00")
        assert by_apt[zero_id].tenant_charge == Decimal("0.00")
        assert by_apt[zero_id].owner_charge == Decimal("0.00")

    # Closed units: 2ος εξ -> 0.30 * 14 = 4.20%, 3ος εξ -> 0.30 * 17 = 5.10%
    assert by_apt[6].effective_share_pct == Decimal("4.2000")
    assert by_apt[6].tenant_charge == Decimal("0.00")
    assert by_apt[6].owner_charge == Decimal("14.00")

    assert by_apt[8].effective_share_pct == Decimal("5.1000")
    assert by_apt[8].tenant_charge == Decimal("0.00")
    assert by_apt[8].owner_charge == Decimal("17.00")


def test_allocate_profile_explicit_shares_and_custom_closed_pct() -> None:
    apts = [
        ApartmentRecord(id=1, organization_id=1, building_id=1, name="A"),
        ApartmentRecord(id=2, organization_id=1, building_id=1, name="B"),
    ]
    periods = [
        ApartmentOccupancyPeriodRecord(
            id=1, organization_id=1, building_id=1, apartment_id=1,
            status="occupied", valid_from=date(2025, 1, 1), occupant_display_name="T1",
        ),
        ApartmentOccupancyPeriodRecord(
            id=2, organization_id=1, building_id=1, apartment_id=2,
            status="vacant", valid_from=date(2025, 1, 1),
        ),
    ]
    occ = resolve_apartment_occupancy(apts, periods, year=2025, month=5)
    profile = AllocationProfileRecord(
        id=9,
        organization_id=1,
        building_id=1,
        name="Custom 50/50",
        code="custom",
        allocation_method="per_mill",
        closed_unit_owner_pct=Decimal("50.0000"),
        shares=(
            AllocationProfileShareRecord(apartment_id=1, share_value=Decimal("60")),
            AllocationProfileShareRecord(apartment_id=2, share_value=Decimal("40")),
        ),
    )

    # Apt 2 closed (40): owner keeps 50% = 20, open apt 1 gets 60 + 20 = 80
    res = allocate_expense(Decimal("200.00"), apts, occ, profile=profile)
    by_apt = res.by_apartment()
    assert by_apt[1].tenant_charge == Decimal("160.00")
    assert by_apt[2].owner_charge == Decimal("40.00")


def test_allocate_all_closed_units_no_division_by_zero() -> None:
    apts = [
        ApartmentRecord(id=1, organization_id=1, building_id=1, name="A"),
        ApartmentRecord(id=2, organization_id=1, building_id=1, name="B"),
    ]
    occ = resolve_apartment_occupancy(apts, [], year=2025, month=5)
    profile = AllocationProfileRecord(
        id=1,
        organization_id=1,
        building_id=1,
        name="Closed",
        shares=(
            AllocationProfileShareRecord(apartment_id=1, share_value=Decimal("40")),
            AllocationProfileShareRecord(apartment_id=2, share_value=Decimal("60")),
        ),
    )
    res = allocate_expense(Decimal("100.00"), apts, occ, profile=profile)
    by_apt = res.by_apartment()

    assert res.closed_unit_rule_applied is False
    assert res.total_tenant_charge == Decimal("0.00")
    assert res.total_owner_charge == Decimal("100.00")
    assert by_apt[1].owner_charge == Decimal("40.00")
    assert by_apt[2].owner_charge == Decimal("60.00")


def test_allocate_per_occupant_per_sqm_per_sqft_and_equal() -> None:
    apts = [
        ApartmentRecord(
            id=1,
            organization_id=1,
            building_id=1,
            name="A1",
            sqm=Decimal("50"),
            occupant_count=1,
            property_identifiers={"sqft": "500"},
        ),
        ApartmentRecord(
            id=2,
            organization_id=1,
            building_id=1,
            name="A2",
            sqm=Decimal("100"),
            occupant_count=3,
            property_identifiers={"sqft": "1500"},
        ),
        ApartmentRecord(
            id=3,
            organization_id=1,
            building_id=1,
            name="A3",
            sqm=Decimal("50"),
            occupant_count=2,
        ),
    ]
    periods = [
        ApartmentOccupancyPeriodRecord(
            id=1, organization_id=1, building_id=1, apartment_id=1,
            status="occupied", valid_from=date(2025, 1, 1), occupant_display_name="T1",
        ),
        ApartmentOccupancyPeriodRecord(
            id=2, organization_id=1, building_id=1, apartment_id=2,
            status="occupied", valid_from=date(2025, 1, 1), occupant_display_name="T2",
        ),
        # A3 is closed (no active period)
    ]
    occ = resolve_apartment_occupancy(apts, periods, year=2025, month=5)

    # per_occupant: A3 is closed -> 0 occupants; A1=1, A2=3 -> 25% / 75%
    r_occ = allocate_expense(Decimal("100.00"), apts, occ, allocation_method="per_occupant")
    assert r_occ.by_apartment()[1].tenant_charge == Decimal("25.00")
    assert r_occ.by_apartment()[2].tenant_charge == Decimal("75.00")
    assert r_occ.by_apartment()[3].total_charge == Decimal("0.00")

    # per_sqm: 50 / 100 / 50 -> 25% / 50% / 25% (A3 closed -> owner_charge)
    r_sqm = allocate_expense(Decimal("200.00"), apts, occ, allocation_method="per_sqm")
    assert r_sqm.by_apartment()[1].tenant_charge == Decimal("50.00")
    assert r_sqm.by_apartment()[2].tenant_charge == Decimal("100.00")
    assert r_sqm.by_apartment()[3].owner_charge == Decimal("50.00")

    # per_sqft: A1=500, A2=1500, A3=50*10.7639104167 -> reconciles exactly
    r_sqft = allocate_expense(Decimal("250.00"), apts, occ, allocation_method="per_sqft")
    assert r_sqft.total_allocated == Decimal("250.00")
    assert r_sqft.by_apartment()[2].total_charge > r_sqft.by_apartment()[1].total_charge

    # equal: 100 / 3 -> 33.34, 33.33, 33.33
    r_eq = allocate_expense(Decimal("100.00"), apts, occ, allocation_method="equal")
    assert r_eq.total_allocated == Decimal("100.00")
    assert [line.total_charge for line in r_eq.lines] == [
        Decimal("33.34"),
        Decimal("33.33"),
        Decimal("33.33"),
    ]
    assert r_eq.by_apartment()[3].owner_charge == Decimal("33.33")


def test_allocate_credit_and_zero_amount() -> None:
    apts = [
        ApartmentRecord(id=1, organization_id=1, building_id=1, name="A"),
        ApartmentRecord(id=2, organization_id=1, building_id=1, name="B"),
    ]
    periods = [
        ApartmentOccupancyPeriodRecord(
            id=1, organization_id=1, building_id=1, apartment_id=1,
            status="occupied", valid_from=date(2025, 1, 1), occupant_display_name="T1",
        ),
        ApartmentOccupancyPeriodRecord(
            id=2, organization_id=1, building_id=1, apartment_id=2,
            status="occupied", valid_from=date(2025, 1, 1), occupant_display_name="T2",
        ),
    ]
    occ = resolve_apartment_occupancy(apts, periods, year=2025, month=5)
    profile = AllocationProfileRecord(
        id=1,
        organization_id=1,
        building_id=1,
        name="50/50",
        shares=(
            AllocationProfileShareRecord(apartment_id=1, share_value=Decimal("50")),
            AllocationProfileShareRecord(apartment_id=2, share_value=Decimal("50")),
        ),
    )

    r_neg = allocate_expense(Decimal("-10.01"), apts, occ, profile=profile)
    assert r_neg.total_allocated == Decimal("-10.01")
    assert r_neg.by_apartment()[1].tenant_charge == Decimal("-5.01")
    assert r_neg.by_apartment()[2].tenant_charge == Decimal("-5.00")

    r_zero = allocate_expense(Decimal("0.00"), apts, occ, profile=profile)
    assert r_zero.total_allocated == Decimal("0.00")
    assert all(line.total_charge == Decimal("0.00") for line in r_zero.lines)


def test_allocate_expense_validation_errors() -> None:
    apt = ApartmentRecord(id=1, organization_id=1, building_id=1, name="A")
    occ = resolve_apartment_occupancy([apt], [], year=2025, month=5)

    with pytest.raises(EngineValidationError):
        allocate_expense(Decimal("100"), [], occ)

    with pytest.raises(EngineValidationError):
        allocate_expense(Decimal("100"), [apt], {})

    with pytest.raises(EngineValidationError):
        allocate_expense(Decimal("100"), [apt], occ, allocation_method="invalid_method")

    with pytest.raises(EngineValidationError):
        allocate_expense(Decimal("100"), [apt], occ, closed_unit_owner_pct=Decimal("120"))

    with pytest.raises(EngineValidationError, match="explicit allocation profile"):
        allocate_expense(Decimal("100"), [apt], occ, allocation_method="per_mill")

    empty_custom = AllocationProfileRecord(
        id=1, organization_id=1, building_id=1, name="Empty", code="custom", shares=()
    )
    with pytest.raises(EngineValidationError):
        allocate_expense(Decimal("100"), [apt], occ, profile=empty_custom)

    missing_share = AllocationProfileRecord(
        id=2,
        organization_id=1,
        building_id=1,
        name="Missing apartment",
        shares=(
            AllocationProfileShareRecord(
                apartment_id=2,
                share_value=Decimal("100"),
            ),
        ),
    )
    with pytest.raises(EngineValidationError, match="missing a share for active apartment 1"):
        allocate_expense(Decimal("100"), [apt], occ, profile=missing_share)


# ---------------------------------------------------------------------------
# 3. Metered utility submeter allocation (gas, water, electricity, heating - §2.7)
# ---------------------------------------------------------------------------


def test_allocate_metered_utility_enanti_and_ekkatharistikos_sequence() -> None:
    """Verify §2.7 rules: Έναντι uses k-1, Εκκαθαριστικός uses last Εκκαθαριστικός (or k=0)."""
    readings = [
        # k=0: Baseline reference
        MeteredUtilityReading(
            bill_date=date(2025, 11, 1),
            bill_type="Έναντι",
            amount=Decimal("0.00"),
            readings_by_unit={"4ος": Decimal("100"), "5ος": Decimal("200")},
            reading_id="R0",
        ),
        # k=1: Έναντι -> delta vs k=0: 4ος=20, 5ος=60 (25% / 75%)
        MeteredUtilityReading(
            bill_date=date(2025, 12, 1),
            bill_type="Έναντι",
            amount=Decimal("100.00"),
            readings_by_unit={"4ος": Decimal("120"), "5ος": Decimal("260")},
            reading_id="R1",
        ),
        # k=2: Έναντι -> delta vs k=1: 4ος=30, 5ος=30 (50% / 50%) on 100.01 -> 50.01 / 50.00
        MeteredUtilityReading(
            bill_date=date(2026, 1, 1),
            bill_type="Έναντι",
            amount=Decimal("100.01"),
            readings_by_unit={"4ος": Decimal("150"), "5ος": Decimal("290")},
            reading_id="R2",
        ),
        # k=3: First Εκκαθαριστικός -> delta vs k=0: 4ος=100, 5ος=100 (50% / 50%)
        MeteredUtilityReading(
            bill_date=date(2026, 2, 1),
            bill_type="Εκκαθαριστικός",
            amount=Decimal("240.00"),
            readings_by_unit={"4ος": Decimal("200"), "5ος": Decimal("300")},
            reading_id="R3",
        ),
        # k=4: Έναντι -> delta vs k=3: 4ος=10, 5ος=40 (20% / 80%)
        MeteredUtilityReading(
            bill_date=date(2026, 3, 1),
            bill_type="estimate",
            amount=Decimal("50.00"),
            readings_by_unit={"4ος": Decimal("210"), "5ος": Decimal("340")},
            reading_id="R4",
        ),
        # k=5: Second Εκκαθαριστικός -> delta vs k=3 (NOT k=0): 4ος=50, 5ος=150 (25% / 75%)
        MeteredUtilityReading(
            bill_date=date(2026, 4, 1),
            bill_type="settlement",
            amount=Decimal("200.00"),
            readings_by_unit={"4ος": Decimal("250"), "5ος": Decimal("450")},
            reading_id="R5",
        ),
    ]

    # Pass unsorted to verify chronological ordering
    unsorted = [readings[3], readings[0], readings[5], readings[1], readings[4], readings[2]]
    results = allocate_metered_utility(unsorted)

    assert [r.reading_id for r in results] == ["R0", "R1", "R2", "R3", "R4", "R5"]

    # R0 baseline
    assert results[0].reference_bill_date is None
    assert results[0].total_delta == Decimal("0")
    assert results[0].charges_by_unit == {"4ος": Decimal("0.00"), "5ος": Decimal("0.00")}

    # R1 Έναντι vs R0
    assert results[1].reference_bill_date == date(2025, 11, 1)
    assert results[1].deltas_by_unit == {"4ος": Decimal("20"), "5ος": Decimal("60")}
    assert results[1].shares_pct_by_unit == {"4ος": Decimal("25.0000"), "5ος": Decimal("75.0000")}
    assert results[1].charges_by_unit == {"4ος": Decimal("25.00"), "5ος": Decimal("75.00")}

    # R2 Έναντι vs R1 (exact cent reconciliation on 100.01)
    assert results[2].reference_bill_date == date(2025, 12, 1)
    assert sum(results[2].charges_by_unit.values()) == Decimal("100.01")
    assert results[2].charges_by_unit == {"4ος": Decimal("50.01"), "5ος": Decimal("50.00")}

    # R3 Εκκαθαριστικός vs R0
    assert results[3].reference_bill_date == date(2025, 11, 1)
    assert results[3].deltas_by_unit == {"4ος": Decimal("100"), "5ος": Decimal("100")}
    assert results[3].charges_by_unit == {"4ος": Decimal("120.00"), "5ος": Decimal("120.00")}

    # R4 Έναντι vs R3
    assert results[4].reference_bill_date == date(2026, 2, 1)
    assert results[4].deltas_by_unit == {"4ος": Decimal("10"), "5ος": Decimal("40")}
    assert results[4].charges_by_unit == {"4ος": Decimal("10.00"), "5ος": Decimal("40.00")}

    # R5 Εκκαθαριστικός vs R3
    assert results[5].reference_bill_date == date(2026, 2, 1)
    assert results[5].deltas_by_unit == {"4ος": Decimal("50"), "5ος": Decimal("150")}
    assert results[5].charges_by_unit == {"4ος": Decimal("50.00"), "5ος": Decimal("150.00")}


def test_allocate_metered_utility_meter_replacement_from_zero_and_settlement() -> None:
    """Broken meter replaced with a new one starting from 0 (and non-zero initial) works across Έναντι & Εκκαθαριστικός."""
    readings = [
        # k=0: Baseline
        MeteredUtilityReading(
            bill_date=date(2025, 11, 1),
            bill_type="Έναντι",
            amount=Decimal("0.00"),
            readings_by_unit={"4ος": Decimal("100"), "5ος": Decimal("200")},
        ),
        # k=1: Έναντι -> 4ος +20, 5ος +40
        MeteredUtilityReading(
            bill_date=date(2025, 12, 1),
            bill_type="Έναντι",
            amount=Decimal("60.00"),
            readings_by_unit={"4ος": Decimal("120"), "5ος": Decimal("240")},
        ),
        # k=2: 4ος meter broke at 150 (+30 on old meter), new meter started at 0 and now reads 10 (+10) -> total 40!
        #      5ος normal: 280 - 240 = 40 -> 50% / 50%
        MeteredUtilityReading(
            bill_date=date(2026, 1, 1),
            bill_type="Έναντι",
            amount=Decimal("80.00"),
            readings_by_unit={"4ος": Decimal("10"), "5ος": Decimal("280")},
            replacements_by_unit={"4ος": MeterReplacement(old_final_reading=Decimal("150"))},
        ),
        # k=3: Εκκαθαριστικός vs k=0 -> 4ος total = 20 + 40 + (25 - 10) = 75; 5ος = 325 - 200 = 125
        MeteredUtilityReading(
            bill_date=date(2026, 2, 1),
            bill_type="Εκκαθαριστικός",
            amount=Decimal("200.00"),
            readings_by_unit={"4ος": Decimal("25"), "5ος": Decimal("325")},
        ),
        # k=4: 5ος meter replaced without extra old_final (defaults to 325), new meter starts at 5 and reads 25 (+20)
        MeteredUtilityReading(
            bill_date=date(2026, 3, 1),
            bill_type="Έναντι",
            amount=Decimal("60.00"),
            readings_by_unit={"4ος": Decimal("65"), "5ος": Decimal("25")},
            replacements_by_unit={"5ος": MeterReplacement(new_initial_reading=Decimal("5"))},
        ),
    ]

    results = allocate_metered_utility(readings)

    # k=2: replacement step
    assert results[2].replaced_units == ("4ος",)
    assert results[2].deltas_by_unit == {"4ος": Decimal("40"), "5ος": Decimal("40")}
    assert results[2].charges_by_unit == {"4ος": Decimal("40.00"), "5ος": Decimal("40.00")}

    # k=3: Εκκαθαριστικός bridges the replacement seamlessly
    assert results[3].reference_bill_date == date(2025, 11, 1)
    assert results[3].deltas_by_unit == {"4ος": Decimal("75"), "5ος": Decimal("125")}
    assert results[3].charges_by_unit == {"4ος": Decimal("75.00"), "5ος": Decimal("125.00")}

    # k=4: 4ος=40, 5ος=20
    assert results[4].replaced_units == ("5ος",)
    assert results[4].deltas_by_unit == {"4ος": Decimal("40"), "5ος": Decimal("20")}
    assert results[4].charges_by_unit == {"4ος": Decimal("40.00"), "5ος": Decimal("20.00")}


def test_allocate_metered_utility_zero_consumption_modes_and_errors() -> None:
    assert allocate_metered_utility([]) == ()

    flat = [
        MeteredUtilityReading(date(2025, 6, 1), "Έναντι", Decimal("0.00"), {"4ος": Decimal("50"), "5ος": Decimal("50")}),
        MeteredUtilityReading(date(2025, 7, 1), "Έναντι", Decimal("20.00"), {"4ος": Decimal("50"), "5ος": Decimal("50")}),
    ]
    r_zero = allocate_metered_utility(flat, zero_consumption_fallback="zero")
    assert r_zero[1].charges_by_unit == {"4ος": Decimal("0.00"), "5ος": Decimal("0.00")}

    r_eq = allocate_metered_utility(flat, zero_consumption_fallback="equal")
    assert r_eq[1].charges_by_unit == {"4ος": Decimal("10.00"), "5ος": Decimal("10.00")}

    with pytest.raises(EngineValidationError):
        allocate_metered_utility(flat, zero_consumption_fallback="error")

    # Backwards meter reading without replacement -> error
    backwards = [
        MeteredUtilityReading(date(2025, 6, 1), "Έναντι", Decimal("0.00"), {"4ος": Decimal("50"), "5ος": Decimal("50")}),
        MeteredUtilityReading(date(2025, 7, 1), "Έναντι", Decimal("20.00"), {"4ος": Decimal("45"), "5ος": Decimal("55")}),
    ]
    with pytest.raises(EngineValidationError):
        allocate_metered_utility(backwards)

    # Replacement validation errors
    with pytest.raises(EngineValidationError):
        allocate_metered_utility([
            MeteredUtilityReading(
                date(2025, 6, 1), "Έναντι", Decimal("0.00"), {"4ος": Decimal("50")},
                replacements_by_unit={"4ος": MeterReplacement()},
            )
        ])

    with pytest.raises(EngineValidationError):
        allocate_metered_utility([
            MeteredUtilityReading(date(2025, 6, 1), "Έναντι", Decimal("0.00"), {"4ος": Decimal("50")}),
            MeteredUtilityReading(
                date(2025, 7, 1), "Έναντι", Decimal("20.00"), {"4ος": Decimal("10")},
                replacements_by_unit={"4ος": MeterReplacement(old_final_reading=Decimal("40"))},  # < 50
            ),
        ])

    with pytest.raises(EngineValidationError):
        allocate_metered_utility([
            MeteredUtilityReading(date(2025, 6, 1), "Έναντι", Decimal("0.00"), {"4ος": Decimal("50")}),
            MeteredUtilityReading(
                date(2025, 7, 1), "Έναντι", Decimal("20.00"), {"4ος": Decimal("5")},
                replacements_by_unit={"4ος": MeterReplacement(new_initial_reading=Decimal("10"))},  # cur < init
            ),
        ])

    # Mismatched unit keys -> error
    mismatch = [
        MeteredUtilityReading(date(2025, 6, 1), "Έναντι", Decimal("0.00"), {"4ος": Decimal("50"), "5ος": Decimal("50")}),
        MeteredUtilityReading(date(2025, 7, 1), "Έναντι", Decimal("20.00"), {"4ος": Decimal("60")}),
    ]
    with pytest.raises(EngineValidationError):
        allocate_metered_utility(mismatch)

    # Unknown bill_type -> error
    bad_type = [
        MeteredUtilityReading(date(2025, 6, 1), "ΑΓΝΩΣΤΟ", Decimal("0.00"), {"4ος": Decimal("50")}),
    ]
    with pytest.raises(EngineValidationError):
        allocate_metered_utility(bad_type)


def test_allocate_metered_utility_rollover_9998_to_5_and_combined_replacement() -> None:
    """Verify wrap-around rollover: limit - previous + current (9998 -> 5 with limit 10000 = 7)."""
    readings = [
        MeteredUtilityReading(
            bill_date=date(2025, 11, 1),
            bill_type="Αρχική",
            amount=Decimal("0.00"),
            readings_by_unit={"A": Decimal("9990"), "B": Decimal("100")},
        ),
        # A: 9998 - 9990 = 8, B: 108 - 100 = 8
        MeteredUtilityReading(
            bill_date=date(2025, 12, 1),
            bill_type="Έναντι",
            amount=Decimal("16.00"),
            readings_by_unit={"A": Decimal("9998"), "B": Decimal("108")},
        ),
        # A rolls over: 10000 - 9998 + 5 = 7, B: 121 - 108 = 13 -> total 20
        MeteredUtilityReading(
            bill_date=date(2026, 1, 1),
            bill_type="Έναντι",
            amount=Decimal("40.00"),
            readings_by_unit={"A": Decimal("5"), "B": Decimal("121")},
        ),
        # Settlement vs baseline (k=0): A total = 8 + 7 + (15 - 5) = 25, B = 146 - 100 = 46
        MeteredUtilityReading(
            bill_date=date(2026, 2, 1),
            bill_type="Εκκαθαριστικός",
            amount=Decimal("71.00"),
            readings_by_unit={"A": Decimal("15"), "B": Decimal("146")},
        ),
        # Jump near rollover limit and roll over a second time:
        # A: 9990 - 15 = 9975, B: 171 - 146 = 25
        MeteredUtilityReading(
            bill_date=date(2026, 3, 1),
            bill_type="Έναντι",
            amount=Decimal("100.00"),
            readings_by_unit={"A": Decimal("9990"), "B": Decimal("171")},
        ),
        # A rolls over a second time AND is replaced: old_final=2 (10000-9990+2=12), new_init=0, cur=5 (+5) -> 17
        # B: 188 - 171 = 17 -> 50% / 50%
        MeteredUtilityReading(
            bill_date=date(2026, 4, 1),
            bill_type="Εκκαθαριστικός",
            amount=Decimal("68.00"),
            readings_by_unit={"A": Decimal("5"), "B": Decimal("188")},
            replacements_by_unit={"A": MeterReplacement(old_final_reading=Decimal("2"))},
        ),
    ]

    results = allocate_metered_utility(
        readings,
        rollover_max_by_unit={"A": Decimal("10000"), "B": None},
    )

    assert results[0].normalized_bill_type == "initial"
    assert results[0].reference_bill_date is None

    # 9998 -> 5 with rollover_max=10000 yields delta=7
    assert results[2].rolled_over_units == ("A",)
    assert results[2].replaced_units == ()
    assert results[2].deltas_by_unit == {"A": Decimal("7"), "B": Decimal("13")}
    assert results[2].charges_by_unit == {"A": Decimal("14.00"), "B": Decimal("26.00")}

    # Settlement bridges the rollover cleanly against baseline (k=0)
    assert results[3].reference_bill_date == date(2025, 11, 1)
    assert results[3].rolled_over_units == ()
    assert results[3].deltas_by_unit == {"A": Decimal("25"), "B": Decimal("46")}
    assert results[3].charges_by_unit == {"A": Decimal("25.00"), "B": Decimal("46.00")}

    # Combined second rollover + replacement on settlement vs k=3 (A: 9975 + 17 = 9992, B: 42)
    assert results[5].reference_bill_date == date(2026, 2, 1)
    assert results[5].rolled_over_units == ("A",)
    assert results[5].replaced_units == ("A",)
    assert results[5].deltas_by_unit == {"A": Decimal("9992"), "B": Decimal("42")}
    assert sum(results[5].charges_by_unit.values()) == Decimal("68.00")

    # Simple 9998 -> 5 check without prior estimate
    simple = allocate_metered_utility(
        [
            MeteredUtilityReading(date(2026, 1, 1), "initial", Decimal("0"), {"M": Decimal("9998")}),
            MeteredUtilityReading(date(2026, 2, 1), "estimate", Decimal("21.00"), {"M": Decimal("5")}),
        ],
        rollover_max_by_unit={"M": Decimal("10000")},
    )
    assert simple[1].deltas_by_unit == {"M": Decimal("7")}
    assert simple[1].charges_by_unit == {"M": Decimal("21.00")}
    assert simple[1].rolled_over_units == ("M",)


def test_allocate_metered_utility_missing_baseline_and_rollover_validation() -> None:
    """Missing baseline, non-initial baseline placement, backwards step before base selection, and bad limits fail."""
    # Missing baseline: first reading has non-zero amount (settlement or estimate)
    with pytest.raises(EngineValidationError, match="baseline reading"):
        allocate_metered_utility([
            MeteredUtilityReading(
                date(2026, 1, 18),
                "Εκκαθαριστικός",
                Decimal("132.45"),
                {"4ος": Decimal("114.90"), "Γκαρσονιέρα": Decimal("156.51")},
            )
        ])

    with pytest.raises(EngineValidationError, match="baseline reading"):
        allocate_metered_utility([
            MeteredUtilityReading(
                date(2026, 3, 13),
                "Έναντι",
                Decimal("28.17"),
                {"4ος": Decimal("149.30")},
            )
        ])

    # 'initial' is only allowed as the first chronological reading
    with pytest.raises(EngineValidationError, match="first chronological reading"):
        allocate_metered_utility([
            MeteredUtilityReading(date(2025, 11, 1), "initial", Decimal("0"), {"A": Decimal("10")}),
            MeteredUtilityReading(date(2025, 12, 1), "initial", Decimal("0"), {"A": Decimal("20")}),
        ])

    # Backwards step between estimate (150) and settlement (140) must fail even though 140 >= baseline (100)
    with pytest.raises(EngineValidationError, match="Negative consumption delta"):
        allocate_metered_utility([
            MeteredUtilityReading(date(2025, 11, 1), "initial", Decimal("0"), {"A": Decimal("100")}),
            MeteredUtilityReading(date(2025, 12, 1), "Έναντι", Decimal("50.00"), {"A": Decimal("150")}),
            MeteredUtilityReading(date(2026, 1, 1), "Εκκαθαριστικός", Decimal("40.00"), {"A": Decimal("140")}),
        ])

    # Invalid rollover_max_by_unit values / keys / out-of-range readings
    base_seq = [
        MeteredUtilityReading(date(2025, 11, 1), "initial", Decimal("0"), {"A": Decimal("100")}),
        MeteredUtilityReading(date(2025, 12, 1), "estimate", Decimal("10.00"), {"A": Decimal("110")}),
    ]
    with pytest.raises(EngineValidationError, match="unknown units"):
        allocate_metered_utility(base_seq, rollover_max_by_unit={"UNKNOWN": Decimal("10000")})

    with pytest.raises(EngineValidationError, match="must be positive"):
        allocate_metered_utility(base_seq, rollover_max_by_unit={"A": Decimal("0")})

    with pytest.raises(EngineValidationError, match="exceeds rollover_max"):
        allocate_metered_utility(
            [
                MeteredUtilityReading(date(2025, 11, 1), "initial", Decimal("0"), {"A": Decimal("100")}),
                MeteredUtilityReading(date(2025, 12, 1), "estimate", Decimal("10.00"), {"A": Decimal("10001")}),
            ],
            rollover_max_by_unit={"A": Decimal("10000")},
        )

    with pytest.raises(EngineValidationError, match="old_final_reading .* exceeds rollover_max"):
        allocate_metered_utility(
            [
                MeteredUtilityReading(date(2025, 11, 1), "initial", Decimal("0"), {"A": Decimal("9990")}),
                MeteredUtilityReading(
                    date(2025, 12, 1),
                    "estimate",
                    Decimal("10.00"),
                    {"A": Decimal("5")},
                    replacements_by_unit={"A": MeterReplacement(old_final_reading=Decimal("10001"))},
                ),
            ],
            rollover_max_by_unit={"A": Decimal("10000")},
        )


def test_allocate_metered_utility_finance_manual_six_bills_and_currency_scale() -> None:
    """Reproduce all six gas bill amounts & totals from docs/FINANCE_MANUAL.md §3 (506.70 = 184.14 + 322.56).

    18/01 and 18/03 use the exact readings stated in §3 (114.90/156.51 and 231.09/383.66).
    The remaining rows use consistent readings matching the manual ratios, including
    September readings identical to June (referencing the March settlement baseline).
    """
    readings = [
        MeteredUtilityReading(
            date(2025, 11, 1), "Αρχική", Decimal("0.00"),
            {"4ος": Decimal("0"), "Γκαρσονιέρα": Decimal("0")},
        ),
        MeteredUtilityReading(
            date(2026, 1, 18), "Εκκαθαριστικός", Decimal("132.45"),
            {"4ος": Decimal("114.90"), "Γκαρσονιέρα": Decimal("156.51")},
        ),
        MeteredUtilityReading(
            date(2026, 3, 13), "Έναντι", Decimal("28.17"),
            {"4ος": Decimal("149.30"), "Γκαρσονιέρα": Decimal("222.11")},
        ),
        MeteredUtilityReading(
            date(2026, 3, 18), "Εκκαθαριστικός", Decimal("209.40"),
            {"4ος": Decimal("231.09"), "Γκαρσονιέρα": Decimal("383.66")},
        ),
        MeteredUtilityReading(
            date(2026, 6, 13), "Έναντι", Decimal("102.86"),
            {"4ος": Decimal("263.41"), "Γκαρσονιέρα": Decimal("451.34")},
        ),
        MeteredUtilityReading(
            date(2026, 9, 20), "Εκκαθαριστικός", Decimal("14.87"),
            {"4ος": Decimal("263.41"), "Γκαρσονιέρα": Decimal("451.34")},
        ),
        MeteredUtilityReading(
            date(2026, 11, 23), "Εκκαθαριστικός", Decimal("18.95"),
            {"4ος": Decimal("273.40"), "Γκαρσονιέρα": Decimal("461.35")},
        ),
    ]

    results = allocate_metered_utility(
        readings,
        zero_consumption_fallback="error",
        currency="EUR",
    )

    assert len(results) == 7
    assert results[0].charges_by_unit == {"4ος": Decimal("0.00"), "Γκαρσονιέρα": Decimal("0.00")}

    expected = [
        (date(2026, 1, 18), date(2025, 11, 1), Decimal("132.45"), Decimal("56.07"), Decimal("76.38")),
        (date(2026, 3, 13), date(2026, 1, 18), Decimal("28.17"), Decimal("9.69"), Decimal("18.48")),
        (date(2026, 3, 18), date(2026, 1, 18), Decimal("209.40"), Decimal("70.86"), Decimal("138.54")),
        (date(2026, 6, 13), date(2026, 3, 18), Decimal("102.86"), Decimal("33.24"), Decimal("69.62")),
        (date(2026, 9, 20), date(2026, 3, 18), Decimal("14.87"), Decimal("4.81"), Decimal("10.06")),
        (date(2026, 11, 23), date(2026, 9, 20), Decimal("18.95"), Decimal("9.47"), Decimal("9.48")),
    ]
    for res, (bill_dt, ref_dt, total, fourth, studio) in zip(results[1:], expected):
        assert res.bill_date == bill_dt
        assert res.reference_bill_date == ref_dt
        assert res.amount == total
        assert res.charges_by_unit == {"4ος": fourth, "Γκαρσονιέρα": studio}

    # Exact §3 consumption deltas for 18/03 settlement
    assert results[3].deltas_by_unit == {"4ος": Decimal("116.19"), "Γκαρσονιέρα": Decimal("227.15")}
    assert results[3].total_delta == Decimal("343.34")

    # Exact totals across the six bills
    assert sum(r.amount for r in results[1:]) == Decimal("506.70")
    assert sum(r.charges_by_unit["4ος"] for r in results[1:]) == Decimal("184.14")
    assert sum(r.charges_by_unit["Γκαρσονιέρα"] for r in results[1:]) == Decimal("322.56")

    # Non-2-decimal ISO 4217 currency precision (JPY = 0 decimals, BHD = 3 decimals)
    jpy_res = allocate_metered_utility(
        [
            MeteredUtilityReading(date(2026, 1, 1), "initial", Decimal("0"), {"A": Decimal("0"), "B": Decimal("0")}),
            MeteredUtilityReading(date(2026, 2, 1), "estimate", Decimal("100"), {"A": Decimal("1"), "B": Decimal("2")}),
        ],
        currency="JPY",
    )
    assert jpy_res[0].charges_by_unit == {"A": Decimal("0"), "B": Decimal("0")}
    assert jpy_res[1].charges_by_unit == {"A": Decimal("33"), "B": Decimal("67")}

    bhd_res = allocate_metered_utility(
        [
            MeteredUtilityReading(date(2026, 1, 1), "initial", Decimal("0"), {"A": Decimal("0"), "B": Decimal("0")}),
            MeteredUtilityReading(date(2026, 2, 1), "estimate", Decimal("1.000"), {"A": Decimal("1"), "B": Decimal("2")}),
        ],
        currency="BHD",
    )
    assert bhd_res[1].charges_by_unit == {"A": Decimal("0.333"), "B": Decimal("0.667")}


# ---------------------------------------------------------------------------
# 4. Purity check (zero framework / DB imports)
# ---------------------------------------------------------------------------


def test_allocation_engine_has_zero_framework_imports() -> None:
    forbidden = ("sqlalchemy", "fastapi", "app.repositories", "app.iam", "app.db")
    src = Path("app/engines/allocation_engine.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(forbidden), f"Forbidden import: {alias.name}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(forbidden), f"Forbidden import: {node.module}"
