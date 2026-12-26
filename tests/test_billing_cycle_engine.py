"""Unit tests for app.engines.billing_cycle_engine."""

from __future__ import annotations

import ast
import struct
import zoneinfo
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from app.countries import CountryRegistry
from app.countries.rental_policy import parse_rental_policies
from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines import (
    ApartmentAllocationLine,
    BudgetAdvanceEntry,
    EngineValidationError,
    ExpenseAllocationResult,
    RecurringExpenseTemplate,
    RecurringWindow,
    build_monthly_actual_statement,
    build_period_assessments,
    generate_recurring_expenses,
    reconcile_annual_budget_advance,
    reconcile_assessments,
    reconcile_expense_allocations,
    recurring_template_from_bill,
    validate_expense_bill,
)
from app.engines._billing_rules import adjust_business_date, property_local_date, resolve_property_time_zone


@pytest.fixture
def local_tzif(tmp_path: Path) -> Path:
    """Create TZif data with the Athens transitions for 2026, independent of the OS."""
    zone = tmp_path / "Europe" / "Athens"
    zone.parent.mkdir()
    transitions = (
        datetime(2026, 3, 29, 1, tzinfo=timezone.utc),
        datetime(2026, 10, 25, 1, tzinfo=timezone.utc),
    )
    abbreviations = b"EET\0EEST\0"
    zone.write_bytes(
        struct.pack(">4sc15x6I", b"TZif", b"\0", 0, 0, 0, len(transitions), 2, len(abbreviations))
        + struct.pack(">2i2B", *(int(instant.timestamp()) for instant in transitions), 1, 0)
        + struct.pack(">iBBiBB", 7200, 0, 0, 10800, 1, 4)
        + abbreviations
    )
    return tmp_path


def test_effective_property_zone_handles_dst_and_local_day_boundaries(local_tzif: Path) -> None:
    config = CountryRegistry.resolve("GR", contract_category="residential", reference_date=date(2026, 1, 1))
    zone = resolve_property_time_zone(config.rental_settings, tzif_root=local_tzif)
    assert zone.key == "Europe/Athens"
    for month, day, before, after in ((3, 29, 2, 3), (10, 25, 3, 2)):
        transition = datetime(2026, month, day, 1, tzinfo=timezone.utc)
        assert (transition - timedelta(seconds=1)).astimezone(zone).utcoffset() == timedelta(hours=before)
        assert transition.astimezone(zone).utcoffset() == timedelta(hours=after)
    assert datetime(2026, 10, 25, 1, 30, tzinfo=timezone.utc).astimezone(zone).fold == 1

    winter = datetime(2026, 1, 31, 21, 30, tzinfo=timezone.utc)
    summer = datetime(2026, 7, 31, 21, 30, tzinfo=timezone.utc)
    new_year = datetime(2026, 12, 31, 22, tzinfo=timezone.utc)
    assert property_local_date(winter, zone) == date(2026, 1, 31)
    assert property_local_date(summer, zone) == date(2026, 8, 1)
    assert property_local_date(new_year, zone) == date(2027, 1, 1)

    for invalid in (winter.replace(tzinfo=None), winter.astimezone(zone)):
        with pytest.raises(EngineValidationError, match="aware UTC"):
            property_local_date(invalid, zone)


def test_property_zone_uses_configured_zoneinfo_search_path(
    local_tzif: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Use a unique key so the test cannot reuse a ZoneInfo object cached by another test.
    (local_tzif / "Test").mkdir()
    (local_tzif / "Europe" / "Athens").rename(local_tzif / "Test" / "Property")
    original_path = zoneinfo.TZPATH
    monkeypatch.setenv("PYTHONTZPATH", str(local_tzif))
    zoneinfo.reset_tzpath()
    try:
        zone = resolve_property_time_zone({"time_zone": "Test/Property"})
        utc_instant = datetime(2026, 12, 31, 22, tzinfo=timezone.utc)
        assert property_local_date(utc_instant, zone) == date(2027, 1, 1)
    finally:
        zoneinfo.ZoneInfo.clear_cache(only_keys=["Test/Property"])
        zoneinfo.reset_tzpath(original_path)


@pytest.mark.parametrize("key", ["../Athens", "Europe/../Athens", "/Europe/Athens", r"Europe\Athens", "C:/Athens"])
def test_rental_policy_and_engine_reject_unsafe_zone_keys(key: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"rent\.time_zone must be an IANA"):
        _rental_policy(time_zone=key)
    with pytest.raises(EngineValidationError, match="time_zone must be an IANA"):
        resolve_property_time_zone({"time_zone": key}, tzif_root=tmp_path)


def test_unavailable_or_invalid_timezone_data_has_diagnostics(tmp_path: Path) -> None:
    with pytest.raises(EngineValidationError, match="must define time_zone"):
        resolve_property_time_zone({})
    with pytest.raises(EngineValidationError, match="Test/Missing.*PYTHONTZPATH"):
        resolve_property_time_zone({"time_zone": "Test/Missing"})
    with pytest.raises(EngineValidationError, match="Test/Missing"):
        resolve_property_time_zone({"time_zone": "Test/Missing"}, tzif_root=tmp_path)
    with pytest.raises(EngineValidationError, match="absolute path"):
        resolve_property_time_zone({"time_zone": "UTC"}, tzif_root=Path("relative"))
    (tmp_path / "Broken").write_bytes(b"invalid")
    with pytest.raises(EngineValidationError, match="Unable to load.*Broken"):
        resolve_property_time_zone({"time_zone": "Broken"}, tzif_root=tmp_path)


def test_explicit_tzif_directory_rejects_file_outside_root(tmp_path: Path) -> None:
    root = tmp_path / "zones"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.touch()
    try:
        (root / "Alias").symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"Cannot create a symlink on this host: {exc}")
    with pytest.raises(EngineValidationError, match="inside the TZif directory"):
        resolve_property_time_zone({"time_zone": "Alias"}, tzif_root=root)


def _rental_policy(**rules):
    return parse_rental_policies([{
        "policy_version": "test-1",
        "effective_from": "2026-01-01",
        "contract_category": "residential",
        "rent": rules,
    }])[0]


@pytest.mark.parametrize(
    ("adjustment", "expected"),
    [
        ("following", date(2027, 1, 5)),
        ("preceding", date(2026, 12, 31)),
        ("none", date(2027, 1, 1)),
    ],
)
def test_business_calendar_applies_configured_weekdays_and_holidays(adjustment: str, expected: date) -> None:
    rule = _rental_policy(calendar={
        "working_weekdays": [2, 3, 4, 5, 6],
        "holidays": ["2027-01-01", "2027-01-02"],
        "adjustment": adjustment,
    }).rent["calendar"]
    assert adjust_business_date(date(2027, 1, 1), rule.default) == expected
    assert adjust_business_date(date(2027, 1, 5), rule.default) == date(2027, 1, 5)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("working_weekdays", []),
        ("working_weekdays", [True, 7]),
        ("working_weekdays", [0, 1]),
        ("working_weekdays", [1, 1]),
        ("holidays", ["2026-02-29"]),
        ("holidays", ["2027-01-01", "2027-01-01"]),
        ("adjustment", "unknown"),
    ],
)
def test_policy_rejects_invalid_calendar_parameters(field: str, value: object) -> None:
    calendar = {"working_weekdays": [1, 2, 3, 4, 5], "holidays": [], "adjustment": "following"}
    calendar[field] = value
    with pytest.raises(ValueError, match=rf"calendar\.{field}"):
        _rental_policy(calendar=calendar)


def _building(*, billing_model: str = "monthly_actual", base_currency: str = "EUR") -> BuildingRecord:
    return BuildingRecord(
        id=1,
        organization_id=10,
        name="Ευδόξου 26",
        city="Αθήνα",
        country_code="GR",
        base_currency=base_currency,
        billing_model=billing_model,
    )


