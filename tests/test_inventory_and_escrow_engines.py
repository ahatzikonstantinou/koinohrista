"""Unit tests for inventory_settlement_engine.py and escrow_deposit_engine.py."""

from __future__ import annotations

import ast
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from app.countries.registry import CountryRegistry
from app.domain.building import (
    ApartmentOccupancyPeriodRecord,
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilPurchaseAllocationRecord,
    OilPurchaseRecord,
)
from app.engines import (
    DEFAULT_OIL_CM_TO_LITERS,
    BuildingSiloDebtItem,
    DepositDeduction,
    EngineValidationError,
    LeaseDepositAccountRecord,
    ModuleDisabledError,
    OilAdvanceRecord,
    ReserveFundEntry,
    apply_unused_oil_advances,
    calculate_deposit_interest,
    calculate_move_in_oil_settlement,
    calculate_move_in_oil_settlement_plan,
    calculate_move_out_oil_settlement,
    calculate_move_out_oil_settlement_plan,
    calculate_oil_purchase_fields,
    calculate_reserve_fund_balance,
    convert_tank_cm_to_liters,
    evaluate_deposit_compliance,
    plan_oil_settlement_payers_and_offsets,
    preview_oil_purchase_allocation,
    require_oil_tank_enabled,
    settle_deposit_return,
    valuate_oil_inventory,
    valuate_oil_layers_for_tenant,
)
from app.engines.escrow_deposit_engine import DepositRentClaim


def _make_building(
    *,
    has_oil_tank: bool = True,
    includes_utilities: bool = True,
    oil_cm_to_liters: Decimal | None = None,
    length_cm: Decimal | None = None,
    width_cm: Decimal | None = None,
    height_cm: Decimal | None = None,
) -> BuildingRecord:
    return BuildingRecord(
        id=1,
        organization_id=1,
        name="Ευδόξου 26",
        country_code="GR",
        includes_utilities=includes_utilities,
        module_overrides={"has_oil_tank": has_oil_tank},
        oil_cm_to_liters=oil_cm_to_liters,
        oil_tank_length_cm=length_cm,
        oil_tank_width_cm=width_cm,
        oil_tank_height_cm=height_cm,
    )


def _make_sample_occupancy() -> tuple[list[ApartmentRecord], list[ApartmentOccupancyPeriodRecord]]:
    apartments = [
        ApartmentRecord(id=1, organization_id=1, building_id=1, name="Ισόγειο"),
        ApartmentRecord(id=2, organization_id=1, building_id=1, name="1ος"),
        ApartmentRecord(id=3, organization_id=1, building_id=1, name="2ος"),
    ]
    occupancy = [
        ApartmentOccupancyPeriodRecord(
            organization_id=1, building_id=1, apartment_id=apt_id, valid_from=date(2025, 1, 1),
        )
        for apt_id in (1, 2)
    ]
    return apartments, occupancy


# ---------------------------------------------------------------------------
# 1. Oil Tank Guard (`has_oil_tank` -> ModuleDisabledError HTTP 400)
# ---------------------------------------------------------------------------


def test_has_oil_tank_guard_raises_http_400_for_disabled_building_and_config() -> None:
    disabled_building = _make_building(has_oil_tank=False)
    disabled_config = CountryRegistry.resolve("GR", building_overrides={"has_oil_tank": False})

    with pytest.raises(ModuleDisabledError) as exc_b:
        require_oil_tank_enabled(building=disabled_building)
    assert exc_b.value.http_status == 400

    with pytest.raises(ModuleDisabledError) as exc_c:
        convert_tank_cm_to_liters(Decimal("40"), config=disabled_config)
    assert exc_c.value.http_status == 400

    apartments, occupancy = _make_sample_occupancy()
    with pytest.raises(ModuleDisabledError) as exc_p:
        preview_oil_purchase_allocation(
            apartments,
            occupancy,
            year=2025,
            month=11,
            liters=Decimal("1000"),
            price_per_liter=Decimal("1.25"),
            building=disabled_building,
        )
    assert exc_p.value.http_status == 400

    with pytest.raises(ModuleDisabledError):
        calculate_move_in_oil_settlement(
            apartment_id=3,
            share_pct=Decimal("17"),
            level_cm=Decimal("30"),
            unit_price=Decimal("1.20"),
            config=disabled_config,
        )


# ---------------------------------------------------------------------------
# 2. Bidirectional Oil Purchase Calculation & What-If Preview
# ---------------------------------------------------------------------------


def test_bidirectional_oil_purchase_calculation_all_three_directions() -> None:
    # liters + price -> total
    r1 = calculate_oil_purchase_fields(liters=Decimal("1000"), price_per_liter=Decimal("1.245"))
    assert r1.computed_field == "total_cost"
    assert r1.total_cost == Decimal("1245.00")
    assert r1.liters == Decimal("1000.00")
    assert r1.price_per_liter == Decimal("1.2450")

    # liters + total -> price
    r2 = calculate_oil_purchase_fields(liters=Decimal("800"), total_cost=Decimal("1000"))
    assert r2.computed_field == "price_per_liter"
    assert r2.price_per_liter == Decimal("1.2500")

    # price + total -> liters
    r3 = calculate_oil_purchase_fields(price_per_liter=Decimal("1.25"), total_cost=Decimal("1000"))
    assert r3.computed_field == "liters"
    assert r3.liters == Decimal("800.00")

    # all 3 consistent
    r4 = calculate_oil_purchase_fields(
        liters=Decimal("800"), price_per_liter=Decimal("1.25"), total_cost=Decimal("1000")
    )
    assert r4.computed_field == "none"

    # inconsistent 3 values rejected
    with pytest.raises(EngineValidationError):
        calculate_oil_purchase_fields(
            liters=Decimal("800"), price_per_liter=Decimal("1.25"), total_cost=Decimal("900")
        )

    # fewer than 2 values or non-positive rejected
    with pytest.raises(EngineValidationError):
        calculate_oil_purchase_fields(liters=Decimal("800"))
    with pytest.raises(EngineValidationError):
        calculate_oil_purchase_fields(liters=Decimal("0"), price_per_liter=Decimal("1.25"))


