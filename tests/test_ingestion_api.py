"""Integration & 3-Silo security tests for FastAPI v2 Bill Ingestion Router (`app/routers/ingestion.py`)."""

from __future__ import annotations

import io
import struct
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy.orm import Session

from app.domain.building import (
    AllocationProfileRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import (
    IamEmergencyDelegationRecord,
    IamUserRecord,
    IamUserRoleRecord,
)
from app.domain.ingestion import BUILDING_OCR_MONTHLY_LIMIT
from app.iam import MAGIC_LINK_HEADER_NAME, LocalBuiltInAuthProvider
from app.ingestion.file_guards import MAX_INGESTION_FILE_BYTES, FileGuardResult
from app.main import app
from app.plugins.ocr import (
    DisabledOcrProvider,
    ExtractedBillData,
    OcrExtractionResult,
)
from app.repositories import (
    SQLAlchemyBuildingRepository,
    SQLAlchemyIAMRepository,
    SQLAlchemyIngestionRepository,
    SQLAlchemyLedgerRepository,
)
from app.routers.ingestion import get_ocr_provider


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_jpeg_segment(marker_low: int, payload: bytes) -> bytes:
    length = len(payload) + 2
    return bytes([0xFF, marker_low]) + struct.pack(">H", length) + payload


def _build_minimal_jpeg(*extra_segments: bytes) -> bytes:
    app0 = _make_jpeg_segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
    sof0 = _make_jpeg_segment(0xC0, b"\x08\x00\x01\x00\x01\x01\x01\x11\x00")
    sos = _make_jpeg_segment(0xDA, b"\x01\x01\x00\x00\x3f\x00")
    entropy = b"\x00\xff\x00\x12"
    return b"\xff\xd8" + app0 + b"".join(extra_segments) + sof0 + sos + entropy + b"\xff\xd9"


def _build_text_pdf(lines: list[str]) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=400, height=400)
    stream = DecodedStreamObject()
    ops = ["BT /F1 12 Tf 20 350 Td"]
    for idx, line in enumerate(lines):
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if idx > 0:
            ops.append("0 -16 Td")
        ops.append(f"({escaped}) Tj")
    ops.append("ET")
    stream.set_data("\n".join(ops).encode("latin-1", errors="replace"))
    font_dict = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font_dict)})}
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class _FakeAiOcrProvider:
    def __init__(self, *, amount: Decimal = Decimal("150.00")) -> None:
        self._amount = amount
        self.calls = 0

    @property
    def provider_name(self) -> str:
        return "fake_gemini"

    @property
    def ai_ocr_enabled(self) -> bool:
        return True

    def extract(
        self,
        file_bytes: bytes,
        *,
        file_type: str | None = None,
        country_code: str = "GR",
        filename: str | None = None,
        file_guard_result: FileGuardResult | None = None,
    ) -> OcrExtractionResult:
        _ = file_bytes, file_type, country_code, filename, file_guard_result
        self.calls += 1
        return OcrExtractionResult(
            provider_name=self.provider_name,
            parser_tier="ai_ocr",
            extracted=ExtractedBillData(
                provider_name="ΔΕΗ Α.Ε.",
                supply_category="electricity",
                amount=self._amount,
                currency="EUR",
                payment_reference_code="RF18123456789012345678901",
            ),
            confidence=0.92,
            needs_manual_review=True,
        )