def _evdoxou_apartments() -> list[ApartmentRecord]:
    specs = [
        (1, "Ισόγειο", "8.00", "10.00", "55.00"),
        (2, "Γκαράζ 1", "4.50", "0.00", "25.00"),
        (3, "Γκαράζ 2", "4.50", "0.00", "25.00"),
        (4, "1ος εξωτερικό", "9.00", "14.00", "65.00"),
        (5, "1ος εσωτερικό", "9.00", "14.00", "65.00"),
        (6, "2ος εξωτερικό", "9.00", "14.00", "65.00"),
        (7, "2ος εσωτερικό", "9.00", "14.00", "65.00"),
        (8, "3ος εξωτερικό", "11.00", "17.00", "75.00"),
        (9, "3ος εσωτερικό", "11.00", "17.00", "75.00"),
        (10, "4ος", "18.00", "0.00", "120.00"),
        (11, "Γκαρσονιέρα", "7.00", "0.00", "40.00"),
    ]
    return [
        ApartmentRecord(
            id=apt_id,
            organization_id=10,
            building_id=1,
            name=name,
            sqm=Decimal(sqm),
        )
        for apt_id, name, gen, heat, sqm in specs
    ]


def _evdoxou_profile_shares(code: str) -> tuple[AllocationProfileShareRecord, ...]:
    specs = [
        (1, "8.00", "10.00"),
        (2, "4.50", "0.00"),
        (3, "4.50", "0.00"),
        (4, "9.00", "14.00"),
        (5, "9.00", "14.00"),
        (6, "9.00", "14.00"),
        (7, "9.00", "14.00"),
        (8, "11.00", "17.00"),
        (9, "11.00", "17.00"),
        (10, "18.00", "0.00"),
        (11, "7.00", "0.00"),
    ]
    value_index = 0 if code == "general" else 1
    return tuple(
        AllocationProfileShareRecord(
            apartment_id=apartment_id,
            share_value=Decimal(values[value_index]),
        )
        for apartment_id, *values in specs
    )


def _evdoxou_leases(closed_ids: set[int] | None = None) -> list[LeaseRecord]:
    closed = closed_ids or set()
    leases: list[LeaseRecord] = []
    for apt_id in range(1, 12):
        if apt_id in closed:
            continue
        is_owner_occ = apt_id in (2, 3, 10)
        leases.append(
            LeaseRecord(
                id=100 + apt_id,
                organization_id=10,
                apartment_id=apt_id,
                tenant_name=f"Ένοικος {apt_id}",
                start_date=date(2024, 1, 1),
                monthly_rent=Decimal("0.00") if is_owner_occ else Decimal("450.00"),
                is_owner_occupied=is_owner_occ,
            )
        )
    return leases


# ---------------------------------------------------------------------------
# 1. validate_expense_bill: future expenses, bill_date & reminder_start_date
# ---------------------------------------------------------------------------


def test_validate_expense_bill_future_allows_null_bill_date_and_reminder_bounds() -> None:
    ref = date(2026, 3, 15)
    future_bill = ExpenseBillRecord(
        organization_id=10,
        building_id=1,
        title="Ετήσια Ασφάλεια Κτηρίου",
        billing_year=2026,
        billing_month=6,
        bill_date=None,
        due_date=date(2026, 6, 20),
        reminder_start_date=date(2026, 5, 15),
        amount_base=Decimal("420.00"),
    )

    res = validate_expense_bill(future_bill, ref)
    assert res.is_future_period is True
    assert res.is_future is True
    assert res.is_reminder_active is False
    assert res.period_start == date(2026, 6, 1)
    assert res.period_end == date(2026, 6, 30)
    assert res.classification == "common_charges"

    # When reference_date reaches reminder_start_date, reminder becomes active
    res_active = validate_expense_bill(future_bill, date(2026, 5, 15))
    assert res_active.is_reminder_active is True
    assert res_active.is_future_period is True


def test_validate_expense_bill_current_and_past_require_bill_date() -> None:
    ref = date(2026, 3, 15)

    current_missing_date = ExpenseBillRecord(
        organization_id=10,
        building_id=1,
        title="Καθαριότητα Μαρτίου",
        billing_year=2026,
        billing_month=3,
        bill_date=None,
        amount_base=Decimal("80.00"),
    )
    with pytest.raises(EngineValidationError, match="bill_date is required"):
        validate_expense_bill(current_missing_date, ref)

    past_missing_date = ExpenseBillRecord(
        organization_id=10,
        building_id=1,
        title="ΔΕΗ Φεβρουαρίου",
        billing_year=2026,
        billing_month=2,
        bill_date=None,
        amount_base=Decimal("120.00"),
    )
    with pytest.raises(EngineValidationError, match="bill_date is required"):
        validate_expense_bill(past_missing_date, ref)

    # Current-period bill with future bill_date (> ref) is valid and marked is_future=True
    current_future_dated = ExpenseBillRecord(
        organization_id=10,
        building_id=1,
        title="Συντήρηση Καυστήρα",
        billing_year=2026,
        billing_month=3,
        bill_date=date(2026, 3, 28),
        amount_base=Decimal("150.00"),
    )
    res = validate_expense_bill(current_future_dated, ref)
    assert res.is_future_period is False
    assert res.is_future is True


def test_validate_expense_bill_reminder_and_structural_errors() -> None:
    ref = date(2026, 3, 15)

    # reminder_start_date after period_end -> error
    with pytest.raises(EngineValidationError, match="period end"):
        validate_expense_bill(
            ExpenseBillRecord(
                organization_id=10,
                building_id=1,
                title="Test",
                billing_year=2026,
                billing_month=6,
                bill_date=None,
                reminder_start_date=date(2026, 7, 1),
                amount_base=Decimal("100.00"),
            ),
            ref,
        )

    # reminder_start_date after due_date -> error
    with pytest.raises(EngineValidationError, match="due_date"):
        validate_expense_bill(
            ExpenseBillRecord(
                organization_id=10,
                building_id=1,
                title="Test",
                billing_year=2026,
                billing_month=6,
                bill_date=None,
                due_date=date(2026, 6, 10),
                reminder_start_date=date(2026, 6, 15),
                amount_base=Decimal("100.00"),
            ),
            ref,
        )

    # reminder_start_date before bill_date -> error
    with pytest.raises(EngineValidationError, match="bill_date"):
        validate_expense_bill(
            ExpenseBillRecord(
                organization_id=10,
                building_id=1,
                title="Test",
                billing_year=2026,
                billing_month=3,
                bill_date=date(2026, 3, 10),
                due_date=date(2026, 3, 25),
                reminder_start_date=date(2026, 3, 5),
                amount_base=Decimal("100.00"),
            ),
            ref,
        )

    # due_date before bill_date -> error
    with pytest.raises(EngineValidationError, match="due_date"):
        validate_expense_bill(
            ExpenseBillRecord(
                organization_id=10,
                building_id=1,
                title="Test",
                billing_year=2026,
                billing_month=3,
                bill_date=date(2026, 3, 20),
                due_date=date(2026, 3, 10),
                amount_base=Decimal("100.00"),
            ),
            ref,
        )

    # ownership silo cannot use collection_mode='common_charges' (domain & engine guards)
    with pytest.raises(ValueError, match="ownership silo"):
        ExpenseBillRecord(
            organization_id=10,
            building_id=1,
            title="Invalid silo mix",
            billing_year=2026,
            billing_month=3,
            bill_date=date(2026, 3, 10),
            collection_mode="common_charges",
            silo="ownership",
            beneficiary_type="unit_owner",
            beneficiary_unit_owner_id=1,
            amount_base=Decimal("50.00"),
        )
    bad_silo = ExpenseBillRecord(
        organization_id=10,
        building_id=1,
        title="Invalid silo mix",
        billing_year=2026,
        billing_month=3,
        bill_date=date(2026, 3, 10),
        collection_mode="standalone",
        silo="ownership",
        beneficiary_type="unit_owner",
        beneficiary_unit_owner_id=1,
        amount_base=Decimal("50.00"),
    )
    object.__setattr__(bad_silo, "collection_mode", "common_charges")
    with pytest.raises(EngineValidationError, match="Ownership-silo"):
        validate_expense_bill(bad_silo, ref)

    # common_charges cannot target unit_owner beneficiary (domain & engine guards)
    with pytest.raises(ValueError, match="unit_owner beneficiary"):
        ExpenseBillRecord(
            organization_id=10,
            building_id=1,
            title="Invalid beneficiary mix",
            billing_year=2026,
            billing_month=3,
            bill_date=date(2026, 3, 10),
            collection_mode="common_charges",
            silo="building",
            beneficiary_type="unit_owner",
            beneficiary_unit_owner_id=1,
            amount_base=Decimal("50.00"),
        )
    bad_ben = ExpenseBillRecord(
        organization_id=10,
        building_id=1,
        title="Invalid beneficiary mix",
        billing_year=2026,
        billing_month=3,
        bill_date=date(2026, 3, 10),
        collection_mode="common_charges",
        amount_base=Decimal("50.00"),
    )
    object.__setattr__(bad_ben, "beneficiary_type", "unit_owner")
    with pytest.raises(EngineValidationError, match="beneficiary_type"):
        validate_expense_bill(bad_ben, ref)

    # standalone classification
    spec = validate_expense_bill(
        ExpenseBillRecord(
            organization_id=10,
            building_id=1,
            title="Επισκευή Ανελκυστήρα",
            billing_year=2026,
            billing_month=3,
            bill_date=date(2026, 3, 10),
            collection_mode="standalone",
            payer_responsibility="owner",
            amount_base=Decimal("300.00"),
        ),
        ref,
    )
    assert spec.classification == "standalone"