def test_what_if_oil_purchase_preview_with_30_70_and_manual_overrides() -> None:
    apartments, occupancy = _make_sample_occupancy()
    building = _make_building(has_oil_tank=True)
    profile = AllocationProfileRecord(
        id=1,
        organization_id=1,
        building_id=1,
        name="Πετρέλαιο / Θέρμανση",
        code="heating",
        allocation_method="per_mill",
        closed_unit_owner_pct=Decimal("30.0000"),
        shares=(
            AllocationProfileShareRecord(apartment_id=1, share_value=Decimal("20")),
            AllocationProfileShareRecord(apartment_id=2, share_value=Decimal("30")),
            AllocationProfileShareRecord(apartment_id=3, share_value=Decimal("50")),
        ),
    )

    # Standard 30%/70% closed-unit rule: Apt 3 (50 mills, closed) -> 15% owner, 35% redistributed to Apt 1 (20) & Apt 2 (30)
    # Apt 1 adjusted = 20 + 35 * (20/50) = 34%, Apt 2 adjusted = 30 + 35 * (30/50) = 51%, Apt 3 = 15%
    preview = preview_oil_purchase_allocation(
        apartments,
        occupancy,
        year=2025,
        month=11,
        liters=Decimal("1000"),
        total_cost=Decimal("1000.00"),
        building=building,
        profile=profile,
    )
    assert preview.is_what_if is True
    assert preview.used_manual_overrides is False
    assert preview.calculation.price_per_liter == Decimal("1.0000")
    by_apt = preview.allocation.by_apartment()
    assert by_apt[1].tenant_charge == Decimal("340.00")
    assert by_apt[2].tenant_charge == Decimal("510.00")
    assert by_apt[3].owner_charge == Decimal("150.00")
    assert by_apt[3].tenant_charge == Decimal("0.00")
    assert preview.allocation.total_allocated == Decimal("1000.00")

    # Manual share overrides
    manual_preview = preview_oil_purchase_allocation(
        apartments,
        occupancy,
        year=2025,
        month=11,
        liters=Decimal("500"),
        price_per_liter=Decimal("1.20"),
        building=building,
        manual_share_overrides={1: Decimal("50"), 2: Decimal("50"), 3: Decimal("0")},
    )
    assert manual_preview.used_manual_overrides is True
    assert manual_preview.calculation.total_cost == Decimal("600.00")
    m_by_apt = manual_preview.allocation.by_apartment()
    assert m_by_apt[1].tenant_charge == Decimal("300.00")
    assert m_by_apt[2].tenant_charge == Decimal("300.00")
    assert m_by_apt[3].total_charge == Decimal("0.00")


def test_what_if_oil_purchase_preview_requires_profile_or_manual_overrides() -> None:
    apartments, occupancy = _make_sample_occupancy()
    building = _make_building(has_oil_tank=True)

    with pytest.raises(EngineValidationError, match="allocation profile or explicit manual share overrides"):
        preview_oil_purchase_allocation(
            apartments,
            occupancy,
            year=2025,
            month=11,
            liters=Decimal("1000"),
            price_per_liter=Decimal("1.00"),
            building=building,
        )


# ---------------------------------------------------------------------------
# 3. Tank cm -> liters Conversion
# ---------------------------------------------------------------------------


def test_convert_tank_cm_to_liters_priority_and_height_validation() -> None:
    # Default 20 L/cm (§2.4.3)
    res_default = convert_tank_cm_to_liters(Decimal("45"))
    assert res_default.factor_source == "default"
    assert res_default.liters_per_cm == DEFAULT_OIL_CM_TO_LITERS
    assert res_default.liters == Decimal("900.00")

    # Rectangular dimensions: 200 cm * 125 cm / 1000 = 25 L/cm, height 100 cm -> 2500 L capacity
    b_dims = _make_building(length_cm=Decimal("200"), width_cm=Decimal("125"), height_cm=Decimal("100"))
    res_dims = convert_tank_cm_to_liters(Decimal("40"), building=b_dims)
    assert res_dims.factor_source == "tank_dimensions"
    assert res_dims.liters_per_cm == Decimal("25.0000")
    assert res_dims.liters == Decimal("1000.00")
    assert res_dims.capacity_liters == Decimal("2500.00")
    assert res_dims.fill_pct == Decimal("40.00")

    # Explicit building oil_cm_to_liters beats dimensions
    b_factor = _make_building(
        oil_cm_to_liters=Decimal("18.5"),
        length_cm=Decimal("200"),
        width_cm=Decimal("125"),
    )
    res_factor = convert_tank_cm_to_liters(Decimal("10"), building=b_factor)
    assert res_factor.factor_source == "building_factor"
    assert res_factor.liters == Decimal("185.00")

    # Override beats building factor
    res_override = convert_tank_cm_to_liters(
        Decimal("10"), building=b_factor, cm_to_liters_override=Decimal("22")
    )
    assert res_override.factor_source == "override"
    assert res_override.liters == Decimal("220.00")

    # Level exceeding tank height rejected
    with pytest.raises(EngineValidationError):
        convert_tank_cm_to_liters(Decimal("105"), building=b_dims)


# ---------------------------------------------------------------------------
# 4. FIFO & Weighted-Average Valuation + Independent Move-Out / Move-In
# ---------------------------------------------------------------------------


