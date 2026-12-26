from __future__ import annotations

import subprocess
import sys
import uuid
from dataclasses import FrozenInstanceError
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_DOWN, localcontext

import pytest

from app.domain import (
    ACTIVE_INGESTION_JOB_STATUSES,
    APARTMENT_OCR_MONTHLY_LIMIT,
    BUILDING_OCR_MONTHLY_LIMIT,
    EXPENSE_BILL_INGESTION_SOURCES,
    EXPENSE_BILL_VERIFICATION_STATUSES,
    INGESTION_JOB_STATUSES,
    SUPPLY_ACCOUNT_AUDIT_EVENTS,
    BillIngestionJobRecord,
    OcrMonthlyQuotaRecord,
    OcrQuotaStatus,
    UtilitySupplyAccountRecord,
    default_ocr_monthly_limit,
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    DocumentTemplateRecord,
    IamAuditLogRecord,
    IamEmergencyDelegationRecord,
    IamMagicLinkRecord,
    IamOrganizationRecord,
    IamSessionRecord,
    IamUserRecord,
    IamUserRoleRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilPurchaseAllocationRecord,
    OilPurchaseRecord,
    OilTankBalanceRecord,
    OilTankSettlementPayerRecord,
    OilTankSettlementRecord,
    PaymentAllocationRecord,
    PaymentRecord,
    ReserveFundEntryRecord,
    UnitOwnerRecord,
    LeaseRentTermRecord,
    RentChargeBeneficiaryRecord,
    RentChargePayerRecord,
    RentChargeRecord,
    RentCorrectionRecord,
    RentSettlementRecord,
)
from app.repositories.rent_interfaces import RentRepositoryPort
from app.engines._common import (
    EngineValidationError,
    currency_minor_units,
    money_calculation_context,
    quantize_cash,
    quantize_money,
)


@pytest.mark.parametrize(
    ("currency", "places", "below", "tie", "rounded_down", "rounded_up"),
    [
        ("JPY", 0, "9.4999", "9.5", "9", "10"),
        (" eur ", 2, "9.9949", "9.995", "9.99", "10.00"),
        ("KWD", 3, "9.99949", "9.9995", "9.999", "10.000"),
        ("CLF", 4, "9.999949", "9.99995", "9.9999", "10.0000"),
    ],
)
def test_iso_currency_quantization(currency, places, below, tie, rounded_down, rounded_up) -> None:
    assert currency_minor_units(currency) == places
    for amount, expected in ((below, rounded_down), (tie, rounded_up), (f"-{tie}", f"-{rounded_up}")):
        result = quantize_money(amount, currency=currency)
        assert result.as_tuple() == Decimal(expected).as_tuple()

    zero = quantize_money("-0.00001", currency=currency)
    assert zero.as_tuple() == (0, (0,), -places)


@pytest.mark.parametrize("currency", ["ZZZ", "uſd", "", "BTC"])
def test_unknown_iso_currency_has_no_default_precision(currency: str) -> None:
    with pytest.raises(EngineValidationError, match="Unknown ISO 4217"):
        quantize_money("1.2345", currency=currency)


def test_iso_code_without_minor_units_is_rejected_for_amounts() -> None:
    with pytest.raises(EngineValidationError, match="XAU has no defined minor units"):
        currency_minor_units("XAU")


def test_accounting_rounding_preserves_the_explicit_scale_entry_point() -> None:
    assert str(quantize_money("1.2345")) == "1.23"
    assert str(quantize_money("1.2345", decimals=3)) == "1.235"
    with pytest.raises(EngineValidationError, match="either currency or decimals"):
        quantize_money("1.2345", decimals=2, currency="KWD")


@pytest.mark.parametrize(
    ("amount", "cash_step", "expected"),
    [
        ("1.024999999999999999999999999999999999", "0.05", "1.00"),
        ("1.025", "0.05", "1.05"),
        ("-1.025", "0.05", "-1.05"),
        ("-0.024", "0.05", "0.00"),
        ("1.049", "0.10", "1.00"),
    ],
)
def test_cash_rounding_uses_one_exact_step(amount: str, cash_step: str, expected: str) -> None:
    assert str(quantize_cash(amount, currency="CHF", cash_step=cash_step)) == expected


def test_cash_step_is_independent_from_accounting_precision() -> None:
    assert str(quantize_money("1.024", currency="CHF")) == "1.02"
    assert str(quantize_cash("104.9", currency="JPY", cash_step="10")) == "100"
    assert str(quantize_cash("1.0025", currency="KWD", cash_step="0.005")) == "1.005"


@pytest.mark.parametrize("cash_step", ["0", "-0.05", "0.015", "NaN"])
def test_invalid_cash_step_is_rejected(cash_step: str) -> None:
    with pytest.raises(EngineValidationError, match="cash_step"):
        quantize_cash("1", currency="CHF", cash_step=cash_step)


def test_calculation_precision_is_independent_and_local() -> None:
    with localcontext() as outer:
        outer.prec = 3
        outer.rounding = ROUND_DOWN
        with money_calculation_context(precision=12):
            per_day = Decimal(1) / Decimal(7)
        assert per_day == Decimal("0.142857142857")
        assert str(quantize_money(per_day, currency="KWD")) == "0.143"
        assert str(quantize_money("99.9995", currency="KWD")) == "100.000"
        assert str(quantize_money("9" * 36 + ".995", currency="EUR")) == "1" + "0" * 36 + ".00"
        assert Decimal(1) / Decimal(7) == Decimal("0.142")
        assert outer.prec == 3
        assert outer.rounding == ROUND_DOWN


def test_domain_package_has_zero_framework_dependencies() -> None:
    """Importing app.domain in a fresh interpreter must not load SQLAlchemy, FastAPI, or Pydantic."""
    code = (
        "import sys, app.domain; "
        "forbidden = [m for m in ('sqlalchemy', 'fastapi', 'pydantic') if m in sys.modules]; "
        "assert not forbidden, f'Forbidden imports loaded: {forbidden}'; "
        "print('CLEAN_DOMAIN_IMPORTS')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CLEAN_DOMAIN_IMPORTS" in result.stdout


def test_rent_records_are_public_uuid_frozen_and_decimal_based() -> None:
    now = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)
    term = LeaseRentTermRecord(
        organization_id=7,
        lease_id=12,
        monthly_amount=Decimal("600.00"),
        valid_from=date(2026, 1, 1),
        valid_to=date(2026, 12, 31),
        coverage_from=date(2026, 1, 15),
        currency="EUR",
        snapshot={"policy_version": "v2"},
    )
    charge = RentChargeRecord(
        organization_id=7,
        lease_id=12,
        rent_term_id=3,
        period_start=date(2026, 12, 1),
        period_end=date(2027, 1, 1),
        contractual_amount=Decimal("600.00"),
        amount_due=Decimal("600.00"),
        issued_at=now,
        calculation_snapshot={"days": 31},
    )
    payer = RentChargePayerRecord(
        organization_id=7,
        rent_charge_id=4,
        payer_id=9,
        amount_responsible=Decimal("360.00"),
        allocation_value=Decimal("60"),
    )
    beneficiary = RentChargeBeneficiaryRecord(
        organization_id=7,
        rent_charge_id=4,
        beneficiary_id=21,
        amount_expected=Decimal("600.00"),
        ownership_right="full_ownership",
    )
    settlement = RentSettlementRecord(
        organization_id=7,
        rent_charge_payer_id=5,
        amount=Decimal("100.00"),
        settlement_type="correction",
        reason="approved adjustment",
        effective_at=now,
    )

    for record in (term, charge, payer, beneficiary, settlement):
        assert not hasattr(record, "__dict__")
        assert uuid.UUID(record.public_uuid).version == 4
    assert isinstance(term.monthly_amount, Decimal)
    assert RentCorrectionRecord is RentSettlementRecord
    with pytest.raises(FrozenInstanceError):
        charge.amount_due = Decimal("1")  # type: ignore[misc]