# ---------------------------------------------------------------------------
# 2. Simplified recurring expense generation (no separate rule title)
# ---------------------------------------------------------------------------


def test_simplified_recurring_generation_without_rule_title() -> None:
    ref = date(2026, 3, 15)
    seed_bill = ExpenseBillRecord(
        organization_id=10,
        building_id=1,
        title="Καθαρισμός Κτηρίου",
        category="general",
        payer_responsibility="tenant",
        billing_year=2026,
        billing_month=3,
        bill_date=date(2026, 3, 5),
        due_date=date(2026, 3, 31),
        amount_base=Decimal("85.00"),
        provider_name="CleanTeam",
    )
    template = recurring_template_from_bill(
        seed_bill,
        interval_months=1,
        end_year=2026,
        end_month=6,
        due_day=31,
        reminder_days_before_due=5,
    )
    assert not hasattr(template, "rule_title")
    assert template.title == "Καθαρισμός Κτηρίου"

    # Suppose March 2026 bill already exists -> should skip March and generate Apr, May, Jun
    generated = generate_recurring_expenses(
        template,
        from_year=2026,
        from_month=3,
        to_year=2026,
        to_month=7,
        reference_date=ref,
        existing_bills=[seed_bill],
    )
    assert [(b.billing_year, b.billing_month) for b in generated] == [
        (2026, 4),
        (2026, 5),
        (2026, 6),
    ]
    # Future bills omit bill_date; due_day=31 clamps to month end
    assert generated[0].bill_date is None
    assert generated[0].due_date == date(2026, 4, 30)
    assert generated[0].reminder_start_date == date(2026, 4, 25)
    assert generated[0].title == "Καθαρισμός Κτηρίου"
    assert generated[1].due_date == date(2026, 5, 31)
    assert generated[2].due_date == date(2026, 6, 30)


def test_recurring_generation_with_windows_interval_and_current_period() -> None:
    ref = date(2026, 3, 15)
    template = RecurringExpenseTemplate(
        organization_id=10,
        building_id=1,
        title="Συντήρηση Καυστήρα",
        collection_mode="common_charges",
        amount_base=Decimal("120.00"),
        start_year=2026,
        start_month=2,
        interval_months=2,
        windows=(
            RecurringWindow(2026, 2, 2026, 4),
            RecurringWindow(2026, 10, 2026, 12),
        ),
        bill_day=10,
        due_day=28,
        reminder_day=20,
    )
    # 2026-02 (in window, past -> bill_date set), 2026-04 (in window, future -> bill_date None),
    # 2026-06 & 2026-08 (outside windows -> skipped), 2026-10 & 2026-12 (in window)
    generated = generate_recurring_expenses(
        template,
        from_year=2026,
        from_month=1,
        to_year=2026,
        to_month=12,
        reference_date=ref,
    )
    assert [(b.billing_year, b.billing_month) for b in generated] == [
        (2026, 2),
        (2026, 4),
        (2026, 10),
        (2026, 12),
    ]
    assert generated[0].bill_date == date(2026, 2, 10)
    assert generated[1].bill_date is None
    assert generated[1].reminder_start_date == date(2026, 4, 20)


def test_recurring_template_validation_errors() -> None:
    bad_interval = RecurringExpenseTemplate(
        organization_id=10,
        building_id=1,
        title="Test",
        amount_base=Decimal("50.00"),
        start_year=2026,
        start_month=1,
        interval_months=0,
    )
    with pytest.raises(EngineValidationError, match="interval_months"):
        generate_recurring_expenses(bad_interval, from_year=2026, from_month=1, to_year=2026, to_month=3)

    bad_window = RecurringExpenseTemplate(
        organization_id=10,
        building_id=1,
        title="Test",
        amount_base=Decimal("50.00"),
        start_year=2026,
        start_month=1,
        windows=(RecurringWindow(2026, 6, 2026, 4),),
    )
    with pytest.raises(EngineValidationError, match="window"):
        generate_recurring_expenses(bad_window, from_year=2026, from_month=1, to_year=2026, to_month=6)

    metered_flag = RecurringExpenseTemplate(
        organization_id=10,
        building_id=1,
        title="Αέριο",
        amount_base=Decimal("80.00"),
        start_year=2026,
        start_month=1,
        requires_meter_readings=True,
    )
    with pytest.raises(EngineValidationError, match="fresh meter readings"):
        generate_recurring_expenses(metered_flag, from_year=2026, from_month=1, to_year=2026, to_month=3)

    submeter_profile = AllocationProfileRecord(
        id=7,
        organization_id=10,
        building_id=1,
        name="Φυσικό Αέριο",
        code="gas",
        allocation_method="submeter",
    )
    metered_profile_tpl = RecurringExpenseTemplate(
        organization_id=10,
        building_id=1,
        title="Αέριο",
        allocation_profile_id=7,
        amount_base=Decimal("80.00"),
        start_year=2026,
        start_month=1,
    )
    with pytest.raises(EngineValidationError, match="submeter"):
        generate_recurring_expenses(
            metered_profile_tpl,
            from_year=2026,
            from_month=1,
            to_year=2026,
            to_month=3,
            profiles=[submeter_profile],
        )


# ---------------------------------------------------------------------------
# 3. build_monthly_actual_statement (GR/ES/IT, §2.3.3 ordering & 0% hiding)
# ---------------------------------------------------------------------------


