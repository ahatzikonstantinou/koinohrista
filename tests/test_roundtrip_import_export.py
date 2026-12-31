from __future__ import annotations

import io
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import openpyxl
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.countries import CountryRegistry
from app.database import Base, create_db_engine
from app.db.models import (
    Apartment, Building, CommonChargeAssessment, DepositMovement, ExpenseAllocation, IamOrganization,
    Lease, LeasePayer, OilPurchase, OilTankSettlement, Payment, PaymentAllocation,
)
from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentOccupancyPeriodRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilPurchaseRecord,
    OilTankBalanceRecord,
    ReserveFundEntryRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.ledger import CommonChargeAssessmentRecord, ExpenseBillRecord, PaymentAllocationRecord, PaymentRecord
from app.domain.rent import (
    DepositMovementRecord, LeaseRentTermRecord, RentChargeBeneficiaryRecord, RentChargePayerRecord,
    RentChargeRecord, RentSettlementRecord,
)
from app.exporter import ExcelExporter, ExportScope
from app.iam.crypto import FieldCryptoService
from app.iam.interfaces import ActorContext
from app.importer import (
    META_SHEET_NAME,
    ZERO_ENUMERATION_ERROR_MSG,
    AllocationShareRow,
    ApartmentRow,
    BuildingRow,
    CanonicalExcelAdapter,
    CanonicalFormatError,
    ExpenseBillRow,
    ImportAuthorizationError,
    ImportScope,
    ImportSecurityError,
    LeaseRow,
    OccupancyPeriodRow,
    PreviewTokenError,
    StalePreviewTokenError,
    WorkbookBundle,
    WorkbookImportService,
)
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository
from app.importer._service_guards import ImportValidationError
from app.importer.schema import OIL_LEDGER_SHEETS, RENT_LEDGER_SHEETS, SHEET_RENT_CHARGE_PAYERS, SHEET_TITLES_EN
from app.services.oil_service import OilService
from app.services.oil_settlement_service import OilSettlementService
from app.services.rent_billing_service import RentBillingService


def _make_crypto() -> FieldCryptoService:
    return FieldCryptoService("test-master-key-for-roundtrip-suite-32b!")


def _make_user_with_role(
    iam_repo: SQLAlchemyIAMRepository,
    *,
    org_id: int,
    org_uuid: str,
    email: str,
    role: str,
    scope_type: str = "organization",
    scope_id: int | None = None,
) -> tuple[IamUserRecord, ActorContext]:
    user = iam_repo.create_user(
        IamUserRecord(
            email=email,
            password_hash="not-used-in-direct-service-test",
            is_active=True,
        )
    )
    assert user.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            user_id=user.id,
            organization_id=org_id,
            role=role,
            scope_type=scope_type,
            scope_id=scope_id,
        )
    )
    actor = ActorContext(
        user_uuid=user.public_uuid,
        organization_uuid=org_uuid,
        active_role=role,
    )
    return user, actor


def _seed_rich_building(
    db_session: Session,
    *,
    org_id: int,
    crypto: FieldCryptoService,
    name: str = "Ευδόξου 26",
    address: str = "Ευδόξου 26",
    iban_plain: str = "GR1601101250000000012300695",
    owner_iban_plain: str = "GR4501720110005011000012345",
    owner_user_id: int | None = None,
) -> dict:
    b_repo = SQLAlchemyBuildingRepository(db_session)
    l_repo = SQLAlchemyLedgerRepository(db_session)

    bld = b_repo.create_building(
        BuildingRecord(
            organization_id=org_id,
            name=name,
            address=address,
            city="Αθήνα",
            country_code="GR",
            base_currency="EUR",
            billing_model="monthly_actual",
            includes_utilities=True,
            module_overrides={"has_oil_tank": True},
            initial_reserve_fund=Decimal("500.0000"),
            oil_cm_to_liters=Decimal("10.0000"),
            beneficiary_name="Διαχείριση Ευδόξου",
            iban_encrypted=crypto.encrypt_iban(iban_plain),
            iban_hmac=crypto.compute_iban_hmac(iban_plain),
        )
    )
    assert bld.id is not None

    apt1 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=bld.id,
            name="Α1",
            floor="1ος",
            sqm=Decimal("80.0000"),
            property_identifiers={"kaek": "050091234567", "afm": "123456789"},
        )
    )
    apt2 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=bld.id,
            name="Β1",
            floor="2ος",
            sqm=Decimal("60.0000"),
        )
    )
    assert apt1.id is not None and apt2.id is not None

    owner1 = b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=apt1.id,
            user_id=owner_user_id,
            owner_name="Γιώργος Παπαδόπουλος",
            ownership_share_pct=Decimal("100.0000"),
            ownership_type="full_ownership",
            payout_iban_encrypted=crypto.encrypt_iban(owner_iban_plain),
            payout_iban_hmac=crypto.compute_iban_hmac(owner_iban_plain),
        )
    )
    owner2 = b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=apt2.id,
            owner_name="Μαρία Νικολάου",
            ownership_share_pct=Decimal("100.0000"),
            ownership_type="full_ownership",
        )
    )

    general_profile = b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org_id,
            building_id=bld.id,
            name="Γενικά Κοινόχρηστα",
            code="general",
            allocation_method="per_mill",
            closed_unit_owner_pct=Decimal("30.0000"),
            is_default=True,
            shares=(
                AllocationProfileShareRecord(apartment_id=apt1.id, share_value=Decimal("600.0000")),
                AllocationProfileShareRecord(apartment_id=apt2.id, share_value=Decimal("400.0000")),
            ),
        )
    )
    profile = b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org_id,
            building_id=bld.id,
            name="Ειδικό Ανελκυστήρα",
            code="elevator_custom",
            allocation_method="per_mill",
            closed_unit_owner_pct=Decimal("30.0000"),
            shares=(
                AllocationProfileShareRecord(apartment_id=apt1.id, share_value=Decimal("600.0000")),
                AllocationProfileShareRecord(apartment_id=apt2.id, share_value=Decimal("400.0000")),
            ),
        )
    )

    b_repo.create_occupancy_period(ApartmentOccupancyPeriodRecord(
        organization_id=org_id, building_id=bld.id, apartment_id=apt1.id,
        status="occupied", valid_from=date(2025, 1, 1),
    ))
    lease1 = b_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=apt1.id,
            tenant_name="Νίκος Ενοικιαστής",
            start_date=date(2025, 1, 1),
            monthly_rent=Decimal("650.0000"),
            deposit_amount=Decimal("650.0000"),
            salutation_gender="male",
        )
    )
    assert lease1.id is not None
    lp1 = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org_id,
            lease_id=lease1.id,
            payer_name="Νίκος Ενοικιαστής",
        )
    )

    bill1 = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id,
            building_id=bld.id,
            title="ΔΕΗ Κοινοχρήστων",
            category="general",
            billing_year=2025,
            billing_month=3,
            amount_base=Decimal("100.0000"),
            payer_responsibility="tenant",
            include_in_monthly_sheet=True,
            status="issued",
            bill_date=date(2025, 3, 5),
        )
    )

    pmt1 = l_repo.create_payment(
        PaymentRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=apt1.id,
            lease_id=lease1.id,
            lease_payer_id=lp1.id,
            payer_type="tenant",
            payment_date=date(2025, 3, 15),
            amount_base=Decimal("60.0000"),
            reference_code="REF-2025-03-A1",
            verification_status="verified",
        )
    )
    assert pmt1.id is not None
    statement = l_repo.get_or_create_statement(bld.id, 2025, 3, organization_id=org_id)
    assessment = l_repo.create_assessment(CommonChargeAssessmentRecord(
        organization_id=org_id, statement_id=statement.id, apartment_id=apt1.id,
        lease_id=lease1.id, lease_payer_id=lp1.id, amount_due=Decimal("60.0000"),
    ))
    l_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id,
            payment_id=pmt1.id,
            target_type="common_charge_assessment",
            common_charge_assessment_id=assessment.id,
            lease_payer_id=lp1.id,
            billing_year=2025,
            billing_month=3,
            allocated_amount=Decimal("60.0000"),
        )
    )

    oil_p = b_repo.create_oil_purchase(
        OilPurchaseRecord(
            organization_id=org_id,
            building_id=bld.id,
            purchase_date=date(2025, 2, 10),
            liters=Decimal("500.0000"),
            price_per_liter=Decimal("1.2000"),
            total_cost=Decimal("600.0000"),
            supplier_name="EKO Fuels",
            billing_year=2025,
            billing_month=2,
        )
    )
    oil_b = b_repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            organization_id=org_id,
            building_id=bld.id,
            measured_at=datetime(2025, 3, 1, 10, 0, tzinfo=timezone.utc),
            level_cm=Decimal("35.0000"),
            liters=Decimal("350.0000"),
            unit_price=Decimal("1.2000"),
            estimated_value=Decimal("420.0000"),
            measurement_type="periodic",
            reference_purchase_id=oil_p.id,
        )
    )
    db_session.commit()
    return {
        "building": bld,
        "apt1": apt1,
        "apt2": apt2,
        "owner1": owner1,
        "owner2": owner2,
        "profile": profile,
        "lease1": lease1,
        "bill1": bill1,
        "pmt1": pmt1,
        "oil_p": oil_p,
        "oil_b": oil_b,
    }


def test_canonical_adapter_rejects_missing_or_wrong_meta_and_catches_bad_refs() -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Κτήρια"
    ws.append(["Όνομα Κτηρίου", "Οδός"])
    ws.append(["Τεστ", "Οδός 1"])
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()

    adapter = CanonicalExcelAdapter()
    with pytest.raises(CanonicalFormatError, match=META_SHEET_NAME):
        adapter.parse_file(buf.getvalue(), filename="no_meta.xlsx")

    # Wrong schema_version
    wb2 = openpyxl.Workbook()
    meta = wb2.active
    meta.title = META_SHEET_NAME
    meta.append(["key", "value"])
    meta.append(["schema_version", "1.0"])
    buf2 = io.BytesIO()
    wb2.save(buf2)
    wb2.close()
    with pytest.raises(CanonicalFormatError, match="1.0"):
        adapter.parse_file(buf2.getvalue(), filename="old_ver.xlsx")

    # Broken natural-key cross-reference
    bad_bundle = WorkbookBundle(
        buildings=(BuildingRow(name="Κτήριο Α", address="Οδός Α"),),
        apartments=(ApartmentRow(building_address="Άγνωστη Οδός", name="Α1"),),
    )
    xlsx_bytes = ExcelExporter().export_bundle_to_xlsx(bad_bundle)
    parsed = adapter.parse_file(xlsx_bytes, filename="bad_ref.xlsx")
    assert parsed.has_errors
    assert any(w.code == "unresolved_building_ref" for w in parsed.warnings)


def test_canonical_profile_shares_roundtrip_zero_and_normal() -> None:
    bundle = WorkbookBundle(
        buildings=(BuildingRow(name="Κτήριο Α", address="Οδός Α"),),
        apartments=(
            ApartmentRow(building_address="Οδός Α", name="Α1"),
            ApartmentRow(building_address="Οδός Α", name="Α2"),
        ),
        allocation_shares=(
            AllocationShareRow(
                building_address="Οδός Α",
                profile_name="Κατανομή Α",
                apartment_name="Α1",
                share_value=Decimal("0.0000"),
            ),
            AllocationShareRow(
                building_address="Οδός Α",
                profile_name="Κατανομή Α",
                apartment_name="Α2",
                share_value=Decimal("1000.0000"),
            ),
        ),
    )

    xlsx_bytes = ExcelExporter().export_bundle_to_xlsx(bundle)
    parsed = CanonicalExcelAdapter().parse_file(xlsx_bytes, filename="profile_shares.xlsx")

    assert not parsed.has_errors
    assert tuple(row.share_value for row in parsed.bundle.allocation_shares) == (
        Decimal("0.0000"),
        Decimal("1000.0000"),
    )