def test_rent_records_reject_invalid_intervals_amounts_and_naive_snapshots() -> None:
    with pytest.raises(ValueError, match="monthly_amount"):
        LeaseRentTermRecord(
            organization_id=1,
            lease_id=1,
            monthly_amount=Decimal("-1"),
            valid_from=date(2026, 1, 1),
        )
    with pytest.raises(ValueError, match="validity interval"):
        LeaseRentTermRecord(
            organization_id=1,
            lease_id=1,
            monthly_amount=Decimal("1"),
            valid_from=date(2026, 2, 1),
            valid_to=date(2026, 1, 1),
        )
    with pytest.raises(ValueError, match="timezone-aware"):
        RentSettlementRecord(
            organization_id=1,
            rent_charge_payer_id=1,
            amount=Decimal("1"),
            settlement_type="historical",
            reason="backfill",
            effective_at=datetime(2026, 1, 1),
        )
    with pytest.raises(ValueError, match="unsupported settlement_type"):
        RentSettlementRecord(
            organization_id=1,
            rent_charge_payer_id=1,
            amount=Decimal("1"),
            settlement_type="unknown",
            reason="bad input",
            effective_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )


def test_rent_repository_port_requires_organization_scope_and_batch_operations() -> None:
    annotations = RentRepositoryPort.list_rent_charges_by_uuids.__annotations__
    assert "organization_id" in annotations
    assert "public_uuids" in annotations
    assert RentRepositoryPort.list_rent_charges_by_uuids.__name__ == "list_rent_charges_by_uuids"


def test_all_domain_records_are_frozen_and_slotted() -> None:
    now = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)
    today = date(2026, 12, 11)

    records = [
        BuildingRecord(organization_id=1, name="Ευδόξου 26"),
        ApartmentRecord(organization_id=1, building_id=1, name="1ος εξωτερικό"),
        UnitOwnerRecord(organization_id=1, apartment_id=1, owner_name="Χατζηκωνσταντίνου Αχιλλέας"),
        AllocationProfileShareRecord(apartment_id=1, share_value=Decimal("9.0000")),
        AllocationProfileRecord(organization_id=1, building_id=1, name="Γενικά Κοινόχρηστα"),
        LeaseRecord(
            organization_id=1,
            apartment_id=1,
            tenant_name="Κοσσίδας Γιώργος",
            start_date=today,
        ),
        LeasePayerRecord(organization_id=1, lease_id=1, payer_name="ΟΠΕΚΑ"),
        OilTankBalanceRecord(organization_id=1, building_id=1, measured_at=now),
        OilPurchaseRecord(
            organization_id=1,
            building_id=1,
            purchase_date=today,
            liters=Decimal("1000.0000"),
            price_per_liter=Decimal("1.2500"),
            total_cost=Decimal("1250.0000"),
        ),
        CommonChargeStatementRecord(organization_id=1, building_id=1, year=2026, month=12),
        CommonChargeAssessmentRecord(
            organization_id=1,
            statement_id=1,
            apartment_id=1,
            amount_due=Decimal("75.5000"),
        ),
        ExpenseBillRecord(
            organization_id=1,
            building_id=1,
            title="ΔΕΗ Κοινοχρήστων",
            billing_year=2026,
            billing_month=12,
            amount_base=Decimal("120.0000"),
        ),
        PaymentRecord(
            organization_id=1,
            building_id=1,
            apartment_id=1,
            payment_date=today,
            amount_base=Decimal("75.5000"),
        ),
        PaymentAllocationRecord(
            organization_id=1,
            payment_id=1,
            allocated_amount=Decimal("75.5000"),
        ),
        IamOrganizationRecord(name="Διαχείριση Ακινήτων Αθηνών"),
        IamUserRecord(email="admin@koinohrista.local"),
        IamUserRoleRecord(
            organization_id=1,
            user_id=1,
            scope_type="building",
            scope_id=1,
            role="building_admin",
        ),
        IamEmergencyDelegationRecord(
            organization_id=1,
            grantor_user_id=1,
            delegate_email="heir@koinohrista.local",
        ),
        IamMagicLinkRecord(
            token_hash="a" * 64,
            organization_id=1,
            scope_type="lease",
            scope_id=1,
            expires_at=now,
        ),
        IamSessionRecord(
            token_hash="b" * 64,
            organization_id=1,
            user_id=1,
            active_role="building_admin",
            expires_at=now,
        ),
        IamAuditLogRecord(
            organization_id=1,
            action="break_glass_access",
            entity_type="building",
            entity_uuid=str(uuid.uuid4()),
            new_value_json={"mode": "read"},
        ),
        DocumentTemplateRecord(
            organization_id=1,
            template_key="receipt",
        ),
    ]

    for rec in records:
        assert not hasattr(rec, "__dict__"), f"{type(rec).__name__} should use slots=True"
        if hasattr(rec, "public_uuid"):
            parsed_uuid = uuid.UUID(rec.public_uuid)
            assert parsed_uuid.version == 4

    with pytest.raises(FrozenInstanceError):
        records[0].name = "Changed"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        records[3].share_value = Decimal("10.0000")  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        records[11].title = "Changed"  # type: ignore[misc]
    with pytest.raises(TypeError):
        BuildingRecord(name="Missing Org")  # type: ignore[call-arg]


def test_apartment_record_rejects_removed_mill_fields() -> None:
    apartment = ApartmentRecord(
        organization_id=1,
        building_id=1,
        name="Ισόγειο",
    )

    assert not hasattr(apartment, "general_mills")
    assert not hasattr(apartment, "heating_mills")
    assert not hasattr(apartment, "elevator_mills")
    with pytest.raises(TypeError):
        ApartmentRecord(
            organization_id=1,
            building_id=1,
            name="Ισόγειο",
            general_mills=Decimal("500"),
        )


def test_building_has_oil_tank_override_logic() -> None:
    b_default = BuildingRecord(organization_id=1, name="Ευδόξου 26", includes_utilities=True)
    assert b_default.has_oil_tank is True

    b_disabled_override = BuildingRecord(
        organization_id=1,
        name="Ευδόξου 26",
        includes_utilities=True,
        module_overrides={"has_oil_tank": False},
        oil_tank_length_cm=Decimal("200.0000"),
        oil_tank_width_cm=Decimal("100.0000"),
    )
    assert b_disabled_override.has_oil_tank is False
    assert b_disabled_override.oil_tank_length_cm == Decimal("200.0000")

    b_no_utils_enabled = BuildingRecord(
        organization_id=1,
        name="Ποσειδώνος 65",
        includes_utilities=False,
        module_overrides={"has_oil_tank": True},
    )
    assert b_no_utils_enabled.has_oil_tank is True


def test_ledger_domain_records_calculations_and_defaults() -> None:
    assessment = CommonChargeAssessmentRecord(
        organization_id=1,
        statement_id=10,
        apartment_id=3,
        lease_payer_id=5,
        payer_responsibility="tenant",
        amount_due=Decimal("82.4500"),
        amount_paid=Decimal("30.0000"),
        status="partially_paid",
    )
    assert assessment.balance_due == Decimal("52.4500")

    future_bill = ExpenseBillRecord(
        organization_id=1,
        building_id=1,
        title="Απολύμανση Ιανουαρίου",
        billing_year=2027,
        billing_month=1,
        amount_base=Decimal("90.0000"),
        bill_date=None,
        reminder_start_date=date(2027, 1, 5),
        include_in_monthly_sheet=False,
        track_settlement=True,
        payer_responsibility="owner",
    )
    assert future_bill.bill_date is None
    assert future_bill.track_settlement is True

    owner_payment = PaymentRecord(
        organization_id=1,
        building_id=1,
        apartment_id=3,
        unit_owner_id=2,
        payer_type="owner",
        payment_date=date(2026, 12, 11),
        currency_original="GBP",
        amount_original=Decimal("100.0000"),
        exchange_rate_to_base=Decimal("1.1700"),
        base_currency="EUR",
        amount_base=Decimal("117.0000"),
        withholding_tax_amount=Decimal("0.0000"),
        verification_status="pending_review",
    )
    assert owner_payment.lease_id is None
    assert owner_payment.unit_owner_id == 2
    assert owner_payment.verification_status == "pending_review"