def test_build_monthly_actual_statement_evdoxou_ordering_and_zero_hiding() -> None:
    building = _building(billing_model="monthly_actual")
    apts = _evdoxou_apartments()
    leases = _evdoxou_leases(closed_ids={6, 8})
    gr_config = CountryRegistry.resolve("GR")

    profiles = [
        AllocationProfileRecord(
            id=1,
            organization_id=10,
            building_id=1,
            name="Γενικά Κοινόχρηστα",
            code="general",
            allocation_method="per_mill",
            closed_unit_owner_pct=Decimal("30.0000"),
            is_default=True,
            shares=_evdoxou_profile_shares("general"),
        ),
        AllocationProfileRecord(
            id=2,
            organization_id=10,
            building_id=1,
            name="Θέρμανση / Πετρέλαιο",
            code="heating",
            allocation_method="per_mill",
            closed_unit_owner_pct=Decimal("30.0000"),
            shares=_evdoxou_profile_shares("heating"),
        ),
    ]

    # Intentionally pass heating bill BEFORE general bills, plus specific_bill and other-month bill
    bills = [
        ExpenseBillRecord(
            id=101,
            organization_id=10,
            building_id=1,
            allocation_profile_id=2,
            title="Συντήρηση Καυστήρα",
            category="heating",
            include_in_monthly_sheet=True,
            billing_year=2025,
            billing_month=11,
            bill_date=date(2025, 11, 10),
            amount_base=Decimal("200.00"),
        ),
        ExpenseBillRecord(
            id=102,
            organization_id=10,
            building_id=1,
            title="Καθαριότητα Σκάλας",
            category="cleaning",
            include_in_monthly_sheet=True,
            billing_year=2025,
            billing_month=11,
            bill_date=date(2025, 11, 5),
            amount_base=Decimal("100.00"),
        ),
        ExpenseBillRecord(
            id=103,
            organization_id=10,
            building_id=1,
            allocation_profile_id=1,
            title="ΔΕΗ Κοινοχρήστων",
            category="general",
            include_in_monthly_sheet=True,
            billing_year=2025,
            billing_month=11,
            bill_date=date(2025, 11, 8),
            amount_base=Decimal("400.00"),
        ),
        ExpenseBillRecord(
            id=104,
            organization_id=10,
            building_id=1,
            apartment_id=6,
            title="Ιδιωτική Επισκευή Β2",
            category="repair",
            payer_responsibility="owner",
            include_in_monthly_sheet=False,
            track_settlement=True,
            billing_year=2025,
            billing_month=11,
            bill_date=date(2025, 11, 12),
            amount_base=Decimal("250.00"),
        ),
        ExpenseBillRecord(
            id=105,
            organization_id=10,
            building_id=1,
            title="Παλαιό Έξοδο Οκτωβρίου",
            category="general",
            include_in_monthly_sheet=True,
            billing_year=2025,
            billing_month=10,
            bill_date=date(2025, 10, 15),
            amount_base=Decimal("999.00"),
        ),
    ]

    result = build_monthly_actual_statement(
        building,
        apts,
        leases,
        bills,
        year=2025,
        month=11,
        profiles=profiles,
        country_config=gr_config,
        due_date=date(2025, 11, 30),
        reference_date=date(2025, 11, 15),
    )

    # Single consolidated statement: 400 + 100 + 200 = 700.00
    assert result.statement.year == 2025
    assert result.statement.month == 11
    assert result.statement.total_amount == Decimal("700.00")
    assert result.total_amount == Decimal("700.00")
    assert result.total_tenant_charge + result.total_owner_charge == Decimal("700.00")
    assert [b.id for b in result.excluded_bills] == [104]

    # Display order: general first, then other non-heating (cleaning), then heating/oil (§2.3.3)
    assert [line.bill.title for line in result.bill_lines] == [
        "ΔΕΗ Κοινοχρήστων",
        "Καθαριότητα Σκάλας",
        "Συντήρηση Καυστήρα",
    ]
    assert [line.display_group for line in result.bill_lines] == [
        "general",
        "general",
        "heating",
    ]

    by_apt = result.by_apartment()

    # Ισόγειο (apt 1, open, 8% gen / 10% heat) sees all 3 lines in §2.3.3 order
    apt1 = by_apt[1]
    assert apt1.status == "Α"
    assert apt1.hidden_zero_share_bill_count == 0
    assert [item.bill.title for item in apt1.visible_lines] == [
        "ΔΕΗ Κοινοχρήστων",
        "Καθαριότητα Σκάλας",
        "Συντήρηση Καυστήρα",
    ]
    # General+Cleaning total 500 -> 9.40% = 47.00; Heating 200 -> 10 * (1 + 0.70*31/69)
    assert apt1.general_tenant_charge == Decimal("47.00")
    assert apt1.total_owner_charge == Decimal("0.00")

    # Γκαρσονιέρα (apt 11, open, 7% gen / 0% heat) hides the 0% heating line completely (§2.3.3)
    apt11 = by_apt[11]
    assert apt11.hidden_zero_share_bill_count == 1
    assert [item.bill.title for item in apt11.visible_lines] == [
        "ΔΕΗ Κοινοχρήστων",
        "Καθαριότητα Σκάλας",
    ]
    assert apt11.heating_tenant_charge == Decimal("0.00")
    assert apt11.heating_owner_charge == Decimal("0.00")

    # 2ος εξωτερικό (apt 6, closed) receives 30% owner share on both general and heating
    apt6 = by_apt[6]
    assert apt6.status == "Κ"
    assert apt6.display_name == "2ος εξωτερικό (κλειστό)"
    assert apt6.total_tenant_charge == Decimal("0.00")
    # General+Cleaning 500 * (0.30 * 9)% = 500 * 2.7% = 13.50; Heating 200 * (0.30 * 14)% = 8.40
    assert apt6.general_owner_charge == Decimal("13.50")
    assert apt6.heating_owner_charge == Decimal("8.40")
    assert apt6.total_owner_charge == Decimal("21.90")


def test_build_monthly_actual_statement_owner_bill_and_single_apartment_bill() -> None:
    building = _building(billing_model="monthly_actual")
    apts = [
        ApartmentRecord(id=1, organization_id=10, building_id=1, name="Α1"),
        ApartmentRecord(id=2, organization_id=10, building_id=1, name="Α2"),
    ]
    leases = [
        LeaseRecord(id=1, organization_id=10, apartment_id=1, tenant_name="T1", start_date=date(2025, 1, 1)),
        # Α2 closed
    ]
    bills = [
        # Owner-only monthly sheet bill: must NOT shift 70% of Α2 to Α1's tenant; 100% owner_charge
        ExpenseBillRecord(
            id=1,
            organization_id=10,
            building_id=1,
            title="Αποθεματικό Ιδιοκτητών",
            category="general",
            payer_responsibility="owner",
            include_in_monthly_sheet=True,
            billing_year=2025,
            billing_month=11,
            bill_date=date(2025, 11, 1),
            amount_base=Decimal("100.00"),
        ),
        # Single-apartment monthly bill for Α1 only
        ExpenseBillRecord(
            id=2,
            organization_id=10,
            building_id=1,
            apartment_id=1,
            title="Αντικατάσταση Κλειδαριάς Α1",
            category="general",
            payer_responsibility="tenant",
            include_in_monthly_sheet=True,
            billing_year=2025,
            billing_month=11,
            bill_date=date(2025, 11, 2),
            amount_base=Decimal("40.00"),
        ),
    ]

    profile = AllocationProfileRecord(
        organization_id=10,
        building_id=1,
        name="general",
        code="general",
        allocation_method="per_mill",
        is_default=True,
        shares=(
            AllocationProfileShareRecord(apartment_id=1, share_value=Decimal("600.0000")),
            AllocationProfileShareRecord(apartment_id=2, share_value=Decimal("400.0000")),
        ),
    )
    res = build_monthly_actual_statement(
        building,
        apts,
        leases,
        bills,
        year=2025,
        month=11,
        profiles=[profile],
    )
    by_apt = res.by_apartment()

    assert res.total_amount == Decimal("140.00")
    assert by_apt[1].total_owner_charge == Decimal("60.00")
    assert by_apt[1].total_tenant_charge == Decimal("40.00")
    assert len(by_apt[1].visible_lines) == 2

    # Α2 hides the single-apartment bill for Α1 (0% share)
    assert by_apt[2].total_owner_charge == Decimal("40.00")
    assert by_apt[2].total_tenant_charge == Decimal("0.00")
    assert by_apt[2].hidden_zero_share_bill_count == 1
    assert [line.bill.title for line in by_apt[2].visible_lines] == ["Αποθεματικό Ιδιοκτητών"]


def test_build_monthly_actual_statement_rejects_annual_model_and_empty_period() -> None:
    building_de = _building(billing_model="annual_budget_advance")
    apts = [ApartmentRecord(id=1, organization_id=10, building_id=1, name="Α1")]

    with pytest.raises(EngineValidationError, match="monthly_actual"):
        build_monthly_actual_statement(building_de, apts, [], [], year=2026, month=1)

    building_gr = _building(billing_model="monthly_actual")
    empty_res = build_monthly_actual_statement(building_gr, apts, [], [], year=2026, month=1)
    assert empty_res.statement.total_amount == Decimal("0.00")
    assert empty_res.bill_lines == ()


# ---------------------------------------------------------------------------
# 4. reconcile_annual_budget_advance (DE/FR/US)
# ---------------------------------------------------------------------------