def test_full_roundtrip_export_parse_replace_scope_parity_and_iban_preservation(
    db_session: Session, default_org
) -> None:
    crypto = _make_crypto()
    iam_repo = SQLAlchemyIAMRepository(db_session)
    b_repo = SQLAlchemyBuildingRepository(db_session)
    l_repo = SQLAlchemyLedgerRepository(db_session)

    _, org_admin = _make_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="admin@example.com",
        role="building_admin",
    )
    db_session.commit()

    seeded = _seed_rich_building(db_session, org_id=default_org.id, crypto=crypto)
    orig_bld = seeded["building"]
    orig_owner1 = seeded["owner1"]

    # 1. Export to canonical .xlsx
    xlsx_bytes = ExcelExporter(crypto_service=crypto).export_organization_to_xlsx(
        b_repo, l_repo, default_org.id, organization_uuid=default_org.public_uuid
    )

    # 2. Parse back via CanonicalExcelAdapter
    parsed = CanonicalExcelAdapter().parse_file(xlsx_bytes, filename="roundtrip.xlsx")
    assert not parsed.has_errors
    assert len(parsed.bundle.buildings) == 1
    assert parsed.bundle.buildings[0].iban_masked is None
    assert len(parsed.bundle.apartments) == 2
    assert len(parsed.bundle.owners) == 2
    assert len(parsed.bundle.allocation_shares) == 4
    assert len(parsed.bundle.leases) == 1
    assert len(parsed.bundle.expense_bills) == 1
    assert len(parsed.bundle.payments) == 1
    assert len(parsed.bundle.oil_purchases) == 1
    assert len(parsed.bundle.oil_tank_balances) == 1

    # 3. Preview + Atomic replace_scope commit
    service = WorkbookImportService(db_session, crypto_service=crypto)
    scope = ImportScope(import_strategy="replace_scope")
    preview = service.preview(parsed.bundle, org_admin, scope=scope, source_filename="roundtrip.xlsx")
    assert preview.can_commit is True
    assert preview.counts["buildings"] == 1

    result = service.commit(
        parsed.bundle, org_admin, scope=scope, preview_token=preview.preview_token
    )
    assert result.buildings_created == 1
    assert result.apartments_created == 2
    assert result.owners_created == 2
    assert result.allocation_shares_written == 4
    assert result.leases_created == 1
    assert result.expense_bills_created == 1
    assert result.payments_created == 1
    assert result.oil_purchases_created == 1
    assert result.oil_tank_balances_created == 1
    assert result.statements_recalculated == 1

    # 4. Verify IBAN & HMAC survived full replace_scope without being overwritten by '****'
    reloaded_bld = b_repo.get_building_by_uuid(orig_bld.public_uuid, organization_id=default_org.id)
    assert reloaded_bld is not None
    assert reloaded_bld.iban_encrypted == orig_bld.iban_encrypted
    assert reloaded_bld.iban_hmac == orig_bld.iban_hmac
    assert crypto.decrypt_iban(reloaded_bld.iban_encrypted) == "GR1601101250000000012300695"

    reloaded_owner1 = b_repo.get_unit_owner_by_uuid(
        orig_owner1.public_uuid, organization_id=default_org.id
    )
    assert reloaded_owner1 is not None
    assert reloaded_owner1.payout_iban_encrypted == orig_owner1.payout_iban_encrypted
    assert reloaded_owner1.payout_iban_hmac == orig_owner1.payout_iban_hmac

    # 5. Verify recalculated statement & reconciled assessments (A1: 60 EUR paid, B1 closed: owner pays)
    assert reloaded_bld.id is not None
    stmt = l_repo.get_statement_by_period(reloaded_bld.id, 2025, 3, organization_id=default_org.id)
    assert stmt is not None
    assert stmt.total_amount == Decimal("100.0000")
    assessments = l_repo.list_assessments_for_statement(stmt.id, organization_id=default_org.id)
    assert len(assessments) == 2
    tenant_assess = next(a for a in assessments if a.payer_responsibility == "tenant")
    assert tenant_assess.amount_paid == Decimal("60.0000")

    # 6. Verify append-only IamAuditLog entry
    logs = iam_repo.list_audit_logs(default_org.id, action="workbook_import_commit")
    assert len(logs) == 1
    assert logs[0].new_value_json["import_strategy"] == "replace_scope"


def test_append_upsert_is_idempotent_with_and_without_uuids(
    db_session: Session, default_org
) -> None:
    crypto = _make_crypto()
    iam_repo = SQLAlchemyIAMRepository(db_session)
    b_repo = SQLAlchemyBuildingRepository(db_session)
    l_repo = SQLAlchemyLedgerRepository(db_session)

    _, org_admin = _make_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="upsert-admin@example.com",
        role="building_admin",
    )
    db_session.commit()
    seeded = _seed_rich_building(db_session, org_id=default_org.id, crypto=crypto)

    xlsx_bytes = ExcelExporter(crypto_service=crypto).export_organization_to_xlsx(
        b_repo, l_repo, default_org.id
    )
    parsed = CanonicalExcelAdapter().parse_file(xlsx_bytes, filename="idempotent.xlsx")

    service = WorkbookImportService(db_session, crypto_service=crypto)
    scope = ImportScope(import_strategy="append_upsert")

    # Re-import with UUIDs -> updates only, zero new duplicates
    p1 = service.preview(parsed.bundle, org_admin, scope=scope)
    r1 = service.commit(parsed.bundle, org_admin, scope=scope, preview_token=p1.preview_token)
    assert r1.buildings_created == 0 and r1.buildings_updated == 1
    assert r1.apartments_created == 0 and r1.apartments_updated == 2
    assert r1.expense_bills_created == 0 and r1.expense_bills_updated == 1
    assert r1.payments_created == 0 and r1.payments_updated == 1
    assert r1.oil_purchases_created == 0 and r1.oil_purchases_updated == 1

    # Strip all UUIDs and re-import -> natural-key matching must STILL produce zero duplicates!
    stripped_bundle = WorkbookBundle(
        buildings=tuple(replace(b, public_uuid=None) for b in parsed.bundle.buildings),
        apartments=tuple(replace(a, public_uuid=None) for a in parsed.bundle.apartments),
        owners=tuple(replace(o, public_uuid=None) for o in parsed.bundle.owners),
        allocation_shares=tuple(replace(s, profile_public_uuid=None) for s in parsed.bundle.allocation_shares),
        leases=tuple(replace(l, public_uuid=None) for l in parsed.bundle.leases),
        expense_bills=tuple(replace(e, public_uuid=None) for e in parsed.bundle.expense_bills),
        payments=tuple(replace(p, public_uuid=None) for p in parsed.bundle.payments),
        oil_purchases=tuple(replace(op, public_uuid=None) for op in parsed.bundle.oil_purchases),
        oil_tank_balances=tuple(replace(ot, public_uuid=None) for ot in parsed.bundle.oil_tank_balances),
    )
    p2 = service.preview(stripped_bundle, org_admin, scope=scope)
    r2 = service.commit(stripped_bundle, org_admin, scope=scope, preview_token=p2.preview_token)
    assert r2.buildings_created == 0 and r2.buildings_updated == 1
    assert r2.apartments_created == 0 and r2.apartments_updated == 2
    assert r2.leases_created == 0 and r2.leases_updated == 1
    assert r2.expense_bills_created == 0 and r2.expense_bills_updated == 1
    assert r2.payments_created == 0 and r2.payments_updated == 1

    # Confirm masked ΑΦΜ in property_identifiers was preserved in DB
    reloaded_apt1 = b_repo.get_apartment_by_uuid(seeded["apt1"].public_uuid, organization_id=default_org.id)
    assert reloaded_apt1 is not None
    assert reloaded_apt1.property_identifiers["afm"] == "123456789"


def test_role_silo_guards_org_vs_building_admin_vs_owner_vs_tenant(
    db_session: Session, default_org
) -> None:
    crypto = _make_crypto()
    iam_repo = SQLAlchemyIAMRepository(db_session)
    b_repo = SQLAlchemyBuildingRepository(db_session)
    l_repo = SQLAlchemyLedgerRepository(db_session)

    owner_user, unit_owner_actor = _make_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="owner@example.com",
        role="unit_owner",
        scope_type="organization",
    )
    _, tenant_actor = _make_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="tenant@example.com",
        role="tenant",
    )
    db_session.commit()

    b1 = _seed_rich_building(
        db_session,
        org_id=default_org.id,
        crypto=crypto,
        name="Κτήριο 1",
        address="Οδός 1",
        owner_user_id=owner_user.id,
    )
    b2 = _seed_rich_building(
        db_session,
        org_id=default_org.id,
        crypto=crypto,
        name="Κτήριο 2",
        address="Οδός 2",
        iban_plain="GR9608100010000001234567890",
    )

    _, bld1_admin = _make_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="bld1-admin@example.com",
        role="building_admin",
        scope_type="building",
        scope_id=b1["building"].id,
    )
    db_session.commit()

    service = WorkbookImportService(db_session, crypto_service=crypto)
    empty_bundle = WorkbookBundle()

    # 1. Tenant is strictly forbidden from importing
    with pytest.raises(ImportAuthorizationError):
        service.preview(empty_bundle, tenant_actor)

    # 2. Building_Admin CANNOT run org-level replace_scope (missing target_building_uuid)
    with pytest.raises(ImportAuthorizationError):
        service.preview(empty_bundle, bld1_admin, scope=ImportScope(import_strategy="replace_scope"))

    # 3. Building_Admin targeting Building 2 gets Zero Enumeration error
    with pytest.raises(ImportAuthorizationError, match=ZERO_ENUMERATION_ERROR_MSG):
        service.preview(
            empty_bundle,
            bld1_admin,
            scope=ImportScope(
                import_strategy="replace_scope", target_building_uuid=b2["building"].public_uuid
            ),
        )

    # 4. Building_Admin CAN run Single-Building Replace on Building 1 without touching Building 2
    b1_xlsx = ExcelExporter(crypto_service=crypto).export_organization_to_xlsx(
        b_repo,
        l_repo,
        default_org.id,
    )
    all_parsed = CanonicalExcelAdapter().parse_file(b1_xlsx, filename="all.xlsx").bundle
    b1_only = WorkbookBundle(
        buildings=tuple(b for b in all_parsed.buildings if b.address == "Οδός 1"),
        apartments=tuple(a for a in all_parsed.apartments if a.building_address == "Οδός 1"),
        owners=tuple(o for o in all_parsed.owners if o.building_address == "Οδός 1"),
        allocation_shares=tuple(s for s in all_parsed.allocation_shares if s.building_address == "Οδός 1"),
        leases=tuple(l for l in all_parsed.leases if l.building_address == "Οδός 1"),
        expense_bills=tuple(e for e in all_parsed.expense_bills if e.building_address == "Οδός 1"),
    )
    b1_scope = ImportScope(
        import_strategy="replace_scope", target_building_uuid=b1["building"].public_uuid
    )
    p_b1 = service.preview(b1_only, bld1_admin, scope=b1_scope)
    assert p_b1.can_commit is True
    service.commit(b1_only, bld1_admin, scope=b1_scope, preview_token=p_b1.preview_token)
    assert b_repo.get_building_by_uuid(b2["building"].public_uuid, organization_id=default_org.id) is not None

    # 5. Unit_Owner: blocked from replace_scope; blocked from touching other apartment (Zero Enumeration)
    with pytest.raises(ImportAuthorizationError):
        service.preview(empty_bundle, unit_owner_actor, scope=ImportScope(import_strategy="replace_scope"))

    cross_apt_bundle = WorkbookBundle(
        leases=(
            LeaseRow(
                building_address="Οδός 1",
                apartment_name="Β1",  # belongs to Maria, NOT owner_user
                tenant_name="Άλλος Ένοικος",
                start_date=date(2025, 4, 1),
            ),
        )
    )
    p_cross = service.preview(cross_apt_bundle, unit_owner_actor)
    assert p_cross.can_commit is False
    assert any(w.message == ZERO_ENUMERATION_ERROR_MSG for w in p_cross.warnings)
    with pytest.raises(ImportAuthorizationError, match=ZERO_ENUMERATION_ERROR_MSG):
        service.commit(cross_apt_bundle, unit_owner_actor, preview_token=p_cross.preview_token)

    # 6. Unit_Owner CAN append_upsert a lease in their OWN apartment (Α1)
    own_apt_bundle = WorkbookBundle(
        leases=(
            LeaseRow(
                building_address="Οδός 1",
                apartment_name="Α1",
                tenant_name="Νέος Ένοικος Α1",
                start_date=date(2025, 6, 1),
                monthly_rent=Decimal("700.0000"),
            ),
        )
    )
    p_own = service.preview(own_apt_bundle, unit_owner_actor)
    assert p_own.can_commit is True
    res_own = service.commit(own_apt_bundle, unit_owner_actor, preview_token=p_own.preview_token)
    assert res_own.leases_created == 1


def test_iban_change_requires_2fa_step_up_and_preview_ttl_and_state_hash(
    db_session: Session, default_org
) -> None:
    crypto = _make_crypto()
    iam_repo = SQLAlchemyIAMRepository(db_session)
    b_repo = SQLAlchemyBuildingRepository(db_session)
    l_repo = SQLAlchemyLedgerRepository(db_session)

    _, org_admin = _make_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="sec-admin@example.com",
        role="building_admin",
    )
    db_session.commit()
    seeded = _seed_rich_building(db_session, org_id=default_org.id, crypto=crypto)
    bld = seeded["building"]

    service = WorkbookImportService(db_session, crypto_service=crypto)
    new_iban = "GR9608100010000001234567890"
    iban_change_bundle = WorkbookBundle(
        buildings=(
            BuildingRow(
                name=bld.name,
                address=bld.address,
                iban_masked=new_iban,
                public_uuid=bld.public_uuid,
            ),
        )
    )

    # 1. Without 2FA step-up -> preview flags error & commit raises ImportSecurityError
    p_no2fa = service.preview(iban_change_bundle, org_admin)
    assert p_no2fa.can_commit is False
    with pytest.raises(ImportSecurityError, match="2FA"):
        service.commit(iban_change_bundle, org_admin, preview_token=p_no2fa.preview_token)

    # 2. Expired preview token (TTL > 10 minutes) -> PreviewTokenError
    t0 = datetime(2025, 5, 1, 12, 0, tzinfo=timezone.utc)
    step_up_scope = ImportScope(import_strategy="append_upsert", step_up_2fa_verified=True)
    p_ttl = service.preview(iban_change_bundle, org_admin, scope=step_up_scope, as_of=t0)
    with pytest.raises(PreviewTokenError, match="λήξει"):
        service.commit(
            iban_change_bundle,
            org_admin,
            scope=step_up_scope,
            preview_token=p_ttl.preview_token,
            as_of=t0 + timedelta(minutes=11),
        )

    # 3. Stale state_hash (DB mutated between preview and commit) -> StalePreviewTokenError (409)
    p_stale = service.preview(iban_change_bundle, org_admin, scope=step_up_scope, as_of=t0)
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            title="Έκτακτη Δαπάνη",
            billing_year=2025,
            billing_month=4,
            amount_base=Decimal("50.0000"),
        )
    )
    db_session.commit()
    with pytest.raises(StalePreviewTokenError) as exc_info:
        service.commit(
            iban_change_bundle,
            org_admin,
            scope=step_up_scope,
            preview_token=p_stale.preview_token,
            as_of=t0 + timedelta(minutes=1),
        )
    assert exc_info.value.http_status == 409

    # 4. Fresh preview + 2FA step-up -> succeeds and encrypts new IBAN
    p_ok = service.preview(iban_change_bundle, org_admin, scope=step_up_scope, as_of=t0)
    assert p_ok.can_commit is True
    service.commit(
        iban_change_bundle,
        org_admin,
        scope=step_up_scope,
        preview_token=p_ok.preview_token,
        as_of=t0 + timedelta(minutes=1),
    )
    updated_bld = b_repo.get_building_by_uuid(bld.public_uuid, organization_id=default_org.id)
    assert updated_bld is not None
    assert crypto.decrypt_iban(updated_bld.iban_encrypted) == new_iban
    assert updated_bld.iban_hmac == crypto.compute_iban_hmac(new_iban)

    # 5. Replaying consumed token -> PreviewTokenError
    with pytest.raises(PreviewTokenError):
        service.commit(
            iban_change_bundle,
            org_admin,
            scope=step_up_scope,
            preview_token=p_ok.preview_token,
            as_of=t0 + timedelta(minutes=2),
        )


