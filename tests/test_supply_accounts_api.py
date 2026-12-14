"""Integration & 3-Silo security tests for Supply Accounts & Bill Connectors API + Lifespan Scheduler."""

from __future__ import annotations

import io
import json
import time
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy.orm import Session

import app.main as main_mod
from app.db.models import UtilitySupplyAccount
from app.domain.building import ApartmentRecord, BuildingRecord, LeaseRecord, UnitOwnerRecord
from app.domain.iam import IamEmergencyDelegationRecord, IamUserRecord, IamUserRoleRecord
from app.iam import MAGIC_LINK_HEADER_NAME, LocalBuiltInAuthProvider
from app.iam.crypto import FieldCryptoService
from app.ingestion import compute_rf_check_digits
from app.main import app
from app.plugins.bill_connectors import (
    BaseBillConnector,
    BillConnectorRegistry,
    ConnectorAttachment,
    ConnectorConfigError,
    ConnectorResult,
    EmailImapConnector,
    GrDeiCommonConnector,
    GrEydapCommonConnector,
    mask_secret_value,
)
from app.plugins.ocr import DisabledOcrProvider
from app.routers.ingestion import (
    get_connector_registry,
    get_ocr_provider,
    get_supply_crypto_service,
)
from app.services.supply_account_service import DuePollingRunReport

TEST_MASTER_KEY = "api-test-master-secret-key-for-supply-accounts-v2"


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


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


def _build_dei_pdf(*, amount: str = "95.40", contract: str = "123456789012") -> bytes:
    dias_body = "900123456789012345678"
    rf = f"RF{compute_rf_check_digits(dias_body)}{dias_body}"
    return _build_text_pdf(
        [
            "DEI ELECTRICITY BILL",
            f"CONTRACT NO: {contract}",
            f"PAYMENT REFERENCE: {rf}",
            "ISSUE DATE: 2026-12-01",
            "DUE DATE: 2026-12-22",
            f"AMOUNT DUE: {amount} EUR",
        ]
    )


class _FakePortalConnector(BaseBillConnector):
    default_supply_category = "electricity"
    source_type = "provider_api"
    config_fields = ("contract_number",)

    def __init__(self, *, code: str = "gr_dei_common", countries: tuple[str, ...] = ("GR",)) -> None:
        self._code = code
        self._countries = countries
        self.next_result = ConnectorResult(status="no_new_bill")
        self.calls: list[dict[str, Any]] = []

    @property
    def provider_code(self) -> str:
        return self._code

    @property
    def supported_countries(self) -> tuple[str, ...]:
        return self._countries

    def validate_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        raw = config.get("contract_number")
        if not isinstance(raw, str) or len(raw.strip()) != 12 or not raw.strip().isdigit():
            raise ConnectorConfigError("contract_number must be 12 digits.")
        return {"contract_number": raw.strip()}

    def mask_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        return {"contract_number": mask_secret_value(str(config.get("contract_number") or ""), visible_prefix=4)}

    def fetch_bills(
        self,
        config: Mapping[str, Any],
        *,
        last_external_bill_id: str | None = None,
    ) -> ConnectorResult:
        self.calls.append({"config": dict(config), "last_external_bill_id": last_external_bill_id})
        return self.next_result