def test_reconcile_annual_budget_advance_with_bills_and_verification_guard() -> None:
    building = _building(billing_model="annual_budget_advance", base_currency="EUR")
    de_style_config = CountryRegistry.resolve(
        "GR",
        building_overrides={
            "billing_model": "annual_budget_advance",
            "default_allocation_method": "per_sqm",
            "closed_unit_owner_pct": "100.00",
        },
    )
    apts = [
        ApartmentRecord(id=1, organization_id=10, building_id=1, name="W1", sqm=Decimal("50")),
        ApartmentRecord(id=2, organization_id=10, building_id=1, name="W2", sqm=Decimal("100")),
        ApartmentRecord(id=3, organization_id=10, building_id=1, name="W3", sqm=Decimal("50")),
    ]
    # W1 & W2 open all year, W3 open Jan-Jun and closed Jul-Dec
    leases = [
        LeaseRecord(id=1, organization_id=10, apartment_id=1, tenant_name="T1", start_date=date(2025, 1, 1)),
        LeaseRecord(id=2, organization_id=10, apartment_id=2, tenant_name="T2", start_date=date(2025, 1, 1)),
        LeaseRecord(
            id=3,
            organization_id=10,
            apartment_id=3,
            tenant_name="T3",
            start_date=date(2025, 1, 1),
            end_date=date(2026, 6, 15),
        ),
    ]
    # Total sqm = 200 -> W1=25%, W2=50%, W3=25%
    actual_bills = [
        ExpenseBillRecord(
            id=1,
            organization_id=10,
            building_id=1,
            title="H1 Operating Costs",
            billing_year=2026,
            billing_month=3,
            bill_date=date(2026, 3, 20),
            amount_base=Decimal("2000.00"),  # W1=500, W2=1000, W3(open)=500 tenant
        ),
        ExpenseBillRecord(
            id=2,
            organization_id=10,
            building_id=1,
            title="H2 Operating Costs",
            billing_year=2026,
            billing_month=9,
            bill_date=date(2026, 9, 20),
            amount_base=Decimal("2000.00"),  # W1=500, W2=1000, W3(closed)=500 owner
        ),
        # Specific bill excluded from annual budget reconciliation
        ExpenseBillRecord(
            id=3,
            organization_id=10,
            building_id=1,
            apartment_id=1,
            title="Private Repair",
            include_in_monthly_sheet=False,
            track_settlement=True,
            billing_year=2026,
            billing_month=5,
            bill_date=date(2026, 5, 10),
            amount_base=Decimal("500.00"),
        ),
    ]
    # Actuals: W1=1000, W2=2000, W3=500 tenant + 500 owner
    advances = [
        # W1 paid 12 * 75 = 900 -> owes +100.00 (charge_due)
        *[
            BudgetAdvanceEntry(apartment_id=1, period_year=2026, period_month=m, amount=Decimal("75.00"))
            for m in range(1, 13)
        ],
        # Plus unverified advance for W1 that MUST NOT be credited
        BudgetAdvanceEntry(
            apartment_id=1,
            period_year=2026,
            period_month=12,
            amount=Decimal("250.00"),
            verification_status="pending_review",
        ),
        # W2 paid 12 * 200 = 2400 -> refund -400.00 (refund_credit)
        *[
            BudgetAdvanceEntry(apartment_id=2, period_year=2026, period_month=m, amount=Decimal("200.00"))
            for m in range(1, 13)
        ],
        # W3 tenant paid 500.01 (0.01 dust -> settled!), owner paid 400.00 (owes +100.00)
        BudgetAdvanceEntry(
            apartment_id=3,
            period_year=2026,
            period_month=1,
            amount=Decimal("500.01"),
            payer_responsibility="tenant",
        ),
        BudgetAdvanceEntry(
            apartment_id=3,
            period_year=2026,
            period_month=7,
            amount=Decimal("400.00"),
            payer_responsibility="owner",
        ),
        # Out-of-year advance (2025) ignored
        BudgetAdvanceEntry(
            apartment_id=1,
            period_year=2025,
            period_month=12,
            amount=Decimal("999.00"),
        ),
    ]

    rec = reconcile_annual_budget_advance(
        building,
        apts,
        2026,
        advances,
        actual_bills=actual_bills,
        leases=leases,
        country_config=de_style_config,
        advance_installments=12,
    )

    assert rec.billing_model == "annual_budget_advance"
    assert rec.total_actual == Decimal("4000.00")
    assert rec.total_advances == Decimal("4200.01")
    assert rec.ignored_unverified_advances == Decimal("250.00")

    by_apt = rec.by_apartment()

    # W1: 1000 - 900 = +100.00
    assert by_apt[1].actual_total == Decimal("1000.00")
    assert by_apt[1].advances_total == Decimal("900.00")
    assert by_apt[1].net_settlement == Decimal("100.00")
    assert by_apt[1].settlement_direction == "charge_due"
    assert by_apt[1].suggested_periodic_advance == Decimal("83.33")

    # W2: 2000 - 2400 = -400.00
    assert by_apt[2].net_settlement == Decimal("-400.00")
    assert by_apt[2].settlement_direction == "refund_credit"
    assert by_apt[2].suggested_periodic_advance == Decimal("166.67")

    # W3: tenant 500 - 500.01 = 0.00 (dust); owner 500 - 400 = +100.00
    assert by_apt[3].tenant_net_settlement == Decimal("0.00")
    assert by_apt[3].owner_net_settlement == Decimal("100.00")
    assert by_apt[3].net_settlement == Decimal("99.99")
    assert by_apt[3].settlement_direction == "charge_due"

    assert rec.total_charge_due == Decimal("199.99")
    assert rec.total_refund_credit == Decimal("400.00")


def test_reconcile_annual_budget_advance_direct_mapping_and_validation() -> None:
    building_us = _building(billing_model="annual_budget_advance", base_currency="USD")
    apts = [
        ApartmentRecord(id=1, organization_id=10, building_id=1, name="1A"),
        ApartmentRecord(id=2, organization_id=10, building_id=1, name="1B"),
    ]

    rec = reconcile_annual_budget_advance(
        building_us,
        apts,
        2026,
        advances={1: Decimal("1200.00"), 2: Decimal("1200.01")},
        actual_charges_by_apartment={1: Decimal("1200.01"), 2: Decimal("1050.00")},
    )
    by_apt = rec.by_apartment()
    # 1200.01 - 1200.00 = 0.01 -> dust zeroed to 0.00 ("settled")
    assert by_apt[1].net_settlement == Decimal("0.00")
    assert by_apt[1].settlement_direction == "settled"
    # 1050.00 - 1200.01 = -150.01 ("refund_credit")
    assert by_apt[2].net_settlement == Decimal("-150.01")
    assert by_apt[2].settlement_direction == "refund_credit"

    # Wrong billing_model -> error
    with pytest.raises(EngineValidationError, match="annual_budget_advance"):
        reconcile_annual_budget_advance(
            _building(billing_model="monthly_actual"),
            apts,
            2026,
            advances={1: Decimal("100")},
        )

    # Supplying both actual_bills and actual_charges_by_apartment -> error
    with pytest.raises(EngineValidationError, match="not both"):
        reconcile_annual_budget_advance(
            building_us,
            apts,
            2026,
            advances={1: Decimal("100")},
            actual_bills=[
                ExpenseBillRecord(
                    organization_id=10,
                    building_id=1,
                    title="Bill",
                    billing_year=2026,
                    billing_month=1,
                    bill_date=date(2026, 1, 5),
                    amount_base=Decimal("100.00"),
                )
            ],
            actual_charges_by_apartment={1: Decimal("100.00")},
        )


# ---------------------------------------------------------------------------
# 5. Edge cases & purity check (zero framework / DB imports)
# ---------------------------------------------------------------------------


def test_validate_expense_bill_default_ref_and_reminder_boundaries() -> None:
    next_year = date.today().year + 1
    future_no_date = ExpenseBillRecord(
        organization_id=10,
        building_id=1,
        title="Αποθεματικό Επόμενου Έτους",
        billing_year=next_year,
        billing_month=6,
        bill_date=None,
        due_date=date(next_year, 6, 30),
        reminder_start_date=date(next_year, 5, 31),
        amount_base=Decimal("100.00"),
    )
    res_default = validate_expense_bill(future_no_date)
    assert res_default.is_future_period is True
    assert res_default.is_reminder_active is False

    # Future period with bill_date=None and reminder_start_date in preceding month
    assert validate_expense_bill(future_no_date, date(next_year, 5, 31)).is_reminder_active is True
    assert validate_expense_bill(future_no_date, date(next_year, 5, 30)).is_reminder_active is False

    # Current period with bill_date set and reminder_start_date == due_date == period_end
    current_bill = ExpenseBillRecord(
        organization_id=10,
        building_id=1,
        title="Εξόφληση Τρέχοντος Μήνα",
        billing_year=next_year,
        billing_month=6,
        bill_date=date(next_year, 6, 1),
        due_date=date(next_year, 6, 30),
        reminder_start_date=date(next_year, 6, 30),
        amount_base=Decimal("100.00"),
    )
    assert validate_expense_bill(current_bill, date(next_year, 6, 30)).is_reminder_active is True
    assert validate_expense_bill(current_bill, date(next_year, 6, 29)).is_reminder_active is False

    # Passing datetime instead of date raises clean EngineValidationError
    from datetime import datetime

    with pytest.raises(EngineValidationError, match="reference_date"):
        validate_expense_bill(future_no_date, datetime(next_year, 1, 1, 12, 0))