def test_atomic_rollback_preserves_existing_data_on_mid_commit_failure(
    db_session: Session, default_org, monkeypatch: pytest.MonkeyPatch
) -> None:
    crypto = _make_crypto()
    iam_repo = SQLAlchemyIAMRepository(db_session)
    b_repo = SQLAlchemyBuildingRepository(db_session)
    l_repo = SQLAlchemyLedgerRepository(db_session)

    _, org_admin = _make_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="rollback-admin@example.com",
        role="building_admin",
    )
    db_session.commit()
    seeded = _seed_rich_building(db_session, org_id=default_org.id, crypto=crypto)
    orig_bld_uuid = seeded["building"].public_uuid

    xlsx_bytes = ExcelExporter(crypto_service=crypto).export_organization_to_xlsx(
        b_repo, l_repo, default_org.id
    )
    parsed = CanonicalExcelAdapter().parse_file(xlsx_bytes, filename="rollback.xlsx")

    service = WorkbookImportService(db_session, crypto_service=crypto)
    scope = ImportScope(import_strategy="replace_scope")
    preview = service.preview(parsed.bundle, org_admin, scope=scope)

    # Inject a failure AFTER replace_scope deleted old rows & recreated buildings/apartments
    def _boom(*args, **kwargs):
        raise RuntimeError("Simulated DB crash mid-commit")

    monkeypatch.setattr("app.importer.service.upsert_payments", _boom)

    with pytest.raises(RuntimeError, match="Simulated DB crash"):
        service.commit(parsed.bundle, org_admin, scope=scope, preview_token=preview.preview_token)

    # Everything must be rolled back: original building, apartments, bills, payments intact, 0 audit logs
    reloaded = b_repo.get_building_by_uuid(orig_bld_uuid, organization_id=default_org.id)
    assert reloaded is not None
    assert reloaded.name == "Ευδόξου 26"
    assert len(b_repo.list_apartments_for_building(reloaded.id, organization_id=default_org.id)) == 2
    assert len(l_repo.list_expense_bills(reloaded.id, organization_id=default_org.id)) == 1
    assert len(l_repo.list_payments(reloaded.id, organization_id=default_org.id)) == 1
    assert len(iam_repo.list_audit_logs(default_org.id, action="workbook_import_commit")) == 0


def _export_rent_workbook(session, org_id):
    return ExcelExporter().export_organization_to_xlsx(
        SQLAlchemyBuildingRepository(session), SQLAlchemyLedgerRepository(session), org_id,
        rent_repo=SQLAlchemyRentRepository(session), lang="en",
    )


@pytest.fixture
def oil_workbooks():
    engine = create_db_engine("sqlite://")
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as source:
            org = IamOrganization(name="Heating oil")
            source.add(org)
            source.flush()
            org_id = org.id
            seed = _seed_rich_building(source, org_id=org_id, crypto=_make_crypto())
            buildings = SQLAlchemyBuildingRepository(source)
            ledger = SQLAlchemyLedgerRepository(source)
            iam = SQLAlchemyIAMRepository(source)
            actor = _workbook_admin(source, org)
            oil = OilService(building_repo=buildings, ledger_repo=ledger, iam_repo=iam)
            service = OilSettlementService(building_repo=buildings, ledger_repo=ledger, iam_repo=iam)
            building, apartment, lease = seed["building"], seed["apt1"], seed["lease1"]
            payer = buildings.list_lease_payers(lease.id, organization_id=org_id)[0]
            buildings.update_lease_payer(replace(payer, split_value=Decimal("60")), organization_id=org_id)
            buildings.create_lease_payer(LeasePayerRecord(
                organization_id=org_id, lease_id=lease.id, payer_name="Roommate",
                payer_role="roommate", charge_category="oil", split_value=Decimal("40"),
            ))
            purchase = oil.create_oil_purchase(
                actor, building.public_uuid, purchase_date=date(2025, 4, 1),
                liters=Decimal("100"), price_per_liter=Decimal("1.5"),
            )
            oil_share = next(row for row in purchase.allocations if row.apartment_id == apartment.id)
            assert oil_share.expense_bill_id is not None
            move_in = dict(lease_uuid=lease.public_uuid, settlement_date=date(2025, 4, 2),
                           remaining_liters=Decimal("150"), share_pct=Decimal("60"))
            preview = service.preview_move_in(actor, building.public_uuid, **move_in)
            incoming = service.confirm_move_in(actor, building.public_uuid, preview_fingerprint=preview.fingerprint, **move_in)
            bill = ledger.get_expense_bill_by_uuid(incoming.expense_bill_uuid, organization_id=org_id)
            split = next(row for row in ledger.list_expense_allocations(
                organization_id=org_id, expense_bill_id=bill.id,
            ) if row.lease_payer_id == payer.id)
            payment = ledger.create_payment(PaymentRecord(
                organization_id=org_id, building_id=building.id, apartment_id=apartment.id,
                lease_id=lease.id, lease_payer_id=payer.id, payment_domain="private_bill",
                payment_date=date(2025, 4, 2), amount_base=Decimal("11"),
            ))
            ledger.create_payment_allocation(PaymentAllocationRecord(
                organization_id=org_id, payment_id=payment.id, payment_domain="private_bill",
                target_type="specific_bill", expense_bill_id=bill.id, expense_allocation_id=split.id,
                lease_payer_id=payer.id, billing_year=2025, billing_month=4, allocated_amount=Decimal("10"),
            ))
            ledger.update_expense_allocation_settlement(
                split.public_uuid, amount_paid=Decimal("10"), status="partially_paid", organization_id=org_id,
            )
            buildings.create_reserve_fund_entry(ReserveFundEntryRecord(
                organization_id=org_id, building_id=building.id, apartment_id=apartment.id,
                lease_id=lease.id, lease_payer_id=payer.id, oil_tank_settlement_id=incoming.settlement.id,
                payment_id=payment.id, entry_date=payment.payment_date, entry_type="contribution",
                source_type="oil_move_in", amount=Decimal("10"),
            ))
            statement = ledger.get_or_create_statement(building.id, 2025, 4, organization_id=org_id)
            assessment = ledger.create_assessment(CommonChargeAssessmentRecord(
                organization_id=org_id, statement_id=statement.id, apartment_id=apartment.id,
                lease_id=lease.id, lease_payer_id=payer.id, amount_due=Decimal("25"),
                due_date=date(2025, 4, 3),
            ))
            move_out = dict(lease_uuid=lease.public_uuid, settlement_date=date(2025, 4, 30),
                            remaining_liters=Decimal("400"), selected_offsets={
                                assessment.public_uuid: Decimal("15"), split.public_uuid: Decimal("20"),
                            })
            preview = service.preview_move_out(actor, building.public_uuid, **move_out)
            assert preview.offset_amount > 0
            assert len(preview.layers) == 2
            outgoing = service.confirm_move_out(
                actor, building.public_uuid, preview_fingerprint=preview.fingerprint, **move_out,
            )
            service.update_settlement(
                actor, building.public_uuid, outgoing.settlement.public_uuid, manual_override=True,
                notes="Manual adjustment",
            )
            source.commit()
            exporter = ExcelExporter()
            kwargs = dict(rent_repo=SQLAlchemyRentRepository(source))
            yield {
                lang: exporter.export_organization_to_xlsx(buildings, ledger, org_id, lang=lang, **kwargs)
                for lang in ("el", "en")
            }, exporter.export_organization_to_xlsx(
                buildings, ledger, org_id, scope=ExportScope(silo="BUILDING_SILO"), **kwargs,
            ), exporter.export_organization_to_xlsx(
                buildings, ledger, org_id,
                scope=ExportScope(year=2025, month=4, sections=frozenset({"oil_tank_settlements"})),
                lang="en", **kwargs,
            )
    finally:
        engine.dispose()


def test_oil_workbook_restores_links_and_replays(db_session, default_org, second_org, oil_workbooks):
    workbooks, restricted, section = oil_workbooks
    expected = CanonicalExcelAdapter().parse_file(workbooks["en"])
    assert not expected.has_errors, expected.warnings
    assert not CanonicalExcelAdapter().parse_file(restricted).bundle.oil_ledger_row_count
    selected = CanonicalExcelAdapter().parse_file(section)
    assert not selected.has_errors
    assert len(selected.bundle.oil_tank_settlements) == 2
    assert selected.bundle.oil_ledger_row_count == 2
    workbook = openpyxl.load_workbook(io.BytesIO(workbooks["el"]))
    assert {"Sheet1", "Sheet2"}.isdisjoint(workbook.sheetnames)
    assert all("Helper" not in str(cell.value) for ws in workbook for cell in ws[1])
    assert set(OIL_LEDGER_SHEETS).issubset(workbook.sheetnames)

    # Occupy the source IDs in another organization before restoring the workbook.
    _seed_rich_building(db_session, org_id=second_org.id, crypto=_make_crypto())
    actor = _workbook_admin(db_session, default_org)
    importer = WorkbookImportService(db_session)
    for lang in ("el", "en"):
        parsed = CanonicalExcelAdapter().parse_file(workbooks[lang])
        assert not parsed.has_errors, parsed.warnings
        bundle = parsed.bundle
        preview = importer.preview(bundle, actor, existing_warnings=parsed.warnings)
        assert preview.can_commit, preview.warnings
        result = importer.commit(bundle, actor, preview_token=preview.preview_token)
        assert sum(result.oil_ledger_created.values()) == (bundle.oil_ledger_row_count if lang == "el" else 0)
        restored = CanonicalExcelAdapter().parse_file(_export_rent_workbook(db_session, default_org.id))
        assert not restored.has_errors, restored.warnings
        for field, _ in OIL_LEDGER_SHEETS.values():
            assert getattr(restored.bundle, field) == getattr(expected.bundle, field), field

    outgoing = db_session.scalar(select(OilTankSettlement).where(OilTankSettlement.settlement_type == "move_out"))
    oil_bills = db_session.scalars(
        select(OilPurchase.expense_bill_id).where(OilPurchase.organization_id == default_org.id)
    ).all()
    linked_oil_bills = [bid for bid in oil_bills if bid is not None]
    assert len(linked_oil_bills) == 1
    assert outgoing.manual_override
    assert len(outgoing.payers) == 2
    assert {detail["target_type"] for payer in outgoing.payers for detail in payer.offset_details} == {
        "common_charge_assessment", "expense_allocation",
    }
    layers = outgoing.valuation_snapshot["layers"]
    assert all(db_session.get(OilPurchase, row["purchase_id"]).organization_id == default_org.id for row in layers)
    line = db_session.scalar(select(PaymentAllocation).where(PaymentAllocation.payment_domain == "private_bill"))
    assert db_session.get(ExpenseAllocation, line.expense_allocation_id).lease_payer_id == line.lease_payer_id
    assert line.allocated_amount == Decimal("10")
    assert line.payment.amount_base == Decimal("11")
    offset = next(detail for payer in outgoing.payers for detail in payer.offset_details
                  if detail["target_type"] == "common_charge_assessment")
    assessment = db_session.get(CommonChargeAssessment, offset["target_id"])
    assert assessment.public_uuid == offset["target_uuid"]
    assert assessment.amount_paid == Decimal("15")
    oil = OilSettlementService(
        building_repo=SQLAlchemyBuildingRepository(db_session), ledger_repo=SQLAlchemyLedgerRepository(db_session),
        iam_repo=SQLAlchemyIAMRepository(db_session),
    )
    building = db_session.get(Building, outgoing.building_id)
    oil.update_settlement(actor, building.public_uuid, outgoing.public_uuid, status="void")
    assert assessment.amount_paid == 0
    assert db_session.get(ExpenseAllocation, line.expense_allocation_id).amount_paid == Decimal("10")