def test_oil_inventory_valuation_fifo_and_weighted_average() -> None:
    purchases = [
        OilPurchaseRecord(
            id=1,
            organization_id=1,
            building_id=1,
            purchase_date=date(2025, 11, 1),
            liters=Decimal("1000"),
            price_per_liter=Decimal("1.10"),
            total_cost=Decimal("1100.00"),
        ),
        OilPurchaseRecord(
            id=2,
            organization_id=1,
            building_id=1,
            purchase_date=date(2026, 1, 15),
            liters=Decimal("500"),
            price_per_liter=Decimal("1.40"),
            total_cost=Decimal("700.00"),
        ),
    ]

    # FIFO: 700 L remaining = 500 L @ 1.40 (700.00) + 200 L @ 1.10 (220.00) = 920.00
    fifo = valuate_oil_inventory(Decimal("700"), purchases, method="fifo")
    assert fifo.estimated_value == Decimal("920.00")
    assert fifo.effective_unit_price == Decimal("1.3143")
    assert fifo.reference_purchase_id == 2
    assert len(fifo.layers) == 2
    assert fifo.layers[0].purchase_id == 2
    assert fifo.layers[0].liters_used == Decimal("500.00")
    assert fifo.layers[1].purchase_id == 1
    assert fifo.layers[1].liters_used == Decimal("200.00")

    # Weighted-Average: total cost 1800 / 1500 L = 1.20 €/L -> 700 * 1.20 = 840.00
    wavg = valuate_oil_inventory(Decimal("700"), purchases, method="weighted_average")
    assert wavg.estimated_value == Decimal("840.00")
    assert wavg.effective_unit_price == Decimal("1.2000")

    # Exceeding total purchased liters in FIFO raises validation error
    with pytest.raises(EngineValidationError):
        valuate_oil_inventory(Decimal("2000"), purchases, method="fifo")


def test_independent_move_out_credit_and_move_in_charge_settlements() -> None:
    building = _make_building(has_oil_tank=True)
    # §2.4.3 example: 35 cm * 20 L/cm = 700 L * 1.20 €/L = 840.00 €; share 17% -> 142.80 €
    move_out = calculate_move_out_oil_settlement(
        apartment_id=8,
        lease_id=101,
        share_pct=Decimal("17"),
        level_cm=Decimal("35"),
        unit_price=Decimal("1.20"),
        building=building,
        measured_at=datetime(2026, 2, 28, 12, 0, tzinfo=timezone.utc),
    )
    assert move_out.settlement_type == "move_out"
    assert move_out.direction == "credit"
    assert move_out.remaining_liters == Decimal("700.00")
    assert move_out.tank_total_value == Decimal("840.00")
    assert move_out.credit_amount == Decimal("142.80")
    assert move_out.charge_amount == Decimal("0.00")

    # Independent move-in weeks later at a different level (25 cm = 500 L)
    move_in = calculate_move_in_oil_settlement(
        apartment_id=8,
        lease_id=102,
        share_pct=Decimal("17"),
        level_cm=Decimal("25"),
        unit_price=Decimal("1.20"),
        building=building,
        measured_at=datetime(2026, 3, 15, 10, 0, tzinfo=timezone.utc),
    )
    assert move_in.settlement_type == "move_in"
    assert move_in.direction == "charge"
    assert move_in.remaining_liters == Decimal("500.00")
    assert move_in.tank_total_value == Decimal("600.00")
    assert move_in.charge_amount == Decimal("102.00")
    assert move_in.credit_amount == Decimal("0.00")
    assert move_in.is_lump_sum is True


# ---------------------------------------------------------------------------
# 5. Unused Oil Advances Matching (§2.4.2)
# ---------------------------------------------------------------------------


def test_apply_unused_oil_advances_fifo_and_leftover_carry() -> None:
    charges = {1: Decimal("150.00"), 2: Decimal("80.00"), 3: Decimal("60.00")}
    advances = [
        OilAdvanceRecord(advance_id=20, apartment_id=1, amount=Decimal("60.00"), payment_date=date(2025, 10, 15)),
        OilAdvanceRecord(advance_id=19, apartment_id=1, amount=Decimal("50.00"), payment_date=date(2025, 10, 1)),
        OilAdvanceRecord(advance_id=21, apartment_id=2, amount=Decimal("100.00"), payment_date=date(2025, 10, 5)),
    ]

    result = apply_unused_oil_advances(charges, advances)
    by_apt = result.by_apartment()

    # Apt 1: 50 + 60 = 110 applied -> 40 remaining due, FIFO order (19 then 20)
    assert by_apt[1].advances_applied == Decimal("110.00")
    assert by_apt[1].remaining_due == Decimal("40.00")
    assert [a.advance_id for a in by_apt[1].applications] == [19, 20]

    # Apt 2: 100 advance vs 80 charge -> 80 applied, 0 due, 20 leftover unapplied
    assert by_apt[2].advances_applied == Decimal("80.00")
    assert by_apt[2].remaining_due == Decimal("0.00")
    assert by_apt[2].remaining_unapplied_advance == Decimal("20.00")

    # Apt 3: no advances -> 60 due
    assert by_apt[3].remaining_due == Decimal("60.00")

    assert result.total_charges == Decimal("290.00")
    assert result.total_advances_applied == Decimal("190.00")
    assert result.total_remaining_due == Decimal("100.00")
    assert result.total_unapplied_advances == Decimal("20.00")


# ---------------------------------------------------------------------------
# 6. Escrow Deposit Engine: Interest (Mietkaution), Compliance & Settlement
# ---------------------------------------------------------------------------


def test_deposit_simple_and_compound_interest_mietkaution() -> None:
    # Simple interest: 2000 * 2.5% * 1 year (365/365) = 50.00
    simple = calculate_deposit_interest(
        Decimal("2000.00"),
        Decimal("2.5"),
        date(2025, 1, 1),
        date(2026, 1, 1),
        method="simple",
    )
    assert simple.days_elapsed == 365
    assert simple.accrued_interest == Decimal("50.00")
    assert simple.total_balance == Decimal("2050.00")

    # Compound annual over 2 exact years (730 days): 2000 * (1.03^2 - 1) = 121.80
    compound_annual = calculate_deposit_interest(
        Decimal("2000.00"),
        Decimal("3.0"),
        date(2025, 1, 1),
        date(2027, 1, 1),
        method="compound",
        compounding="annual",
    )
    assert compound_annual.accrued_interest == Decimal("121.80")
    assert compound_annual.total_balance == Decimal("2121.80")

    # Compound monthly over 1 exact year (365 days): 2000 * ((1 + 0.03/12)^12 - 1) = 60.83
    compound_monthly = calculate_deposit_interest(
        Decimal("2000.00"),
        Decimal("3.0"),
        date(2025, 1, 1),
        date(2026, 1, 1),
        method="compound",
        compounding="monthly",
    )
    assert compound_monthly.accrued_interest == Decimal("60.83")

    with pytest.raises(EngineValidationError):
        calculate_deposit_interest(Decimal("1000"), Decimal("2"), date(2026, 1, 1), date(2025, 1, 1))