def test_apartment_country_agnostic_json_fields_defaults_and_immutability() -> None:
    apt_a = ApartmentRecord(organization_id=1, building_id=1, name="Α1")
    apt_b = ApartmentRecord(organization_id=1, building_id=1, name="Α2")

    assert apt_a.property_identifiers == {}
    assert apt_a.property_identifiers is not apt_b.property_identifiers

    apt_full = ApartmentRecord(
        organization_id=1,
        building_id=1,
        name="Β1",
        property_identifiers={
            "kaek": "050681234001",
            "atak": "12345678901",
            "tax_zone": "B",
        },
    )
    assert apt_full.property_identifiers["kaek"] == "050681234001"

    with pytest.raises(FrozenInstanceError):
        apt_full.property_identifiers = {}  # type: ignore[misc]


def test_unit_owner_temporal_ownership_defaults_and_is_current() -> None:
    default_owner = UnitOwnerRecord(
        organization_id=1,
        apartment_id=1,
        owner_name="Χατζηκωνσταντίνου Αχιλλέας",
    )
    assert default_owner.ownership_type == "full_ownership"
    assert default_owner.valid_from is None
    assert default_owner.valid_to is None
    assert default_owner.acquisition_reason == "initial"
    assert default_owner.deed_reference is None
    assert default_owner.is_active is True
    assert default_owner.is_current is True

    ended_owner = UnitOwnerRecord(
        organization_id=1,
        apartment_id=1,
        owner_name="Παλαιός Ιδιοκτήτης",
        ownership_type="bare_ownership",
        valid_from=date(2020, 1, 1),
        valid_to=date(2026, 11, 30),
        acquisition_reason="purchase",
        deed_reference="Συμβόλαιο 1234/2020",
        is_active=True,
    )
    assert ended_owner.is_current is False

    inactive_owner = UnitOwnerRecord(
        organization_id=1,
        apartment_id=1,
        owner_name="Ανενεργός Επικαρπωτής",
        ownership_type="usufruct",
        acquisition_reason="inheritance",
        is_active=False,
    )
    assert inactive_owner.is_current is False

    inactive_and_ended = UnitOwnerRecord(
        organization_id=1,
        apartment_id=1,
        owner_name="Πλήρως Ληγμένος",
        valid_to=date(2025, 5, 1),
        is_active=False,
    )
    assert inactive_and_ended.is_current is False

    with pytest.raises(FrozenInstanceError):
        ended_owner.ownership_type = "full_ownership"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        ended_owner.valid_to = None  # type: ignore[misc]


def test_iam_domain_records_defaults_and_immutability() -> None:
    now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)

    org = IamOrganizationRecord(name="Koinohrista Org")
    assert org.subscription_tier == "free"
    assert org.is_active is True
    assert org.subscription_status == "active"
    assert org.trial_ends_at is None
    assert org.grace_ends_at is None
    assert org.current_period_ends_at is None
    assert org.max_buildings is None
    assert org.max_units is None
    assert org.billing_customer_id is None

    user_a = IamUserRecord(email="a@example.com")
    user_b = IamUserRecord(email="b@example.com")
    assert user_a.is_platform_admin is False
    assert user_a.locale_country_code == "GR"
    assert user_a.ui_language == "el"
    assert user_a.reporting_currency == "EUR"
    assert user_a.tax_residence_country == "GR"
    assert user_a.preferred_messaging == "email"
    assert user_a.font_scale_pct == 100
    assert user_a.theme_mode == "light"
    assert user_a.emergency_inactivity_days == 90
    assert user_a.is_active is True
    assert user_a.webauthn_json == {}
    assert user_a.ui_preferences_json == {}
    assert user_a.webauthn_json is not user_b.webauthn_json
    assert user_a.ui_preferences_json is not user_b.ui_preferences_json

    role = IamUserRoleRecord(
        organization_id=1,
        user_id=2,
        scope_type="unit",
        scope_id=10,
        role="property_manager",
        is_read_only=True,
        granted_by_user_id=1,
    )
    assert role.is_read_only is True
    assert role.revoked_at is None

    delegation = IamEmergencyDelegationRecord(
        organization_id=1,
        grantor_user_id=1,
        delegate_email="delegate@example.com",
    )
    assert delegation.scope_type == "organization"
    assert delegation.status == "inactive"
    assert delegation.inactivity_threshold_days == 90

    link_a = IamMagicLinkRecord(
        token_hash="c" * 64,
        organization_id=1,
        scope_type="lease",
        expires_at=now,
    )
    link_b = IamMagicLinkRecord(
        token_hash="d" * 64,
        organization_id=1,
        scope_type="lease",
        expires_at=now,
    )
    assert link_a.permissions_json == {}
    assert link_a.permissions_json is not link_b.permissions_json

    session = IamSessionRecord(
        token_hash="e" * 64,
        organization_id=1,
        user_id=2,
        active_role="unit_owner",
        expires_at=now,
    )
    assert session.revoked_at is None
    assert session.last_seen_at is None

    audit = IamAuditLogRecord(
        organization_id=1,
        action="break_glass_activate",
        entity_type="emergency_delegation",
    )
    assert audit.id is None
    assert audit.actor_user_id is None
    assert audit.actor_magic_link_id is None
    assert audit.ip_address is None
    assert audit.entity_uuid is None
    assert audit.old_value_json is None
    assert audit.new_value_json is None
    assert audit.created_at is None

    with pytest.raises(FrozenInstanceError):
        user_a.email = "other@example.com"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        role.role = "tenant"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        delegation.status = "active"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        session.active_role = "tenant"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        audit.action = "tampered"  # type: ignore[misc]

    tmpl = DocumentTemplateRecord(organization_id=1, template_key="notice")
    assert tmpl.scope_type == "organization"
    assert tmpl.scope_id is None
    assert tmpl.lang == "el"
    with pytest.raises(FrozenInstanceError):
        tmpl.template_key = "receipt"  # type: ignore[misc]


def test_expense_bill_ingestion_fields_defaults_and_overrides() -> None:
    manual = ExpenseBillRecord(
        organization_id=1,
        building_id=1,
        title="ΔΕΗ Κοινοχρήστων",
        billing_year=2026,
        billing_month=12,
        amount_base=Decimal("120.0000"),
    )
    assert manual.contract_number is None
    assert manual.payment_reference_code is None
    assert manual.ingestion_source == "manual"
    assert manual.verification_status == "verified"

    ocr = ExpenseBillRecord(
        organization_id=1,
        building_id=1,
        title="ΕΥΔΑΠ",
        billing_year=2026,
        billing_month=12,
        amount_base=Decimal("45.2000"),
        contract_number="123456789012",
        payment_reference_code="RF18539007547034",
        ingestion_source="camera_ocr",
        verification_status="pending_review",
    )
    assert ocr.ingestion_source in EXPENSE_BILL_INGESTION_SOURCES
    assert ocr.verification_status in EXPENSE_BILL_VERIFICATION_STATUSES
    with pytest.raises(FrozenInstanceError):
        ocr.verification_status = "verified"  # type: ignore[misc]

    # Ingestion fields must be added only to ExpenseBillRecord.
    for cls in (CommonChargeStatementRecord, PaymentAllocationRecord):
        assert "ingestion_source" not in cls.__dataclass_fields__
    assert "contract_number" not in PaymentRecord.__dataclass_fields__


def test_default_ocr_monthly_limits() -> None:
    assert BUILDING_OCR_MONTHLY_LIMIT == 25
    assert APARTMENT_OCR_MONTHLY_LIMIT == 15
    assert default_ocr_monthly_limit("building") == 25
    assert default_ocr_monthly_limit("apartment") == 15
    with pytest.raises(ValueError):
        default_ocr_monthly_limit("organization")