def test_oil_workbook_rejects_bad_scope_and_rolls_back(db_session, default_org, second_org, oil_workbooks):
    workbooks, _, _ = oil_workbooks
    bundle = CanonicalExcelAdapter().parse_file(workbooks["en"]).bundle
    admin = _workbook_admin(db_session, default_org)
    other = _seed_rich_building(db_session, org_id=second_org.id, crypto=_make_crypto())
    service = WorkbookImportService(db_session)
    allocations = bundle.oil_purchase_allocations
    out_of_scope = replace(bundle, oil_purchase_allocations=(
        replace(allocations[0], apartment_uuid=other["apt1"].public_uuid), *allocations[1:],
    ))
    assert not service.preview(out_of_scope, admin).can_commit
    if len(allocations) >= 2 and allocations[0].expense_bill_uuid is not None:
        mismatched_bills = replace(bundle, oil_purchase_allocations=(
            allocations[0],
            replace(allocations[1], expense_bill_uuid=str(uuid4())),
            *allocations[2:],
        ))
        assert not service.preview(mismatched_bills, admin).can_commit
        with pytest.raises(ImportValidationError):
            service.commit(mismatched_bills, admin, skip_preview_token=True)
    entries = bundle.reserve_fund_entries
    invalid = replace(bundle, reserve_fund_entries=(replace(entries[0], amount=Decimal("-1")), *entries[1:]))
    with pytest.raises(ImportValidationError):
        service.commit(invalid, admin, skip_preview_token=True)
    assert db_session.scalar(select(func.count()).select_from(Building).where(
        Building.organization_id == default_org.id,
    )) == 0


@pytest.fixture
def rent_workbook():
    engine = create_db_engine("sqlite://")
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as source:
            org = IamOrganization(name="Source")
            source.add(org)
            source.flush()
            org_id = org.id
            repo = SQLAlchemyRentRepository(source)
            buildings = SQLAlchemyBuildingRepository(source)
            ledger = SQLAlchemyLedgerRepository(source)
            user, _ = _make_user_with_role(
                SQLAlchemyIAMRepository(source), org_id=org_id, org_uuid=org.public_uuid,
                email="source-admin@example.com", role="org_admin",
            )
            building = buildings.create_building(BuildingRecord(
                organization_id=org_id, name="Rental", address="1 The Street", base_currency="KWD",
            ))
            unit = buildings.create_apartment(ApartmentRecord(
                organization_id=org_id, building_id=building.id, name="A1",
            ))
            owner = buildings.create_unit_owner(UnitOwnerRecord(
                organization_id=org_id, apartment_id=unit.id, owner_name="Owner",
            ))
            start = date(2026, 1, 1)
            end = date(2026, 2, 1)
            issued = datetime(2026, 1, 1, 8, tzinfo=timezone.utc)
            lease = buildings.create_lease(LeaseRecord(
                organization_id=org_id, apartment_id=unit.id, tenant_name="Payer One", start_date=start,
                monthly_rent=Decimal("600.125"), currency="KWD", deposit_amount=Decimal("250.777"),
            ))
            term = repo.create_rent_term(LeaseRentTermRecord(
                organization_id=org_id, lease_id=lease.id, monthly_amount=lease.monthly_rent,
                valid_from=start, coverage_from=start, coverage_to=end, currency="KWD",
                snapshot={"policy": "test", "lease_id": lease.id},
            ))
            charge = repo.create_rent_charge(RentChargeRecord(
                organization_id=org_id, lease_id=lease.id, rent_term_id=term.id, period_start=start,
                period_end=end, contractual_amount=lease.monthly_rent, amount_due=lease.monthly_rent,
                issued_at=issued, due_date=start, currency=lease.currency,
            ))
            repo.create_charge_beneficiary(RentChargeBeneficiaryRecord(
                organization_id=org_id, rent_charge_id=charge.id, beneficiary_id=owner.id,
                amount_expected=charge.amount_due, ownership_right=owner.ownership_type,
            ))
            shares = []
            for name, role, percentage, amount in (
                ("Payer One", "primary_tenant", "75", "450.124"),
                ("Payer Two", "roommate", "25", "150.001"),
            ):
                payer = buildings.create_lease_payer(LeasePayerRecord(
                    organization_id=org_id, lease_id=lease.id, payer_name=name, payer_role=role,
                    split_value=Decimal(percentage), preferred_currency="KWD", valid_from=start,
                ))
                shares.append(repo.create_charge_payer(RentChargePayerRecord(
                    organization_id=org_id, rent_charge_id=charge.id, payer_id=payer.id,
                    amount_responsible=Decimal(amount), allocation_value=payer.split_value, due_date=start,
                )))
            for share, status, value in (
                (shares[0], "verified", "33.020"), (shares[0], "pending_review", "9.002"),
                (shares[1], "rejected", "3.005"),
            ):
                amount = Decimal(value)
                payment = ledger.create_payment(PaymentRecord(
                    organization_id=org_id, building_id=building.id, apartment_id=unit.id, lease_id=lease.id,
                    lease_payer_id=share.payer_id, payment_domain="rent", payment_date=start,
                    amount_base=amount, amount_original=amount, base_currency="KWD", currency_original="KWD",
                    verification_status=status,
                ))
                ledger.create_payment_allocation(PaymentAllocationRecord(
                    organization_id=org_id, payment_id=payment.id, target_type="rent", payment_domain="rent",
                    rent_charge_payer_id=share.id, lease_payer_id=share.payer_id, billing_year=2026,
                    billing_month=1, allocated_amount=amount,
                ))
            repo.create_settlement(RentSettlementRecord(
                organization_id=org_id, rent_charge_payer_id=shares[1].id, amount=Decimal("70.001"),
                settlement_type="historical", reason="Historical settlement", effective_at=issued,
                actor_user_id=user.id, target_uuid=charge.public_uuid,
            ))
            repo.create_deposit_movement(DepositMovementRecord(
                organization_id=org_id, lease_id=lease.id, movement_type="receipt", amount=Decimal("200.003"),
                currency="KWD", reason="Confirmed deposit", effective_at=issued, actor_user_id=user.id,
            ))
            repo.create_deposit_offset(RentSettlementRecord(
                organization_id=org_id, rent_charge_payer_id=shares[0].id, amount=Decimal("7.001"),
                settlement_type="deposit_offset", reason="Approved offset", effective_at=issued,
                actor_user_id=user.id,
            ), lease_id=lease.id)
            source.commit()
            return _export_rent_workbook(source, org_id)
    finally:
        engine.dispose()


def _parse_rent_workbook(workbook):
    parsed = CanonicalExcelAdapter().parse_file(workbook, filename="rent.xlsx")
    assert not parsed.has_errors, parsed.warnings
    return parsed.bundle


def _workbook_admin(session, org, role="org_admin"):
    _, actor = _make_user_with_role(
        SQLAlchemyIAMRepository(session), org_id=org.id, org_uuid=org.public_uuid,
        email=f"{role}-{org.id}@example.com", role=role,
    )
    session.commit()
    return actor


def test_rent_workbook_roundtrip_into_empty_database_and_replay(db_session, default_org, rent_workbook, monkeypatch):
    actor = _workbook_admin(db_session, default_org)
    bundle = _parse_rent_workbook(rent_workbook)
    payer, *others = bundle.lease_payers
    bundle = replace(bundle, lease_payers=(replace(payer, contact_email="tenant@example.test"), *others))
    service = WorkbookImportService(db_session)
    for pass_number in (1, 2):
        preview = service.preview(bundle, actor)
        assert preview.can_commit, preview.warnings
        assert preview.counts["rent_payments"] == 3
        result = service.commit(bundle, actor, preview_token=preview.preview_token)
        assert result.payments_created == (3 if pass_number == 1 else 0)
        exported = _parse_rent_workbook(_export_rent_workbook(db_session, default_org.id))
        for field, _ in RENT_LEDGER_SHEETS.values():
            assert sorted(getattr(exported, field), key=lambda row: row.public_uuid) == sorted(
                getattr(bundle, field), key=lambda row: row.public_uuid,
            ), field

    lease = db_session.scalar(select(Lease))
    assert lease.deposit_amount == Decimal("250.777")
    assert db_session.scalar(select(func.count()).select_from(LeasePayer)) == 2
    assert db_session.scalars(select(Payment.amount_base).where(Payment.verification_status == "verified")).all() == [
        Decimal("33.020"),
    ]
    repo = SQLAlchemyRentRepository(db_session)
    assert repo.get_confirmed_deposit_balance(organization_id=default_org.id, lease_id=lease.id) == Decimal("193.002")
    config = CountryRegistry.resolve("GR", contract_category="residential", reference_date=lease.start_date)
    monkeypatch.setattr("app.services.rent_billing_service.resolve_property_time_zone", lambda _: timezone.utc)
    billing = RentBillingService(repo, SQLAlchemyBuildingRepository(db_session)).generate_missing(
        default_org.id, lease.public_uuid, config=config, now=datetime(2026, 1, 15, tzinfo=timezone.utc),
    )
    assert not billing.created
    assert len(repo.list_rent_charges(default_org.id, lease_id=lease.id)) == 1


def test_rent_import_rejects_missing_uuid_and_respects_silos(db_session, default_org, second_org, rent_workbook):
    bundle = _parse_rent_workbook(rent_workbook)
    actor = _workbook_admin(db_session, default_org)
    building_admin = _workbook_admin(db_session, default_org, role="building_admin")
    other_actor = _workbook_admin(db_session, second_org)
    service = WorkbookImportService(db_session)
    assert not service.preview(bundle, building_admin).can_commit
    blocked = service.preview(bundle, building_admin, scope=ImportScope(import_strategy="replace_scope"))
    assert not blocked.can_commit
    assert any(issue.code == "ledger_replace_requires_org_admin" for issue in blocked.warnings)
    with pytest.raises(ImportAuthorizationError, match=ZERO_ENUMERATION_ERROR_MSG):
        service.commit(bundle, building_admin, skip_preview_token=True)

    workbook = openpyxl.load_workbook(io.BytesIO(rent_workbook))
    workbook[SHEET_TITLES_EN[SHEET_RENT_CHARGE_PAYERS]].cell(2, 2, "bad-uuid")
    contents = io.BytesIO()
    workbook.save(contents)
    invalid = CanonicalExcelAdapter().parse_file(contents.getvalue(), filename="invalid.xlsx")
    assert any(warning.code == "invalid_uuid" for warning in invalid.warnings)

    missing_target = WorkbookBundle(rent_charge_payers=(replace(bundle.rent_charge_payers[0],
        rent_charge_uuid=str(uuid4()),
    ),))
    assert not service.preview(missing_target, actor).can_commit
    with pytest.raises(ImportValidationError):
        service.commit(missing_target, actor, skip_preview_token=True)
    service.commit(bundle, actor, skip_preview_token=True)
    assert not service.preview(WorkbookBundle(rent_charges=bundle.rent_charges), other_actor).can_commit

    replacement = ImportScope(import_strategy="replace_scope")
    assert not service.preview(WorkbookBundle(), actor, scope=replacement).can_commit
    with pytest.raises(ImportValidationError):
        service.commit(WorkbookBundle(), actor, scope=replacement, skip_preview_token=True)


def test_replace_all_reimports_rent_history_and_removes_omitted_buildings(
    db_session, default_org, second_org, rent_workbook,
):
    bundle = _parse_rent_workbook(rent_workbook)
    admin = _workbook_admin(db_session, default_org)
    actor = admin.model_copy(update={"active_roles": ("building_admin", "org_admin")})
    service = WorkbookImportService(db_session)
    service.commit(bundle, actor, skip_preview_token=True)
    other_admin = _workbook_admin(db_session, second_org)
    extra = WorkbookBundle(buildings=(BuildingRow(name="Extra", address="Extra 1"),))
    for recipient in (admin, other_admin):
        service.commit(extra, recipient, skip_preview_token=True)

    scope = ImportScope(import_strategy="replace_scope")
    preview = service.preview(bundle, actor, scope=scope)
    assert preview.can_commit, preview.warnings
    movement = db_session.scalars(select(DepositMovement)).first()
    movement.reason = "Changed after preview"
    db_session.commit()
    with pytest.raises(StalePreviewTokenError):
        service.commit(bundle, actor, scope=scope, preview_token=preview.preview_token)
    assert db_session.scalar(select(Building.id).where(
        Building.organization_id == default_org.id, Building.name == "Extra",
    )) is not None
    preview = service.preview(bundle, actor, scope=scope)
    result = service.commit(bundle, actor, scope=scope, preview_token=preview.preview_token)
    assert result.payments_created == len(bundle.rent_payments)
    assert db_session.scalars(select(Building.name).where(
        Building.organization_id == default_org.id,
    )).all() == [row.name for row in bundle.buildings]
    assert db_session.scalar(select(Building.name).where(Building.organization_id == second_org.id)) == "Extra"
    restored = _parse_rent_workbook(_export_rent_workbook(db_session, default_org.id))
    for field, _ in RENT_LEDGER_SHEETS.values():
        assert sorted(getattr(restored, field), key=lambda row: row.public_uuid) == sorted(
            getattr(bundle, field), key=lambda row: row.public_uuid,
        ), field


def test_invalid_deposit_balance_rolls_back_rent_and_property_rows(db_session, default_org, rent_workbook):
    bundle = _parse_rent_workbook(rent_workbook)
    actor = _workbook_admin(db_session, default_org)
    service = WorkbookImportService(db_session)
    insufficient = replace(bundle, deposit_movements=tuple(
        replace(row, amount=Decimal("1.001")) if row.movement_type == "receipt" else row
        for row in bundle.deposit_movements
    ))
    with pytest.raises(ImportValidationError, match="επιβεβαιωμένο υπόλοιπο"):
        service.commit(insufficient, actor, skip_preview_token=True)
    for model in (Building, Apartment, Lease, LeasePayer, Payment, DepositMovement):
        assert db_session.scalar(select(func.count()).select_from(model)) == 0
    assert SQLAlchemyIAMRepository(db_session).list_audit_logs(default_org.id, action="workbook_import_commit") == []

    service.commit(bundle, actor, skip_preview_token=True)
    replay_with_changed_status = WorkbookBundle(rent_payments=(replace(
        next(row for row in bundle.rent_payments if row.verification_status == "pending_review"),
        verification_status="verified",
    ),))
    with pytest.raises(ImportValidationError, match="διαφορετικά στοιχεία"):
        service.commit(replay_with_changed_status, actor, skip_preview_token=True)
    assert db_session.scalar(select(func.count()).select_from(Payment).where(
        Payment.verification_status == "verified",
    )) == 1