def test_deposit_compliance_deadlines_and_scheme_reference() -> None:
    # Compliant UK DPS account
    dps_ok = LeaseDepositAccountRecord(
        lease_id=1,
        holder_type="government_scheme",
        principal_amount=Decimal("1200.00"),
        currency="GBP",
        scheme_name="DPS",
        scheme_reference="DPS-998877",
        compliance_deadline=date(2026, 1, 31),
        registered_at=date(2026, 1, 20),
    )
    st_ok = evaluate_deposit_compliance(dps_ok, as_of_date=date(2026, 2, 1))
    assert st_ok.status == "compliant"
    assert st_ok.is_compliant is True
    assert st_ok.requires_scheme_reference is False

    # Due soon (unregistered, 3 days left)
    dps_soon = LeaseDepositAccountRecord(
        lease_id=2,
        holder_type="escrow_bank",
        principal_amount=Decimal("1500.00"),
        compliance_deadline=date(2026, 2, 10),
    )
    st_soon = evaluate_deposit_compliance(dps_soon, as_of_date=date(2026, 2, 7), warning_window_days=7)
    assert st_soon.status == "due_soon"
    assert st_soon.days_until_deadline == 3
    assert st_soon.requires_scheme_reference is True
    assert st_soon.is_compliant is False

    # Overdue
    st_overdue = evaluate_deposit_compliance(dps_soon, as_of_date=date(2026, 2, 15))
    assert st_overdue.status == "overdue"
    assert st_overdue.days_overdue == 5

    # Invalid holder_type rejected at dataclass creation
    with pytest.raises(EngineValidationError):
        LeaseDepositAccountRecord(lease_id=3, holder_type="crypto_wallet", principal_amount=Decimal("500"))


def test_settle_deposit_return_with_interest_and_itemized_deductions() -> None:
    account = LeaseDepositAccountRecord(
        lease_id=10,
        holder_type="escrow_bank",
        principal_amount=Decimal("1000.00"),
        accrued_interest=Decimal("25.50"),
    )

    # Normal refund case
    res_refund = settle_deposit_return(
        account,
        deductions=[
            DepositDeduction(category="unpaid_utilities", description="Κοινόχρηστα Φεβ.", amount=Decimal("85.50")),
            DepositDeduction(category="damages", description="Βάψιμο τοίχου", amount=Decimal("140.00")),
        ],
        additional_accrued_interest=Decimal("4.50"),
    )
    assert res_refund.gross_available == Decimal("1030.00")
    assert res_refund.total_deductions == Decimal("225.50")
    assert res_refund.refund_to_tenant == Decimal("804.50")
    assert res_refund.additional_owed_by_tenant == Decimal("0.00")
    assert res_refund.deductions_by_category["damages"] == Decimal("140.00")


def test_deposit_return_applies_only_the_permitted_rent_offset() -> None:
    account = LeaseDepositAccountRecord(10, "landlord", Decimal("600"))
    claim = DepositRentClaim(32, date(2026, 11, 1), Decimal("200"))
    deductions = (
        DepositDeduction("unpaid_rent", "November rent", Decimal("200"), rent_charge_payer_id=32),
        DepositDeduction("damages", "Agreed repair", Decimal("50")),
    )

    permitted = settle_deposit_return(account, deductions, rent_claims=(claim,), allow_rent_offset=True)
    assert permitted.refund_to_tenant == Decimal("350.00")
    assert permitted.additional_owed_by_tenant == Decimal("0.00")
    assert permitted.applied_items == deductions
    assert permitted.rent_balances[0].claim == claim
    assert permitted.rent_balances[0].applied_offset == Decimal("200.00")
    assert permitted.rent_balances[0].remaining_due == Decimal("0.00")

    prohibited = settle_deposit_return(account, deductions, rent_claims=(claim,))
    assert prohibited.refund_to_tenant == Decimal("550.00")
    assert prohibited.applied_items == (deductions[1],)
    assert prohibited.additional_owed_by_tenant == Decimal("200.00")
    assert prohibited.rent_balances[0].applied_offset == Decimal("0.00")
    assert prohibited.rent_balances[0].remaining_due == Decimal("200.00")


def test_deposit_return_caps_each_deduction_and_preserves_uncovered_claims() -> None:
    account = LeaseDepositAccountRecord(10, "landlord", Decimal("600"), accrued_interest=Decimal("8"))
    claims = (
        DepositRentClaim(32, date(2026, 10, 1), Decimal("100")),
        DepositRentClaim(33, date(2026, 11, 1), Decimal("200")),
        DepositRentClaim(34, date(2026, 12, 1), Decimal("75")),
    )
    deductions = (
        DepositDeduction("damages", "Agreed repair", Decimal("300")),
        DepositDeduction("unpaid_rent", "October rent", Decimal("60"), rent_charge_payer_id=32),
        DepositDeduction("unpaid_rent", "November rent", Decimal("200"), rent_charge_payer_id=33),
    )
    result = settle_deposit_return(
        account,
        deductions,
        rent_claims=claims,
        allow_rent_offset=True,
        prior_debits=Decimal("150"),
        additional_accrued_interest=Decimal("2"),
    )

    assert result.principal_amount == Decimal("600.00")
    assert result.total_accrued_interest == Decimal("10.00")
    assert result.gross_available == result.applied_deductions == Decimal("460.00")
    assert result.total_deductions == Decimal("560.00")
    assert result.refund_to_tenant == Decimal("0.00")
    assert result.additional_owed_by_tenant == Decimal("215.00")
    assert [(item.rent_charge_payer_id, item.amount) for item in result.applied_items] == [
        (None, Decimal("300.00")), (32, Decimal("60.00")), (33, Decimal("100.00")),
    ]
    assert [(balance.applied_offset, balance.remaining_due) for balance in result.rent_balances] == [
        (Decimal("60.00"), Decimal("40.00")),
        (Decimal("100.00"), Decimal("100.00")),
        (Decimal("0.00"), Decimal("75.00")),
    ]