def test_ocr_quota_status_and_monthly_quota_record() -> None:
    status = OcrQuotaStatus(used_count=10, limit_count=25)
    assert status.remaining_count == 15
    assert status.is_exhausted is False

    over = OcrQuotaStatus(used_count=30, limit_count=25)
    assert over.remaining_count == 0
    assert over.is_exhausted is True

    with pytest.raises(ValueError):
        OcrQuotaStatus(used_count=-1, limit_count=25)
    with pytest.raises(ValueError):
        OcrQuotaStatus(used_count=0, limit_count=25, remaining_count=-5)

    default_status = OcrQuotaStatus.for_default_scope(
        organization_id=1, scope_type="apartment", scope_id=7, year=2026, month=12
    )
    assert (default_status.used_count, default_status.limit_count, default_status.remaining_count) == (0, 15, 15)

    quota_b = OcrMonthlyQuotaRecord(organization_id=1, scope_type="building", scope_id=1, year=2026, month=12)
    quota_a = OcrMonthlyQuotaRecord(
        organization_id=1, scope_type="apartment", scope_id=3, year=2026, month=12, used_count=15
    )
    assert quota_b.limit_count == 25
    assert quota_b.remaining_count == 25
    assert quota_a.limit_count == 15
    assert quota_a.is_exhausted is True

    snapshot = quota_a.to_status()
    assert isinstance(snapshot, OcrQuotaStatus)
    assert (snapshot.scope_type, snapshot.scope_id, snapshot.remaining_count) == ("apartment", 3, 0)

    custom = OcrMonthlyQuotaRecord(
        organization_id=1, scope_type="building", scope_id=1, year=2026, month=12, limit_count=50
    )
    assert custom.limit_count == 50
    with pytest.raises(ValueError):
        OcrMonthlyQuotaRecord(organization_id=1, scope_type="unit", scope_id=1, year=2026, month=12)
    with pytest.raises(FrozenInstanceError):
        quota_b.used_count = 3  # type: ignore[misc]


def test_utility_supply_account_and_ingestion_job_records() -> None:
    account = UtilitySupplyAccountRecord(
        organization_id=1, scope_type="building", scope_id=1, provider_code="gr_dei_common"
    )
    assert account.polling_enabled is True
    assert account.polling_interval_hours == 24
    assert account.last_status == "ok"
    assert account.is_auto_paused is False
    paused = UtilitySupplyAccountRecord(
        organization_id=1,
        scope_type="building",
        scope_id=1,
        provider_code="gr_eydap_common",
        consecutive_failures=5,
        last_status="blocked_captcha",
    )
    assert paused.is_auto_paused is True

    job_a = BillIngestionJobRecord(
        organization_id=1, scope_type="building", scope_id=1, source_type="camera_ocr", file_sha256="f" * 64
    )
    job_b = BillIngestionJobRecord(
        organization_id=1, scope_type="building", scope_id=1, source_type="email_inbox", file_sha256="e" * 64,
        status="failed",
    )
    assert job_a.status == "pending_review"
    assert job_a.parser_tier == "deterministic"
    assert job_a.is_active_for_dedup is True
    assert job_b.is_active_for_dedup is False
    assert job_a.extracted_payload_json == {}
    assert job_a.validation_warnings_json == []
    assert job_a.extracted_payload_json is not job_b.extracted_payload_json
    assert uuid.UUID(job_a.public_uuid).version == 4

    assert set(ACTIVE_INGESTION_JOB_STATUSES) < set(INGESTION_JOB_STATUSES)
    assert all(ev.startswith("supply_account_") for ev in SUPPLY_ACCOUNT_AUDIT_EVENTS)

    for rec in (account, job_a, OcrQuotaStatus(used_count=0, limit_count=1)):
        assert not hasattr(rec, "__dict__")
    with pytest.raises(FrozenInstanceError):
        job_a.status = "confirmed"  # type: ignore[misc]


def test_oil_settlement_reserve_and_expense_allocation_records() -> None:
    now = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    today = date(2026, 12, 22)

    purchase_alloc = OilPurchaseAllocationRecord(
        organization_id=1,
        oil_purchase_id=10,
        apartment_id=2,
        share_pct=Decimal("25.0000"),
        allocated_liters=Decimal("250.0000"),
        allocated_amount=Decimal("312.5000"),
    )
    settlement_payer = OilTankSettlementPayerRecord(
        organization_id=1,
        settlement_id=3,
        lease_payer_id=5,
        payer_name="Ενοικιαστής Α",
        split_pct=Decimal("50.0000"),
        gross_amount=Decimal("100.0000"),
        offset_amount=Decimal("20.0000"),
        net_amount=Decimal("80.0000"),
        offset_details=[{"bill_uuid": str(uuid.uuid4()), "amount": "20.00"}],
    )
    settlement = OilTankSettlementRecord(
        organization_id=1,
        building_id=1,
        apartment_id=2,
        lease_id=7,
        oil_tank_balance_id=9,
        settlement_type="move_out",
        settlement_date=today,
        remaining_liters=Decimal("400.0000"),
        share_pct=Decimal("25.0000"),
        gross_amount=Decimal("200.0000"),
        offset_amount=Decimal("40.0000"),
        net_amount=Decimal("160.0000"),
        created_at=now,
        payers=(settlement_payer,),
    )
    reserve_entry = ReserveFundEntryRecord(
        organization_id=1,
        building_id=1,
        entry_date=today,
        entry_type="withdrawal",
        amount=Decimal("160.0000"),
        source_type="oil_move_out",
        oil_tank_settlement_id=3,
        created_at=now,
    )
    expense_alloc = ExpenseAllocationRecord(
        organization_id=1,
        expense_bill_id=12,
        apartment_id=2,
        lease_id=7,
        lease_payer_id=5,
        payer_name="Ενοικιαστής Α",
        share_pct=Decimal("50.0000"),
        amount_due=Decimal("100.0000"),
        amount_paid=Decimal("35.0000"),
        status="partially_paid",
    )

    for rec in (purchase_alloc, settlement_payer, settlement, reserve_entry, expense_alloc):
        assert not hasattr(rec, "__dict__")
        assert uuid.UUID(rec.public_uuid).version == 4

    assert purchase_alloc.payer_responsibility == "tenant"
    assert purchase_alloc.is_closed_unit is False
    assert settlement.currency == "EUR"
    assert settlement.valuation_method == "fifo_layers"
    assert settlement.status == "confirmed"
    assert settlement.manual_override is False
    assert settlement.valuation_snapshot == {}
    assert settlement.payers == (settlement_payer,)
    assert reserve_entry.party_type == "building"
    assert reserve_entry.manual_override is False
    assert expense_alloc.balance_due == Decimal("65.0000")

    bill = ExpenseBillRecord(
        organization_id=1,
        building_id=1,
        title="Πετρέλαιο Move-In",
        billing_year=2026,
        billing_month=12,
        amount_base=Decimal("200.0000"),
        lease_id=7,
        entry_direction="charge",
        origin_type="oil_move_in",
        manual_override=True,
    )
    assert bill.lease_id == 7
    assert bill.entry_direction == "charge"
    assert bill.origin_type == "oil_move_in"
    assert bill.manual_override is True

    default_bill = ExpenseBillRecord(
        organization_id=1,
        building_id=1,
        title="Κοινόχρηστα",
        billing_year=2026,
        billing_month=12,
        amount_base=Decimal("100.0000"),
    )
    assert default_bill.lease_id is None
    assert default_bill.entry_direction == "charge"
    assert default_bill.origin_type == "manual"
    assert default_bill.manual_override is False

    alloc = PaymentAllocationRecord(
        organization_id=1,
        payment_id=1,
        allocated_amount=Decimal("35.0000"),
        target_type="specific_bill",
        payment_domain="private_bill",
        expense_bill_id=12,
        expense_allocation_id=44,
    )
    assert alloc.expense_allocation_id == 44

    default_alloc = PaymentAllocationRecord(
        organization_id=1,
        payment_id=1,
        allocated_amount=Decimal("35.0000"),
    )
    assert default_alloc.expense_allocation_id is None

    with pytest.raises(FrozenInstanceError):
        settlement.net_amount = Decimal("0.0000")  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        expense_alloc.amount_paid = Decimal("100.0000")  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        reserve_entry.amount = Decimal("1.0000")  # type: ignore[misc]