def test_rent_allocation_and_cycle_conflicts_leave_ledger_unchanged(db_session, default_org, rent_workbook):
    bundle = _parse_rent_workbook(rent_workbook)
    actor = _workbook_admin(db_session, default_org)
    service = WorkbookImportService(db_session)
    service.commit(bundle, actor, skip_preview_token=True)

    with pytest.raises(ImportValidationError, match="ποσό της είσπραξης"):
        duplicates = WorkbookBundle(rent_payment_allocations=(replace(
            bundle.rent_payment_allocations[0], public_uuid=str(uuid4()),
        ),))
        service.commit(duplicates, actor, skip_preview_token=True)

    with pytest.raises(ImportValidationError, match="διπλό κύκλο χρέωσης"):
        duplicate_cycle = WorkbookBundle(rent_charges=(replace(bundle.rent_charges[0], public_uuid=str(uuid4())),))
        service.commit(duplicate_cycle, actor, skip_preview_token=True)

    assert _parse_rent_workbook(_export_rent_workbook(db_session, default_org.id)).rent_payment_allocations == (
        bundle.rent_payment_allocations
    )


def test_finance_ledger_import_submeters_advances_credits_and_guards(db_session, default_org, second_org):
    from app.db.models.building import MeterReadingSnapshot, Submeter, SubmeterParticipant
    from app.db.models.ledger import AdvanceRequest, AdvanceSettlement, CreditEntry, CreditSource
    from app.importer.schema import (
        AdvanceRequestRow,
        AdvanceSettlementRow,
        CreditEntryRow,
        CreditSourceRow,
        MeterReadingRow,
    )

    seeded = _seed_rich_building(db_session, org_id=default_org.id, crypto=_make_crypto())
    actor = _workbook_admin(db_session, default_org)
    bld_admin = _workbook_admin(db_session, default_org, role="building_admin")
    bld = seeded["building"]
    apt1 = seeded["apt1"]
    lease1 = seeded["lease1"]
    oil_p = seeded["oil_p"]
    b_repo = SQLAlchemyBuildingRepository(db_session)
    l_repo = SQLAlchemyLedgerRepository(db_session)
    lp1 = b_repo.list_lease_payers(lease1.id, organization_id=default_org.id)[0]
    stmt = l_repo.get_statement_by_period(bld.id, 2025, 3, organization_id=default_org.id)
    assessment = l_repo.list_assessments_for_statement(stmt.id, organization_id=default_org.id)[0]

    prof_uuid = str(uuid4())
    sm_uuid = str(uuid4())
    rd_uuid = str(uuid4())
    adv_uuid = str(uuid4())
    adv_settle_uuid = str(uuid4())
    cs_uuid = str(uuid4())
    ce_uuid = str(uuid4())

    bundle = WorkbookBundle(
        allocation_shares=(
            AllocationShareRow(
                building_address=bld.address,
                profile_name="Φυσικό Αέριο",
                apartment_name=apt1.name,
                share_value=Decimal("0"),
                profile_code="gas",
                allocation_method="submeter",
                default_collection_mode="standalone",
                profile_public_uuid=prof_uuid,
                is_submeter_participant=True,
                submeter_uuid=sm_uuid,
                submeter_label="GAS-A1",
                initial_reading=Decimal("100.5000"),
            ),
        ),
        meter_readings=(
            MeterReadingRow(
                public_uuid=rd_uuid,
                submeter_uuid=sm_uuid,
                profile_uuid=prof_uuid,
                apartment_uuid=apt1.public_uuid,
                expense_bill_uuid=None,
                reading_type="initial",
                reading_value=Decimal("100.5000"),
                reading_date=date(2025, 1, 1),
            ),
        ),
        advance_requests=(
            AdvanceRequestRow(
                public_uuid=adv_uuid,
                building_uuid=bld.public_uuid,
                allocation_profile_uuid=None,
                title="Προκαταβολή Πετρελαίου",
                status="settled",
                currency="EUR",
                total_amount=Decimal("600.0000"),
                billing_year=2025,
                billing_month=2,
                due_date=date(2025, 2, 1),
            ),
        ),
        advance_settlements=(
            AdvanceSettlementRow(
                public_uuid=adv_settle_uuid,
                advance_request_uuid=adv_uuid,
                expense_bill_uuid=None,
                oil_purchase_uuid=oil_p.public_uuid,
                currency="EUR",
                actual_amount=Decimal("600.0000"),
                collected_amount=Decimal("600.0000"),
                settled_date=date(2025, 2, 10),
            ),
        ),
        credit_sources=(
            CreditSourceRow(
                public_uuid=cs_uuid,
                building_uuid=bld.public_uuid,
                apartment_uuid=apt1.public_uuid,
                lease_uuid=lease1.public_uuid,
                lease_payer_uuid=lp1.public_uuid,
                unit_owner_uuid=None,
                silo="building",
                beneficiary_type="building",
                beneficiary_unit_owner_uuid=None,
                source_type="overpayment",
                currency="EUR",
                amount=Decimal("50.0000"),
                effective_date=date(2025, 3, 1),
            ),
        ),
        credit_entries=(
            CreditEntryRow(
                public_uuid=ce_uuid,
                credit_source_uuid=cs_uuid,
                entry_type="application",
                target_type="common_charge_assessment",
                target_uuid=assessment.public_uuid,
                currency="EUR",
                amount=Decimal("20.0000"),
                effective_date=date(2025, 3, 15),
            ),
        ),
    )

    service = WorkbookImportService(db_session)
    for _ in (1, 2):
        preview = service.preview(bundle, actor)
        assert preview.can_commit, preview.warnings
        service.commit(bundle, actor, preview_token=preview.preview_token)

    assert db_session.scalar(select(func.count()).select_from(Submeter)) == 1
    assert db_session.scalar(select(func.count()).select_from(SubmeterParticipant)) == 1
    assert db_session.scalar(select(func.count()).select_from(MeterReadingSnapshot)) == 1
    assert db_session.scalar(select(func.count()).select_from(OilPurchase)) == 1
    assert db_session.scalar(select(func.count()).select_from(AdvanceRequest)) == 1
    assert db_session.scalar(select(func.count()).select_from(AdvanceSettlement)) == 1
    assert db_session.scalar(select(func.count()).select_from(CreditSource)) == 1
    assert db_session.scalar(select(func.count()).select_from(CreditEntry)) == 1

    # An empty workbook cannot clear the organization's finance history.
    with pytest.raises(ImportValidationError):
        service.commit(
            WorkbookBundle(), actor,
            scope=ImportScope(import_strategy="replace_scope"),
            skip_preview_token=True,
        )

    # Overdraft credit entry is rejected and rolled back
    overdraft = WorkbookBundle(
        credit_entries=(
            CreditEntryRow(
                public_uuid=str(uuid4()),
                credit_source_uuid=cs_uuid,
                entry_type="application",
                target_type="common_charge_assessment",
                target_uuid=assessment.public_uuid,
                currency="EUR",
                amount=Decimal("40.0000"),
                effective_date=date(2025, 3, 20),
            ),
        ),
    )
    with pytest.raises(ImportValidationError):
        service.commit(overdraft, actor, skip_preview_token=True)
    assert db_session.scalar(select(func.count()).select_from(CreditEntry)) == 1

    # Building admin cannot import dual-silo inter-silo settlements
    from app.importer.schema import InterSiloSettlementRow
    inter_bundle = WorkbookBundle(
        inter_silo_settlements=(
            InterSiloSettlementRow(
                public_uuid=str(uuid4()),
                building_uuid=bld.public_uuid,
                apartment_uuid=apt1.public_uuid,
                credit_source_uuid=cs_uuid,
                source_silo="building",
                target_silo="ownership",
                target_type="common_charge_assessment",
                target_uuid=assessment.public_uuid,
                currency="EUR",
                amount=Decimal("5.0000"),
                settlement_date=date(2025, 3, 20),
            ),
        ),
    )
    with pytest.raises(ImportAuthorizationError, match=ZERO_ENUMERATION_ERROR_MSG):
        service.commit(inter_bundle, bld_admin, skip_preview_token=True)

    # Stale preview token triggers 409 when finance state changes between preview and commit
    p_stale = service.preview(WorkbookBundle(), actor)
    service.commit(
        WorkbookBundle(
            credit_entries=(
                CreditEntryRow(
                    public_uuid=str(uuid4()),
                    credit_source_uuid=cs_uuid,
                    entry_type="refund",
                    target_type=None,
                    target_uuid=None,
                    currency="EUR",
                    amount=Decimal("10.0000"),
                    effective_date=date(2025, 3, 22),
                ),
            ),
        ),
        actor,
        skip_preview_token=True,
    )
    with pytest.raises(StalePreviewTokenError):
        service.commit(WorkbookBundle(), actor, preview_token=p_stale.preview_token)


def test_advance_expense_import_rejects_duplicate_or_invalid_targets(db_session, default_org):
    from app.db.models.ledger import AdvanceRequest
    from app.importer.schema import AdvanceRequestRow, AdvanceSettlementRow

    seeded = _seed_rich_building(db_session, org_id=default_org.id, crypto=_make_crypto())
    actor = _workbook_admin(db_session, default_org)
    bld, apt = seeded["building"], seeded["apt1"]
    bill = ExpenseBillRow(
        building_address=bld.address, apartment_name=apt.name, public_uuid=str(uuid4()),
        billing_year=2026, billing_month=3, amount_base=Decimal("100"), title="Roof",
        collection_mode="standalone", status="draft",
    )
    req = AdvanceRequestRow(
        public_uuid=str(uuid4()), building_uuid=bld.public_uuid, allocation_profile_uuid=None,
        title="Roof advance", status="issued", currency="EUR", total_amount=Decimal("80"),
        billing_year=2026, billing_month=2, expense_bill_uuid=bill.public_uuid,
    )
    svc = WorkbookImportService(db_session)
    bundle = WorkbookBundle(expense_bills=(bill,), advance_requests=(req,))
    duplicate = replace(req, public_uuid=str(uuid4()))
    for bad in (
        replace(bundle, advance_requests=(req, duplicate)),
        replace(bundle, expense_bills=(replace(bill, bill_date=date(2026, 3, 5)),)),
        replace(bundle, expense_bills=(replace(bill, collection_mode="common_charges"),)),
        replace(bundle, advance_requests=(replace(req, status="cancelled"),)),
    ):
        with pytest.raises(ImportValidationError):
            svc.commit(bad, actor, skip_preview_token=True)
    assert not db_session.scalar(select(AdvanceRequest.id))
    svc.commit(bundle, actor, skip_preview_token=True)
    settlement = AdvanceSettlementRow(
        public_uuid=str(uuid4()), advance_request_uuid=req.public_uuid, expense_bill_uuid=None,
        oil_purchase_uuid=seeded["oil_p"].public_uuid, currency="EUR", actual_amount=Decimal("100"),
        collected_amount=Decimal("80"), settled_date=date(2026, 3, 5),
    )
    for conflict in (
        WorkbookBundle(advance_requests=(duplicate,)),
        WorkbookBundle(advance_settlements=(settlement,)),
    ):
        with pytest.raises(ImportValidationError):
            svc.commit(conflict, actor, skip_preview_token=True)
    assert db_session.scalars(select(AdvanceRequest.status)).all() == ["issued"]

    oil = seeded["oil_p"]
    closed = replace(
        bill, status="issued", bill_date=oil.purchase_date, amount_base=oil.total_cost,
        origin_type="oil_purchase",
    )
    settled = WorkbookBundle(
        expense_bills=(closed,),
        advance_requests=(replace(req, status="settled"),),
        advance_settlements=(replace(
            settlement, expense_bill_uuid=bill.public_uuid, actual_amount=oil.total_cost,
        ),),
    )
    for _ in range(2):
        svc.commit(settled, actor, skip_preview_token=True)
    restored = db_session.scalar(select(AdvanceRequest))
    assert restored.status == "settled"
    assert restored.expense_bill.public_uuid == bill.public_uuid
    assert restored.oil_purchase_id == oil.id
    assert restored.settlement.expense_bill_id == restored.expense_bill_id
    assert restored.settlement.oil_purchase_id == oil.id