def _seed_ingestion_world(db_session: Session, default_org, second_org) -> dict:
    iam_repo = SQLAlchemyIAMRepository(db_session)
    b_repo = SQLAlchemyBuildingRepository(db_session)
    auth = LocalBuiltInAuthProvider.for_testing(iam_repo)

    org1_id = default_org.id
    org2_id = second_org.id
    assert org1_id is not None and org2_id is not None

    b1 = b_repo.create_building(
        BuildingRecord(
            organization_id=org1_id,
            name="Ευδόξου 26",
            address="Ευδόξου 26",
            city="Αθήνα",
            country_code="GR",
            base_currency="EUR",
        )
    )
    b2 = b_repo.create_building(
        BuildingRecord(
            organization_id=org1_id,
            name="Πατησίων 100",
            address="Πατησίων 100",
            city="Αθήνα",
            country_code="GR",
            base_currency="EUR",
        )
    )
    b_other = b_repo.create_building(
        BuildingRecord(
            organization_id=org2_id,
            name="Ξένο Κτήριο",
            address="Ξένης 1",
            city="Θεσσαλονίκη",
            country_code="GR",
            base_currency="EUR",
        )
    )
    assert b1.id is not None and b2.id is not None and b_other.id is not None

    apt1 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org1_id,
            building_id=b1.id,
            name="Α1",
            floor="1ος",
        )
    )
    apt2 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org1_id,
            building_id=b1.id,
            name="Α2",
            floor="2ος",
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
            floor="1ος",
        )
    )
    assert apt1.id is not None and apt2.id is not None and apt_b2.id is not None and apt_other.id is not None

    prof_b1 = b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org1_id,
            building_id=b1.id,
            name="Γενικά Κοινόχρηστα",
            code="general",
            is_default=True,
        )
    )
    prof_b2 = b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org1_id,
            building_id=b2.id,
            name="Γενικά Β2",
            code="general",
            is_default=True,
        )
    )

    shared_pw_hash = auth.hash_password("Pass123!")

    def _mk_user(
        email: str,
        role: str,
        scope_type: str,
        scope_id: int | None,
        *,
        org_id: int = org1_id,
        org_uuid: str = default_org.public_uuid,
        granted_by_user_id: int | None = None,
        is_read_only: bool = False,
    ) -> tuple[IamUserRecord, str]:
        user = iam_repo.create_user(
            IamUserRecord(
                email=email,
                password_hash=shared_pw_hash,
                is_active=True,
            )
        )
        assert user.id is not None
        iam_repo.grant_user_role(
            IamUserRoleRecord(
                organization_id=org_id,
                user_id=user.id,
                role=role,
                scope_type=scope_type,
                scope_id=scope_id,
                granted_by_user_id=granted_by_user_id,
                is_read_only=is_read_only,
            )
        )
        sess = auth.create_session_for_user(
            user_uuid=user.public_uuid,
            organization_uuid=org_uuid,
            active_role=role,
        )
        return user, sess.raw_token

    org_admin, org_admin_tok = _mk_user("orgadmin@example.com", "building_admin", "organization", None)
    b1_admin, b1_admin_tok = _mk_user("b1admin@example.com", "building_admin", "building", b1.id)
    b2_admin, b2_admin_tok = _mk_user("b2admin@example.com", "building_admin", "building", b2.id)
    owner1, owner1_tok = _mk_user("owner1@example.com", "unit_owner", "unit", apt1.id)
    bare_owner2, bare_owner2_tok = _mk_user("bare2@example.com", "unit_owner", "unit", apt2.id)
    assert owner1.id is not None and bare_owner2.id is not None and org_admin.id is not None
    pm_user, pm_tok = _mk_user(
        "pm@example.com",
        "property_manager",
        "unit",
        apt1.id,
        granted_by_user_id=owner1.id,
    )
    field_user, field_tok = _mk_user("field@example.com", "field_staff", "organization", None)
    acct_user, acct_tok = _mk_user("acct@example.com", "accountant", "organization", None, is_read_only=True)
    agent_user, agent_tok = _mk_user(
        "agent@example.com",
        "agent",
        "unit",
        apt1.id,
        granted_by_user_id=owner1.id,
        is_read_only=True,
    )
    tenant_user, tenant_tok = _mk_user("tenant@example.com", "tenant", "unit", apt1.id)
    other_org_user, other_org_tok = _mk_user(
        "other@example.com",
        "building_admin",
        "organization",
        None,
        org_id=org2_id,
        org_uuid=second_org.public_uuid,
    )

    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1_id,
            apartment_id=apt1.id,
            user_id=owner1.id,
            owner_name="Owner One",
            ownership_type="full_ownership",
            ownership_share_pct=Decimal("100.00"),
        )
    )
    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1_id,
            apartment_id=apt2.id,
            user_id=bare_owner2.id,
            owner_name="Bare Owner Two",
            ownership_type="bare_ownership",
            ownership_share_pct=Decimal("100.00"),
        )
    )

    lease1 = b_repo.create_lease(
        LeaseRecord(
            organization_id=org1_id,
            apartment_id=apt1.id,
            tenant_name="Tenant One",
            start_date=datetime(2026, 1, 1, tzinfo=timezone.utc).date(),
            monthly_rent=Decimal("600.00"),
        )
    )
    assert lease1.id is not None and tenant_user.id is not None
    b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org1_id,
            lease_id=lease1.id,
            user_id=tenant_user.id,
            payer_name="Tenant One",
        )
    )
    magic = auth.issue_magic_link(
        organization_uuid=default_org.public_uuid,
        scope_type="lease",
        scope_id=lease1.id,
        permissions={"can_view_portal": True},
    )

    # Break-glass delegate granted by b1_admin and another granted by field_staff
    bg_admin_user = iam_repo.create_user(
        IamUserRecord(email="bgadmin@example.com", password_hash=shared_pw_hash, is_active=True)
    )
    bg_field_user = iam_repo.create_user(
        IamUserRecord(email="bgfield@example.com", password_hash=shared_pw_hash, is_active=True)
    )
    assert bg_admin_user.id is not None and bg_field_user.id is not None
    assert b1_admin.id is not None and field_user.id is not None
    now = datetime.now(timezone.utc)
    iam_repo.create_emergency_delegation(
        IamEmergencyDelegationRecord(
            organization_id=org1_id,
            grantor_user_id=b1_admin.id,
            delegate_user_id=bg_admin_user.id,
            delegate_email=bg_admin_user.email,
            scope_type="building",
            scope_id=b1.id,
            status="active",
            grace_ends_at=now - timedelta(hours=1),
            activated_at=now - timedelta(minutes=30),
        )
    )
    iam_repo.create_emergency_delegation(
        IamEmergencyDelegationRecord(
            organization_id=org1_id,
            grantor_user_id=field_user.id,
            delegate_user_id=bg_field_user.id,
            delegate_email=bg_field_user.email,
            scope_type="building",
            scope_id=b1.id,
            status="active",
            grace_ends_at=now - timedelta(hours=1),
            activated_at=now - timedelta(minutes=30),
        )
    )
    bg_admin_tok = auth.create_session_for_user(
        user_uuid=bg_admin_user.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role="emergency_delegate",
    ).raw_token
    bg_field_tok = auth.create_session_for_user(
        user_uuid=bg_field_user.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role="emergency_delegate",
    ).raw_token

    db_session.commit()
    return {
        "org1": default_org,
        "org2": second_org,
        "b1": b1,
        "b2": b2,
        "b_other": b_other,
        "apt1": apt1,
        "apt2": apt2,
        "apt_b2": apt_b2,
        "apt_other": apt_other,
        "prof_b1": prof_b1,
        "prof_b2": prof_b2,
        "org_admin_tok": org_admin_tok,
        "b1_admin_tok": b1_admin_tok,
        "b2_admin_tok": b2_admin_tok,
        "owner1_tok": owner1_tok,
        "bare_owner2_tok": bare_owner2_tok,
        "pm_tok": pm_tok,
        "field_tok": field_tok,
        "acct_tok": acct_tok,
        "agent_tok": agent_tok,
        "tenant_tok": tenant_tok,
        "magic_tok": magic.raw_token,
        "other_org_tok": other_org_tok,
        "bg_admin_tok": bg_admin_tok,
        "bg_field_tok": bg_field_tok,
    }


