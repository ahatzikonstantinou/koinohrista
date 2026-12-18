from __future__ import annotations

import io
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import openpyxl
import pytest
from sqlalchemy.orm import Session

from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilPurchaseRecord,
    OilTankBalanceRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.ledger import ExpenseBillRecord, PaymentAllocationRecord, PaymentRecord
from app.exporter import ExcelExporter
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
    PreviewTokenError,
    StalePreviewTokenError,
    WorkbookBundle,
    WorkbookImportService,
)
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository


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
    l_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id,
            payment_id=pmt1.id,
            target_type="common_charge_assessment",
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
    assert parsed.bundle.buildings[0].iban_masked == "GR16*******************0695"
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