def test_finance_ledger_export_parse_fresh_db_roundtrip_el_en_and_replay(tmp_path) -> None:
    """Full §9 finance export -> CanonicalExcelAdapter -> empty DB double-import parity in EL/EN."""
    from app.database import _run_alembic_upgrade_head
    from app.db.models.building import MeterReadingSnapshot, Submeter, SubmeterParticipant
    from app.db.models.ledger import (
        AdvanceRequest,
        AdvanceSettlement,
        CreditEntry,
        CreditSource,
        ExpenseAllocation,
        InterSiloSettlement,
    )
    from app.domain.building import (
        MeterReadingSnapshotRecord,
        SubmeterParticipantRecord,
        SubmeterRecord,
    )
    from app.domain.ledger import (
        AdvanceRequestRecord,
        AdvanceSettlementRecord,
        CreditEntryRecord,
        CreditSourceRecord,
        ExpenseAllocationRecord,
        FinancialRelationshipKey,
        ReceivableTargetRef,
    )
    from app.importer.schema import FINANCE_LEDGER_SHEETS
    from app.repositories.finance_repo import SQLAlchemyFinanceRepository

    src_eng = create_db_engine(f"sqlite:///{(tmp_path / 'fin_src.db').as_posix()}")
    dst_engines = {
        lang: create_db_engine(f"sqlite:///{(tmp_path / f'fin_dst_{lang}.db').as_posix()}")
        for lang in ("el", "en")
    }
    try:
        _run_alembic_upgrade_head(src_eng)
        for eng in dst_engines.values():
            _run_alembic_upgrade_head(eng)

        with Session(src_eng) as s:
            org = IamOrganization(name="Finance Roundtrip Org")
            s.add(org)
            s.flush()
            org_id = org.id
            iam = SQLAlchemyIAMRepository(s)
            br = SQLAlchemyBuildingRepository(s)
            lr = SQLAlchemyLedgerRepository(s)
            rr = SQLAlchemyRentRepository(s)
            fr = SQLAlchemyFinanceRepository(s)
            admin, _ = _make_user_with_role(
                iam, org_id=org_id, org_uuid=org.public_uuid,
                email="fin-src@example.com", role="org_admin",
            )
            bld = br.create_building(BuildingRecord(
                organization_id=org_id, name="Ευδόξου 26", address="Ευδόξου 26", base_currency="EUR",
            ))
            apt = br.create_apartment(ApartmentRecord(
                organization_id=org_id, building_id=bld.id, name="4ος",
            ))
            owner = br.create_unit_owner(UnitOwnerRecord(
                organization_id=org_id, apartment_id=apt.id, owner_name="Αντώνης",
                ownership_share_pct=Decimal("100.0000"), ownership_type="full_ownership",
            ))
            start, end = date(2026, 1, 1), date(2026, 2, 1)
            issued_dt = datetime(2026, 1, 1, 8, tzinfo=timezone.utc)
            lease = br.create_lease(LeaseRecord(
                organization_id=org_id, apartment_id=apt.id, tenant_name="Μαρία",
                start_date=start, monthly_rent=Decimal("500.0000"), currency="EUR",
            ))
            payer = br.create_lease_payer(LeasePayerRecord(
                organization_id=org_id, lease_id=lease.id, payer_name="Μαρία",
                payer_role="primary_tenant", split_value=Decimal("100"), valid_from=start,
            ))
            # Submeter profile + meter + frozen initial baseline + frozen bill reading + standalone allocation
            gas_prof = br.create_allocation_profile(AllocationProfileRecord(
                organization_id=org_id, building_id=bld.id, name="Φυσικό Αέριο", code="natural_gas",
                allocation_method="submeter", default_collection_mode="standalone",
                closed_unit_owner_pct=Decimal("0.0000"),
            ))
            meter = br.create_submeter(SubmeterRecord(
                organization_id=org_id, building_id=bld.id, apartment_id=apt.id,
                profile_id=gas_prof.id, meter_code="GAS-4", unit="h",
                initial_reading=Decimal("10.0000"), initial_reading_date=date(2025, 11, 1),
            ))
            br.create_meter_reading_snapshot(MeterReadingSnapshotRecord(
                organization_id=org_id, building_id=bld.id, apartment_id=apt.id,
                meter_id=meter.id, reading_date=date(2025, 11, 1),
                current_reading=Decimal("10.0000"), reading_type="initial", unit="h", is_frozen=True,
            ))
            br.replace_submeter_participants(
                gas_prof.id,
                [SubmeterParticipantRecord(apartment_id=apt.id, profile_id=gas_prof.id, meter_id=meter.id)],
                organization_id=org_id, building_id=bld.id,
            )
            gas_bill = lr.create_expense_bill(ExpenseBillRecord(
                organization_id=org_id, building_id=bld.id, allocation_profile_id=gas_prof.id,
                title="Φυσικό Αέριο 01/2026", billing_year=2026, billing_month=1,
                amount_base=Decimal("120.0000"), collection_mode="standalone", status="issued",
                silo="building", beneficiary_type="building", bill_date=date(2026, 1, 18),
            ))
            br.create_meter_reading_snapshot(MeterReadingSnapshotRecord(
                organization_id=org_id, building_id=bld.id, apartment_id=apt.id,
                meter_id=meter.id, expense_bill_id=gas_bill.id, reading_date=date(2026, 1, 18),
                current_reading=Decimal("25.0000"), reading_type="settlement", unit="h", is_frozen=True,
            ))
            gas_alloc = lr.create_expense_allocation(ExpenseAllocationRecord(
                organization_id=org_id, building_id=bld.id, expense_bill_id=gas_bill.id,
                apartment_id=apt.id, lease_id=lease.id, lease_payer_id=payer.id,
                payer_responsibility="tenant", payer_name="Μαρία", collection_mode="standalone",
                beneficiary_type="building", share_pct=Decimal("100.0000"), currency="EUR",
                amount_due=Decimal("120.0000"), amount_paid=Decimal("0.0000"), status="unpaid",
            ))

            future = lr.create_expense_bill(ExpenseBillRecord(
                organization_id=org_id, building_id=bld.id, apartment_id=apt.id,
                title="Roof", billing_year=2026, billing_month=3, amount_base=Decimal("100"),
                collection_mode="standalone", status="draft", payer_responsibility="owner",
            ))
            future_uuid = future.public_uuid
            fr.create_advance_request(AdvanceRequestRecord(
                organization_id=org_id, building_id=bld.id, title="Roof advance",
                status="draft", currency="EUR", total_requested=Decimal("80"),
                expense_bill_id=future.id, payer_responsibility="owner", purpose_type="other",
                due_date=date(2026, 2, 1), created_by_user_id=admin.id,
            ))
            # Advance request + settlement linked to one OilPurchase
            oil_p = br.create_oil_purchase(OilPurchaseRecord(
                organization_id=org_id, building_id=bld.id, purchase_date=date(2026, 1, 10),
                liters=Decimal("500.0000"), price_per_liter=Decimal("1.2000"),
                total_cost=Decimal("600.0000"), billing_year=2026, billing_month=1,
            ))
            adv = fr.create_advance_request(AdvanceRequestRecord(
                organization_id=org_id, building_id=bld.id, title="Προκαταβολή Πετρελαίου",
                status="settled", currency="EUR", total_requested=Decimal("600.0000"),
                issued_at=issued_dt, due_date=date(2026, 1, 5), settled_at=datetime(2026, 1, 10, 12, tzinfo=timezone.utc),
                oil_purchase_id=oil_p.id, created_by_user_id=admin.id,
            ))
            fr.create_advance_settlement(AdvanceSettlementRecord(
                organization_id=org_id, building_id=bld.id, advance_request_id=adv.id,
                oil_purchase_id=oil_p.id, currency="EUR",
                actual_total_amount=Decimal("600.0000"), collected_total_amount=Decimal("550.0000"),
                settled_at=datetime(2026, 1, 10, 12, tzinfo=timezone.utc), recorded_by_user_id=admin.id,
            ))

            # Rent charge + payer + beneficiary (ownership silo target)
            term = rr.create_rent_term(LeaseRentTermRecord(
                organization_id=org_id, lease_id=lease.id, monthly_amount=Decimal("500.0000"),
                valid_from=start, coverage_from=start, coverage_to=end, currency="EUR",
                snapshot={"policy": "test"},
            ))
            charge = rr.create_rent_charge(RentChargeRecord(
                organization_id=org_id, lease_id=lease.id, rent_term_id=term.id,
                period_start=start, period_end=end, contractual_amount=Decimal("500.0000"),
                amount_due=Decimal("500.0000"), issued_at=issued_dt, due_date=start, currency="EUR",
            ))
            rr.create_charge_beneficiary(RentChargeBeneficiaryRecord(
                organization_id=org_id, rent_charge_id=charge.id, beneficiary_id=owner.id,
                amount_expected=Decimal("500.0000"), ownership_right="full_ownership",
            ))
            rcp = rr.create_charge_payer(RentChargePayerRecord(
                organization_id=org_id, rent_charge_id=charge.id, payer_id=payer.id,
                amount_responsible=Decimal("500.0000"), allocation_value=Decimal("100"), due_date=start,
            ))

            # Building credit (80) - same-silo entry (15 -> gas_alloc) - inter-silo (30 -> rent) = 35 available
            rel_bld = FinancialRelationshipKey(
                organization_id=org_id, building_id=bld.id, apartment_id=apt.id,
                payer_responsibility="tenant", payer_role="primary_tenant", silo="building",
                beneficiary_type="building", beneficiary_id=bld.id, currency="EUR",
                lease_id=lease.id, lease_payer_id=payer.id,
            )
            cs_bld = fr.create_credit_source(CreditSourceRecord(
                organization_id=org_id, relationship=rel_bld, source_type="overpayment",
                original_amount=Decimal("80.0000"), currency="EUR", effective_date=date(2026, 1, 19),
            ))
            fr.create_credit_entry(CreditEntryRecord(
                organization_id=org_id, credit_source_id=cs_bld.id, entry_type="application",
                amount=Decimal("15.0000"), currency="EUR", effective_date=date(2026, 1, 20),
                target=ReceivableTargetRef(
                    target_type="expense_allocation", target_id=gas_alloc.id,
                    target_uuid=gas_alloc.public_uuid, currency="EUR",
                ),
                recorded_by_user_id=admin.id,
            ))
            ce_b2o = fr.create_credit_entry(
                CreditEntryRecord(
                    organization_id=org_id, credit_source_id=cs_bld.id, entry_type="application",
                    amount=Decimal("30.0000"), currency="EUR", effective_date=date(2026, 1, 21),
                    target=ReceivableTargetRef(
                        target_type="rent_charge_payer", target_id=rcp.id,
                        target_uuid=rcp.public_uuid, currency="EUR",
                    ),
                    counterpart_ref=str(uuid4()), recorded_by_user_id=admin.id,
                ),
                allow_inter_silo=True,
            )
            s.add(InterSiloSettlement(
                organization_id=org_id, building_id=bld.id, apartment_id=apt.id,
                counterpart_group_uuid=ce_b2o.counterpart_ref, payer_responsibility="tenant",
                lease_id=lease.id, lease_payer_id=payer.id,
                from_silo="building", to_silo="ownership",
                from_beneficiary_type="building", to_beneficiary_type="unit_owner",
                to_beneficiary_unit_owner_id=owner.id, credit_entry_id=ce_b2o.id,
                currency="EUR", amount=Decimal("30.0000"), effective_date=date(2026, 1, 21),
                cash_status="pending", recorded_by_user_id=admin.id,
            ))

            # Ownership credit (100) - inter-silo (25 -> gas_alloc, cash settled) = 75 available
            rel_own = FinancialRelationshipKey(
                organization_id=org_id, building_id=bld.id, apartment_id=apt.id,
                payer_responsibility="tenant", payer_role="primary_tenant", silo="ownership",
                beneficiary_type="unit_owner", beneficiary_id=owner.id, currency="EUR",
                lease_id=lease.id, lease_payer_id=payer.id,
            )
            cs_own = fr.create_credit_source(CreditSourceRecord(
                organization_id=org_id, relationship=rel_own, source_type="third_party_expense",
                original_amount=Decimal("100.0000"), currency="EUR", effective_date=date(2026, 1, 15),
            ))
            ce_o2b = fr.create_credit_entry(
                CreditEntryRecord(
                    organization_id=org_id, credit_source_id=cs_own.id, entry_type="application",
                    amount=Decimal("25.0000"), currency="EUR", effective_date=date(2026, 1, 22),
                    target=ReceivableTargetRef(
                        target_type="expense_allocation", target_id=gas_alloc.id,
                        target_uuid=gas_alloc.public_uuid, currency="EUR",
                    ),
                    counterpart_ref=str(uuid4()), recorded_by_user_id=admin.id,
                ),
                allow_inter_silo=True,
            )
            s.add(InterSiloSettlement(
                organization_id=org_id, building_id=bld.id, apartment_id=apt.id,
                counterpart_group_uuid=ce_o2b.counterpart_ref, payer_responsibility="tenant",
                lease_id=lease.id, lease_payer_id=payer.id,
                from_silo="ownership", to_silo="building",
                from_beneficiary_type="unit_owner", from_beneficiary_unit_owner_id=owner.id,
                to_beneficiary_type="building", credit_entry_id=ce_o2b.id,
                currency="EUR", amount=Decimal("25.0000"), effective_date=date(2026, 1, 22),
                cash_status="settled", cash_settled_at=datetime(2026, 1, 22, 15, tzinfo=timezone.utc),
                recorded_by_user_id=admin.id,
            ))
            s.commit()

            # Secondary KWD building verifying non-EUR CreditEntry roundtrip currency preservation
            bld_kwd = br.create_building(BuildingRecord(
                organization_id=org_id, name="KWD Unit", address="1 Kuwait St", base_currency="KWD",
            ))
            apt_kwd = br.create_apartment(ApartmentRecord(
                organization_id=org_id, building_id=bld_kwd.id, name="K1",
            ))
            own_kwd = br.create_unit_owner(UnitOwnerRecord(
                organization_id=org_id, apartment_id=apt_kwd.id, owner_name="K Owner",
            ))
            ls_kwd = br.create_lease(LeaseRecord(
                organization_id=org_id, apartment_id=apt_kwd.id, tenant_name="K Tenant",
                start_date=start, monthly_rent=Decimal("300.125"), currency="KWD",
            ))
            lp_kwd = br.create_lease_payer(LeasePayerRecord(
                organization_id=org_id, lease_id=ls_kwd.id, payer_name="K Tenant",
                preferred_currency="KWD", valid_from=start,
            ))
            term_kwd = rr.create_rent_term(LeaseRentTermRecord(
                organization_id=org_id, lease_id=ls_kwd.id, monthly_amount=Decimal("300.125"),
                valid_from=start, coverage_from=start, coverage_to=end, currency="KWD",
                snapshot={"policy": "test"},
            ))
            ch_kwd = rr.create_rent_charge(RentChargeRecord(
                organization_id=org_id, lease_id=ls_kwd.id, rent_term_id=term_kwd.id,
                period_start=start, period_end=end, contractual_amount=Decimal("300.125"),
                amount_due=Decimal("300.125"), issued_at=issued_dt, due_date=start, currency="KWD",
            ))
            rr.create_charge_beneficiary(RentChargeBeneficiaryRecord(
                organization_id=org_id, rent_charge_id=ch_kwd.id, beneficiary_id=own_kwd.id,
                amount_expected=Decimal("300.125"), ownership_right="full_ownership",
            ))
            rcp_kwd = rr.create_charge_payer(RentChargePayerRecord(
                organization_id=org_id, rent_charge_id=ch_kwd.id, payer_id=lp_kwd.id,
                amount_responsible=Decimal("300.125"), allocation_value=Decimal("100"), due_date=start,
            ))
            rel_kwd = FinancialRelationshipKey(
                organization_id=org_id, building_id=bld_kwd.id, apartment_id=apt_kwd.id,
                payer_responsibility="tenant", payer_role="primary_tenant", silo="ownership",
                beneficiary_type="unit_owner", beneficiary_id=own_kwd.id, currency="KWD",
                lease_id=ls_kwd.id, lease_payer_id=lp_kwd.id,
            )
            cs_kwd = fr.create_credit_source(CreditSourceRecord(
                organization_id=org_id, relationship=rel_kwd, source_type="opening_balance",
                original_amount=Decimal("50.250"), currency="KWD", effective_date=date(2026, 1, 2),
            ))
            fr.create_credit_entry(CreditEntryRecord(
                organization_id=org_id, credit_source_id=cs_kwd.id, entry_type="application",
                amount=Decimal("10.125"), currency="KWD", effective_date=date(2026, 1, 3),
                target=ReceivableTargetRef(
                    target_type="rent_charge_payer", target_id=rcp_kwd.id,
                    target_uuid=rcp_kwd.public_uuid, currency="KWD",
                ),
                recorded_by_user_id=admin.id,
            ))
            s.commit()

            exporter = ExcelExporter()
            exports = {
                lang: exporter.export_organization_to_xlsx(
                    br, lr, org_id, rent_repo=rr, finance_repo=fr, lang=lang,
                )
                for lang in ("el", "en")
            }
            bld_scoped = CanonicalExcelAdapter().parse_file(
                exporter.export_organization_to_xlsx(
                    br, lr, org_id, rent_repo=rr, finance_repo=fr,
                    scope=ExportScope(silo="BUILDING_SILO"), lang="en",
                )
            ).bundle
            assert not bld_scoped.inter_silo_settlements
            assert all(row.expense_bill_uuid is None for row in bld_scoped.advance_requests)
            assert all(cs.silo == "building" for cs in bld_scoped.credit_sources)
            ten_scoped = CanonicalExcelAdapter().parse_file(
                exporter.export_organization_to_xlsx(
                    br, lr, org_id, rent_repo=rr, finance_repo=fr,
                    scope=ExportScope(silo="TENANCY_SILO"), lang="en",
                )
            ).bundle
            assert not ten_scoped.inter_silo_settlements
            assert not ten_scoped.credit_sources

            expected_cs_bld_uuid = cs_bld.public_uuid
            expected_cs_own_uuid = cs_own.public_uuid
            expected_cs_kwd_uuid = cs_kwd.public_uuid
            expected_linked_entry_uuids = {ce_b2o.public_uuid, ce_o2b.public_uuid}
            expected_bundle = CanonicalExcelAdapter().parse_file(exports["en"]).bundle
            advances_only = CanonicalExcelAdapter().parse_file(
                exporter.export_organization_to_xlsx(
                    br, lr, org_id, finance_repo=fr,
                    scope=ExportScope(year=2026, month=2, sections=frozenset({"advance_requests"})),
                )
            ).bundle
            assert not advances_only.expense_bills
            assert [r.expense_bill_uuid for r in advances_only.advance_requests] == [future_uuid]

            old_book = openpyxl.load_workbook(io.BytesIO(exports["el"]))
            requests = old_book["Προκαταβολές"]
            requests.delete_cols(requests.max_column)
            old_bytes = io.BytesIO()
            old_book.save(old_bytes)
            old_book.close()
            old = CanonicalExcelAdapter().parse_file(old_bytes.getvalue())
            assert not old.has_errors
            assert [r.expense_bill_uuid for r in old.bundle.advance_requests] == [None, None]

        for lang, xlsx_bytes in exports.items():
            parsed = CanonicalExcelAdapter().parse_file(xlsx_bytes, filename=f"fin_{lang}.xlsx")
            assert not parsed.has_errors, parsed.warnings
            assert {r.expense_bill_uuid for r in parsed.bundle.advance_requests} == {future_uuid, None}
            with Session(dst_engines[lang]) as d:
                org = IamOrganization(name=f"Finance Dst {lang}")
                d.add(org)
                d.flush()
                actor = _workbook_admin(d, org)
                svc = WorkbookImportService(d)
                for pass_no in (1, 2):
                    preview = svc.preview(parsed.bundle, actor, existing_warnings=parsed.warnings)
                    assert preview.can_commit, preview.warnings
                    svc.commit(parsed.bundle, actor, preview_token=preview.preview_token)

                assert d.scalar(select(func.count()).select_from(Submeter)) == 1
                assert d.scalar(select(func.count()).select_from(SubmeterParticipant)) == 1
                assert d.scalar(select(func.count()).select_from(MeterReadingSnapshot)) == 2
                assert d.scalar(select(func.count()).select_from(OilPurchase)) == 1
                assert d.scalar(select(func.count()).select_from(AdvanceRequest)) == 2
                restored = d.scalar(select(AdvanceRequest).where(AdvanceRequest.status == "draft"))
                assert restored.expense_bill.public_uuid == future_uuid
                assert restored.payer_responsibility == "owner"
                assert restored.purpose_type == "other"
                assert d.scalar(select(func.count()).select_from(AdvanceSettlement)) == 1
                assert d.scalar(select(func.count()).select_from(ExpenseAllocation)) == 1
                assert d.scalar(select(func.count()).select_from(CreditSource)) == 3
                assert d.scalar(select(func.count()).select_from(CreditEntry)) == 4
                assert d.scalar(select(func.count()).select_from(InterSiloSettlement)) == 2

                d_fin = SQLAlchemyFinanceRepository(d)
                b_src = d_fin.get_credit_source_by_uuid(expected_cs_bld_uuid, organization_id=org.id)
                o_src = d_fin.get_credit_source_by_uuid(expected_cs_own_uuid, organization_id=org.id)
                k_src = d_fin.get_credit_source_by_uuid(expected_cs_kwd_uuid, organization_id=org.id)
                assert d_fin.get_credit_source_available_balance(b_src.id, organization_id=org.id) == Decimal("35.0000")
                assert d_fin.get_credit_source_available_balance(o_src.id, organization_id=org.id) == Decimal("75.0000")
                assert d_fin.get_credit_source_available_balance(k_src.id, organization_id=org.id) == Decimal("40.1250")

                iss_rows = d.scalars(select(InterSiloSettlement)).all()
                assert {r.cash_status for r in iss_rows} == {"pending", "settled"}
                assert {d.get(CreditEntry, r.credit_entry_id).public_uuid for r in iss_rows} == expected_linked_entry_uuids

                re_xlsx = ExcelExporter().export_organization_to_xlsx(
                    SQLAlchemyBuildingRepository(d), SQLAlchemyLedgerRepository(d), org.id,
                    rent_repo=SQLAlchemyRentRepository(d), finance_repo=d_fin, lang="en",
                )
                re_bundle = CanonicalExcelAdapter().parse_file(re_xlsx).bundle
                for field, _ in FINANCE_LEDGER_SHEETS.values():
                    if field == "submeter_participants":
                        assert len(getattr(re_bundle, field)) == len(getattr(expected_bundle, field))
                        assert {(r.profile_uuid, r.apartment_uuid, r.is_active) for r in getattr(re_bundle, field)} == {
                            (r.profile_uuid, r.apartment_uuid, r.is_active) for r in getattr(expected_bundle, field)
                        }
                    else:
                        assert sorted(getattr(re_bundle, field), key=lambda r: r.public_uuid) == sorted(
                            getattr(expected_bundle, field), key=lambda r: r.public_uuid
                        ), (lang, field)
    finally:
        src_eng.dispose()
        for eng in dst_engines.values():
            eng.dispose()