def test_recurring_phase_alignment_and_org_isolation() -> None:
    ref = date(2026, 3, 15)
    template = RecurringExpenseTemplate(
        organization_id=10,
        building_id=1,
        title="Τριμηνιαία Συντήρηση",
        amount_base=Decimal("90.00"),
        start_year=2026,
        start_month=1,
        interval_months=3,  # Phase grid: Jan, Apr, Jul, Oct
        end_year=2026,
        end_month=11,
        due_day=20,
    )
    # Unrelated org's bill in 2026-04 must NOT suppress generation for org 10
    other_org_bill = ExpenseBillRecord(
        organization_id=99,
        building_id=1,
        title="Τριμηνιαία Συντήρηση",
        billing_year=2026,
        billing_month=4,
        bill_date=None,
        amount_base=Decimal("90.00"),
    )
    generated = generate_recurring_expenses(
        template,
        from_year=2026,
        from_month=3,
        to_year=2026,
        to_month=10,
        reference_date=ref,
        existing_bills=[other_org_bill],
    )
    assert [(b.billing_year, b.billing_month) for b in generated] == [
        (2026, 4),
        (2026, 7),
        (2026, 10),
    ]

    # Requested range after template.end -> empty
    assert (
        generate_recurring_expenses(
            template,
            from_year=2026,
            from_month=12,
            to_year=2027,
            to_month=3,
            reference_date=ref,
        )
        == ()
    )


def test_build_monthly_actual_statement_per_sqm_without_profiles() -> None:
    building = _building(billing_model="monthly_actual")
    config = CountryRegistry.resolve(
        "GR",
        building_overrides={"default_allocation_method": "per_sqm"},
    )
    apts = [
        ApartmentRecord(id=1, organization_id=10, building_id=1, name="Α1", sqm=Decimal("50")),
        ApartmentRecord(id=2, organization_id=10, building_id=1, name="Α2", sqm=Decimal("100")),
    ]
    leases = [
        LeaseRecord(id=1, organization_id=10, apartment_id=1, tenant_name="T1", start_date=date(2025, 1, 1)),
        LeaseRecord(id=2, organization_id=10, apartment_id=2, tenant_name="T2", start_date=date(2025, 1, 1)),
    ]
    bills = [
        ExpenseBillRecord(
            id=1,
            organization_id=10,
            building_id=1,
            title="Κοινόχρηστα per sqm",
            category="general",
            include_in_monthly_sheet=True,
            billing_year=2026,
            billing_month=2,
            bill_date=date(2026, 2, 10),
            amount_base=Decimal("300.00"),
        )
    ]
    res = build_monthly_actual_statement(
        building,
        apts,
        leases,
        bills,
        year=2026,
        month=2,
        profiles=None,
        country_config=config,
    )
    by_apt = res.by_apartment()
    assert by_apt[1].total_tenant_charge == Decimal("100.00")
    assert by_apt[2].total_tenant_charge == Decimal("200.00")
    assert by_apt[1].visible_lines[0].allocation_method == "per_sqm"


def test_reconcile_annual_budget_custom_fiscal_year_and_payment_dates() -> None:
    building = _building(billing_model="annual_budget_advance", base_currency="GBP")
    apts = [
        ApartmentRecord(id=1, organization_id=10, building_id=1, name="Flat 1", sqm=Decimal("60")),
        ApartmentRecord(id=2, organization_id=10, building_id=1, name="Flat 2", sqm=Decimal("40")),
    ]
    leases = [
        LeaseRecord(id=1, organization_id=10, apartment_id=1, tenant_name="A", start_date=date(2025, 1, 1)),
        LeaseRecord(id=2, organization_id=10, apartment_id=2, tenant_name="B", start_date=date(2025, 1, 1)),
    ]
    fiscal_start = date(2026, 4, 6)
    fiscal_end = date(2027, 4, 5)
    bills = [
        # Inside 2026-04..2027-04 fiscal window
        ExpenseBillRecord(
            id=1,
            organization_id=10,
            building_id=1,
            title="Summer Maintenance",
            billing_year=2026,
            billing_month=8,
            bill_date=date(2026, 8, 5),
            amount_base=Decimal("500.00"),
        ),
        ExpenseBillRecord(
            id=2,
            organization_id=10,
            building_id=1,
            title="Winter Heating",
            billing_year=2027,
            billing_month=2,
            bill_date=date(2027, 2, 5),
            amount_base=Decimal("500.00"),
        ),
        # Outside window (2026-03 and 2027-05)
        ExpenseBillRecord(
            id=3,
            organization_id=10,
            building_id=1,
            title="Prior Year",
            billing_year=2026,
            billing_month=3,
            bill_date=date(2026, 3, 20),
            amount_base=Decimal("999.00"),
        ),
        ExpenseBillRecord(
            id=4,
            organization_id=10,
            building_id=1,
            title="Next Year",
            billing_year=2027,
            billing_month=5,
            bill_date=date(2027, 5, 1),
            amount_base=Decimal("888.00"),
        ),
    ]
    # Advances identified strictly via payment_date (period_year/month=None)
    advances = [
        BudgetAdvanceEntry(apartment_id=1, amount=Decimal("650.00"), payment_date=date(2026, 10, 1)),
        BudgetAdvanceEntry(apartment_id=2, amount=Decimal("300.00"), payment_date=date(2027, 3, 1)),
        # Prior payment outside custom fiscal dates ignored
        BudgetAdvanceEntry(apartment_id=2, amount=Decimal("500.00"), payment_date=date(2026, 4, 5)),
    ]
    config = CountryRegistry.resolve(
        "GR",
        building_overrides={
            "billing_model": "annual_budget_advance",
            "default_allocation_method": "per_sqm",
            "base_currency": "GBP",
        },
    )
    rec = reconcile_annual_budget_advance(
        building,
        apts,
        2026,
        advances,
        actual_bills=bills,
        leases=leases,
        country_config=config,
        period_start=fiscal_start,
        period_end=fiscal_end,
    )
    by_apt = rec.by_apartment()
    assert rec.total_actual == Decimal("1000.00")
    assert rec.total_advances == Decimal("950.00")
    assert by_apt[1].net_settlement == Decimal("-50.00")  # 600 - 650
    assert by_apt[2].net_settlement == Decimal("100.00")  # 400 - 300


def test_billing_cycle_engine_has_zero_framework_imports() -> None:
    forbidden = ("sqlalchemy", "fastapi", "app.repositories", "app.iam", "app.db")
    modules = (
        "app/engines/_billing_rules.py",
        "app/engines/_billing_recurring.py",
        "app/engines/_billing_annual.py",
        "app/engines/billing_cycle_engine.py",
        "app/engines/__init__.py",
    )
    for rel_path in modules:
        src = Path(rel_path).read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden), f"{rel_path}: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(forbidden), f"{rel_path}: {node.module}"


def test_engines_package_exports_receipt_and_advance_apis() -> None:
    import app.engines as engines

    for name in (
        "ReceiptTarget",
        "ReceiptAllocationLine",
        "ReceiptAllocationResult",
        "plan_receipt_allocations",
        "ADVANCE_ALLOWED_TRANSITIONS",
        "AdvanceCommitmentInput",
        "ActualShareInput",
        "AdvanceSettlementPlan",
        "AdvanceCancellationPlan",
        "can_transition_advance_status",
        "require_advance_transition",
        "plan_advance_settlement",
        "plan_advance_cancellation",
    ):
        assert hasattr(engines, name), f"app.engines missing export {name}"


# ---------------------------------------------------------------------------
# 6. Step 16: precomputed allocations, frozen obligors & standalone exclusion
# ---------------------------------------------------------------------------


