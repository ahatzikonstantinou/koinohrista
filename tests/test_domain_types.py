from __future__ import annotations

import subprocess
import sys
import uuid
from dataclasses import FrozenInstanceError
from datetime import date, datetime, timezone
from decimal import Decimal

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
    OilPurchaseRecord,
    OilTankBalanceRecord,
    PaymentAllocationRecord,
    PaymentRecord,
    UnitOwnerRecord,
)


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