def test_oil_purchase_linked_levels_roundtrip() -> None:
    """Export & clean-restore oil purchase with linked `purchase_before`/`purchase_after` levels."""
    from app.db.models.building import OilTankBalance
    from app.importer.schema import OilPurchaseRow, OilTankBalanceRow

    src_eng = create_db_engine("sqlite:///:memory:")
    dst_engines = {lang: create_db_engine("sqlite:///:memory:") for lang in ("el", "en")}
    for eng in (src_eng, *dst_engines.values()):
        Base.metadata.create_all(eng)

    try:
        with Session(src_eng) as s:
            org = IamOrganization(name="Oil Levels Src")
            s.add(org)
            s.flush()
            br = SQLAlchemyBuildingRepository(s)
            lr = SQLAlchemyLedgerRepository(s)
            bld = br.create_building(
                BuildingRecord(
                    organization_id=org.id,
                    name="Ευδόξου 26",
                    address="Ευδόξου 26",
                    city="Αθήνα",
                    country_code="GR",
                    base_currency="EUR",
                    billing_model="monthly_actual",
                    module_overrides={"has_oil_tank": True},
                    oil_cm_to_liters=Decimal("10.0000"),
                )
            )
            assert bld.id is not None
            purchase = br.create_oil_purchase(
                OilPurchaseRecord(
                    organization_id=org.id,
                    building_id=bld.id,
                    purchase_date=date(2025, 2, 10),
                    liters=Decimal("500.0000"),
                    price_per_liter=Decimal("1.2000"),
                    total_cost=Decimal("600.0000"),
                    supplier_name="EKO Fuels",
                    billing_year=2025,
                    billing_month=2,
                )
            )
            assert purchase.id is not None
            before_bal = br.record_oil_tank_balance(
                OilTankBalanceRecord(
                    organization_id=org.id,
                    building_id=bld.id,
                    measured_at=datetime(2025, 2, 10, 0, 0, tzinfo=timezone.utc),
                    level_cm=Decimal("20.0000"),
                    liters=Decimal("200.0000"),
                    unit_price=Decimal("1.1000"),
                    estimated_value=Decimal("220.0000"),
                    measurement_type="purchase_before",
                    source_purchase_id=purchase.id,
                )
            )
            after_bal = br.record_oil_tank_balance(
                OilTankBalanceRecord(
                    organization_id=org.id,
                    building_id=bld.id,
                    measured_at=datetime(2025, 2, 10, 0, 1, tzinfo=timezone.utc),
                    level_cm=Decimal("70.0000"),
                    liters=Decimal("700.0000"),
                    unit_price=Decimal("1.1714"),
                    estimated_value=Decimal("820.0000"),
                    measurement_type="purchase_after",
                    source_purchase_id=purchase.id,
                )
            )
            s.commit()

            exporter = ExcelExporter()
            exports = {
                lang: exporter.export_organization_to_xlsx(br, lr, org.id, lang=lang)
                for lang in ("el", "en")
            }
            purchase_uuid = purchase.public_uuid
            before_uuid = before_bal.public_uuid
            after_uuid = after_bal.public_uuid

        for lang, xlsx_bytes in exports.items():
            parsed = CanonicalExcelAdapter().parse_file(xlsx_bytes, filename=f"oil_levels_{lang}.xlsx")
            assert not parsed.has_errors, parsed.warnings
            by_type = {ot.measurement_type: ot for ot in parsed.bundle.oil_tank_balances}
            assert set(by_type) == {"purchase_before", "purchase_after"}
            assert by_type["purchase_before"].source_purchase_uuid == purchase_uuid
            assert by_type["purchase_after"].source_purchase_uuid == purchase_uuid

            with Session(dst_engines[lang]) as d:
                org = IamOrganization(name=f"Oil Levels Dst {lang}")
                d.add(org)
                d.flush()
                actor = _workbook_admin(d, org)
                svc = WorkbookImportService(d)
                for _ in (1, 2):
                    preview = svc.preview(parsed.bundle, actor, existing_warnings=parsed.warnings)
                    assert preview.can_commit, preview.warnings
                    svc.commit(parsed.bundle, actor, preview_token=preview.preview_token)

                dst_purchase = d.scalar(select(OilPurchase).where(OilPurchase.public_uuid == purchase_uuid))
                assert dst_purchase is not None
                dst_balances = d.scalars(
                    select(OilTankBalance).where(OilTankBalance.organization_id == org.id)
                ).all()
                assert len(dst_balances) == 2
                dst_by_uuid = {b.public_uuid: b for b in dst_balances}
                assert dst_by_uuid[before_uuid].measurement_type == "purchase_before"
                assert dst_by_uuid[before_uuid].source_purchase_id == dst_purchase.id
                assert dst_by_uuid[after_uuid].measurement_type == "purchase_after"
                assert dst_by_uuid[after_uuid].source_purchase_id == dst_purchase.id

        # Invalid coupling: purchase_before without source_purchase_uuid is rejected by adapter
        bad_bundle = WorkbookBundle(
            buildings=(BuildingRow(name="Κτήριο Α", address="Οδός Α"),),
            oil_purchases=(
                OilPurchaseRow(
                    building_address="Οδός Α",
                    purchase_date=date(2025, 2, 10),
                    liters=Decimal("500.0000"),
                    price_per_liter=Decimal("1.2000"),
                    total_cost=Decimal("600.0000"),
                    public_uuid=str(uuid4()),
                ),
            ),
            oil_tank_balances=(
                OilTankBalanceRow(
                    building_address="Οδός Α",
                    measured_at=datetime(2025, 2, 10, 0, 0, tzinfo=timezone.utc),
                    level_cm=Decimal("20.0000"),
                    liters=Decimal("200.0000"),
                    measurement_type="purchase_before",
                    source_purchase_uuid=None,
                    public_uuid=str(uuid4()),
                ),
            ),
        )
        bad_xlsx = ExcelExporter().export_bundle_to_xlsx(bad_bundle, lang="el")
        bad_parsed = CanonicalExcelAdapter().parse_file(bad_xlsx, filename="bad_oil_link.xlsx")
        assert bad_parsed.has_errors
        assert any(w.code == "invalid_source_purchase_link" for w in bad_parsed.warnings)
    finally:
        src_eng.dispose()
        for eng in dst_engines.values():
            eng.dispose()