def test_deposit_return_with_no_receipt_cannot_offset_rent() -> None:
    account = LeaseDepositAccountRecord(10, "landlord", Decimal("0"))
    claim = DepositRentClaim(32, date(2026, 11, 1), Decimal("200"))
    deductions = (DepositDeduction("unpaid_rent", "November rent", Decimal("200"), 32),)
    result = settle_deposit_return(account, deductions, rent_claims=(claim,), allow_rent_offset=True)
    assert result.applied_items == ()
    assert result.refund_to_tenant == Decimal("0.00")
    assert result.additional_owed_by_tenant == Decimal("200.00")
    with pytest.raises(EngineValidationError, match="interest requires a confirmed receipt"):
        settle_deposit_return(account, additional_accrued_interest=Decimal("10"))


@pytest.mark.parametrize(
    ("currency", "principal", "rate", "interest", "deduction", "refund"),
    [
        ("KWD", "0.010", "10", "0.001", "0.010", "0.001"),
        ("JPY", "101", "1.5", "2", "102", "1"),
    ],
)
def test_deposit_return_preserves_currency_minor_units(
    currency: str, principal: str, rate: str, interest: str, deduction: str, refund: str,
) -> None:
    accrued = calculate_deposit_interest(
        principal, rate, date(2025, 1, 1), date(2026, 1, 1), currency=currency,
    )
    assert accrued.accrued_interest.as_tuple() == Decimal(interest).as_tuple()
    account = LeaseDepositAccountRecord(10, "escrow_bank", Decimal(principal), currency=currency)
    result = settle_deposit_return(
        account,
        (DepositDeduction("damages", "Agreed repair", Decimal(deduction)),),
        additional_accrued_interest=accrued.accrued_interest,
    )
    assert result.refund_to_tenant.as_tuple() == Decimal(refund).as_tuple()


def test_deposit_return_rejects_unlinked_excess_and_duplicate_rent_offsets() -> None:
    account = LeaseDepositAccountRecord(10, "landlord", Decimal("600"))
    claim = DepositRentClaim(32, date(2026, 11, 1), Decimal("200"))
    requested = DepositDeduction("unpaid_rent", "November rent", Decimal("150"), 32)
    with pytest.raises(EngineValidationError, match="distinct open payer-share"):
        settle_deposit_return(account, (requested,), allow_rent_offset=True)
    with pytest.raises(EngineValidationError, match="distinct open payer-share"):
        settle_deposit_return(account, (requested, requested), rent_claims=(claim,), allow_rent_offset=True)
    with pytest.raises(EngineValidationError, match="exceeds the payer-share balance"):
        settle_deposit_return(
            account, (DepositDeduction("unpaid_rent", "November rent", Decimal("201"), 32),),
            rent_claims=(claim,), allow_rent_offset=True,
        )


def test_deposit_return_rejects_invalid_movement_amounts() -> None:
    account = LeaseDepositAccountRecord(10, "landlord", Decimal("600"))
    with pytest.raises(EngineValidationError, match="debits exceed"):
        settle_deposit_return(account, prior_debits=Decimal("601"), additional_accrued_interest=Decimal("10"))
    with pytest.raises(EngineValidationError, match="deduction.amount must be non-negative"):
        settle_deposit_return(account, (DepositDeduction("damages", "Agreed repair", Decimal("-0.001")),))


# ---------------------------------------------------------------------------
# 7. Building Reserve Fund Balance
# ---------------------------------------------------------------------------


def test_calculate_reserve_fund_balance_and_party_tracking() -> None:
    entries = [
        ReserveFundEntry(
            entry_date=date(2026, 1, 5),
            entry_type="contribution",
            amount=Decimal("200.00"),
            party_type="owner",
            apartment_id=1,
            description="Εισφορά αποθεματικού ιδιοκτήτη",
        ),
        ReserveFundEntry(
            entry_date=date(2026, 1, 10),
            entry_type="contribution",
            amount=Decimal("150.00"),
            party_type="tenant",
            apartment_id=2,
            description="Προκαταβολή τρεχόντων εξόδων",
        ),
        ReserveFundEntry(
            entry_date=date(2026, 2, 1),
            entry_type="withdrawal",
            amount=Decimal("600.00"),
            party_type="building",
            description="Επισκευή ανελκυστήρα",
        ),
        ReserveFundEntry(
            entry_date=date(2026, 3, 1),
            entry_type="replenishment",
            amount=Decimal("300.00"),
            party_type="owner",
            apartment_id=1,
            description="Αναπλήρωση αποθεματικού",
        ),
    ]

    # As of end of Feb (excludes March replenishment)
    feb = calculate_reserve_fund_balance(
        initial_reserve_fund=Decimal("1000.00"),
        entries=entries,
        as_of_date=date(2026, 2, 28),
        target_minimum_balance=Decimal("1000.00"),
    )
    assert feb.entries_processed == 3
    assert feb.total_contributions == Decimal("350.00")
    assert feb.total_withdrawals == Decimal("600.00")
    assert feb.closing_balance == Decimal("750.00")
    assert feb.building_portion_balance == Decimal("400.00")
    assert feb.owner_portion_balance == Decimal("200.00")
    assert feb.tenant_portion_balance == Decimal("150.00")
    assert feb.balance_by_apartment[1] == Decimal("200.00")
    assert feb.balance_by_apartment[2] == Decimal("150.00")
    assert feb.replenishment_needed == Decimal("250.00")

    # Including March replenishment -> 1050.00 >= target 1000.00
    mar = calculate_reserve_fund_balance(
        initial_reserve_fund=Decimal("1000.00"),
        entries=entries,
        target_minimum_balance=Decimal("1000.00"),
    )
    assert mar.closing_balance == Decimal("1050.00")
    assert mar.replenishment_needed == Decimal("0.00")


# ---------------------------------------------------------------------------
# 8. Layered N -> N-1 Oil Tank Settlements, Roommates, BUILDING_SILO Offsets & Reserve Entries
# ---------------------------------------------------------------------------