def test_monthly_statement_excludes_standalone_ownership_and_void_bills() -> None:
    building = _building(billing_model="monthly_actual")
    apts = [
        ApartmentRecord(id=1, organization_id=10, building_id=1, name="Α1"),
        ApartmentRecord(id=2, organization_id=10, building_id=1, name="Α2"),
    ]
    leases = [
        LeaseRecord(id=1, organization_id=10, apartment_id=1, tenant_name="T1", start_date=date(2025, 1, 1)),
        LeaseRecord(id=2, organization_id=10, apartment_id=2, tenant_name="T2", start_date=date(2025, 1, 1)),
    ]
    profile = AllocationProfileRecord(
        id=1,
        organization_id=10,
        building_id=1,
        name="Γενικά",
        code="general",
        allocation_method="per_mill",
        is_default=True,
        shares=(
            AllocationProfileShareRecord(apartment_id=1, share_value=Decimal("500")),
            AllocationProfileShareRecord(apartment_id=2, share_value=Decimal("500")),
        ),
    )
    bills = [
        ExpenseBillRecord(
            id=1,
            organization_id=10,
            building_id=1,
            title="ΔΕΗ Κοινοχρήστων",
            billing_year=2026,
            billing_month=4,
            amount_base=Decimal("100.00"),
            collection_mode="common_charges",
            status="issued",
        ),
        ExpenseBillRecord(
            id=2,
            organization_id=10,
            building_id=1,
            apartment_id=1,
            title="Αυτοτελές Αέριο",
            billing_year=2026,
            billing_month=4,
            amount_base=Decimal("70.86"),
            collection_mode="standalone",
            status="issued",
        ),
        ExpenseBillRecord(
            id=3,
            organization_id=10,
            building_id=1,
            apartment_id=1,
            title="Ιδιωτική Επισκευή",
            billing_year=2026,
            billing_month=4,
            amount_base=Decimal("250.00"),
            collection_mode="standalone",
            silo="ownership",
            beneficiary_type="unit_owner",
            beneficiary_unit_owner_id=9,
            status="issued",
        ),
        ExpenseBillRecord(
            id=4,
            organization_id=10,
            building_id=1,
            title="Ακυρωμένη Δαπάνη",
            billing_year=2026,
            billing_month=4,
            amount_base=Decimal("90.00"),
            collection_mode="common_charges",
            status="void",
        ),
    ]
    res = build_monthly_actual_statement(building, apts, leases, bills, year=2026, month=4, profiles=[profile])
    assert [ln.bill.id for ln in res.bill_lines] == [1]
    assert [b.id for b in res.excluded_bills] == [2, 3, 4]
    assert res.total_amount == Decimal("100.00")

    # Mismatched currency raises
    usd_bill = replace(bills[0], id=5, base_currency="USD")
    with pytest.raises(EngineValidationError, match="currency"):
        build_monthly_actual_statement(building, apts, leases, [usd_bill], year=2026, month=4, profiles=[profile])


def test_monthly_statement_with_precomputed_submeter_allocation_and_assessments() -> None:
    building = _building(billing_model="monthly_actual")
    apts = [
        ApartmentRecord(id=1, organization_id=10, building_id=1, name="Ισόγειο"),
        ApartmentRecord(id=2, organization_id=10, building_id=1, name="4ος"),
        ApartmentRecord(id=3, organization_id=10, building_id=1, name="Γκαρσονιέρα"),
    ]
    leases = [
        LeaseRecord(id=101, organization_id=10, apartment_id=1, tenant_name="T1", start_date=date(2025, 1, 1)),
        LeaseRecord(id=102, organization_id=10, apartment_id=2, tenant_name="T2", start_date=date(2025, 1, 1)),
        LeaseRecord(id=103, organization_id=10, apartment_id=3, tenant_name="T3", start_date=date(2025, 1, 1)),
    ]
    payers = [
        LeasePayerRecord(id=201, organization_id=10, lease_id=101, payer_name="P1", split_type="percentage", split_value=Decimal("100")),
        LeasePayerRecord(id=202, organization_id=10, lease_id=102, payer_name="P2", split_type="percentage", split_value=Decimal("100")),
        LeasePayerRecord(id=203, organization_id=10, lease_id=103, payer_name="P3", split_type="percentage", split_value=Decimal("100")),
    ]
    profiles = [
        AllocationProfileRecord(
            id=1,
            organization_id=10,
            building_id=1,
            name="Γενικά",
            code="general",
            allocation_method="per_mill",
            is_default=True,
            shares=(
                AllocationProfileShareRecord(apartment_id=1, share_value=Decimal("200")),
                AllocationProfileShareRecord(apartment_id=2, share_value=Decimal("500")),
                AllocationProfileShareRecord(apartment_id=3, share_value=Decimal("300")),
            ),
        ),
        AllocationProfileRecord(
            id=2,
            organization_id=10,
            building_id=1,
            name="Φυσικό Αέριο",
            code="heating",
            allocation_method="submeter",
        ),
    ]
    bills = [
        ExpenseBillRecord(
            id=10,
            organization_id=10,
            building_id=1,
            allocation_profile_id=1,
            title="Καθαριότητα",
            billing_year=2026,
            billing_month=3,
            amount_base=Decimal("100.00"),
            collection_mode="common_charges",
            status="issued",
        ),
        ExpenseBillRecord(
            id=11,
            organization_id=10,
            building_id=1,
            allocation_profile_id=2,
            title="Φυσικό Αέριο 18/03",
            billing_year=2026,
            billing_month=3,
            amount_base=Decimal("209.40"),
            collection_mode="common_charges",
            status="issued",
        ),
    ]
    # Precomputed submeter allocation covers ONLY apts 2 & 3 (4ος & Γκαρσονιέρα)
    submeter_alloc = ExpenseAllocationResult(
        allocation_method="submeter",
        total_amount=Decimal("209.40"),
        total_allocated=Decimal("209.40"),
        total_tenant_charge=Decimal("209.40"),
        total_owner_charge=Decimal("0.00"),
        closed_unit_owner_pct=Decimal("0.00"),
        closed_unit_rule_applied=False,
        lines=(
            ApartmentAllocationLine(2, "4ος", "4ος", "Α", Decimal("116.19"), Decimal("116.19"), Decimal("33.8411"), Decimal("70.86"), Decimal("70.86"), Decimal("0.00")),
            ApartmentAllocationLine(3, "Γκαρσονιέρα", "Γκαρσονιέρα", "Α", Decimal("227.15"), Decimal("227.15"), Decimal("66.1589"), Decimal("138.54"), Decimal("138.54"), Decimal("0.00")),
        ),
    )

    stmt_res = build_monthly_actual_statement(
        building,
        apts,
        leases,
        bills,
        year=2026,
        month=3,
        profiles=profiles,
        precomputed_allocations={11: submeter_alloc},
    )
    assert stmt_res.total_amount == Decimal("309.40")
    by_apt = stmt_res.by_apartment()
    # Apt 1 did not participate in submeter -> hidden_zero_share_bill_count == 1
    assert by_apt[1].hidden_zero_share_bill_count == 1
    assert by_apt[1].total_tenant_charge == Decimal("20.00")
    assert by_apt[2].total_tenant_charge == Decimal("120.86")  # 50.00 + 70.86
    assert by_apt[3].total_tenant_charge == Decimal("168.54")  # 30.00 + 138.54

    assess_res = build_period_assessments(stmt_res, [], payers, statement_id=77)
    # Exactly ONE consolidated receivable assessment per (period, apartment, obligor)
    assert [(a.apartment_id, a.lease_payer_id, a.amount_due) for a in assess_res.assessments] == [
        (1, 201, Decimal("20.00")),
        (2, 202, Decimal("120.86")),
        (3, 203, Decimal("168.54")),
    ]
    assert assess_res.total_amount_due == Decimal("309.40")
    # Cost-breakdown lines are non-receivable common_charges lines with zero paid
    assert len(assess_res.cost_breakdown_lines) == 5
    assert all(
        cb.collection_mode == "common_charges" and cb.amount_paid == Decimal("0.00") and cb.status == "unpaid"
        for cb in assess_res.cost_breakdown_lines
    )

    # Validation errors on bad precomputed allocations
    bad_total = replace(submeter_alloc, total_allocated=Decimal("200.00"))
    with pytest.raises(EngineValidationError, match="expected bill amount|inconsistent"):
        build_monthly_actual_statement(
            building, apts, leases, bills, year=2026, month=3, profiles=profiles,
            precomputed_allocations={11: replace(bad_total, lines=(submeter_alloc.lines[0],))},
        )
    unknown_apt = replace(
        submeter_alloc,
        lines=(
            replace(submeter_alloc.lines[0], apartment_id=999),
            submeter_alloc.lines[1],
        ),
    )
    with pytest.raises(EngineValidationError, match="unknown apartment_id"):
        build_monthly_actual_statement(
            building, apts, leases, bills, year=2026, month=3, profiles=profiles,
            precomputed_allocations={11: unknown_apt},
        )