def _seed_supply_world(db_session: Session, default_org, second_org) -> dict[str, Any]:
    from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository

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
            general_mills=Decimal("500.00"),
        )
    )
    apt2 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org1_id,
            building_id=b1.id,
            name="Α2",
            floor="2ος",
            general_mills=Decimal("500.00"),
        )
    )
    assert apt1.id is not None and apt2.id is not None

    pw_hash = auth.hash_password("Pass123!")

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
            IamUserRecord(email=email, password_hash=pw_hash, is_active=True)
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
    bare2, bare2_tok = _mk_user("bare2@example.com", "unit_owner", "unit", apt2.id)
    tenant, tenant_tok = _mk_user("tenant@example.com", "tenant", "unit", apt1.id)
    field_staff, field_tok = _mk_user("field@example.com", "field_staff", "organization", None)
    accountant, acct_tok = _mk_user("acct@example.com", "accountant", "organization", None, is_read_only=True)
    other_admin, other_tok = _mk_user(
        "other@example.com",
        "building_admin",
        "organization",
        None,
        org_id=org2_id,
        org_uuid=second_org.public_uuid,
    )

    assert owner1.id is not None and bare2.id is not None and b1_admin.id is not None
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
            user_id=bare2.id,
            owner_name="Bare Two",
            ownership_type="bare_ownership",
            ownership_share_pct=Decimal("100.00"),
        )
    )

    # Break-Glass delegate for b1
    now = datetime.now(timezone.utc)
    bg_user = iam_repo.create_user(IamUserRecord(email="delegate@example.com", password_hash=pw_hash, is_active=True))
    assert bg_user.id is not None
    iam_repo.create_emergency_delegation(
        IamEmergencyDelegationRecord(
            organization_id=org1_id,
            grantor_user_id=b1_admin.id,
            delegate_user_id=bg_user.id,
            delegate_email=bg_user.email,
            scope_type="building",
            scope_id=b1.id,
            status="active",
            grace_ends_at=now - timedelta(hours=1),
            activated_at=now - timedelta(minutes=30),
        )
    )
    bg_tok = auth.create_session_for_user(
        user_uuid=bg_user.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role="emergency_delegate",
    ).raw_token

    lease1 = b_repo.create_lease(
        LeaseRecord(
            organization_id=org1_id,
            apartment_id=apt1.id,
            tenant_name="Tenant One",
            start_date=datetime(2026, 1, 1, tzinfo=timezone.utc).date(),
            monthly_rent=Decimal("600.00"),
        )
    )
    assert lease1.id is not None
    magic_link = auth.issue_magic_link(
        organization_uuid=default_org.public_uuid,
        scope_type="lease",
        scope_id=lease1.id,
        permissions={"can_view_portal": True},
    )

    db_session.commit()
    return {
        "org1_id": org1_id,
        "b1": b1,
        "b2": b2,
        "b_other": b_other,
        "apt1": apt1,
        "apt2": apt2,
        "tokens": {
            "org_admin": org_admin_tok,
            "b1_admin": b1_admin_tok,
            "b2_admin": b2_admin_tok,
            "owner1": owner1_tok,
            "bare2": bare2_tok,
            "tenant": tenant_tok,
            "field_staff": field_tok,
            "accountant": acct_tok,
            "other_org": other_tok,
            "break_glass": bg_tok,
            "magic_link": magic_link.raw_token,
        },
        "users": {
            "org_admin": org_admin,
            "b1_admin": b1_admin,
            "owner1": owner1,
            "tenant": tenant,
        },
    }


