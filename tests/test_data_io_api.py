from __future__ import annotations

import hashlib
import hmac
import io
import json
import struct
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import ModuleType

import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.iam import (
    MAGIC_LINK_HEADER_NAME,
    SESSION_COOKIE_NAME,
    LocalBuiltInAuthProvider,
)
from app.iam.crypto import FieldCryptoService
from app.importer.readers import MAX_UPLOAD_BYTES
from app.importer.schema import (
    META_SHEET_NAME,
    SHEET_APARTMENTS_OWNERS,
    SHEET_BUILDINGS,
    SHEET_LEASES,
    SHEET_OIL,
)
from app.repositories import (
    SQLAlchemyBuildingRepository,
    SQLAlchemyIAMRepository,
    SQLAlchemyLedgerRepository,
)
from app.routers import data_io as data_io_mod


def _seed_api_world(db_session: Session, default_org, second_org, monkeypatch: pytest.MonkeyPatch) -> dict:
    master_key = "test-master-key-for-data-io-api-32b!"
    monkeypatch.setenv("KOINOHRISTA_MASTER_KEY", master_key)
    crypto = FieldCryptoService(master_key)

    iam_repo = SQLAlchemyIAMRepository(db_session)
    b_repo = SQLAlchemyBuildingRepository(db_session)
    l_repo = SQLAlchemyLedgerRepository(db_session)
    auth = LocalBuiltInAuthProvider.for_testing(iam_repo)

    org1_id = default_org.id
    org2_id = second_org.id
    assert org1_id is not None and org2_id is not None

    # Buildings (Org 1: B1 + B2, Org 2: B_other)
    b1 = b_repo.create_building(
        BuildingRecord(
            organization_id=org1_id,
            name="Ευδόξου 26",
            address="Ευδόξου 26",
            city="Αθήνα",
            module_overrides={"has_oil_tank": True},
            beneficiary_name="Διαχείριση Ευδόξου",
            iban_encrypted=crypto.encrypt_iban("GR1601101250000000012300695"),
            iban_hmac=crypto.compute_iban_hmac("GR1601101250000000012300695"),
        )
    )
    b2 = b_repo.create_building(
        BuildingRecord(
            organization_id=org1_id,
            name="Πατησίων 100",
            address="Πατησίων 100",
            city="Αθήνα",
            module_overrides={"has_oil_tank": False},
        )
    )
    b_other = b_repo.create_building(
        BuildingRecord(
            organization_id=org2_id,
            name="Ξένο Κτήριο",
            address="Ξένης 1",
            city="Θεσσαλονίκη",
        )
    )
    assert b1.id is not None and b2.id is not None and b_other.id is not None

    apt1 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org1_id,
            building_id=b1.id,
            name="Α1",
            floor="1ος",
            sqm=Decimal("75.00"),
        )
    )
    apt2 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org1_id,
            building_id=b1.id,
            name="Α2",
            floor="2ος",
            sqm=Decimal("75.00"),
        )
    )
    apt_b2 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org1_id,
            building_id=b2.id,
            name="Β1",
            floor="1ος",
        )
    )
    apt_other = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org2_id,
            building_id=b_other.id,
            name="Ξ1",
        )
    )
    assert apt1.id is not None and apt2.id is not None and apt_b2.id is not None and apt_other.id is not None

    _create_per_mill_profile(
        b_repo,
        org1_id,
        b1.id,
        apt1.id,
        apt2.id,
        name="General",
        is_default=True,
    )
    b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org1_id,
            building_id=b2.id,
            name="General",
            code="general",
            allocation_method="per_mill",
            is_default=True,
            shares=(AllocationProfileShareRecord(apartment_id=apt_b2.id, share_value=Decimal("1000")),),
        )
    )
    b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org2_id,
            building_id=b_other.id,
            name="General",
            code="general",
            allocation_method="per_mill",
            is_default=True,
            shares=(AllocationProfileShareRecord(apartment_id=apt_other.id, share_value=Decimal("1000")),),
        )
    )

    # Users & Roles
    def _mk_user(email: str, role: str, scope_type: str, scope_id: int | None, org_id: int = org1_id) -> tuple[IamUserRecord, str]:
        user = iam_repo.create_user(
            IamUserRecord(email=email, password_hash=auth.hash_password("Pass123!"), is_active=True)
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
        session = auth.authenticate_with_password(email=email, password="Pass123!", preferred_role=role)
        return user, session.raw_token

    org_admin_user, org_admin_tok = _mk_user("orgadmin@example.com", "building_admin", "organization", None)
    bld_admin_user, bld_admin_tok = _mk_user("b1admin@example.com", "building_admin", "building", b1.id)
    owner1_user, owner1_tok = _mk_user("owner1@example.com", "unit_owner", "unit", apt1.id)
    owner2_user, owner2_tok = _mk_user("owner2@example.com", "unit_owner", "unit", apt2.id)
    tenant1_user, tenant1_tok = _mk_user("tenant1@example.com", "tenant", "lease", None)
    tenant2_user, tenant2_tok = _mk_user("tenant2@example.com", "tenant", "lease", None)
    other_org_admin, other_org_tok = _mk_user("otheradmin@example.com", "building_admin", "organization", None, org_id=org2_id)

    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1_id,
            apartment_id=apt1.id,
            user_id=owner1_user.id,
            owner_name="Νίκος Ιδιοκτήτης",
            ownership_share_pct=Decimal("100.00"),
            ownership_type="full_ownership",
            payout_iban_encrypted=crypto.encrypt_iban("GR4501720110005011000012345"),
            payout_iban_hmac=crypto.compute_iban_hmac("GR4501720110005011000012345"),
        )
    )
    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1_id,
            apartment_id=apt2.id,
            user_id=owner2_user.id,
            owner_name="Μαρία Ιδιοκτήτρια",
            ownership_share_pct=Decimal("100.00"),
            ownership_type="full_ownership",
        )
    )

    lease1 = b_repo.create_lease(
        LeaseRecord(
            organization_id=org1_id,
            apartment_id=apt1.id,
            tenant_name="Γιάννης Παπαδόπουλος",
            start_date=date(2025, 1, 1),
            monthly_rent=Decimal("600.00"),
            extra_doorbell_name="Ιατρείο",
            salutation_gender="M",
        )
    )
    lease2 = b_repo.create_lease(
        LeaseRecord(
            organization_id=org1_id,
            apartment_id=apt2.id,
            tenant_name="Ελένη Κωνσταντίνου",
            start_date=date(2025, 1, 1),
            monthly_rent=Decimal("550.00"),
            salutation_gender="F",
        )
    )
    lease_other = b_repo.create_lease(
        LeaseRecord(
            organization_id=org2_id,
            apartment_id=apt_other.id,
            tenant_name="Ξένος Ένοικος",
            start_date=date(2025, 1, 1),
            monthly_rent=Decimal("400.00"),
        )
    )
    assert lease1.id is not None and lease2.id is not None and lease_other.id is not None

    # Grant explicit lease scopes for tenants
    assert tenant1_user.id is not None and tenant2_user.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            user_id=tenant1_user.id,
            organization_id=org1_id,
            role="tenant",
            scope_type="lease",
            scope_id=lease1.id,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            user_id=tenant2_user.id,
            organization_id=org1_id,
            role="tenant",
            scope_type="lease",
            scope_id=lease2.id,
        )
    )
    lp1 = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org1_id,
            lease_id=lease1.id,
            user_id=tenant1_user.id,
            payer_name="Γιάννης Παπαδόπουλος",
            payer_role="primary_tenant",
            split_value=Decimal("100.00"),
        )
    )
    b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org1_id,
            lease_id=lease2.id,
            user_id=tenant2_user.id,
            payer_name="Ελένη Κωνσταντίνου",
            payer_role="primary_tenant",
            split_value=Decimal("100.00"),
        )
    )

    # Magic link for lease1
    magic_link = auth.issue_magic_link(
        organization_uuid=default_org.public_uuid,
        scope_type="lease",
        scope_id=lease1.id,
        user_uuid=tenant1_user.public_uuid,
        ttl_seconds=3600,
    )

    # Bills, Statement, Assessment & Rent Payment for 2026-11
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org1_id,
            building_id=b1.id,
            title="Καθαρισμός Κλιμακοστασίου",
            category="general",
            billing_year=2026,
            billing_month=11,
            amount_base=Decimal("80.00"),
            bill_date=date(2026, 11, 5),
        )
    )
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org1_id,
            building_id=b1.id,
            title="ΔΕΗ Κοινοχρήστων",
            category="general",
            billing_year=2026,
            billing_month=11,
            amount_base=Decimal("40.00"),
            bill_date=date(2026, 11, 10),
        )
    )
    stmt = l_repo.get_or_create_statement(b1.id, 2026, 11, organization_id=org1_id)
    assert stmt.id is not None and lp1.id is not None
    l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org1_id,
            statement_id=stmt.id,
            apartment_id=apt1.id,
            lease_id=lease1.id,
            lease_payer_id=lp1.id,
            payer_responsibility="tenant",
            amount_due=Decimal("60.00"),
            amount_paid=Decimal("20.00"),
            status="partially_paid",
        )
    )
    rent_pmt = l_repo.create_payment(
        PaymentRecord(
            organization_id=org1_id,
            building_id=b1.id,
            apartment_id=apt1.id,
            lease_id=lease1.id,
            lease_payer_id=lp1.id,
            payer_type="tenant",
            payment_date=date(2026, 11, 4),
            amount_base=Decimal("600.00"),
            verification_status="verified",
            reference_code="RENT-2026-11",
        )
    )
    assert rent_pmt.id is not None
    l_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org1_id,
            payment_id=rent_pmt.id,
            target_type="rent",
            lease_payer_id=lp1.id,
            billing_year=2026,
            billing_month=11,
            allocated_amount=Decimal("600.00"),
        )
    )
    db_session.commit()

    return {
        "b1": b1,
        "b2": b2,
        "b_other": b_other,
        "apt1": apt1,
        "apt2": apt2,
        "lease1": lease1,
        "lease2": lease2,
        "lease_other": lease_other,
        "org_admin_tok": org_admin_tok,
        "bld_admin_tok": bld_admin_tok,
        "owner1_tok": owner1_tok,
        "tenant1_tok": tenant1_tok,
        "tenant2_tok": tenant2_tok,
        "other_org_tok": other_org_tok,
        "magic_tok": magic_link.raw_token,
        "crypto": crypto,
    }