def test_common_charge_import_fifo_lump_sum_and_surplus_carry_forward(
    db_session: Session,
    default_org: IamOrganization,
) -> None:
    """Lump-sum common-charge payments settle earlier unpaid periods FIFO and carry surplus forward."""
    from app.db.models.ledger import CommonChargeAssessment, CommonChargeStatement, PaymentAllocation
    from app.importer.schema import OwnerRow, PaymentRow

    actor = _workbook_admin(db_session, default_org)
    bundle = WorkbookBundle(
        buildings=(BuildingRow(name="FIFO Building", address="FIFO St 1"),),
        apartments=(ApartmentRow(building_address="FIFO St 1", name="A1"),),
        owners=(
            OwnerRow(
                building_address="FIFO St 1",
                apartment_name="A1",
                owner_name="Owner One",
            ),
        ),
        allocation_shares=(
            AllocationShareRow(
                building_address="FIFO St 1",
                profile_name="General",
                profile_code="general",
                allocation_method="per_mill",
                closed_unit_owner_pct=Decimal("100.0000"),
                is_default=True,
                apartment_name="A1",
                share_value=Decimal("1000.0000"),
            ),
        ),
        occupancy_periods=(OccupancyPeriodRow(
            building_address="FIFO St 1", apartment_name="A1", valid_from=date(2026, 1, 1),
            status="occupied", occupant_display_name="Tenant Alpha",
        ),),
        expense_bills=(
            ExpenseBillRow(
                building_address="FIFO St 1",
                title="Electricity Jan",
                billing_year=2026,
                billing_month=1,
                amount_original=Decimal("20.00"),
                amount_base=Decimal("20.00"),
                collection_mode="common_charges",
            ),
            ExpenseBillRow(
                building_address="FIFO St 1",
                title="Electricity Feb",
                billing_year=2026,
                billing_month=2,
                amount_original=Decimal("30.00"),
                amount_base=Decimal("30.00"),
                collection_mode="common_charges",
            ),
            ExpenseBillRow(
                building_address="FIFO St 1",
                title="Electricity Mar",
                billing_year=2026,
                billing_month=3,
                amount_original=Decimal("40.00"),
                amount_base=Decimal("40.00"),
                collection_mode="common_charges",
            ),
            ExpenseBillRow(
                building_address="FIFO St 1",
                title="Electricity Apr",
                billing_year=2026,
                billing_month=4,
                amount_original=Decimal("15.00"),
                amount_base=Decimal("15.00"),
                collection_mode="common_charges",
            ),
        ),
        payments=(
            # Lump-sum 110 EUR in March covers Jan (20) + Feb (30) + Mar (40)
            # and carries 20 EUR surplus forward to cover Apr (15), leaving 5 EUR overpayment on Mar.
            PaymentRow(
                building_address="FIFO St 1",
                apartment_name="A1",
                payment_date=date(2026, 3, 15),
                amount_original=Decimal("110.00"),
                amount_base=Decimal("110.00"),
                payer_name="Tenant Alpha",
                payer_type="tenant",
                target_type="common_charge_assessment",
                billing_year=2026,
                billing_month=3,
                public_uuid=str(uuid4()),
            ),
        ),
    )

    svc = WorkbookImportService(db_session)
    preview = svc.preview(bundle, actor)
    assert preview.can_commit, preview.warnings
    svc.commit(bundle, actor, preview_token=preview.preview_token)

    rows = db_session.execute(
        select(
            CommonChargeStatement.month,
            CommonChargeAssessment.amount_due,
            CommonChargeAssessment.amount_paid,
            CommonChargeAssessment.status,
        )
        .join(CommonChargeAssessment, CommonChargeAssessment.statement_id == CommonChargeStatement.id)
        .where(CommonChargeStatement.organization_id == default_org.id)
        .order_by(CommonChargeStatement.month)
    ).all()
    assert [(m, due, paid, st) for m, due, paid, st in rows] == [
        (1, Decimal("20.0000"), Decimal("20.0000"), "paid"),
        (2, Decimal("30.0000"), Decimal("30.0000"), "paid"),
        (3, Decimal("40.0000"), Decimal("45.0000"), "paid"),
        (4, Decimal("15.0000"), Decimal("15.0000"), "paid"),
    ]
    alloc_total = sum(
        db_session.scalars(
            select(PaymentAllocation.allocated_amount).where(
                PaymentAllocation.organization_id == default_org.id
            )
        ).all(),
        Decimal("0.0000"),
    )
    assert alloc_total == Decimal("110.0000")


@pytest.mark.parametrize("lang", ["el", "en"])
def test_occupancy_and_common_charges_roundtrip(db_session, default_org, lang):
    from app.importer.schema import CarryoverRow, LeasePayerRow, OwnerRow, PaymentRow, SHEET_OCCUPANCY_PERIODS

    address = "Occupancy Street 1"
    lease_uuid = str(uuid4())
    period = OccupancyPeriodRow(
        building_address=address, apartment_name="A1", status="occupied",
        valid_from=date(2026, 1, 1), valid_to=date(2026, 1, 31),
        occupant_display_name="Ένοικος", contact_email="occupant@example.com",
        contact_phone="+30 2100000001", postal_address="Οδός Κατοίκου 1",
        preferred_delivery="email", notes="=Ιστορική περίοδος", public_uuid=str(uuid4()),
    )
    vacant = replace(
        period, status="vacant", valid_from=date(2026, 2, 1), valid_to=None,
        occupant_display_name=None, contact_email=None, contact_phone=None, postal_address=None,
        preferred_delivery="print", notes=None, public_uuid=str(uuid4()),
    )
    owner = OwnerRow(
        building_address=address, apartment_name="A1", owner_name="Ιδιοκτήτης",
        contact_email="owner@example.com", contact_phone="+30 2100000002",
        postal_address="Οδός Ιδιοκτήτη 2", preferred_delivery="messaging", public_uuid=str(uuid4()),
    )
    bundle = WorkbookBundle(
        buildings=(BuildingRow(name="Occupancy", address=address, post_issue_correction_mode="carryover_adjustment"),),
        apartments=(ApartmentRow(building_address=address, name="A1"),),
        owners=(owner,),
        occupancy_periods=(period, vacant),
        allocation_shares=(AllocationShareRow(
            building_address=address, apartment_name="A1", profile_name="General", profile_code="general",
            allocation_method="per_mill", share_value=Decimal("1000"), closed_unit_owner_pct=Decimal("30"),
            is_default=True,
        ),),
        leases=(LeaseRow(
            building_address=address, apartment_name="A1", tenant_name="Ένοικος", start_date=date(2026, 1, 1),
            monthly_rent=Decimal("400"), public_uuid=lease_uuid,
        ),),
        lease_payers=tuple(
            LeasePayerRow(public_uuid=str(uuid4()), lease_uuid=lease_uuid, payer_name=name,
                          payer_role="roommate", charge_category="all", split_type="percentage",
                          split_value=Decimal("50"), grace_days=0, currency="EUR", is_active=True,
                          valid_from=None, valid_to=None)
            for name in ("Συγκάτοικος Α", "Συγκάτοικος Β")
        ),
        expense_bills=tuple(
            ExpenseBillRow(
                building_address=address, title=f"Bill {month}", billing_year=2026, billing_month=month,
                amount_original=Decimal("100"), amount_base=Decimal("100"), collection_mode="common_charges",
            )
            for month in (1, 2)
        ),
        carryovers=(CarryoverRow(
            building_address=address, apartment_name="A1", billing_year=2025, billing_month=12,
            tenant_name=owner.owner_name, carryover_balance=Decimal("10"),
            payer_responsibility="owner", unit_owner_uuid=owner.public_uuid,
        ),),
        payments=(PaymentRow(
            building_address=address, apartment_name="A1", payment_date=date(2026, 1, 20),
            payer_name="Συγκάτοικος Β", payer_type="tenant", target_type="common_charge_assessment",
            billing_year=2026, billing_month=1, amount_original=Decimal("25"), amount_base=Decimal("25"),
        ),),
    )

    def import_bundle(session, actor, data):
        service = WorkbookImportService(session)
        preview = service.preview(data, actor)
        assert preview.can_commit, preview.warnings
        service.commit(data, actor, preview_token=preview.preview_token)

    def verify_assessments(session, org_id):
        from app.db.models.ledger import CommonChargeStatement

        rows = session.execute(
            select(CommonChargeStatement.month, CommonChargeAssessment.payer_responsibility,
                   CommonChargeAssessment.amount_due, CommonChargeAssessment.amount_paid,
                   CommonChargeAssessment.lease_id, CommonChargeAssessment.lease_payer_id)
            .join(CommonChargeAssessment, CommonChargeAssessment.statement_id == CommonChargeStatement.id)
            .order_by(CommonChargeStatement.year, CommonChargeStatement.month)
        ).all()
        assert rows == [(12, "owner", Decimal("10"), Decimal("0"), None, None),
                        (1, "tenant", Decimal("100"), Decimal("25"), None, None),
                        (2, "owner", Decimal("100"), Decimal("0"), None, None)]
        assert session.scalar(select(func.count()).select_from(LeasePayer)) == 2
        ledger = SQLAlchemyLedgerRepository(session)
        building = SQLAlchemyBuildingRepository(session).list_buildings(organization_id=org_id)[0]
        payment = ledger.list_payments(building.id, organization_id=org_id)[0]
        assert payment.lease_payer_id is None
        assert payment.actual_payer.display_name == bundle.payments[0].payer_name

    actor = _workbook_admin(db_session, default_org)
    import_bundle(db_session, actor, bundle)
    verify_assessments(db_session, default_org.id)

    exporter = ExcelExporter()
    building_repo = SQLAlchemyBuildingRepository(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    rent_repo = SQLAlchemyRentRepository(db_session)
    workbook = exporter.export_organization_to_xlsx(
        building_repo, ledger_repo, default_org.id, lang=lang, rent_repo=rent_repo,
    )
    parsed = CanonicalExcelAdapter().parse_file(workbook)
    assert not parsed.has_errors, parsed.warnings
    assert parsed.bundle.occupancy_periods == (period, vacant)
    assert parsed.bundle.owners == (owner,)
    assert parsed.bundle.buildings[0].post_issue_correction_mode == "carryover_adjustment"

    for silo in ("OWNERSHIP_SILO", "TENANCY_SILO"):
        assert SHEET_OCCUPANCY_PERIODS not in ExportScope(silo=silo).effective_sheets()
    scoped = exporter.build_bundle_from_repositories(
        building_repo, ledger_repo, default_org.id,
        scope=ExportScope(silo="BUILDING_SILO", sections=frozenset({"occupancy_periods"})),
    )
    assert scoped.occupancy_periods == (period, vacant)

    engine = create_db_engine("sqlite:///:memory:")
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as destination:
            org = IamOrganization(name=f"Occupancy restore {lang}")
            destination.add(org)
            destination.flush()
            dest_actor = _workbook_admin(destination, org)
            for _ in range(2):
                import_bundle(destination, dest_actor, parsed.bundle)
                verify_assessments(destination, org.id)
            restored = exporter.build_bundle_from_repositories(
                SQLAlchemyBuildingRepository(destination), SQLAlchemyLedgerRepository(destination), org.id,
            )
            assert restored.occupancy_periods == (period, vacant)
            assert restored.owners == (owner,)
            assert restored.buildings[0].post_issue_correction_mode == "carryover_adjustment"

            overlap = replace(vacant, valid_from=date(2026, 1, 31))
            with pytest.raises(ImportValidationError):
                WorkbookImportService(destination).commit(
                    WorkbookBundle(occupancy_periods=(overlap,)), dest_actor, skip_preview_token=True,
                )
            repo = SQLAlchemyBuildingRepository(destination)
            persisted = repo.get_occupancy_period_by_uuid(vacant.public_uuid, organization_id=org.id)
            assert persisted.valid_from == vacant.valid_from
    finally:
        engine.dispose()