def test_frozen_per_obligor_expense_allocations_aggregate_and_reject_direct_payments() -> None:
    building = _building(billing_model="monthly_actual")
    apts = [ApartmentRecord(id=1, organization_id=10, building_id=1, name="Α1")]
    leases = [LeaseRecord(id=101, organization_id=10, apartment_id=1, tenant_name="Roommates", start_date=date(2025, 1, 1))]
    bills = [
        ExpenseBillRecord(
            id=1, organization_id=10, building_id=1, title="ΔΕΗ", billing_year=2026, billing_month=5,
            amount_base=Decimal("60.00"), collection_mode="common_charges", status="issued",
        ),
        ExpenseBillRecord(
            id=2, organization_id=10, building_id=1, title="Νερό", billing_year=2026, billing_month=5,
            amount_base=Decimal("15.00"), collection_mode="common_charges", status="issued",
        ),
    ]
    frozen_rows = [
        ExpenseAllocationRecord(
            id=1, organization_id=10, building_id=1, expense_bill_id=1, apartment_id=1,
            lease_id=101, lease_payer_id=11, payer_responsibility="tenant", share_pct=Decimal("66.6667"),
            currency="EUR", amount_due=Decimal("40.00"), collection_mode="common_charges",
        ),
        ExpenseAllocationRecord(
            id=2, organization_id=10, building_id=1, expense_bill_id=1, apartment_id=1,
            lease_id=101, lease_payer_id=12, payer_responsibility="tenant", share_pct=Decimal("33.3333"),
            currency="EUR", amount_due=Decimal("20.00"), collection_mode="common_charges",
        ),
        ExpenseAllocationRecord(
            id=3, organization_id=10, building_id=1, expense_bill_id=2, apartment_id=1,
            lease_id=101, lease_payer_id=11, payer_responsibility="tenant", share_pct=Decimal("66.6667"),
            currency="EUR", amount_due=Decimal("10.00"), collection_mode="common_charges",
        ),
        ExpenseAllocationRecord(
            id=4, organization_id=10, building_id=1, expense_bill_id=2, apartment_id=1,
            lease_id=101, lease_payer_id=12, payer_responsibility="tenant", share_pct=Decimal("33.3333"),
            currency="EUR", amount_due=Decimal("5.00"), collection_mode="common_charges",
        ),
    ]

    stmt_res = build_monthly_actual_statement(
        building, apts, leases, bills, year=2026, month=5, expense_allocations=frozen_rows
    )
    # Empty lease_payers list proves assessments used the frozen per-obligor rows directly
    assess_res = build_period_assessments(stmt_res, [], [], statement_id=88)
    assert [(a.apartment_id, a.lease_payer_id, a.amount_due) for a in assess_res.assessments] == [
        (1, 11, Decimal("50.00")),
        (1, 12, Decimal("25.00")),
    ]
    assert len(assess_res.cost_breakdown_lines) == 4
    assert all(cb.collection_mode == "common_charges" and cb.amount_paid == Decimal("0.00") for cb in assess_res.cost_breakdown_lines)

    # Reject standalone allocation record targeting an included monthly bill
    bad_mode = replace(frozen_rows[0], collection_mode="standalone")
    with pytest.raises(EngineValidationError, match="common_charges"):
        build_monthly_actual_statement(
            building, apts, leases, [bills[0]], year=2026, month=5,
            expense_allocations=[bad_mode, frozen_rows[1]],
        )

    # Reject cost-breakdown row carrying a direct payment (bypassing domain __post_init__)
    bad_paid = replace(frozen_rows[0])
    object.__setattr__(bad_paid, "amount_paid", Decimal("10.00"))
    with pytest.raises(EngineValidationError, match="payment allocations"):
        build_monthly_actual_statement(
            building, apts, leases, [bills[0]], year=2026, month=5,
            expense_allocations=[bad_paid, frozen_rows[1]],
        )

    # Reject providing both precomputed_allocations and expense_allocations for the same bill
    precomp = stmt_res.bill_lines[0].allocation
    with pytest.raises(EngineValidationError, match="both precomputed_allocations and expense_allocations"):
        build_monthly_actual_statement(
            building, apts, leases, [bills[0]], year=2026, month=5,
            precomputed_allocations={1: precomp},
            expense_allocations=frozen_rows[:2],
        )

    # Reject injected standalone bill inside build_period_assessments
    standalone_line = replace(
        stmt_res.bill_lines[0],
        bill=replace(bills[0], collection_mode="standalone", include_in_monthly_sheet=False, track_settlement=True),
    )
    with pytest.raises(EngineValidationError, match="non-common-charges"):
        build_period_assessments(replace(stmt_res, bill_lines=(standalone_line,)), [], [], statement_id=88)

    # Reject common_charges cost-breakdown lines passed into reconcile_expense_allocations
    standalone_bill = replace(
        bills[0],
        collection_mode="standalone",
        include_in_monthly_sheet=False,
        track_settlement=True,
        apartment_id=1,
    )
    with pytest.raises(EngineValidationError, match="collection_mode='common_charges'"):
        reconcile_expense_allocations(standalone_bill, frozen_rows[:2])

    # Reject payment allocation mixing common_charge_assessment with expense_allocation_id
    assess = CommonChargeAssessmentRecord(
        id=50, organization_id=10, statement_id=88, apartment_id=1,
        lease_id=101, lease_payer_id=11, amount_due=Decimal("50.00"),
    )
    pmt = PaymentRecord(
        id=60, organization_id=10, building_id=1, apartment_id=1,
        payment_date=date(2026, 5, 10), amount_base=Decimal("50.00"), verification_status="verified",
    )
    mixed_pa = PaymentAllocationRecord(
        organization_id=10, payment_id=60, target_type="common_charge_assessment",
        common_charge_assessment_id=50, expense_allocation_id=1, allocated_amount=Decimal("50.00"),
    )
    with pytest.raises(EngineValidationError, match="cannot also target"):
        reconcile_assessments([assess], [pmt], [mixed_pa])


def test_monthly_statement_kwd_three_decimal_precision() -> None:
    building = _building(billing_model="monthly_actual", base_currency="KWD")
    apts = [ApartmentRecord(id=1, organization_id=10, building_id=1, name="Α1")]
    leases = [LeaseRecord(id=1, organization_id=10, apartment_id=1, tenant_name="T1", start_date=date(2025, 1, 1))]
    bill = ExpenseBillRecord(
        id=1, organization_id=10, building_id=1, title="Utility",
        billing_year=2026, billing_month=5, base_currency="KWD", currency_original="KWD",
        amount_base=Decimal("10.125"), collection_mode="common_charges", status="issued",
    )
    kwd_alloc = ExpenseAllocationRecord(
        id=1, organization_id=10, building_id=1, expense_bill_id=1, apartment_id=1,
        lease_id=1, lease_payer_id=11, payer_responsibility="tenant",
        share_pct=Decimal("100.0000"), currency="KWD", amount_due=Decimal("10.125"),
        collection_mode="common_charges",
    )
    res = build_monthly_actual_statement(
        building, apts, leases, [bill], year=2026, month=5, expense_allocations=[kwd_alloc]
    )
    assert res.statement.currency == "KWD"
    assert res.total_amount == Decimal("10.125")
    assert res.by_apartment()[1].total_tenant_charge == Decimal("10.125")
    assess_res = build_period_assessments(res, [], [], statement_id=99)
    assert assess_res.total_amount_due == Decimal("10.125")
    assert assess_res.assessments[0].amount_due == Decimal("10.125")