def _bearer(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


def _create_per_mill_profile(
    b_repo: SQLAlchemyBuildingRepository,
    organization_id: int,
    building_id: int,
    apt1_id: int,
    apt2_id: int,
    *,
    name: str = "Import Profile",
    is_default: bool = False,
) -> AllocationProfileRecord:
    return b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=organization_id,
            building_id=building_id,
            name=name,
            code=name.lower().replace(" ", "_"),
            allocation_method="per_mill",
            is_default=is_default,
            shares=(
                AllocationProfileShareRecord(apartment_id=apt1_id, share_value=Decimal("500")),
                AllocationProfileShareRecord(apartment_id=apt2_id, share_value=Decimal("500")),
            ),
        )
    )


def test_unauthenticated_and_zero_enumeration_404_guards(
    client: TestClient, db_session: Session, default_org, second_org, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _seed_api_world(db_session, default_org, second_org, monkeypatch)

    # Unauthenticated -> 401
    assert client.get("/api/v2/export/xlsx").status_code == 401
    assert client.post("/api/v2/import/commit", json={"preview_token": "abc"}).status_code == 401
    assert client.get(f"/api/v2/buildings/{world['b1'].public_uuid}/pdf/utilities-table").status_code == 401
    assert client.get(f"/api/v2/leases/{world['lease1'].public_uuid}/pdf/receipt").status_code == 401

    # Cross-org targets -> 404 Zero Enumeration
    assert (
        client.get(
            f"/api/v2/export/xlsx?building_uuid={world['b_other'].public_uuid}",
            headers=_bearer(world["org_admin_tok"]),
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v2/buildings/{world['b_other'].public_uuid}/pdf/utilities-table",
            headers=_bearer(world["org_admin_tok"]),
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v2/leases/{world['lease_other'].public_uuid}/pdf/notice",
            headers=_bearer(world["org_admin_tok"]),
        ).status_code
        == 404
    )

    # Tenant blocked from BUILDING_SILO PDFs -> 404; blocked from other tenant's lease -> 404
    assert (
        client.get(
            f"/api/v2/buildings/{world['b1'].public_uuid}/pdf/utilities-table",
            headers=_bearer(world["tenant1_tok"]),
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v2/buildings/{world['b1'].public_uuid}/pdf/doorbells",
            headers=_bearer(world["tenant1_tok"]),
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v2/leases/{world['lease2'].public_uuid}/pdf/receipt",
            headers=_bearer(world["tenant1_tok"]),
        ).status_code
        == 404
    )

    # Building_Admin (building-scoped) blocked from TENANCY_SILO -> 404
    assert (
        client.get(
            f"/api/v2/leases/{world['lease1'].public_uuid}/pdf/receipt",
            headers=_bearer(world["bld_admin_tok"]),
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v2/export/xlsx?lease_uuid={world['lease1'].public_uuid}",
            headers=_bearer(world["bld_admin_tok"]),
        ).status_code
        == 404
    )


def test_silo_filtered_export_xlsx_per_persona(
    client: TestClient, db_session: Session, default_org, second_org, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _seed_api_world(db_session, default_org, second_org, monkeypatch)

    # 1. Org_Admin exports full workbook with custom theme preset & masked IBAN
    resp_org = client.get(
        "/api/v2/export/xlsx?theme=emerald_clean",
        headers=_bearer(world["org_admin_tok"]),
    )
    assert resp_org.status_code == 200
    assert resp_org.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    wb_org = openpyxl.load_workbook(io.BytesIO(resp_org.content))
    assert META_SHEET_NAME in wb_org.sheetnames
    assert SHEET_LEASES in wb_org.sheetnames
    assert SHEET_OIL in wb_org.sheetnames
    assert wb_org[SHEET_BUILDINGS].max_row == 3  # header + b1 + b2
    assert "GR16" in str(wb_org[SHEET_BUILDINGS].cell(2, 16).value)
    assert "*" in str(wb_org[SHEET_BUILDINGS].cell(2, 16).value)
    wb_org.close()

    # 2. Building_Admin (scoped to b1) -> BUILDING_SILO (no Leases, no Owners, only b1)
    resp_bld = client.get(
        "/api/v2/export/xlsx",
        headers=_bearer(world["bld_admin_tok"]),
    )
    assert resp_bld.status_code == 200
    wb_bld = openpyxl.load_workbook(io.BytesIO(resp_bld.content))
    assert SHEET_LEASES not in wb_bld.sheetnames
    assert wb_bld[SHEET_BUILDINGS].max_row == 2  # header + b1 only
    assert wb_bld[SHEET_APARTMENTS_OWNERS].cell(2, 17).value in (None, "")  # owner masked out
    wb_bld.close()

    # 3. Unit_Owner (apt1 only) -> OWNERSHIP_SILO (only apt1 even when querying b1)
    resp_own = client.get(
        f"/api/v2/export/xlsx?building_uuid={world['b1'].public_uuid}",
        headers=_bearer(world["owner1_tok"]),
    )
    assert resp_own.status_code == 200
    wb_own = openpyxl.load_workbook(io.BytesIO(resp_own.content))
    assert wb_own[SHEET_APARTMENTS_OWNERS].max_row == 2  # header + apt1 only
    assert wb_own[SHEET_APARTMENTS_OWNERS].cell(2, 2).value == "Α1"
    wb_own.close()

    # 4. Tenant (via Magic Link header) -> TENANCY_SILO (only lease1, no Oil, no Owners)
    resp_ml = client.get(
        "/api/v2/export/xlsx",
        headers={MAGIC_LINK_HEADER_NAME: world["magic_tok"]},
    )
    assert resp_ml.status_code == 200
    wb_ml = openpyxl.load_workbook(io.BytesIO(resp_ml.content))
    assert SHEET_OIL not in wb_ml.sheetnames
    assert wb_ml[SHEET_LEASES].max_row == 2  # header + lease1
    assert wb_ml[SHEET_LEASES].cell(2, 3).value == "Γιάννης Παπαδόπουλος"
    wb_ml.close()

    # Invalid theme / sections -> 400
    assert (
        client.get("/api/v2/export/xlsx?theme=nonexistent_theme", headers=_bearer(world["org_admin_tok"])).status_code
        == 400
    )
    assert (
        client.get("/api/v2/export/xlsx?sections=UnknownSheet", headers=_bearer(world["org_admin_tok"])).status_code
        == 400
    )


def test_roundtrip_export_preview_and_atomic_commit_api(
    client: TestClient, db_session: Session, default_org, second_org, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _seed_api_world(db_session, default_org, second_org, monkeypatch)

    # Export canonical .xlsx as Org_Admin
    export_resp = client.get("/api/v2/export/xlsx", headers=_bearer(world["org_admin_tok"]))
    assert export_resp.status_code == 200
    xlsx_bytes = export_resp.content

    # Tenant blocked on preview & commit -> 403
    assert (
        client.post(
            "/api/v2/import/preview",
            headers=_bearer(world["tenant1_tok"]),
            data={"mode": "standard", "import_strategy": "append_upsert"},
            files={"file": ("export.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        ).status_code
        == 403
    )

    # Building_Admin blocked on org-wide replace_scope without building_uuid -> 403
    assert (
        client.post(
            "/api/v2/import/preview",
            headers=_bearer(world["bld_admin_tok"]),
            data={"mode": "standard", "import_strategy": "replace_scope"},
            files={"file": ("export.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        ).status_code
        == 403
    )

    # Unit_Owner blocked on replace_scope -> 403
    assert (
        client.post(
            "/api/v2/import/preview",
            headers=_bearer(world["owner1_tok"]),
            data={"mode": "standard", "import_strategy": "replace_scope"},
            files={"file": ("export.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        ).status_code
        == 403
    )

    # Cross-org building_uuid -> 404 Zero Enumeration
    assert (
        client.post(
            "/api/v2/import/preview",
            headers=_bearer(world["org_admin_tok"]),
            data={
                "mode": "standard",
                "import_strategy": "replace_scope",
                "building_uuid": world["b_other"].public_uuid,
            },
            files={"file": ("export.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        ).status_code
        == 404
    )

    # >10MB file upload guard -> 413
    oversized = b"PK\x03\x04" + (b"\x00" * (MAX_UPLOAD_BYTES + 16))
    assert (
        client.post(
            "/api/v2/import/preview",
            headers=_bearer(world["org_admin_tok"]),
            data={"mode": "standard", "import_strategy": "append_upsert"},
            files={"file": ("huge.xlsx", oversized, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        ).status_code
        == 413
    )

    # Valid Dry-Run Preview (replace_scope on org)
    prev_resp = client.post(
        "/api/v2/import/preview",
        headers=_bearer(world["org_admin_tok"]),
        data={"mode": "standard", "import_strategy": "replace_scope"},
        files={"file": ("export.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert prev_resp.status_code == 200
    prev_json = prev_resp.json()
    assert prev_json["can_commit"] is True
    assert prev_json["iban_change_detected"] is False
    assert prev_json["requires_totp"] is False
    assert prev_json["counts"]["buildings"] == 2
    assert prev_json["counts"]["apartments"] == 3
    token = prev_json["preview_token"]

    # Atomic Commit using preview_token
    commit_resp = client.post(
        "/api/v2/import/commit",
        headers=_bearer(world["org_admin_tok"]),
        json={
            "preview_token": token,
            "mode": "standard",
            "import_strategy": "replace_scope",
        },
    )
    assert commit_resp.status_code == 200, commit_resp.text
    commit_json = commit_resp.json()
    assert commit_json["buildings_created"] == 2
    assert commit_json["apartments_created"] == 3
    assert commit_json["statements_recalculated"] >= 1

    # Encrypted IBAN preserved across masked roundtrip replace
    b_repo = SQLAlchemyBuildingRepository(db_session)
    db_session.expire_all()
    reloaded_b1 = [b for b in b_repo.list_buildings(organization_id=default_org.id) if b.address == "Ευδόξου 26"][0]
    assert reloaded_b1.iban_encrypted is not None
    assert world["crypto"].decrypt_iban(reloaded_b1.iban_encrypted) == "GR1601101250000000012300695"

    # Re-using consumed preview_token -> 400
    assert (
        client.post(
            "/api/v2/import/commit",
            headers=_bearer(world["org_admin_tok"]),
            json={"preview_token": token, "mode": "standard", "import_strategy": "replace_scope"},
        ).status_code
        == 400
    )

    # Building_Admin single-building replace_scope succeeds when scoped to b1
    b1_uuid = reloaded_b1.public_uuid
    b1_export = client.get(
        f"/api/v2/export/xlsx?building_uuid={b1_uuid}",
        headers=_bearer(world["org_admin_tok"]),
    )
    assert b1_export.status_code == 200
    b1_prev = client.post(
        "/api/v2/import/preview",
        headers=_bearer(world["bld_admin_tok"]),
        data={"mode": "standard", "import_strategy": "replace_scope", "building_uuid": b1_uuid},
        files={"file": ("b1.xlsx", b1_export.content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert b1_prev.status_code == 200
    b1_commit = client.post(
        "/api/v2/import/commit",
        headers=_bearer(world["bld_admin_tok"]),
        json={
            "preview_token": b1_prev.json()["preview_token"],
            "mode": "standard",
            "import_strategy": "replace_scope",
            "building_uuid": b1_uuid,
        },
    )
    assert b1_commit.status_code == 200
    assert b1_commit.json()["buildings_created"] == 1

    # Verify IamAuditLog entry recorded for workbook_import_commit
    iam_repo = SQLAlchemyIAMRepository(db_session)
    audit_logs = iam_repo.list_audit_logs(default_org.id, action="workbook_import_commit")
    assert len(audit_logs) >= 2


@pytest.mark.parametrize("invalid_case", ["missing_apartment", "incorrect_total"])
def test_import_commit_rejects_invalid_per_mill_profile_shares(
    client: TestClient,
    db_session: Session,
    default_org,
    second_org,
    monkeypatch: pytest.MonkeyPatch,
    invalid_case: str,
) -> None:
    world = _seed_api_world(db_session, default_org, second_org, monkeypatch)
    b_repo = SQLAlchemyBuildingRepository(db_session)
    assert default_org.id is not None
    profile = _create_per_mill_profile(
        b_repo,
        default_org.id,
        world["b1"].id,
        world["apt1"].id,
        world["apt2"].id,
    )
    db_session.commit()

    export_resp = client.get("/api/v2/export/xlsx", headers=_bearer(world["org_admin_tok"]))
    assert export_resp.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(export_resp.content))
    profile_sheet = next(
        ws
        for ws in wb.worksheets
        if any(profile.name in str(cell.value or "") for row in ws.iter_rows() for cell in row)
    )
    target_row = next(
        row_idx
        for row_idx, row in enumerate(profile_sheet.iter_rows(values_only=True), start=1)
        if profile.name in map(str, row) and "Α2" in map(str, row)
    )
    if invalid_case == "missing_apartment":
        profile_sheet.delete_rows(target_row)
    else:
        share_cell = next(
            profile_sheet.cell(target_row, col_idx)
            for col_idx in range(1, profile_sheet.max_column + 1)
            if profile_sheet.cell(target_row, col_idx).value is not None
            and isinstance(profile_sheet.cell(target_row, col_idx).value, (int, float, Decimal))
            and not isinstance(profile_sheet.cell(target_row, col_idx).value, bool)
            and Decimal(str(profile_sheet.cell(target_row, col_idx).value)) == Decimal("500")
        )
        share_cell.value = 499
    invalid_workbook = io.BytesIO()
    wb.save(invalid_workbook)
    wb.close()

    preview = client.post(
        "/api/v2/import/preview",
        headers=_bearer(world["org_admin_tok"]),
        data={"mode": "standard", "import_strategy": "replace_scope"},
        files={
            "file": (
                "invalid-profile.xlsx",
                invalid_workbook.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert preview.status_code == 200, preview.text
    commit = client.post(
        "/api/v2/import/commit",
        headers=_bearer(world["org_admin_tok"]),
        json={
            "preview_token": preview.json()["preview_token"],
            "mode": "standard",
            "import_strategy": "replace_scope",
        },
    )
    assert commit.status_code == 400


def test_import_preview_fingerprint_includes_profile_metadata_and_shares(
    client: TestClient, db_session: Session, default_org, second_org, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _seed_api_world(db_session, default_org, second_org, monkeypatch)
    b_repo = SQLAlchemyBuildingRepository(db_session)
    assert default_org.id is not None
    profile = _create_per_mill_profile(
        b_repo,
        default_org.id,
        world["b1"].id,
        world["apt1"].id,
        world["apt2"].id,
    )
    db_session.commit()

    export_resp = client.get("/api/v2/export/xlsx", headers=_bearer(world["org_admin_tok"]))
    assert export_resp.status_code == 200

    share_preview = client.post(
        "/api/v2/import/preview",
        headers=_bearer(world["org_admin_tok"]),
        data={"mode": "standard", "import_strategy": "replace_scope"},
        files={
            "file": (
                "profiles.xlsx",
                export_resp.content,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert share_preview.status_code == 200, share_preview.text
    assert profile.id is not None
    b_repo.replace_allocation_profile_shares(
        profile.id,
        (
            AllocationProfileShareRecord(apartment_id=world["apt1"].id, share_value=Decimal("600")),
            AllocationProfileShareRecord(apartment_id=world["apt2"].id, share_value=Decimal("400")),
        ),
        organization_id=default_org.id,
    )
    db_session.commit()
    stale_shares = client.post(
        "/api/v2/import/commit",
        headers=_bearer(world["org_admin_tok"]),
        json={
            "preview_token": share_preview.json()["preview_token"],
            "mode": "standard",
            "import_strategy": "replace_scope",
        },
    )
    assert stale_shares.status_code == 409

    metadata_preview = client.post(
        "/api/v2/import/preview",
        headers=_bearer(world["org_admin_tok"]),
        data={"mode": "standard", "import_strategy": "replace_scope"},
        files={
            "file": (
                "profiles.xlsx",
                export_resp.content,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert metadata_preview.status_code == 200, metadata_preview.text
    _create_per_mill_profile(
        b_repo,
        default_org.id,
        world["b1"].id,
        world["apt1"].id,
        world["apt2"].id,
        name="Second Profile",
    )
    db_session.commit()
    stale_metadata = client.post(
        "/api/v2/import/commit",
        headers=_bearer(world["org_admin_tok"]),
        json={
            "preview_token": metadata_preview.json()["preview_token"],
            "mode": "standard",
            "import_strategy": "replace_scope",
        },
    )
    assert stale_metadata.status_code == 409


def test_smart_import_preview_and_commit_with_overrides_and_stale_guard(
    client: TestClient, db_session: Session, default_org, second_org, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _seed_api_world(db_session, default_org, second_org, monkeypatch)

    # Build a messy English workbook without canonical _koinohrista_meta
    wb = openpyxl.Workbook()
    ws_b = wb.active
    ws_b.title = "Apartments"
    ws_b.append(["Unit Code", "Gen Shares", "Heat Shares", "Floor", "Owner"])
    ws_b.append(["Γ1", 250, 250, "3rd", "Κώστας Ιδιοκτήτης"])

    ws_e = wb.create_sheet("Bills")
    ws_e.append(["Expense Label", "Custom_Month_Col", "Billing Year", "Total EUR", "Invoice Date"])
    ws_e.append(["Ανελκυστήρας Συντήρηση", 12, 2026, "95,50 €", "05/12/2026"])

    ws_alloc = wb.create_sheet("Allocation Shares")
    ws_alloc.append(["Building Address", "Profile Name", "Apartment Name", "Share Value", "Allocation Method"])
    ws_alloc.append(["Ευδόξου 26", "General", "Α1", 400, "per_mill"])
    ws_alloc.append(["Ευδόξου 26", "General", "Α2", 400, "per_mill"])
    ws_alloc.append(["Ευδόξου 26", "General", "Γ1", 200, "per_mill"])

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    messy_bytes = buf.getvalue()

    # Invalid mapping_overrides JSON -> 400
    assert (
        client.post(
            "/api/v2/import/preview",
            headers=_bearer(world["org_admin_tok"]),
            data={"mode": "smart", "mapping_overrides": "{bad-json"},
            files={"file": ("messy.xlsx", messy_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        ).status_code
        == 400
    )

    # Preview in smart mode for Building 1
    prev_resp = client.post(
        "/api/v2/import/preview",
        headers=_bearer(world["org_admin_tok"]),
        data={
            "mode": "smart",
            "import_strategy": "append_upsert",
            "building_uuid": world["b1"].public_uuid,
            "default_building_address": "Ευδόξου 26",
            "mapping_overrides": json.dumps(
                {
                    "Allocation Shares": {
                        "target_entity": "allocation_shares",
                        "columns": {
                            "Building Address": "building_address",
                            "Profile Name": "profile_name",
                            "Apartment Name": "apartment_name",
                            "Share Value": "share_value",
                            "Allocation Method": "allocation_method",
                        },
                    }
                }
            ),
        },
        files={"file": ("messy.xlsx", messy_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert prev_resp.status_code == 200
    prev_data = prev_resp.json()
    token = prev_data["preview_token"]
    assert prev_data["mode"] == "smart"
    assert prev_data["counts"]["apartments"] == 1

    # Commit with explicit mapping_overrides JSON fixing Custom_Month_Col -> billing_month
    overrides = {
        "Bills": {
            "target_entity": "expense_bills",
            "columns": {
                "Custom_Month_Col": "billing_month",
            },
        },
        "Allocation Shares": {
            "target_entity": "allocation_shares",
            "columns": {
                "Building Address": "building_address",
                "Profile Name": "profile_name",
                "Apartment Name": "apartment_name",
                "Share Value": "share_value",
                "Allocation Method": "allocation_method",
            },
        },
    }
    commit_resp = client.post(
        "/api/v2/import/commit",
        headers=_bearer(world["org_admin_tok"]),
        json={
            "preview_token": token,
            "mode": "smart",
            "import_strategy": "append_upsert",
            "building_uuid": world["b1"].public_uuid,
            "default_building_address": "Ευδόξου 26",
            "mapping_overrides": overrides,
        },
    )
    assert commit_resp.status_code == 200, commit_resp.text
    c_data = commit_resp.json()
    assert c_data["apartments_created"] == 1
    assert c_data["expense_bills_created"] == 1
    assert c_data["statements_recalculated"] == 1

    # Verify stale DB state check (409) when DB mutates between preview and commit
    prev2 = client.post(
        "/api/v2/import/preview",
        headers=_bearer(world["org_admin_tok"]),
        data={
            "mode": "smart",
            "import_strategy": "append_upsert",
            "building_uuid": world["b1"].public_uuid,
            "default_building_address": "Ευδόξου 26",
        },
        files={"file": ("messy.xlsx", messy_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert prev2.status_code == 200
    tok2 = prev2.json()["preview_token"]

    # Mutate DB behind the scenes
    b_repo = SQLAlchemyBuildingRepository(db_session)
    b_repo.create_apartment(
        ApartmentRecord(organization_id=default_org.id, building_id=world["b1"].id, name="Δ1")
    )
    db_session.commit()

    stale_resp = client.post(
        "/api/v2/import/commit",
        headers=_bearer(world["org_admin_tok"]),
        json={
            "preview_token": tok2,
            "mode": "smart",
            "import_strategy": "append_upsert",
            "building_uuid": world["b1"].public_uuid,
            "default_building_address": "Ευδόξου 26",
            "mapping_overrides": overrides,
        },
    )
    assert stale_resp.status_code == 409


def test_pdf_endpoints_building_and_lease_silo_downloads(
    client: TestClient, db_session: Session, default_org, second_org, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _seed_api_world(db_session, default_org, second_org, monkeypatch)

    captured_html: list[str] = []

    class _FakeHTML:
        def __init__(self, string: str, base_url: str | None = None):
            captured_html.append(string)

        def write_pdf(self) -> bytes:
            return b"%PDF-1.4\n%koinohrista-api-test\n"

    fake_weasy = ModuleType("weasyprint")
    fake_weasy.HTML = _FakeHTML
    monkeypatch.setitem(sys.modules, "weasyprint", fake_weasy)

    # 1. Utilities Table PDF (Building_Admin)
    r_tbl = client.get(
        f"/api/v2/buildings/{world['b1'].public_uuid}/pdf/utilities-table?year=2026&month=11",
        headers=_bearer(world["bld_admin_tok"]),
    )
    assert r_tbl.status_code == 200, r_tbl.text
    assert r_tbl.headers["content-type"] == "application/pdf"
    assert r_tbl.content.startswith(b"%PDF-1.4")

    # 2. Doorbells PDF (Unit_Owner read-only BUILDING_SILO)
    r_bells = client.get(
        f"/api/v2/buildings/{world['b1'].public_uuid}/pdf/doorbells?year=2026&month=11",
        headers=_bearer(world["owner1_tok"]),
    )
    assert r_bells.status_code == 200
    assert r_bells.content.startswith(b"%PDF-1.4")

    # 3. Lease Receipt PDF (Tenant via Magic Link)
    r_rcpt = client.get(
        f"/api/v2/leases/{world['lease1'].public_uuid}/pdf/receipt?year=2026&month=11",
        headers={MAGIC_LINK_HEADER_NAME: world["magic_tok"]},
    )
    assert r_rcpt.status_code == 200
    assert r_rcpt.content.startswith(b"%PDF-1.4")

    # 4. Lease Notice HTML preview (Unit_Owner read-only TENANCY_SILO)
    r_notice_html = client.get(
        f"/api/v2/leases/{world['lease1'].public_uuid}/pdf/notice?year=2026&month=11&format=html",
        headers=_bearer(world["owner1_tok"]),
    )
    assert r_notice_html.status_code == 200
    assert "text/html" in r_notice_html.headers["content-type"]
    assert "Ευδόξου 26" in r_notice_html.text
    assert "Γιάννης Παπαδόπουλος" in r_notice_html.text

    # Verify captured PDF HTML contents
    assert len(captured_html) == 3
    assert "Καθαρισμός Κλιμακοστασίου" in captured_html[0]
    assert "Ιατρείο" in captured_html[1]
    assert "600,00" in captured_html[2]


def _make_totp_code(secret_b32: str, now: datetime | None = None) -> str:
    import base64

    ref = now or datetime.now(timezone.utc)
    key = base64.b32decode(secret_b32.strip().upper() + ("=" * ((-len(secret_b32.strip())) % 8)))
    counter = int(ref.timestamp()) // 30
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    pos = digest[-1] & 0x0F
    return str((struct.unpack(">I", digest[pos : pos + 4])[0] & 0x7FFFFFFF) % 1_000_000).zfill(6)


def _with_modified_building_iban(xlsx_bytes: bytes, new_iban: str) -> bytes:
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
    ws = wb[SHEET_BUILDINGS]
    iban_col = next(
        col for col in range(1, ws.max_column + 1) if "IBAN" in str(ws.cell(1, col).value or "")
    )
    ws.cell(2, iban_col).value = new_iban
    out = io.BytesIO()
    wb.save(out)
    wb.close()
    return out.getvalue()


def test_import_iban_step_up_server_side_enforcement_password_and_totp(
    client: TestClient, db_session: Session, default_org, second_org, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _seed_api_world(db_session, default_org, second_org, monkeypatch)
    export_resp = client.get("/api/v2/export/xlsx", headers=_bearer(world["org_admin_tok"]))
    assert export_resp.status_code == 200

    new_iban_1 = "GR9608100010000001234567890"
    changed_bytes_1 = _with_modified_building_iban(export_resp.content, new_iban_1)

    # 1. Client-supplied step_up_2fa_verified=true on preview is ignored; preview flags iban_change_detected
    prev1 = client.post(
        "/api/v2/import/preview?step_up_2fa_verified=true",
        headers=_bearer(world["org_admin_tok"]),
        data={"mode": "standard", "import_strategy": "replace_scope", "step_up_2fa_verified": "true"},
        files={"file": ("iban1.xlsx", changed_bytes_1, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert prev1.status_code == 200
    p1_json = prev1.json()
    assert p1_json["can_commit"] is True
    assert p1_json["iban_change_detected"] is True
    assert p1_json["requires_totp"] is False
    tok1 = p1_json["preview_token"]

    # 2. Spoofed step_up_2fa_verified=true on commit without password -> 403
    spoof_resp = client.post(
        "/api/v2/import/commit?step_up_2fa_verified=true",
        headers=_bearer(world["org_admin_tok"]),
        json={
            "preview_token": tok1,
            "mode": "standard",
            "import_strategy": "replace_scope",
            "step_up_2fa_verified": True,
        },
    )
    assert spoof_resp.status_code == 403

    # 3. Wrong current_password -> 403 (token remains usable for retry)
    bad_pwd_resp = client.post(
        "/api/v2/import/commit",
        headers=_bearer(world["org_admin_tok"]),
        json={
            "preview_token": tok1,
            "mode": "standard",
            "import_strategy": "replace_scope",
            "current_password": "WrongPassword!",
        },
    )
    assert bad_pwd_resp.status_code == 403

    # 4. Valid current_password -> 200 and new IBAN encrypted & stored
    ok_pwd_resp = client.post(
        "/api/v2/import/commit",
        headers=_bearer(world["org_admin_tok"]),
        json={
            "preview_token": tok1,
            "mode": "standard",
            "import_strategy": "replace_scope",
            "current_password": "Pass123!",
        },
    )
    assert ok_pwd_resp.status_code == 200, ok_pwd_resp.text
    b_repo = SQLAlchemyBuildingRepository(db_session)
    db_session.expire_all()
    b1_after_1 = [b for b in b_repo.list_buildings(organization_id=default_org.id) if b.address == "Ευδόξου 26"][0]
    assert b1_after_1.iban_encrypted is not None
    assert world["crypto"].decrypt_iban(b1_after_1.iban_encrypted) == new_iban_1

    # 5. Enable 2FA TOTP on org_admin user -> requires_totp=True & password alone rejected
    iam_repo = SQLAlchemyIAMRepository(db_session)
    secret_b32 = "JBSWY3DPEHPK3PXP"
    org_admin_rec = iam_repo.get_user_by_email("orgadmin@example.com")
    assert org_admin_rec is not None
    from dataclasses import replace as dc_replace

    iam_repo.update_user(
        dc_replace(org_admin_rec, totp_secret_enc=world["crypto"].encrypt_totp_secret(secret_b32))
    )
    db_session.commit()

    new_iban_2 = "GR4501720110005011000099999"
    changed_bytes_2 = _with_modified_building_iban(export_resp.content, new_iban_2)
    prev2 = client.post(
        "/api/v2/import/preview",
        headers=_bearer(world["org_admin_tok"]),
        data={"mode": "standard", "import_strategy": "replace_scope"},
        files={"file": ("iban2.xlsx", changed_bytes_2, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert prev2.status_code == 200
    p2_json = prev2.json()
    assert p2_json["can_commit"] is True
    assert p2_json["iban_change_detected"] is True
    assert p2_json["requires_totp"] is True
    tok2 = p2_json["preview_token"]

    # Password alone when 2FA is active -> 403
    pwd_only = client.post(
        "/api/v2/import/commit",
        headers=_bearer(world["org_admin_tok"]),
        json={
            "preview_token": tok2,
            "mode": "standard",
            "import_strategy": "replace_scope",
            "current_password": "Pass123!",
        },
    )
    assert pwd_only.status_code == 403

    # Wrong TOTP -> 403
    bad_totp = client.post(
        "/api/v2/import/commit",
        headers=_bearer(world["org_admin_tok"]),
        json={
            "preview_token": tok2,
            "mode": "standard",
            "import_strategy": "replace_scope",
            "totp_code": "000000",
        },
    )
    assert bad_totp.status_code == 403

    # Valid TOTP (via query parameter) -> 200
    valid_code = _make_totp_code(secret_b32)
    ok_totp = client.post(
        f"/api/v2/import/commit?preview_token={tok2}&mode=standard&import_strategy=replace_scope&totp_code={valid_code}",
        headers=_bearer(world["org_admin_tok"]),
    )
    assert ok_totp.status_code == 200
    db_session.expire_all()
    b1_after_2 = [b for b in b_repo.list_buildings(organization_id=default_org.id) if b.address == "Ευδόξου 26"][0]
    assert b1_after_2.iban_encrypted is not None
    assert world["crypto"].decrypt_iban(b1_after_2.iban_encrypted) == new_iban_2


def test_saas_subscription_guard_blocks_import_commit_402_but_allows_export(
    client: TestClient, db_session: Session, default_org, second_org, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _seed_api_world(db_session, default_org, second_org, monkeypatch)
    monkeypatch.setenv("DEPLOYMENT_MODE", "saas")

    # Export canonical workbook while still active
    export_active = client.get("/api/v2/export/xlsx", headers=_bearer(world["org_admin_tok"]))
    assert export_active.status_code == 200
    xlsx_bytes = export_active.content

    # Preview while active/expired
    prev_resp = client.post(
        "/api/v2/import/preview",
        headers=_bearer(world["org_admin_tok"]),
        data={"mode": "standard", "import_strategy": "replace_scope"},
        files={"file": ("export.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert prev_resp.status_code == 200
    token = prev_resp.json()["preview_token"]

    # Expire organization subscription
    from app.db.models import IamOrganization

    org_row = db_session.get(IamOrganization, default_org.id)
    assert org_row is not None
    org_row.subscription_status = "expired"
    db_session.commit()

    # Export XLSX remains available even when subscription is expired
    export_expired = client.get("/api/v2/export/xlsx", headers=_bearer(world["org_admin_tok"]))
    assert export_expired.status_code == 200

    # Import commit blocked with HTTP 402 Payment Required
    commit_expired = client.post(
        "/api/v2/import/commit",
        headers=_bearer(world["org_admin_tok"]),
        json={"preview_token": token, "mode": "standard", "import_strategy": "replace_scope"},
    )
    assert commit_expired.status_code == 402

    # Suspended organization also blocked with HTTP 402
    org_row.subscription_status = "suspended"
    db_session.commit()
    commit_suspended = client.post(
        "/api/v2/import/commit",
        headers=_bearer(world["org_admin_tok"]),
        json={"preview_token": token, "mode": "standard", "import_strategy": "replace_scope"},
    )
    assert commit_suspended.status_code == 402

    # Active grace period restores import commit (200)
    org_row.subscription_status = "grace"
    org_row.grace_ends_at = datetime.now(timezone.utc) + timedelta(days=3)
    db_session.commit()
    commit_grace = client.post(
        "/api/v2/import/commit",
        headers=_bearer(world["org_admin_tok"]),
        json={"preview_token": token, "mode": "standard", "import_strategy": "replace_scope"},
    )
    assert commit_grace.status_code == 200, commit_grace.text


def test_first_run_org_admin_empty_db_preview_and_commit(
    client: TestClient, db_session: Session, default_org
) -> None:
    """Regression: 1st-run `org_admin` on an empty DB must be authorized for /import/preview & /commit."""
    iam_repo = SQLAlchemyIAMRepository(db_session)
    auth = LocalBuiltInAuthProvider.for_testing(iam_repo)
    assert default_org.id is not None

    user = iam_repo.create_user(
        IamUserRecord(
            email="first_run_admin@example.com",
            password_hash=auth.hash_password("StrongPass123!"),
            is_active=True,
        )
    )
    assert user.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            user_id=user.id,
            organization_id=default_org.id,
            role="org_admin",
            scope_type="organization",
            scope_id=None,
        )
    )
    session = auth.authenticate_with_password(
        email="first_run_admin@example.com",
        password="StrongPass123!",
        preferred_role="org_admin",
    )
    db_session.commit()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = SHEET_BUILDINGS
    ws.append(["Ονομασία", "Διεύθυνση", "Πόλη"])
    ws.append(["Ακαδημίας 10", "Ακαδημίας 10", "Αθήνα"])
    buf = io.BytesIO()
    wb.save(buf)

    prev_resp = client.post(
        "/api/v2/import/preview",
        headers=_bearer(session.raw_token),
        data={"mode": "smart", "import_strategy": "append_upsert"},
        files={"file": ("first_run.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert prev_resp.status_code == 200, prev_resp.text
    prev_data = prev_resp.json()
    assert prev_data["can_commit"] is True

    commit_resp = client.post(
        "/api/v2/import/commit",
        headers=_bearer(session.raw_token),
        json={
            "preview_token": prev_data["preview_token"],
            "mode": "smart",
            "import_strategy": "append_upsert",
        },
    )
    assert commit_resp.status_code == 200, commit_resp.text
    assert commit_resp.json()["buildings_created"] == 1