def test_move_out_layered_valuation_n_to_n_minus_1_with_move_in_fallback_and_debt_isolation() -> None:
    """Layer N uses historical oil_purchase_allocation; pre-entry layer N-1 falls back to Move-In share.

    Unpaid debts NEVER reduce the gross valuation share (handled separately via BUILDING_SILO offset).
    Future purchases after settlement_date are ignored.
    """
    building = _make_building(has_oil_tank=True)
    purchases = [
        OilPurchaseRecord(
            id=1,
            organization_id=1,
            building_id=1,
            purchase_date=date(2025, 11, 1),
            liters=Decimal("1000"),
            price_per_liter=Decimal("1.20"),
            total_cost=Decimal("1200.00"),
        ),
        OilPurchaseRecord(
            id=2,
            organization_id=1,
            building_id=1,
            purchase_date=date(2026, 1, 15),
            liters=Decimal("500"),
            price_per_liter=Decimal("1.40"),
            total_cost=Decimal("700.00"),
        ),
        # Future purchase after settlement_date must be ignored
        OilPurchaseRecord(
            id=3,
            organization_id=1,
            building_id=1,
            purchase_date=date(2026, 4, 1),
            liters=Decimal("400"),
            price_per_liter=Decimal("1.90"),
            total_cost=Decimal("760.00"),
        ),
    ]
    allocations = [
        # Purchase 1 happened BEFORE tenant moved in (apt 3 was closed -> 15% owner)
        OilPurchaseAllocationRecord(
            id=101,
            organization_id=1,
            oil_purchase_id=1,
            apartment_id=3,
            lease_id=None,
            payer_responsibility="owner",
            share_pct=Decimal("15.0000"),
            is_closed_unit=True,
        ),
        # Purchase 2 happened DURING lease 30 (apt 2 was closed so apt 3 participated at 60%)
        OilPurchaseAllocationRecord(
            id=102,
            organization_id=1,
            oil_purchase_id=2,
            apartment_id=3,
            lease_id=30,
            payer_responsibility="tenant",
            share_pct=Decimal("60.0000"),
            is_closed_unit=False,
        ),
    ]

    val = valuate_oil_layers_for_tenant(
        Decimal("700"),
        purchases,
        apartment_id=3,
        settlement_type="move_out",
        lease_id=30,
        lease_start_date=date(2025, 12, 1),
        move_in_date=date(2025, 12, 1),
        move_in_share_pct=Decimal("50"),
        settlement_date=date(2026, 3, 1),
        purchase_allocations=allocations,
        building=building,
    )

    assert val.valuation_method == "fifo_layers"
    assert val.remaining_liters == Decimal("700.00")
    assert val.tank_total_value == Decimal("940.00")  # 500*1.40 + 200*1.20
    assert val.gross_amount == Decimal("540.00")  # 700*60% (420) + 240*50% (120)
    assert val.reference_purchase_id == 2
    assert len(val.layers) == 2

    # Layer N (Purchase 2): uses historical 60% allocation
    assert val.layers[0].purchase_id == 2
    assert val.layers[0].liters_used == Decimal("500.00")
    assert val.layers[0].share_pct == Decimal("60.0000")
    assert val.layers[0].share_source == "oil_purchase_allocation"
    assert val.layers[0].purchase_allocation_id == 102
    assert val.layers[0].tenant_amount == Decimal("420.00")

    # Layer N-1 (Purchase 1): pre-entry -> ignores closed-unit 15% and uses Move-In 50% fallback
    assert val.layers[1].purchase_id == 1
    assert val.layers[1].liters_used == Decimal("200.00")
    assert val.layers[1].share_pct == Decimal("50.0000")
    assert val.layers[1].share_source == "move_in_fallback"
    assert val.layers[1].purchase_allocation_id is None
    assert val.layers[1].tenant_amount == Decimal("120.00")

    # Exact reconciliation invariants
    assert sum((layer.layer_tank_value for layer in val.layers), Decimal("0.00")) == val.tank_total_value
    assert sum((layer.tenant_amount for layer in val.layers), Decimal("0.00")) == val.gross_amount

    with pytest.raises(EngineValidationError, match="Missing historical oil purchase allocation"):
        valuate_oil_layers_for_tenant(
            Decimal("700"), purchases, apartment_id=3, settlement_type="move_out",
            lease_id=30, lease_start_date=date(2025, 12, 1),
            move_in_share_pct=Decimal("50"), settlement_date=date(2026, 3, 1),
            purchase_allocations=allocations[:1], building=building,
        )


def test_layered_valuation_handles_uncovered_pre_purchase_liters_and_zero_liters() -> None:
    purchases = [
        OilPurchaseRecord(
            id=1,
            organization_id=1,
            building_id=1,
            purchase_date=date(2026, 1, 10),
            liters=Decimal("300"),
            price_per_liter=Decimal("1.50"),
            total_cost=Decimal("450.00"),
        ),
    ]
    allocs = [
        OilPurchaseAllocationRecord(
            id=10,
            organization_id=1,
            oil_purchase_id=1,
            apartment_id=1,
            lease_id=10,
            share_pct=Decimal("40"),
        ),
    ]

    # Without fallback_unit_price, exceeding purchased liters raises validation error
    with pytest.raises(EngineValidationError, match="exceeds eligible purchased liters"):
        valuate_oil_layers_for_tenant(
            Decimal("500"),
            purchases,
            apartment_id=1,
            lease_id=10,
            move_in_share_pct=Decimal("25"),
            purchase_allocations=allocs,
        )

    # With fallback_unit_price, uncovered 200 L use move_in_share_pct @ fallback_unit_price
    val = valuate_oil_layers_for_tenant(
        Decimal("500"),
        purchases,
        apartment_id=1,
        lease_id=10,
        lease_start_date=date(2025, 11, 1),
        move_in_share_pct=Decimal("25"),
        fallback_unit_price=Decimal("1.20"),
        purchase_allocations=allocs,
    )
    assert len(val.layers) == 2
    assert val.layers[0].tenant_amount == Decimal("180.00")  # 300 * 1.50 * 40%
    assert val.layers[1].purchase_id is None
    assert val.layers[1].share_source == "move_in_fallback"
    assert val.layers[1].tenant_amount == Decimal("60.00")  # 200 * 1.20 * 25%
    assert val.gross_amount == Decimal("240.00")

    # Zero liters succeeds cleanly even with no purchases
    zero_val = valuate_oil_layers_for_tenant(
        Decimal("0"),
        (),
        apartment_id=1,
        lease_id=10,
        move_in_share_pct=Decimal("25"),
    )
    assert zero_val.gross_amount == Decimal("0.00")
    assert zero_val.layers == ()