def test_connectors_country_filtering_and_silo_guards(
    client: TestClient, db_session: Session, default_org, second_org
) -> None:
    world = _seed_supply_world(db_session, default_org, second_org)
    toks = world["tokens"]
    b1_uuid = world["b1"].public_uuid
    b2_uuid = world["b2"].public_uuid
    b_other_uuid = world["b_other"].public_uuid

    # Unauthenticated -> 401
    assert client.get("/api/v2/ingestion/connectors").status_code == 401

    # Forbidden roles / bare ownership / magic link -> 404 Zero Enumeration
    for role_key in ("tenant", "field_staff", "accountant", "bare2"):
        res = client.get("/api/v2/ingestion/connectors", headers=_bearer(toks[role_key]))
        assert res.status_code == 404, role_key

    ml_res = client.get(
        "/api/v2/ingestion/connectors",
        headers={MAGIC_LINK_HEADER_NAME: toks["magic_link"]},
    )
    assert ml_res.status_code == 404

    # Cross-org & unauthorized building -> 404 Zero Enumeration
    assert (
        client.get(
            f"/api/v2/ingestion/connectors?building_id={b_other_uuid}",
            headers=_bearer(toks["b1_admin"]),
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v2/ingestion/connectors?building_id={b2_uuid}",
            headers=_bearer(toks["b1_admin"]),
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v2/ingestion/connectors?building_id={b2_uuid}",
            headers=_bearer(toks["owner1"]),
        ).status_code
        == 404
    )

    # b1_admin & owner1 can fetch country-filtered connectors for b1 (GR)
    for role_key in ("b1_admin", "owner1"):
        res = client.get(
            f"/api/v2/ingestion/connectors?building_id={b1_uuid}",
            headers=_bearer(toks[role_key]),
        )
        assert res.status_code == 200
        body = res.json()
        assert body["country_code"] == "GR"
        codes = [item["provider_code"] for item in body["items"]]
        assert codes == ["email_imap", "gr_dei_common", "gr_eydap_common"]
        assert body["total_count"] == 3
        dei = next(i for i in body["items"] if i["provider_code"] == "gr_dei_common")
        assert dei["default_supply_category"] == "electricity"
        assert dei["config_fields"] == ["contract_number"]

    # Country filter outside GR hides GR-only connectors and keeps wildcard email_imap
    de_res = client.get(
        "/api/v2/ingestion/connectors?country_code=DE",
        headers=_bearer(toks["b1_admin"]),
    )
    assert de_res.status_code == 200
    de_body = de_res.json()
    assert de_body["country_code"] == "DE"
    assert [i["provider_code"] for i in de_body["items"]] == ["email_imap"]