def test_financial_relationship_key_isolates_co_owners_and_roommates() -> None:
    from app.domain.ledger import (
        ActualPayerRef,
        BENEFICIARY_TYPES,
        FINANCIAL_SILOS,
        FinancialRelationshipKey,
    )

    assert {"building", "ownership", "tenancy"} == FINANCIAL_SILOS
    assert {"building", "unit_owner"} == BENEFICIARY_TYPES

    roommate_a = FinancialRelationshipKey(
        organization_id=1,
        building_id=10,
        apartment_id=101,
        payer_responsibility="tenant",
        payer_role="co_tenant",
        silo="tenancy",
        beneficiary_type="building",
        beneficiary_id=10,
        currency="eur",
        lease_id=50,
        lease_payer_id=501,
    )
    roommate_b = FinancialRelationshipKey(
        organization_id=1,
        building_id=10,
        apartment_id=101,
        payer_responsibility="tenant",
        payer_role="co_tenant",
        silo="tenancy",
        beneficiary_type="building",
        beneficiary_id=10,
        currency="EUR",
        lease_id=50,
        lease_payer_id=502,
    )
    assert roommate_a.currency == "EUR"
    assert roommate_a != roommate_b
    assert len({roommate_a, roommate_b}) == 2

    co_owner_a = FinancialRelationshipKey(
        organization_id=1,
        building_id=10,
        apartment_id=101,
        payer_responsibility="owner",
        payer_role="co_owner",
        silo="ownership",
        beneficiary_type="unit_owner",
        beneficiary_id=201,
        currency="EUR",
        unit_owner_id=201,
    )
    co_owner_b = FinancialRelationshipKey(
        organization_id=1,
        building_id=10,
        apartment_id=101,
        payer_responsibility="owner",
        payer_role="co_owner",
        silo="ownership",
        beneficiary_type="unit_owner",
        beneficiary_id=202,
        currency="EUR",
        unit_owner_id=202,
    )
    assert co_owner_a != co_owner_b
    assert len({roommate_a, roommate_b, co_owner_a, co_owner_b}) == 4
    assert not hasattr(roommate_a, "__dict__")
    with pytest.raises(FrozenInstanceError):
        roommate_a.currency = "USD"  # type: ignore[misc]

    # Invalid tenant / owner / beneficiary / currency combinations
    with pytest.raises(ValueError, match="lease_id and lease_payer_id"):
        FinancialRelationshipKey(
            organization_id=1,
            building_id=10,
            apartment_id=101,
            payer_responsibility="tenant",
            payer_role="primary_tenant",
            silo="tenancy",
            beneficiary_type="building",
            beneficiary_id=10,
        )
    with pytest.raises(ValueError, match="must not set unit_owner_id"):
        FinancialRelationshipKey(
            organization_id=1,
            building_id=10,
            apartment_id=101,
            payer_responsibility="tenant",
            payer_role="primary_tenant",
            silo="tenancy",
            beneficiary_type="building",
            beneficiary_id=10,
            lease_id=50,
            lease_payer_id=501,
            unit_owner_id=201,
        )
    with pytest.raises(ValueError, match="unit_owner_id"):
        FinancialRelationshipKey(
            organization_id=1,
            building_id=10,
            apartment_id=101,
            payer_responsibility="owner",
            payer_role="full_owner",
            silo="ownership",
            beneficiary_type="building",
            beneficiary_id=10,
        )
    with pytest.raises(ValueError, match="must not set lease_id"):
        FinancialRelationshipKey(
            organization_id=1,
            building_id=10,
            apartment_id=101,
            payer_responsibility="owner",
            payer_role="full_owner",
            silo="ownership",
            beneficiary_type="building",
            beneficiary_id=10,
            unit_owner_id=201,
            lease_id=50,
        )
    with pytest.raises(ValueError, match="building beneficiary_id"):
        FinancialRelationshipKey(
            organization_id=1,
            building_id=10,
            apartment_id=101,
            payer_responsibility="owner",
            payer_role="full_owner",
            silo="building",
            beneficiary_type="building",
            beneficiary_id=99,
            unit_owner_id=201,
        )
    with pytest.raises(ValueError, match="silo"):
        FinancialRelationshipKey(
            organization_id=1,
            building_id=10,
            apartment_id=101,
            payer_responsibility="owner",
            payer_role="full_owner",
            silo="unknown",
            beneficiary_type="building",
            beneficiary_id=10,
            unit_owner_id=201,
        )
    with pytest.raises(ValueError, match="currency"):
        FinancialRelationshipKey(
            organization_id=1,
            building_id=10,
            apartment_id=101,
            payer_responsibility="owner",
            payer_role="full_owner",
            silo="ownership",
            beneficiary_type="building",
            beneficiary_id=10,
            currency="EURO",
            unit_owner_id=201,
        )

    # Distinct actual payer (no IAM user required), obligor, and recording user
    third_party = ActualPayerRef(
        display_name="  Πατέρας Ενοίκου  ",
        party_kind="third_party",
        reference="BANK-REF-1",
    )
    assert third_party.display_name == "Πατέρας Ενοίκου"
    assert third_party.user_id is None
    assert not hasattr(third_party, "__dict__")

    payment = PaymentRecord(
        organization_id=1,
        building_id=10,
        apartment_id=101,
        payment_date=date(2026, 12, 23),
        amount_base=Decimal("100.0000"),
        lease_id=50,
        lease_payer_id=501,
        actual_payer=third_party,
        recorded_by_user_id=9,
    )
    assert payment.actual_payer == third_party
    assert payment.lease_payer_id == 501
    assert payment.recorded_by_user_id == 9

    with pytest.raises(ValueError, match="display_name"):
        ActualPayerRef(display_name="   ")
    with pytest.raises(ValueError, match="party_kind"):
        ActualPayerRef(display_name="Α", party_kind="unknown")