def test_move_in_and_move_out_roommate_split_building_silo_offsets_and_coupled_reserve_entries() -> None:
    """Roommates split Move-In/Move-Out via split_tenant_liability; Move-Out offsets are isolated per payer
    within BUILDING_SILO and produce coupled (-withdrawal / +offset_recovery) reserve movements.
    """
    building = _make_building(has_oil_tank=True)
    lease = LeaseRecord(
        id=30,
        organization_id=1,
        apartment_id=3,
        tenant_name="Γιώργος & Άννα",
        start_date=date(2025, 12, 1),
    )
    payers = [
        LeasePayerRecord(
            id=301,
            organization_id=1,
            lease_id=30,
            payer_name="Γιώργος",
            payer_role="primary_tenant",
            charge_category="all",
            split_type="percentage",
            split_value=Decimal("60"),
            grace_days=0,
        ),
        LeasePayerRecord(
            id=302,
            organization_id=1,
            lease_id=30,
            payer_name="Άννα",
            payer_role="co_tenant",
            charge_category="oil",
            split_type="percentage",
            split_value=Decimal("40"),
            grace_days=5,
        ),
        # Rent-only subsidy payer must NOT participate in oil Move-In / Move-Out
        LeasePayerRecord(
            id=303,
            organization_id=1,
            lease_id=30,
            payer_name="ΟΠΕΚΑ Επίδομα",
            payer_role="third_party",
            charge_category="rent",
            split_type="fixed_amount",
            split_value=Decimal("150"),
        ),
    ]
    purchases = [
        OilPurchaseRecord(
            id=1,
            organization_id=1,
            building_id=1,
            purchase_date=date(2025, 11, 1),
            liters=Decimal("1000"),
            price_per_liter=Decimal("1.00"),
            total_cost=Decimal("1000.00"),
        ),
        OilPurchaseRecord(
            id=2,
            organization_id=1,
            building_id=1,
            purchase_date=date(2026, 1, 15),
            liters=Decimal("500"),
            price_per_liter=Decimal("1.00"),
            total_cost=Decimal("500.00"),
        ),
    ]

    # 1. Move-In plan: 500 L @ 1.00 = 500.00, 40% share = 200.00 -> 120.00 (Γιώργος) + 80.00 (Άννα)
    move_in_plan = calculate_move_in_oil_settlement_plan(
        lease=lease,
        lease_payers=payers,
        settlement_date=date(2025, 12, 1),
        share_pct=Decimal("40"),
        remaining_liters=Decimal("500"),
        purchases=purchases,
        building=building,
        base_due_date=date(2025, 12, 10),
    )
    assert move_in_plan.direction == "charge"
    assert move_in_plan.gross_amount == Decimal("200.00")
    assert move_in_plan.offset_amount == Decimal("0.00")
    assert move_in_plan.net_amount == Decimal("200.00")
    assert move_in_plan.reserve_movements == ()
    assert [(p.lease_payer_id, p.gross_amount, p.due_date) for p in move_in_plan.payers] == [
        (301, Decimal("120.00"), date(2025, 12, 10)),
        (302, Decimal("80.00"), date(2025, 12, 15)),
    ]

    # 2. Move-Out plan: 500 L from Purchase 2 @ 1.00 with 40% allocation -> gross = 200.00
    #    Γιώργος (60% -> 120.00) owes 90.00 unpaid oil_purchase + 50.00 common charges (total 140.00 > 120.00)
    #    Άννα (40% -> 80.00) owes 0.00 -> MUST keep full 80.00 refund (never eaten by Γιώργος's 20.00 leftover!)
    allocs = [
        OilPurchaseAllocationRecord(
            id=50,
            organization_id=1,
            oil_purchase_id=2,
            apartment_id=3,
            lease_id=30,
            share_pct=Decimal("40"),
        )
    ]
    open_debts = [
        BuildingSiloDebtItem(
            target_type="common_charge_assessment",
            target_id=900,
            lease_id=30,
            lease_payer_id=301,
            due_date=date(2026, 1, 10),
            outstanding_amount=Decimal("50.00"),
            origin_type="manual",
            description="Κοινόχρηστα Ιαν",
        ),
        BuildingSiloDebtItem(
            target_type="expense_allocation",
            target_id=901,
            expense_bill_id=80,
            lease_id=30,
            lease_payer_id=301,
            due_date=date(2026, 1, 20),
            outstanding_amount=Decimal("90.00"),
            origin_type="oil_purchase",
            description="Αγορά πετρελαίου Ιαν",
        ),
    ]

    move_out_plan = calculate_move_out_oil_settlement_plan(
        lease=lease,
        lease_payers=payers,
        settlement_date=date(2026, 3, 1),
        remaining_liters=Decimal("500"),
        purchases=purchases,
        purchase_allocations=allocs,
        move_in_share_pct=Decimal("40"),
        building=building,
        open_debts=open_debts,
    )
    assert move_out_plan.direction == "refund"
    assert move_out_plan.gross_amount == Decimal("200.00")
    assert move_out_plan.offset_amount == Decimal("120.00")
    assert move_out_plan.net_amount == Decimal("80.00")

    p_giorgos, p_anna = move_out_plan.payers
    # Oil debt (90.00) is prioritized before common charges (remaining 30.00 of 50.00)
    assert p_giorgos.lease_payer_id == 301
    assert p_giorgos.gross_amount == Decimal("120.00")
    assert p_giorgos.offset_amount == Decimal("120.00")
    assert p_giorgos.net_amount == Decimal("0.00")
    assert [(o.target_type, o.target_id, o.applied_amount, o.remaining_outstanding) for o in p_giorgos.offsets] == [
        ("expense_allocation", 901, Decimal("90.00"), Decimal("0.00")),
        ("common_charge_assessment", 900, Decimal("30.00"), Decimal("20.00")),
    ]

    # Anna is 100% insulated from Giorgos's remaining 20.00 debt
    assert p_anna.lease_payer_id == 302
    assert p_anna.gross_amount == Decimal("80.00")
    assert p_anna.offset_amount == Decimal("0.00")
    assert p_anna.net_amount == Decimal("80.00")
    assert p_anna.offsets == ()

    # Coupled reserve movements: -120 + 120 (Giorgos) and -80 (Anna) => net -80.00
    assert [(m.lease_payer_id, m.entry_type, m.source_type, m.amount) for m in move_out_plan.reserve_movements] == [
        (301, "withdrawal", "oil_move_out", Decimal("120.00")),
        (301, "offset_recovery", "oil_move_out_offset", Decimal("120.00")),
        (302, "withdrawal", "oil_move_out", Decimal("80.00")),
    ]

    # Direct integration with calculate_reserve_fund_balance: 1000 - 200 + 120 = 920.00
    rf_balance = calculate_reserve_fund_balance(
        initial_reserve_fund=Decimal("1000.00"),
        entries=move_out_plan.reserve_movements,
    )
    assert rf_balance.total_withdrawals == Decimal("200.00")
    assert rf_balance.total_contributions == Decimal("120.00")
    assert rf_balance.closing_balance == Decimal("920.00")

    # Valuation snapshot contains serializable strings and layers
    snapshot = move_out_plan.to_valuation_snapshot()
    assert snapshot["gross_amount"] == "200.00"
    assert snapshot["offset_amount"] == "120.00"
    assert snapshot["net_amount"] == "80.00"
    assert len(snapshot["layers"]) == 1