def test_supply_accounts_crud_encryption_and_masking(
    client: TestClient, db_session: Session, default_org, second_org, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KOINOHRISTA_MASTER_KEY", TEST_MASTER_KEY)
    world = _seed_supply_world(db_session, default_org, second_org)
    toks = world["tokens"]
    b1_uuid = world["b1"].public_uuid
    apt1_uuid = world["apt1"].public_uuid

    # Register an extra DE-only connector to verify CountryMismatch -> 422
    custom_reg = BillConnectorRegistry()
    custom_reg.register(GrDeiCommonConnector)
    custom_reg.register(GrEydapCommonConnector)
    custom_reg.register(EmailImapConnector)
    custom_reg.register(_FakePortalConnector(code="de_only_power", countries=("DE",)))
    app.dependency_overrides[get_connector_registry] = lambda: custom_reg
    try:
        mismatch = client.post(
            "/api/v2/ingestion/supply-accounts",
            headers=_bearer(toks["b1_admin"]),
            json={
                "building_uuid": b1_uuid,
                "provider_code": "de_only_power",
                "config": {"contract_number": "123456789012"},
            },
        )
        assert mismatch.status_code == 422

        # Invalid DEI contract number -> 422
        bad_cfg = client.post(
            "/api/v2/ingestion/supply-accounts",
            headers=_bearer(toks["b1_admin"]),
            json={
                "building_uuid": b1_uuid,
                "provider_code": "gr_dei_common",
                "config": {"contract_number": "12345"},
            },
        )
        assert bad_cfg.status_code == 422

        # Forbidden notify_target_role ('tenant') -> 422
        bad_role = client.post(
            "/api/v2/ingestion/supply-accounts",
            headers=_bearer(toks["b1_admin"]),
            json={
                "building_uuid": b1_uuid,
                "provider_code": "gr_dei_common",
                "config": {"contract_number": "123456789012"},
                "notify_target_role": "tenant",
            },
        )
        assert bad_role.status_code == 422

        # Create BUILDING_SILO supply account
        create_res = client.post(
            "/api/v2/ingestion/supply-accounts",
            headers=_bearer(toks["b1_admin"]),
            json={
                "building_uuid": b1_uuid,
                "provider_code": "gr_dei_common",
                "config": {"contract_number": "123456789012"},
                "polling_interval_hours": 48,
            },
        )
        assert create_res.status_code == 201
        created = create_res.json()
        acc_uuid = created["account_uuid"]
        assert created["scope_type"] == "building"
        assert created["scope_uuid"] == b1_uuid
        assert created["country_code"] == "GR"
        assert created["supply_category"] == "electricity"
        assert created["polling_interval_hours"] == 48
        assert created["masked_config"] == {"contract_number": "1234********"}
        assert "123456789012" not in json.dumps(created)
        assert "identifier_config_enc" not in created

        # Verify DB stores Fernet-encrypted blob, never plaintext
        db_row = db_session.query(UtilitySupplyAccount).filter_by(public_uuid=acc_uuid).one()
        assert db_row.identifier_config_enc is not None
        assert "123456789012" not in db_row.identifier_config_enc
        assert FieldCryptoService(TEST_MASTER_KEY).decrypt_supply_config(db_row.identifier_config_enc) == {
            "contract_number": "123456789012"
        }

        # Create OWNERSHIP_SILO email_imap account as owner1 (password masked)
        email_res = client.post(
            "/api/v2/ingestion/supply-accounts",
            headers=_bearer(toks["owner1"]),
            json={
                "apartment_uuid": apt1_uuid,
                "provider_code": "email_imap",
                "config": {
                    "imap_host": "imap.example.com",
                    "imap_port": 993,
                    "username": "owner1@example.com",
                    "password": "UltraSecretImapPassword!",
                },
            },
        )
        assert email_res.status_code == 201
        email_body = email_res.json()
        assert email_body["scope_type"] == "apartment"
        assert email_body["scope_uuid"] == apt1_uuid
        assert email_body["masked_config"]["username"] == "****@example.com"
        assert email_body["masked_config"]["password"] == "********"
        assert "UltraSecretImapPassword" not in json.dumps(email_body)

        # GET list as b1_admin sees ONLY building account (never owner1's email account!)
        list_b1 = client.get(
            f"/api/v2/ingestion/supply-accounts?building_id={b1_uuid}",
            headers=_bearer(toks["b1_admin"]),
        )
        assert list_b1.status_code == 200
        assert [i["account_uuid"] for i in list_b1.json()["items"]] == [acc_uuid]

        # GET list as owner1 sees ONLY apt1 email account (never building DEI account!)
        list_o1 = client.get(
            f"/api/v2/ingestion/supply-accounts?building_id={b1_uuid}",
            headers=_bearer(toks["owner1"]),
        )
        assert list_o1.status_code == 200
        assert [i["account_uuid"] for i in list_o1.json()["items"]] == [email_body["account_uuid"]]

        # PATCH rotate credentials + toggle polling
        patch_res = client.patch(
            f"/api/v2/ingestion/supply-accounts/{acc_uuid}",
            headers=_bearer(toks["b1_admin"]),
            json={
                "config": {"contract_number": "999988887777"},
                "polling_interval_hours": 72,
                "polling_enabled": False,
            },
        )
        assert patch_res.status_code == 200
        patched = patch_res.json()
        assert patched["masked_config"] == {"contract_number": "9999********"}
        assert patched["polling_interval_hours"] == 72
        assert patched["polling_enabled"] is False
        assert patched["last_status"] == "disabled"
        assert patched["is_paused"] is True
        assert "999988887777" not in json.dumps(patched)

        # DELETE
        del_res = client.delete(
            f"/api/v2/ingestion/supply-accounts/{acc_uuid}",
            headers=_bearer(toks["b1_admin"]),
        )
        assert del_res.status_code == 200
        assert del_res.json() == {"account_uuid": acc_uuid, "deleted": True}

        # Deleted account returns 404
        assert (
            client.patch(
                f"/api/v2/ingestion/supply-accounts/{acc_uuid}",
                headers=_bearer(toks["b1_admin"]),
                json={"polling_interval_hours": 24},
            ).status_code
            == 404
        )
    finally:
        app.dependency_overrides.pop(get_connector_registry, None)


def test_supply_accounts_3_silo_isolation_and_break_glass(
    client: TestClient, db_session: Session, default_org, second_org, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KOINOHRISTA_MASTER_KEY", TEST_MASTER_KEY)
    world = _seed_supply_world(db_session, default_org, second_org)
    toks = world["tokens"]
    b1_uuid = world["b1"].public_uuid
    apt1_uuid = world["apt1"].public_uuid

    # b1_admin creates building account; owner1 creates apartment account
    b1_acc_uuid = client.post(
        "/api/v2/ingestion/supply-accounts",
        headers=_bearer(toks["b1_admin"]),
        json={"building_uuid": b1_uuid, "provider_code": "gr_dei_common", "config": {"contract_number": "123456789012"}},
    ).json()["account_uuid"]
    apt1_acc_uuid = client.post(
        "/api/v2/ingestion/supply-accounts",
        headers=_bearer(toks["owner1"]),
        json={"apartment_uuid": apt1_uuid, "provider_code": "gr_eydap_common", "config": {"am_prefix": "1234567"}},
    ).json()["account_uuid"]

    # Cross-silo & cross-org mutations -> 404 Zero Enumeration
    for bad_tok, target_uuid in (
        (toks["b2_admin"], b1_acc_uuid),
        (toks["other_org"], b1_acc_uuid),
        (toks["owner1"], b1_acc_uuid),
        (toks["b1_admin"], apt1_acc_uuid),
        (toks["tenant"], b1_acc_uuid),
        (toks["bare2"], apt1_acc_uuid),
    ):
        assert (
            client.patch(
                f"/api/v2/ingestion/supply-accounts/{target_uuid}",
                headers=_bearer(bad_tok),
                json={"polling_interval_hours": 36},
            ).status_code
            == 404
        )
        assert (
            client.delete(
                f"/api/v2/ingestion/supply-accounts/{target_uuid}",
                headers=_bearer(bad_tok),
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/v2/ingestion/supply-accounts/{target_uuid}/sync",
                headers=_bearer(bad_tok),
            ).status_code
            == 404
        )

    # Break-Glass delegate on b1 can list b1's account and records audit log
    bg_list = client.get("/api/v2/ingestion/supply-accounts", headers=_bearer(toks["break_glass"]))
    assert bg_list.status_code == 200
    assert [i["account_uuid"] for i in bg_list.json()["items"]] == [b1_acc_uuid]


def test_manual_sync_cooldown_429_blocked_captcha_and_unpause(
    client: TestClient, db_session: Session, default_org, second_org, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KOINOHRISTA_MASTER_KEY", TEST_MASTER_KEY)
    world = _seed_supply_world(db_session, default_org, second_org)
    toks = world["tokens"]
    b1_uuid = world["b1"].public_uuid

    fake_dei = _FakePortalConnector(code="gr_dei_common", countries=("GR",))
    fake_dei.next_result = ConnectorResult(
        status="ok",
        external_bill_id="DEI-2026-12",
        attachments=(
            ConnectorAttachment(
                filename="dei_2026_12.pdf",
                content=_build_dei_pdf(amount="118.25"),
                content_type="application/pdf",
                external_bill_id="DEI-2026-12",
            ),
        ),
    )
    reg = BillConnectorRegistry()
    reg.register(fake_dei)

    app.dependency_overrides[get_connector_registry] = lambda: reg
    app.dependency_overrides[get_ocr_provider] = lambda: DisabledOcrProvider()
    try:
        acc_uuid = client.post(
            "/api/v2/ingestion/supply-accounts",
            headers=_bearer(toks["b1_admin"]),
            json={
                "building_uuid": b1_uuid,
                "provider_code": "gr_dei_common",
                "config": {"contract_number": "123456789012"},
            },
        ).json()["account_uuid"]

        # First manual sync succeeds and creates a pending_review ingestion job
        sync1 = client.post(
            f"/api/v2/ingestion/supply-accounts/{acc_uuid}/sync",
            headers=_bearer(toks["b1_admin"]),
        )
        assert sync1.status_code == 200
        body1 = sync1.json()
        assert body1["connector_status"] == "ok"
        assert len(body1["ingested_jobs"]) == 1
        assert body1["ingested_jobs"][0]["status"] == "pending_review"
        assert body1["ingested_jobs"][0]["source_type"] == "provider_api"
        assert body1["account"]["last_external_bill_id"] == "DEI-2026-12"
        assert body1["account"]["masked_config"] == {"contract_number": "1234********"}
        assert "123456789012" not in json.dumps(body1["account"])

        # Immediate second manual sync hits 15-minute cooldown -> HTTP 429 + Retry-After
        sync2 = client.post(
            f"/api/v2/ingestion/supply-accounts/{acc_uuid}/sync",
            headers=_bearer(toks["b1_admin"]),
        )
        assert sync2.status_code == 429
        assert int(sync2.headers["Retry-After"]) >= 1

        # Backdate last_checked_at by 16 minutes and trigger blocked_captcha auto-pause
        row = db_session.query(UtilitySupplyAccount).filter_by(public_uuid=acc_uuid).one()
        row.last_checked_at = datetime.now(timezone.utc) - timedelta(minutes=16)
        db_session.commit()

        fake_dei.next_result = ConnectorResult(
            status="blocked_captcha",
            error_message="CAPTCHA challenge presented by provider",
        )
        sync3 = client.post(
            f"/api/v2/ingestion/supply-accounts/{acc_uuid}/sync",
            headers=_bearer(toks["b1_admin"]),
        )
        assert sync3.status_code == 200
        body3 = sync3.json()
        assert body3["connector_status"] == "blocked_captcha"
        assert body3["auto_paused"] is True
        assert body3["account"]["polling_enabled"] is False
        assert body3["account"]["is_paused"] is True

        # Syncing while paused -> 409 Conflict
        sync4 = client.post(
            f"/api/v2/ingestion/supply-accounts/{acc_uuid}/sync",
            headers=_bearer(toks["b1_admin"]),
        )
        assert sync4.status_code == 409

        # Unpause resets state and failures
        unpause_res = client.post(
            f"/api/v2/ingestion/supply-accounts/{acc_uuid}/unpause",
            headers=_bearer(toks["b1_admin"]),
        )
        assert unpause_res.status_code == 200
        unpaused = unpause_res.json()
        assert unpaused["polling_enabled"] is True
        assert unpaused["last_status"] == "ok"
        assert unpaused["consecutive_failures"] == 0
        assert unpaused["is_paused"] is False
    finally:
        app.dependency_overrides.pop(get_connector_registry, None)
        app.dependency_overrides.pop(get_ocr_provider, None)


def test_lifespan_scheduler_disabled_by_default_and_runs_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_mod, "init_database", lambda: None)
    monkeypatch.delenv("ENABLE_BILL_CONNECTOR_SCHEDULER", raising=False)

    calls = 0

    def _fake_poll() -> DuePollingRunReport:
        nonlocal calls
        calls += 1
        return DuePollingRunReport(
            evaluated_at=datetime.now(timezone.utc),
            organizations_scanned=0,
            accounts_evaluated=0,
            due_accounts_polled=0,
            skipped_not_due=0,
            ingested_jobs_count=0,
            auto_paused_count=0,
            error_count=0,
        )

    monkeypatch.setattr(main_mod, "_run_scheduled_connector_polls", _fake_poll)

    # Disabled by default -> no background task started
    with TestClient(app):
        assert app.state.bill_connector_scheduler_task is None
    assert calls == 0

    # Enabled via env -> task starts, runs via asyncio.to_thread, and cancels cleanly on shutdown
    monkeypatch.setenv("ENABLE_BILL_CONNECTOR_SCHEDULER", "true")
    monkeypatch.setenv("BILL_CONNECTOR_SCHEDULER_INTERVAL_SECONDS", "0.05")
    with TestClient(app):
        task = app.state.bill_connector_scheduler_task
        assert task is not None
        deadline = time.monotonic() + 2.0
        while calls == 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert calls >= 1
    assert app.state.bill_connector_scheduler_task is None