def test_collection_mode_submeter_participants_and_meter_snapshots() -> None:
    from app.domain.building import (
        COLLECTION_MODES,
        MeterReadingSnapshotRecord,
        SubmeterParticipantRecord,
        SubmeterRecord,
    )

    assert COLLECTION_MODES == {"common_charges", "standalone"}

    p_4th = SubmeterParticipantRecord(apartment_id=4, profile_id=1, meter_id=10)
    p_studio = SubmeterParticipantRecord(apartment_id=5, profile_id=1, meter_id=11)
    assert not hasattr(p_4th, "share_value")
    assert not hasattr(p_4th, "previous_reading")
    assert uuid.UUID(p_4th.public_uuid).version == 4

    profile = AllocationProfileRecord(
        organization_id=1,
        building_id=1,
        name="Φυσικό αέριο",
        allocation_method="submeter",
        default_collection_mode="standalone",
        participants=(p_4th, p_studio),
    )
    assert profile.default_collection_mode == "standalone"
    assert len(profile.participants) == 2

    with pytest.raises(ValueError, match="duplicate submeter participant"):
        AllocationProfileRecord(
            organization_id=1,
            building_id=1,
            name="Φυσικό αέριο",
            allocation_method="submeter",
            participants=(p_4th, SubmeterParticipantRecord(apartment_id=4)),
        )
    with pytest.raises(ValueError, match="default_collection_mode"):
        AllocationProfileRecord(
            organization_id=1,
            building_id=1,
            name="Bad",
            default_collection_mode="invalid",
        )

    bill = ExpenseBillRecord(
        organization_id=1,
        building_id=1,
        title="Φυσικό αέριο",
        billing_year=2026,
        billing_month=12,
        amount_base=Decimal("506.7000"),
        collection_mode="standalone",
    )
    assert bill.collection_mode == "standalone"
    with pytest.raises(ValueError, match="collection_mode"):
        ExpenseBillRecord(
            organization_id=1,
            building_id=1,
            title="Bad",
            billing_year=2026,
            billing_month=12,
            amount_base=Decimal("10.0000"),
            collection_mode="bad_mode",
        )

    meter = SubmeterRecord(
        organization_id=1,
        building_id=1,
        apartment_id=4,
        meter_code=" GAS-4 ",
        unit=" hours ",
        initial_reading=Decimal("100.0000"),
        initial_reading_date=date(2026, 1, 1),
        rollover_max=Decimal("9999.0000"),
        profile_id=1,
    )
    assert meter.meter_code == "GAS-4"
    assert meter.unit == "hours"
    assert not hasattr(meter, "__dict__")
    with pytest.raises(ValueError, match="exceed rollover_max"):
        SubmeterRecord(
            organization_id=1,
            building_id=1,
            apartment_id=4,
            meter_code="GAS-4",
            unit="hours",
            initial_reading=Decimal("10000.0000"),
            initial_reading_date=date(2026, 1, 1),
            rollover_max=Decimal("9999.0000"),
        )

    snapshot = MeterReadingSnapshotRecord(
        organization_id=1,
        building_id=1,
        apartment_id=4,
        meter_id=10,
        expense_bill_id=99,
        reading_date=date(2026, 12, 15),
        current_reading=Decimal("140.0000"),
        previous_reading=Decimal("100.0000"),
        previous_reading_date=date(2026, 1, 1),
        consumption_delta=Decimal("40.0000"),
        reading_type="settlement",
        unit="hours",
        period_start=date(2026, 11, 1),
        period_end=date(2026, 12, 15),
        allocated_amount=Decimal("184.1400"),
        is_frozen=True,
    )
    assert snapshot.is_frozen is True
    assert snapshot.allocated_amount == Decimal("184.1400")
    assert not hasattr(snapshot, "__dict__")
    with pytest.raises(FrozenInstanceError):
        snapshot.current_reading = Decimal("200.0000")  # type: ignore[misc]
    with pytest.raises(ValueError, match="reading_type"):
        MeterReadingSnapshotRecord(
            organization_id=1,
            building_id=1,
            apartment_id=4,
            meter_id=10,
            reading_date=date(2026, 12, 15),
            current_reading=Decimal("140.0000"),
            reading_type="unknown",
        )
    with pytest.raises(ValueError, match="period_start"):
        MeterReadingSnapshotRecord(
            organization_id=1,
            building_id=1,
            apartment_id=4,
            meter_id=10,
            reading_date=date(2026, 12, 15),
            current_reading=Decimal("140.0000"),
            reading_type="estimate",
            period_start=date(2026, 12, 20),
            period_end=date(2026, 12, 15),
        )


def test_finance_transaction_contracts_and_port() -> None:
    from app.domain.ledger import (
        ADVANCE_REQUEST_STATUSES,
        CREDIT_ENTRY_TYPES,
        CREDIT_SOURCE_TYPES,
        PROVIDER_FUNDING_SOURCES,
        RECEIVABLE_TARGET_TYPES,
        REVERSAL_ENTRY_TYPES,
        AdvanceCommitmentRecord,
        AdvanceRequestRecord,
        CreditEntryRecord,
        CreditSourceRecord,
        FinancialRelationshipKey,
        ProviderPaymentRecord,
        ReceivableTargetRef,
        ReversalEntryRecord,
    )
    from app.repositories.interfaces import FinanceLedgerRepositoryPort

    assert "manager_personal" in PROVIDER_FUNDING_SOURCES
    assert {"common_charge_assessment", "expense_allocation", "rent_charge_payer", "advance_request_payer"} == RECEIVABLE_TARGET_TYPES
    assert {"overpayment", "prepayment", "advance_settlement", "third_party_expense", "correction", "opening_balance"} == CREDIT_SOURCE_TYPES
    assert {"application", "refund", "reversal"} == CREDIT_ENTRY_TYPES
    assert {"draft", "issued", "settled", "cancelled"} == ADVANCE_REQUEST_STATUSES
    assert "inter_silo_settlement" in REVERSAL_ENTRY_TYPES

    today = date(2026, 12, 23)
    now = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)

    rel = FinancialRelationshipKey(
        organization_id=1,
        building_id=10,
        apartment_id=101,
        payer_responsibility="tenant",
        payer_role="primary_tenant",
        silo="tenancy",
        beneficiary_type="building",
        beneficiary_id=10,
        currency="EUR",
        lease_id=50,
        lease_payer_id=501,
    )

    # Provider payment
    provider_pmt = ProviderPaymentRecord(
        organization_id=1,
        building_id=10,
        expense_bill_id=77,
        payment_date=today,
        amount=Decimal("70.0000"),
        currency="eur",
        funding_source="manager_personal",
        payer_name="Διαχειριστής",
        recorded_by_user_id=9,
        idempotency_key="prov-70",
    )
    assert provider_pmt.currency == "EUR"
    assert uuid.UUID(provider_pmt.public_uuid).version == 4
    assert not hasattr(provider_pmt, "__dict__")
    with pytest.raises(FrozenInstanceError):
        provider_pmt.amount = Decimal("1.0000")  # type: ignore[misc]
    with pytest.raises(ValueError, match="funding_source"):
        ProviderPaymentRecord(
            organization_id=1,
            building_id=10,
            expense_bill_id=77,
            payment_date=today,
            amount=Decimal("10.0000"),
            funding_source="invalid",
        )
    with pytest.raises(ValueError, match="positive Decimal"):
        ProviderPaymentRecord(
            organization_id=1,
            building_id=10,
            expense_bill_id=77,
            payment_date=today,
            amount=Decimal("0.0000"),
        )

    # Receivable target ref
    target = ReceivableTargetRef(
        target_type="common_charge_assessment",
        target_id=12,
        target_uuid=str(uuid.uuid4()),
        currency="eur",
        relationship=rel,
        due_date=today,
    )
    assert target.currency == "EUR"
    with pytest.raises(ValueError, match="relationship.currency"):
        ReceivableTargetRef(
            target_type="common_charge_assessment",
            target_id=12,
            target_uuid=str(uuid.uuid4()),
            currency="USD",
            relationship=rel,
        )

    # Credit source
    credit_src = CreditSourceRecord(
        organization_id=1,
        relationship=rel,
        source_type="overpayment",
        original_amount=Decimal("50.0000"),
        effective_date=today,
        currency="eur",
        payment_id=5,
        recorded_by_user_id=9,
    )
    assert credit_src.currency == "EUR"
    assert credit_src.is_restricted is False
    assert uuid.UUID(credit_src.public_uuid).version == 4
    with pytest.raises(ValueError, match="relationship.currency"):
        CreditSourceRecord(
            organization_id=1,
            relationship=rel,
            source_type="overpayment",
            original_amount=Decimal("50.0000"),
            effective_date=today,
            currency="GBP",
        )
    with pytest.raises(ValueError, match="relationship.organization_id"):
        CreditSourceRecord(
            organization_id=2,
            relationship=rel,
            source_type="overpayment",
            original_amount=Decimal("50.0000"),
            effective_date=today,
        )

    # Credit entries
    credit_app = CreditEntryRecord(
        organization_id=1,
        credit_source_id=1,
        entry_type="application",
        amount=Decimal("32.0000"),
        effective_date=today,
        target=target,
        counterpart_ref="pair-1",
    )
    assert credit_app.amount == Decimal("32.0000")
    credit_refund = CreditEntryRecord(
        organization_id=1,
        credit_source_id=1,
        entry_type="refund",
        amount=Decimal("18.0000"),
        effective_date=today,
    )
    assert credit_refund.target is None
    with pytest.raises(ValueError, match="requires target"):
        CreditEntryRecord(
            organization_id=1,
            credit_source_id=1,
            entry_type="application",
            amount=Decimal("10.0000"),
            effective_date=today,
        )
    with pytest.raises(ValueError, match="requires reverses_entry_id"):
        CreditEntryRecord(
            organization_id=1,
            credit_source_id=1,
            entry_type="reversal",
            amount=Decimal("10.0000"),
            effective_date=today,
        )

    # Advance request & commitment
    adv_req = AdvanceRequestRecord(
        organization_id=1,
        building_id=10,
        title="  Προκαταβολή Πετρελαίου  ",
        total_requested=Decimal("1000.0000"),
        currency="eur",
        status="settled",
        settled_at=now,
    )
    assert adv_req.title == "Προκαταβολή Πετρελαίου"
    assert adv_req.currency == "EUR"
    with pytest.raises(ValueError, match="timezone-aware"):
        AdvanceRequestRecord(
            organization_id=1,
            building_id=10,
            title="Oil",
            total_requested=Decimal("1000.0000"),
            settled_at=datetime(2026, 12, 23, 10, 0),
        )

    pending_commit = AdvanceCommitmentRecord(
        organization_id=1,
        advance_request_id=1,
        relationship=rel,
        requested_amount=Decimal("200.0000"),
        collected_amount=Decimal("160.0000"),
    )
    assert pending_commit.settlement_delta is None

    credit_commit = AdvanceCommitmentRecord(
        organization_id=1,
        advance_request_id=1,
        relationship=rel,
        requested_amount=Decimal("200.0000"),
        collected_amount=Decimal("200.0000"),
        actual_share_amount=Decimal("185.0000"),
    )
    assert credit_commit.settlement_delta == Decimal("-15.0000")

    owed_commit = AdvanceCommitmentRecord(
        organization_id=1,
        advance_request_id=1,
        relationship=rel,
        requested_amount=Decimal("200.0000"),
        collected_amount=Decimal("100.0000"),
        actual_share_amount=Decimal("280.0000"),
    )
    assert owed_commit.settlement_delta == Decimal("180.0000")

    # Reversal entry
    group_uuid = str(uuid.uuid4())
    rev = ReversalEntryRecord(
        organization_id=1,
        original_entity_type="provider_payment",
        original_entity_id=1,
        original_entity_uuid=provider_pmt.public_uuid,
        amount=Decimal("70.0000"),
        reason="  Λάθος ποσό  ",
        effective_at=now,
        currency="eur",
        relationship=rel,
        counterpart_group_uuid=group_uuid,
    )
    assert rev.reason == "Λάθος ποσό"
    assert rev.currency == "EUR"
    assert not hasattr(rev, "__dict__")
    with pytest.raises(ValueError, match="timezone-aware"):
        ReversalEntryRecord(
            organization_id=1,
            original_entity_type="payment",
            original_entity_id=1,
            original_entity_uuid=str(uuid.uuid4()),
            amount=Decimal("10.0000"),
            reason="error",
            effective_at=datetime(2026, 12, 23),
        )
    with pytest.raises(ValueError, match="original_entity_type"):
        ReversalEntryRecord(
            organization_id=1,
            original_entity_type="unknown",
            original_entity_id=1,
            original_entity_uuid=str(uuid.uuid4()),
            amount=Decimal("10.0000"),
            reason="error",
            effective_at=now,
        )

    # Repository port check
    for method_name in (
        "get_provider_payment_by_uuid",
        "list_provider_payments",
        "get_credit_source_by_uuid",
        "list_credit_sources",
        "list_credit_entries",
        "get_available_credit_balance",
        "get_advance_request_by_uuid",
        "list_advance_requests",
        "update_advance_request",
        "list_advance_commitments",
        "get_reversal_by_uuid",
        "list_reversal_entries",
    ):
        method = getattr(FinanceLedgerRepositoryPort, method_name)
        assert "organization_id" in method.__annotations__, f"{method_name} missing organization_id"