def test_move_out_offsets_enforce_building_silo_and_manual_selection_guards() -> None:
    lease = LeaseRecord(id=40, organization_id=1, apartment_id=1, tenant_name="Ένοικος", start_date=date(2025, 1, 1))
    payer = LeasePayerRecord(id=401, organization_id=1, lease_id=40, payer_name="Ένοικος", split_value=Decimal("100"))

    # Rent (OWNERSHIP_SILO) MUST be rejected
    rent_debt = BuildingSiloDebtItem(
        target_type="rent",  # type: ignore[arg-type]
        target_id=1,
        lease_id=40,
        lease_payer_id=401,
        due_date=date(2026, 2, 1),
        outstanding_amount=Decimal("100.00"),
    )
    with pytest.raises(EngineValidationError, match="OWNERSHIP_SILO forbidden"):
        plan_oil_settlement_payers_and_offsets(
            settlement_type="move_out",
            gross_amount=Decimal("150.00"),
            lease=lease,
            lease_payers=[payer],
            settlement_date=date(2026, 3, 1),
            open_debts=[rent_debt],
        )

    # Wrong lease_id MUST be rejected
    other_lease_debt = BuildingSiloDebtItem(
        target_type="expense_allocation",
        target_id=2,
        lease_id=999,
        lease_payer_id=401,
        due_date=date(2026, 2, 1),
        outstanding_amount=Decimal("50.00"),
    )
    with pytest.raises(EngineValidationError, match="belongs to lease 999"):
        plan_oil_settlement_payers_and_offsets(
            settlement_type="move_out",
            gross_amount=Decimal("150.00"),
            lease=lease,
            lease_payers=[payer],
            settlement_date=date(2026, 3, 1),
            open_debts=[other_lease_debt],
        )

    # Explicit partial selection works and respects caps
    valid_debt = BuildingSiloDebtItem(
        target_type="expense_allocation",
        target_id=10,
        lease_id=40,
        lease_payer_id=401,
        due_date=date(2026, 2, 1),
        outstanding_amount=Decimal("80.00"),
        origin_type="oil_purchase",
    )
    payers_res, moves_res = plan_oil_settlement_payers_and_offsets(
        settlement_type="move_out",
        gross_amount=Decimal("150.00"),
        lease=lease,
        lease_payers=[payer],
        settlement_date=date(2026, 3, 1),
        open_debts=[valid_debt],
        selected_offsets={("expense_allocation", 10): Decimal("35.00")},
    )
    assert payers_res[0].offset_amount == Decimal("35.00")
    assert payers_res[0].net_amount == Decimal("115.00")
    assert payers_res[0].offsets[0].remaining_outstanding == Decimal("45.00")
    assert [(m.entry_type, m.amount) for m in moves_res] == [
        ("withdrawal", Decimal("150.00")),
        ("offset_recovery", Decimal("35.00")),
    ]

    # Exceeding payer credit is rejected
    with pytest.raises(EngineValidationError, match="exceed their Move-Out credit"):
        plan_oil_settlement_payers_and_offsets(
            settlement_type="move_out",
            gross_amount=Decimal("20.00"),
            lease=lease,
            lease_payers=[payer],
            settlement_date=date(2026, 3, 1),
            open_debts=[valid_debt],
            selected_offsets={("expense_allocation", 10): Decimal("30.00")},
        )


# ---------------------------------------------------------------------------
# 9. AST Purity Guard
# ---------------------------------------------------------------------------


def test_inventory_and_escrow_engines_have_zero_framework_imports() -> None:
    forbidden = {"sqlalchemy", "fastapi", "starlette", "pydantic", "app.db", "app.repositories", "app.iam"}
    engine_files = [
        Path("app/engines/inventory_settlement_engine.py"),
        Path("app/engines/_oil_tank_settlements.py"),
        Path("app/engines/escrow_deposit_engine.py"),
    ]
    for path in engine_files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for bad in forbidden:
                        assert not alias.name.startswith(bad), f"{path} imports forbidden {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                for bad in forbidden:
                    assert not node.module.startswith(bad), f"{path} imports forbidden {node.module}"