def _dei_pdf_bytes() -> bytes:
    return _build_text_pdf(
        [
            "DEI S.A. Electricity Bill",
            "Amount Due: 150.00 EUR",
            "RF18123456789012345678901",
            "Issue Date: 05/12/2026",
            "Due Date: 20/12/2026",
        ]
    )


def test_ingestion_requires_authentication_401(client: TestClient) -> None:
    pdf = _dei_pdf_bytes()
    assert (
        client.post(
            "/api/v2/ingestion/upload",
            data={"building_uuid": "00000000-0000-0000-0000-000000000001"},
            files={"file": ("dei.pdf", pdf, "application/pdf")},
        ).status_code
        == 401
    )
    assert client.get("/api/v2/ingestion/context", params={"building_uuid": "00000000-0000-0000-0000-000000000001"}).status_code == 401
    assert client.get("/api/v2/ingestion/pending").status_code == 401
    assert (
        client.post(
            "/api/v2/ingestion/00000000-0000-0000-0000-000000000001/confirm",
            json={"lines": []},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v2/ingestion/00000000-0000-0000-0000-000000000001/discard",
        ).status_code
        == 401
    )


def test_ingestion_silo_and_zero_enumeration_matrix(
    client: TestClient,
    db_session: Session,
    default_org,
    second_org,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KOINOHRISTA_DATA_DIR", str(tmp_path))
    app.dependency_overrides[get_ocr_provider] = lambda: DisabledOcrProvider()
    world = _seed_ingestion_world(db_session, default_org, second_org)

    pdf_bld = _dei_pdf_bytes()
    pdf_apt = _build_text_pdf(["EYDAP Water", "Amount Due: 42.50 EUR", "Issue Date: 02/12/2026"])

    # Forbidden roles ALWAYS get 404 Zero Enumeration on upload and pending
    for tok in (
        world["field_tok"],
        world["acct_tok"],
        world["agent_tok"],
        world["tenant_tok"],
        world["bare_owner2_tok"],
        world["bg_field_tok"],
    ):
        assert (
            client.post(
                "/api/v2/ingestion/upload",
                headers=_bearer(tok),
                data={"building_uuid": world["b1"].public_uuid},
                files={"file": ("dei.pdf", pdf_bld, "application/pdf")},
            ).status_code
            == 404
        )
        assert client.get("/api/v2/ingestion/pending", headers=_bearer(tok)).status_code == 404

    assert (
        client.get(
            "/api/v2/ingestion/pending",
            headers={MAGIC_LINK_HEADER_NAME: world["magic_tok"]},
        ).status_code
        == 404
    )

    # Unit owner cannot upload at building scope (BUILDING_SILO write -> 404)
    assert (
        client.post(
            "/api/v2/ingestion/upload",
            headers=_bearer(world["owner1_tok"]),
            data={"scope_type": "building", "scope_uuid": world["b1"].public_uuid},
            files={"file": ("dei.pdf", pdf_bld, "application/pdf")},
        ).status_code
        == 404
    )

    # Building admin of B1 cannot upload to B2, B_other, or apartment scope (OWNERSHIP_SILO -> 404)
    for target_data in (
        {"building_uuid": world["b2"].public_uuid},
        {"building_uuid": world["b_other"].public_uuid},
        {"apartment_uuid": world["apt1"].public_uuid},
        {"building_uuid": "not-a-uuid"},
    ):
        assert (
            client.post(
                "/api/v2/ingestion/upload",
                headers=_bearer(world["b1_admin_tok"]),
                data=target_data,
                files={"file": ("dei.pdf", pdf_bld, "application/pdf")},
            ).status_code
            == 404
        )

    # b1_admin uploads building-scoped bill
    r_bld = client.post(
        "/api/v2/ingestion/upload",
        headers=_bearer(world["b1_admin_tok"]),
        data={"scope_type": "building", "scope_uuid": world["b1"].public_uuid},
        files={"file": ("dei.pdf", pdf_bld, "application/pdf")},
    )
    assert r_bld.status_code == 200
    bld_job_id = r_bld.json()["job"]["job_id"]

    # owner1 uploads apartment-scoped bill to apt1 (and pm can view it too, bare_owner2 cannot)
    r_apt = client.post(
        "/api/v2/ingestion/upload",
        headers=_bearer(world["owner1_tok"]),
        data={"scope_type": "apartment", "scope_uuid": world["apt1"].public_uuid},
        files={"file": ("water.pdf", pdf_apt, "application/pdf")},
    )
    assert r_apt.status_code == 200
    apt_job_id = r_apt.json()["job"]["job_id"]

    # Pending isolation: b1_admin sees ONLY building job; owner1/pm see ONLY apt1 job; org_admin sees both
    p_b1 = client.get(
        f"/api/v2/ingestion/pending?building_uuid={world['b1'].public_uuid}",
        headers=_bearer(world["b1_admin_tok"]),
    )
    assert p_b1.status_code == 200
    assert [it["job_id"] for it in p_b1.json()["items"]] == [bld_job_id]

    p_owner1 = client.get(
        f"/api/v2/ingestion/pending?building_uuid={world['b1'].public_uuid}",
        headers=_bearer(world["owner1_tok"]),
    )
    assert p_owner1.status_code == 200
    assert [it["job_id"] for it in p_owner1.json()["items"]] == [apt_job_id]

    p_pm = client.get(
        f"/api/v2/ingestion/pending?apartment_uuid={world['apt1'].public_uuid}",
        headers=_bearer(world["pm_tok"]),
    )
    assert p_pm.status_code == 200
    assert [it["job_id"] for it in p_pm.json()["items"]] == [apt_job_id]

    # owner1 requesting B2 pending -> 404 Zero Enumeration
    assert (
        client.get(
            f"/api/v2/ingestion/pending?building_uuid={world['b2'].public_uuid}",
            headers=_bearer(world["owner1_tok"]),
        ).status_code
        == 404
    )

    p_org = client.get("/api/v2/ingestion/pending", headers=_bearer(world["org_admin_tok"]))
    assert p_org.status_code == 200
    # Org-wide building_admin sees BUILDING_SILO jobs only (3-Silo separation from OWNERSHIP_SILO)
    assert [it["job_id"] for it in p_org.json()["items"]] == [bld_job_id]

    # Cross-silo / cross-org mutations return 404 Zero Enumeration
    assert (
        client.post(
            f"/api/v2/ingestion/{bld_job_id}/discard",
            headers=_bearer(world["owner1_tok"]),
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v2/ingestion/{apt_job_id}/discard",
            headers=_bearer(world["b1_admin_tok"]),
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v2/ingestion/{bld_job_id}/discard",
            headers=_bearer(world["other_org_tok"]),
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v2/ingestion/bad-uuid/confirm",
            headers=_bearer(world["org_admin_tok"]),
            json={
                "lines": [
                    {
                        "title": "X",
                        "amount_base": "10.00",
                        "billing_year": 2026,
                        "billing_month": 12,
                    }
                ]
            },
        ).status_code
        == 404
    )


def test_upload_tier1_tier2_quota_and_file_guards(
    client: TestClient,
    db_session: Session,
    default_org,
    second_org,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KOINOHRISTA_DATA_DIR", str(tmp_path))
    fake_ai = _FakeAiOcrProvider(amount=Decimal("150.00"))
    app.dependency_overrides[get_ocr_provider] = lambda: fake_ai
    world = _seed_ingestion_world(db_session, default_org, second_org)

    # 1. Magic-bytes spoofing (PNG/EXE masked as image/jpeg) -> 415
    bad_resp = client.post(
        "/api/v2/ingestion/upload",
        headers=_bearer(world["b1_admin_tok"]),
        data={"building_uuid": world["b1"].public_uuid},
        files={"file": ("evil.jpg", b"MZ\x90\x00not-a-jpeg", "image/jpeg")},
    )
    assert bad_resp.status_code == 415

    # 2. >5 MB file guard -> 413
    oversized = _build_minimal_jpeg() + (b"\x00" * MAX_INGESTION_FILE_BYTES)
    big_resp = client.post(
        "/api/v2/ingestion/upload",
        headers=_bearer(world["b1_admin_tok"]),
        data={"building_uuid": world["b1"].public_uuid},
        files={"file": ("huge.jpg", oversized, "image/jpeg")},
    )
    assert big_resp.status_code == 413

    # 3. Tier 1 digital PDF consumes 0 AI quota and exposes zero internal DB IDs
    pdf = _dei_pdf_bytes()
    r1 = client.post(
        "/api/v2/ingestion/upload",
        headers=_bearer(world["b1_admin_tok"]),
        data={"building_uuid": world["b1"].public_uuid},
        files={"file": ("dei.pdf", pdf, "application/pdf")},
    )
    assert r1.status_code == 200
    body1 = r1.json()
    assert fake_ai.calls == 0
    assert body1["job"]["parser_tier"] == "deterministic"
    assert body1["job"]["scope_uuid"] == world["b1"].public_uuid
    assert body1["job"]["has_staged_file"] is True
    assert "id" not in body1["job"]
    assert "scope_id" not in body1["job"]
    assert "organization_id" not in body1["job"]
    assert body1["quota_status"]["used_count"] == 0
    assert body1["quota_status"]["remaining_count"] == BUILDING_OCR_MONTHLY_LIMIT
    assert body1["quota_status"]["ai_ocr_enabled"] is True

    # 4. Duplicate SHA-256 in same scope -> 409
    dup = client.post(
        "/api/v2/ingestion/upload",
        headers=_bearer(world["b1_admin_tok"]),
        data={"building_uuid": world["b1"].public_uuid},
        files={"file": ("dei_copy.pdf", pdf, "application/pdf")},
    )
    assert dup.status_code == 409

    # 5. Tier 2 JPEG image triggers AI OCR and consumes 1 quota
    jpeg_bytes = _build_minimal_jpeg()
    r2 = client.post(
        "/api/v2/ingestion/upload",
        headers=_bearer(world["b1_admin_tok"]),
        data={"building_uuid": world["b1"].public_uuid},
        files={"file": ("receipt.jpg", jpeg_bytes, "image/jpeg")},
    )
    assert r2.status_code == 200
    body2 = r2.json()
    assert fake_ai.calls == 1
    assert body2["job"]["parser_tier"] == "ai_ocr"
    assert body2["job"]["extracted_payload"]["amount"] == "150.00"
    assert body2["quota_status"]["used_count"] == 1
    assert body2["quota_status"]["remaining_count"] == BUILDING_OCR_MONTHLY_LIMIT - 1


def test_confirm_1_to_n_split_discard_and_break_glass(
    client: TestClient,
    db_session: Session,
    default_org,
    second_org,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KOINOHRISTA_DATA_DIR", str(tmp_path))
    app.dependency_overrides[get_ocr_provider] = lambda: _FakeAiOcrProvider(amount=Decimal("150.00"))
    world = _seed_ingestion_world(db_session, default_org, second_org)

    jpeg_bytes = _build_minimal_jpeg()
    up = client.post(
        "/api/v2/ingestion/upload",
        headers=_bearer(world["b1_admin_tok"]),
        data={"building_uuid": world["b1"].public_uuid},
        files={"file": ("invoice.jpg", jpeg_bytes, "image/jpeg")},
    )
    assert up.status_code == 200
    job_id = up.json()["job"]["job_id"]

    # 1. Invalid split sum (100 + 40 != 150) -> 422, job stays pending_review
    bad_split = client.post(
        f"/api/v2/ingestion/{job_id}/confirm",
        headers=_bearer(world["b1_admin_tok"]),
        json={
            "total_amount": "150.00",
            "lines": [
                {
                    "title": "Κοινόχρηστο ΔΕΗ",
                    "amount_base": "100.00",
                    "billing_year": 2026,
                    "billing_month": 12,
                    "collection_mode": "common_charges",
                },
                {
                    "title": "Ιδιωτική Δαπάνη Α1",
                    "amount_base": "40.00",
                    "billing_year": 2026,
                    "billing_month": 12,
                    "collection_mode": "standalone",
                    "apartment_uuid": world["apt1"].public_uuid,
                },
            ],
        },
    )
    assert bad_split.status_code == 422

    # 2. Cross-building apartment/profile inside split -> 404 Zero Enumeration
    cross_split = client.post(
        f"/api/v2/ingestion/{job_id}/confirm",
        headers=_bearer(world["b1_admin_tok"]),
        json={
            "total_amount": "150.00",
            "lines": [
                {
                    "title": "Κοινόχρηστο",
                    "amount_base": "100.00",
                    "billing_year": 2026,
                    "billing_month": 12,
                    "collection_mode": "common_charges",
                },
                {
                    "title": "Ξένο Διαμέρισμα",
                    "amount_base": "50.00",
                    "billing_year": 2026,
                    "billing_month": 12,
                    "collection_mode": "standalone",
                    "apartment_uuid": world["apt_b2"].public_uuid,
                },
            ],
        },
    )
    assert cross_split.status_code == 404

    # 3. Valid 1-to-N Split (common_charges + standalone) via Break-Glass emergency_delegate
    split_resp = client.post(
        f"/api/v2/ingestion/{job_id}/confirm",
        headers=_bearer(world["bg_admin_tok"]),
        json={
            "total_amount": "150.00",
            "lines": [
                {
                    "title": "ΔΕΗ Κοινόχρηστο",
                    "amount_base": "100.00",
                    "billing_year": 2026,
                    "billing_month": 12,
                    "collection_mode": "common_charges",
                    "silo": "building",
                    "beneficiary_type": "building",
                    "allocation_profile_uuid": world["prof_b1"].public_uuid,
                    "payment_reference_code": "RF18 1234 5678 9012 3456 7890 1",
                },
                {
                    "title": "ΔΕΗ Ειδική Χρέωση Α1",
                    "amount_base": "50.00",
                    "billing_year": 2026,
                    "billing_month": 12,
                    "collection_mode": "standalone",
                    "silo": "building",
                    "beneficiary_type": "building",
                    "apartment_uuid": world["apt1"].public_uuid,
                },
            ],
        },
    )
    assert split_resp.status_code == 200
    s_json = split_resp.json()
    assert s_json["is_split"] is True
    assert s_json["total_amount"] == "150.00"
    assert s_json["has_receipt_document"] is True
    assert s_json["job"]["status"] == "confirmed"
    assert s_json["job"]["has_staged_file"] is False
    assert len(s_json["created_bills"]) == 2
    assert s_json["created_bills"][0]["allocation_profile_uuid"] == world["prof_b1"].public_uuid
    assert s_json["created_bills"][0]["collection_mode"] == "common_charges"
    assert s_json["created_bills"][0]["status"] == "draft"
    assert s_json["created_bills"][0]["silo"] == "building"
    assert s_json["created_bills"][0]["beneficiary_type"] == "building"
    assert s_json["created_bills"][1]["apartment_uuid"] == world["apt1"].public_uuid
    assert s_json["created_bills"][1]["collection_mode"] == "standalone"
    assert s_json["created_bills"][1]["status"] == "draft"
    assert s_json["created_bills"][1]["silo"] == "building"
    assert s_json["created_bills"][1]["beneficiary_type"] == "building"

    # Confirming again -> 409 Conflict
    assert (
        client.post(
            f"/api/v2/ingestion/{job_id}/confirm",
            headers=_bearer(world["b1_admin_tok"]),
            json={
                "lines": [
                    {
                        "title": "Retry",
                        "amount_base": "150.00",
                        "billing_year": 2026,
                        "billing_month": 12,
                    }
                ]
            },
        ).status_code
        == 409
    )

    # Verify DB persistence, file move to receipts, and audit logs (including break_glass_access)
    db_session.expire_all()
    l_repo = SQLAlchemyLedgerRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)
    bills = l_repo.list_expense_bills(world["b1"].id, organization_id=world["org1"].id)
    assert len(bills) == 2
    assert all(b.receipt_document_path is not None for b in bills)
    receipt_file = tmp_path / bills[0].receipt_document_path  # type: ignore[operator]
    assert receipt_file.is_file()

    actions = {log.action for log in iam_repo.list_audit_logs(world["org1"].id, limit=50)}
    assert {"bill_ingestion_uploaded", "bill_ingestion_split", "break_glass_access"} <= actions

    # 4. Upload new file & discard it, then re-upload same SHA-256 succeeds
    pdf2 = _dei_pdf_bytes()
    up2 = client.post(
        "/api/v2/ingestion/upload",
        headers=_bearer(world["b1_admin_tok"]),
        data={"building_uuid": world["b1"].public_uuid},
        files={"file": ("dei2.pdf", pdf2, "application/pdf")},
    )
    assert up2.status_code == 200
    job2_id = up2.json()["job"]["job_id"]

    disc = client.post(
        f"/api/v2/ingestion/{job2_id}/discard",
        headers=_bearer(world["b1_admin_tok"]),
        json={"reason": "Wrong scan"},
    )
    assert disc.status_code == 200
    assert disc.json()["job"]["status"] == "discarded"
    assert disc.json()["file_deleted"] is True

    # Re-uploading identical bytes succeeds after discard
    re_up = client.post(
        "/api/v2/ingestion/upload",
        headers=_bearer(world["b1_admin_tok"]),
        data={"building_uuid": world["b1"].public_uuid},
        files={"file": ("dei2.pdf", pdf2, "application/pdf")},
    )
    assert re_up.status_code == 200


def test_ingestion_context_endpoint_zero_dead_ui_and_silo_isolation(
    client: TestClient,
    db_session: Session,
    default_org,
    second_org,
) -> None:
    world = _seed_ingestion_world(db_session, default_org, second_org)

    try:
        # 1. AI OCR enabled -> returns quota badge (`ok`) + upload targets + allocation profiles
        app.dependency_overrides[get_ocr_provider] = lambda: _FakeAiOcrProvider()
        resp = client.get(
            "/api/v2/ingestion/context",
            headers=_bearer(world["b1_admin_tok"]),
            params={"building_uuid": world["b1"].public_uuid, "year": 2026, "month": 12},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["can_upload"] is True
        assert body["ai_ocr_enabled"] is True
        assert body["ocr_quota"]["state"] == "ok"
        assert body["ocr_quota"]["limit"] == BUILDING_OCR_MONTHLY_LIMIT
        assert len(body["upload_targets"]) == 1
        assert body["upload_targets"][0]["scope_uuid"] == world["b1"].public_uuid
        assert len(body["allocation_profiles"]) >= 1

        # 2. DisabledOcrProvider -> Zero Dead UI hides ONLY ocr_quota, keeps can_upload=True
        app.dependency_overrides[get_ocr_provider] = lambda: DisabledOcrProvider()
        disabled_resp = client.get(
            "/api/v2/ingestion/context",
            headers=_bearer(world["b1_admin_tok"]),
            params={"building_uuid": world["b1"].public_uuid, "year": 2026, "month": 12},
        )
        assert disabled_resp.status_code == 200
        d_body = disabled_resp.json()
        assert d_body["can_upload"] is True
        assert d_body["ai_ocr_enabled"] is False
        assert d_body["ocr_quota"] is None

        # 3. Tenant / Bare owner -> can_upload=False, everything hidden
        tenant_resp = client.get(
            "/api/v2/ingestion/context",
            headers=_bearer(world["tenant_tok"]),
            params={"building_uuid": world["b1"].public_uuid, "year": 2026, "month": 12},
        )
        assert tenant_resp.status_code == 200
        t_body = tenant_resp.json()
        assert t_body["can_upload"] is False
        assert t_body["ai_ocr_enabled"] is False
        assert t_body["ocr_quota"] is None
        assert t_body["upload_targets"] == []

        # 4. Cross-org -> 404 Zero Enumeration
        cross_resp = client.get(
            "/api/v2/ingestion/context",
            headers=_bearer(world["other_org_tok"]),
            params={"building_uuid": world["b1"].public_uuid},
        )
        assert cross_resp.status_code == 404
    finally:
        app.dependency_overrides.clear()