def test_expense_bill_allocation_provider_payment_and_ledger_mappers() -> None:
    from app.db.models.ledger import (
        ExpenseAllocation,
        ExpenseBill,
        Payment,
        PaymentAllocation,
        ProviderPayment,
    )
    from app.domain.ledger import (
        ActualPayerRef,
        AdvanceCommitmentRecord,
        AdvanceRequestRecord,
        AdvanceSettlementRecord,
        CreditSourceRecord,
        FinancialRelationshipKey,
        InterSiloSettlementRecord,
        ProviderPaymentRecord,
    )
    from app.repositories._ledger_mappers import (
        EXPENSE_ALLOCATION_FIELDS,
        EXPENSE_BILL_FIELDS,
        PAYMENT_ALLOCATION_FIELDS,
        PAYMENT_FIELDS,
        PROVIDER_PAYMENT_FIELDS,
        payment_actual_payer_kwargs,
        to_expense_allocation_record,
        to_expense_bill_record,
        to_payment_allocation_record,
        to_payment_record,
        to_provider_payment_record,
    )
    from app.repositories.base import extract_fields

    now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    today = date(2026, 12, 23)

    # Legacy columns dropped in 0017_expenses must never appear in EXPENSE_BILL_FIELDS
    for dropped in ("category", "include_in_monthly_sheet", "track_settlement"):
        assert dropped not in EXPENSE_BILL_FIELDS

    # Ownership-silo standalone ExpenseBill ORM <-> domain round-trip
    owner_bill_rec = ExpenseBillRecord(
        organization_id=1,
        building_id=10,
        apartment_id=101,
        title="Ιδιωτική Επισκευή",
        payer_responsibility="tenant",
        billing_year=2026,
        billing_month=12,
        bill_date=today,
        amount_base=Decimal("180.0000"),
        collection_mode="standalone",
        status="issued",
        issued_at=now,
        silo="ownership",
        beneficiary_type="unit_owner",
        beneficiary_unit_owner_id=201,
        origin_type="correction",
        entry_direction="charge",
    )
    assert owner_bill_rec.include_in_monthly_sheet is False
    assert owner_bill_rec.track_settlement is True
    bill_orm = ExpenseBill(
        id=55,
        public_uuid=owner_bill_rec.public_uuid,
        organization_id=1,
        created_at=now,
        updated_at=now,
        **extract_fields(owner_bill_rec, EXPENSE_BILL_FIELDS),
    )
    mapped_bill = to_expense_bill_record(bill_orm)
    assert mapped_bill.id == 55
    assert mapped_bill.collection_mode == "standalone"
    assert mapped_bill.status == "issued"
    assert mapped_bill.issued_at == now
    assert mapped_bill.silo == "ownership"
    assert mapped_bill.beneficiary_type == "unit_owner"
    assert mapped_bill.beneficiary_unit_owner_id == 201
    assert mapped_bill.origin_type == "correction"

    # Invalid ExpenseBillRecord combinations
    with pytest.raises(ValueError, match="standalone"):
        ExpenseBillRecord(
            organization_id=1,
            building_id=10,
            title="Bad",
            billing_year=2026,
            billing_month=12,
            amount_base=Decimal("50.0000"),
            collection_mode="common_charges",
            silo="ownership",
            beneficiary_type="unit_owner",
            beneficiary_unit_owner_id=201,
        )
    with pytest.raises(ValueError, match="common_charge_statement_id"):
        ExpenseBillRecord(
            organization_id=1,
            building_id=10,
            title="Bad",
            billing_year=2026,
            billing_month=12,
            amount_base=Decimal("50.0000"),
            collection_mode="standalone",
            common_charge_statement_id=3,
        )
    with pytest.raises(ValueError, match="beneficiary"):
        ExpenseBillRecord(
            organization_id=1,
            building_id=10,
            title="Bad",
            billing_year=2026,
            billing_month=12,
            amount_base=Decimal("50.0000"),
            silo="building",
            beneficiary_type="building",
            beneficiary_unit_owner_id=201,
        )

    # Monthly cost-breakdown line vs standalone receivable ExpenseAllocation ORM <-> domain
    cost_line_rec = ExpenseAllocationRecord(
        organization_id=1,
        expense_bill_id=55,
        building_id=10,
        apartment_id=101,
        lease_id=50,
        lease_payer_id=501,
        payer_responsibility="tenant",
        payer_name="Ένοικος Α",
        share_pct=Decimal("40.0000"),
        amount_due=Decimal("72.0000"),
        collection_mode="common_charges",
        common_charge_assessment_id=88,
        meter_reading_snapshot_id=99,
    )
    assert cost_line_rec.is_receivable is False
    cost_orm = ExpenseAllocation(
        id=66,
        public_uuid=cost_line_rec.public_uuid,
        organization_id=1,
        created_at=now,
        updated_at=now,
        **extract_fields(cost_line_rec, EXPENSE_ALLOCATION_FIELDS),
    )
    mapped_cost = to_expense_allocation_record(cost_orm)
    assert mapped_cost.building_id == 10
    assert mapped_cost.collection_mode == "common_charges"
    assert mapped_cost.common_charge_assessment_id == 88
    assert mapped_cost.meter_reading_snapshot_id == 99
    assert mapped_cost.is_receivable is False

    standalone_alloc = ExpenseAllocationRecord(
        organization_id=1,
        expense_bill_id=55,
        building_id=10,
        apartment_id=101,
        unit_owner_id=201,
        payer_responsibility="owner",
        payer_name="Ιδιοκτήτης Α",
        amount_due=Decimal("180.0000"),
        amount_paid=Decimal("80.0000"),
        status="partially_paid",
        collection_mode="standalone",
        beneficiary_type="unit_owner",
        beneficiary_unit_owner_id=202,
    )
    assert standalone_alloc.is_receivable is True
    assert standalone_alloc.balance_due == Decimal("100.0000")

    with pytest.raises(ValueError, match="direct payments"):
        ExpenseAllocationRecord(
            organization_id=1,
            expense_bill_id=55,
            apartment_id=101,
            lease_payer_id=501,
            amount_due=Decimal("50.0000"),
            amount_paid=Decimal("10.0000"),
            status="partially_paid",
            collection_mode="common_charges",
        )
    with pytest.raises(ValueError, match="common_charge_assessment_id"):
        ExpenseAllocationRecord(
            organization_id=1,
            expense_bill_id=55,
            apartment_id=101,
            lease_payer_id=501,
            amount_due=Decimal("50.0000"),
            collection_mode="standalone",
            common_charge_assessment_id=88,
        )

    # ProviderPayment ORM <-> domain
    prov_rec = ProviderPaymentRecord(
        organization_id=1,
        building_id=10,
        expense_bill_id=55,
        payment_date=today,
        amount=Decimal("70.0000"),
        funding_source="manager_personal",
        payer_name="Διαχειριστής",
        paid_by_user_id=3,
        recorded_by_user_id=3,
        reference_code="PROV-1",
        idempotency_key="prov-key-1",
        reverses_id=12,
        receipt_document_path="uploads/prov_1.pdf",
        notes="Μερική εξόφληση",
    )
    prov_orm = ProviderPayment(
        id=77,
        public_uuid=prov_rec.public_uuid,
        organization_id=1,
        created_at=now,
        **extract_fields(prov_rec, PROVIDER_PAYMENT_FIELDS),
    )
    mapped_prov = to_provider_payment_record(prov_orm)
    assert mapped_prov.id == 77
    assert mapped_prov.funding_source == "manager_personal"
    assert mapped_prov.reverses_id == 12
    assert mapped_prov.receipt_document_path == "uploads/prov_1.pdf"

    # Payment (with ActualPayerRef, beneficiary, reversal) & PaymentAllocation (advance_commitment_id)
    third_party = ActualPayerRef(
        display_name="Τρίτος Καταβάλλων",
        party_kind="third_party",
        user_id=9,
        reference="SEPA-999",
    )
    pay_rec = PaymentRecord(
        organization_id=1,
        building_id=10,
        apartment_id=101,
        lease_id=50,
        lease_payer_id=501,
        payment_date=today,
        amount_base=Decimal("250.0000"),
        payment_domain="combined",
        actual_payer=third_party,
        recorded_by_user_id=4,
        beneficiary_type="unit_owner",
        beneficiary_unit_owner_id=201,
        reverses_payment_id=19,
        reference_code="SEPA-999",
    )
    pay_orm = Payment(
        id=88,
        public_uuid=pay_rec.public_uuid,
        organization_id=1,
        created_at=now,
        updated_at=now,
        **extract_fields(pay_rec, PAYMENT_FIELDS),
        **payment_actual_payer_kwargs(pay_rec),
    )
    mapped_pay = to_payment_record(pay_orm)
    assert mapped_pay.actual_payer == third_party
    assert mapped_pay.recorded_by_user_id == 4
    assert mapped_pay.beneficiary_type == "unit_owner"
    assert mapped_pay.beneficiary_unit_owner_id == 201
    assert mapped_pay.reverses_payment_id == 19

    pa_rec = PaymentAllocationRecord(
        organization_id=1,
        payment_id=88,
        payment_domain="common_charges",
        target_type="advance_request_payer",
        advance_commitment_id=33,
        lease_payer_id=501,
        allocated_amount=Decimal("200.0000"),
    )
    pa_orm = PaymentAllocation(
        id=91,
        public_uuid=pa_rec.public_uuid,
        organization_id=1,
        created_at=now,
        **extract_fields(pa_rec, PAYMENT_ALLOCATION_FIELDS),
    )
    mapped_pa = to_payment_allocation_record(pa_orm)
    assert mapped_pa.advance_commitment_id == 33
    assert mapped_pa.target_type == "advance_request_payer"

    # Inter-silo settlement, advance settlement, and extended advance/credit records
    rel = FinancialRelationshipKey(
        organization_id=1,
        building_id=10,
        apartment_id=101,
        payer_responsibility="tenant",
        payer_role="primary_tenant",
        silo="building",
        beneficiary_type="building",
        beneficiary_id=10,
        lease_id=50,
        lease_payer_id=501,
    )
    inter_silo = InterSiloSettlementRecord(
        organization_id=1,
        building_id=10,
        apartment_id=101,
        payer_responsibility="tenant",
        lease_id=50,
        lease_payer_id=501,
        from_silo="building",
        to_silo="ownership",
        from_beneficiary_type="building",
        to_beneficiary_type="unit_owner",
        to_beneficiary_unit_owner_id=201,
        credit_entry_id=14,
        amount=Decimal("45.0000"),
        effective_date=today,
        cash_status="settled",
        cash_settled_at=now,
    )
    assert inter_silo.cash_status == "settled"
    assert not hasattr(inter_silo, "__dict__")

    adv_req = AdvanceRequestRecord(
        organization_id=1,
        building_id=10,
        title="Αγορά Πετρελαίου",
        purpose_type="oil_purchase",
        payer_responsibility="tenant",
        total_requested=Decimal("1000.0000"),
        status="settled",
        issued_at=now,
        settled_at=now,
        oil_purchase_id=5,
    )
    adv_settlement = AdvanceSettlementRecord(
        organization_id=1,
        building_id=10,
        advance_request_id=1,
        oil_purchase_id=5,
        actual_total_amount=Decimal("950.0000"),
        collected_total_amount=Decimal("800.0000"),
        settled_at=now,
    )
    adv_commit = AdvanceCommitmentRecord(
        organization_id=1,
        advance_request_id=1,
        relationship=rel,
        requested_amount=Decimal("200.0000"),
        collected_amount=Decimal("100.0000"),
        actual_share_amount=Decimal("280.0000"),
        settled_expense_allocation_id=66,
    )
    adv_credit = CreditSourceRecord(
        organization_id=1,
        relationship=rel,
        source_type="advance_settlement",
        original_amount=Decimal("15.0000"),
        effective_date=today,
        advance_settlement_id=2,
    )
    assert adv_req.oil_purchase_id == 5
    assert adv_settlement.actual_total_amount == Decimal("950.0000")
    assert adv_commit.settled_expense_allocation_id == 66
    assert adv_credit.advance_settlement_id == 2
