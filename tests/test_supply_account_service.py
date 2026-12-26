"""Unit and integration tests for ``app/services/supply_account_service.py``.

Covers:
- AST purity guard (zero top-level SQLAlchemy/FastAPI/Starlette imports)
- CRUD lifecycle with ``FieldCryptoService`` encryption (``supply_credentials`` domain),
  masked config projection (never plaintext), ``CountryRegistry`` validation, and ``iam_audit_logs``
- 15-minute manual sync cooldown (HTTP 429 + ``retry_after_seconds``)
- State machine: ``ok``, ``no_new_bill``, ``blocked_captcha`` immediate auto-pause,
  5-consecutive-failure auto-pause, ``unpause_supply_account``, and attachment forwarding into ``IngestionService``
- Silo-scoped notifications (``BUILDING_SILO`` vs ``OWNERSHIP_SILO``, ``notify_target_role`` & ``notify_user_id``)
- Deterministic ``run_due_connector_polls(session_factory, ...)`` with ``polling_interval_hours + jitter``
"""

from __future__ import annotations

import ast
import io
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import IamOrganization
from app.domain.building import ApartmentRecord, BuildingRecord, UnitOwnerRecord
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.ingestion import (
    AUTO_PAUSE_FAILURE_THRESHOLD,
    SUPPLY_ACCOUNT_AUDIT_EVENTS,
    UtilitySupplyAccountRecord,
)
from app.iam.crypto import FieldCryptoService
from app.ingestion import IngestionService, compute_rf_check_digits
from app.plugins.bill_connectors import (
    BaseBillConnector,
    BillConnectorRegistry,
    ConnectorAttachment,
    ConnectorConfigError,
    ConnectorResult,
    EmailImapConnector,
    GrDeiCommonConnector,
    GrEydapCommonConnector,
    SsrfBlockedError,
    mask_secret_value,
)
from app.plugins.ocr import DisabledOcrProvider
from app.repositories import (
    SQLAlchemyBuildingRepository,
    SQLAlchemyIAMRepository,
    SQLAlchemyIngestionRepository,
    SQLAlchemyLedgerRepository,
)
from app.services.supply_account_service import (
    MANUAL_SYNC_COOLDOWN_SECONDS,
    SupplyAccountConflictError,
    SupplyAccountCooldownError,
    SupplyAccountCountryMismatchError,
    SupplyAccountCryptoError,
    SupplyAccountNotFoundError,
    SupplyAccountNotification,
    SupplyAccountService,
    SupplyAccountValidationError,
    compute_account_jitter_seconds,
    is_supply_account_due,
    run_due_connector_polls,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SERVICES_DIR = PROJECT_ROOT / "app" / "services"
FORBIDDEN_TOP_LEVEL_PREFIXES = ("sqlalchemy", "fastapi", "starlette")
TEST_MASTER_KEY = "unit-test-master-secret-key-for-supply-accounts-v2"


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


def _build_dei_pdf(*, amount: str = "114.50", contract: str = "123456789012") -> bytes:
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


class _ScriptedConnector(BaseBillConnector):
    """Programmable connector returning scripted ``ConnectorResult`` or raising exceptions."""

    def __init__(
        self,
        *,
        provider_code: str = "gr_dei_common",
        supported_countries: tuple[str, ...] = ("GR",),
        default_supply_category: str = "electricity",
        source_type: str = "provider_api",
        handler: Callable[[Mapping[str, Any], str | None], ConnectorResult] | None = None,
    ) -> None:
        self._code = provider_code
        self._countries = supported_countries
        self.default_supply_category = default_supply_category
        self.source_type = source_type
        self._handler = handler
        self.calls: list[tuple[dict[str, Any], str | None]] = []

    @property
    def provider_code(self) -> str:
        return self._code

    @property
    def supported_countries(self) -> tuple[str, ...]:
        return self._countries

    def validate_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        base = super().validate_config(config)
        val = str(base.get("contract_number") or "").strip()
        if len(val) != 12 or not val.isdigit():
            raise ConnectorConfigError("contract_number must be 12 digits.")
        return {"contract_number": val}

    def mask_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        return {"contract_number": mask_secret_value(config.get("contract_number"), visible_prefix=4)}

    def fetch_bills(
        self,
        config: Mapping[str, Any],
        *,
        last_external_bill_id: str | None = None,
    ) -> ConnectorResult:
        validated = self.validate_config(config)
        self.calls.append((validated, last_external_bill_id))
        if self._handler is not None:
            return self._handler(validated, last_external_bill_id)
        return ConnectorResult(status="no_new_bill", external_bill_id=last_external_bill_id)


class _DeOnlyConnector(BaseBillConnector):
    provider_code = "de_strom_portal"
    supported_countries = ("DE",)
    default_supply_category = "electricity"

    def fetch_bills(
        self,
        config: Mapping[str, Any],
        *,
        last_external_bill_id: str | None = None,
    ) -> ConnectorResult:
        return ConnectorResult(status="no_new_bill")

    def mask_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        return {}


def _seed_property_and_users(
    db_session: Session,
    org_id: int,
) -> dict[str, Any]:
    bld_repo = SQLAlchemyBuildingRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)

    building = bld_repo.create_building(
        BuildingRecord(
            organization_id=org_id,
            name="Ευδόξου 26",
            address="Ευδόξου 26, Αθήνα",
            country_code="GR",
            base_currency="EUR",
        )
    )
    assert building.id is not None
    apt = bld_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=building.id,
            name="Α1",
            floor="1",
            sqm=Decimal("68.00"),
        )
    )
    assert apt.id is not None

    org_admin = iam_repo.create_user(IamUserRecord(email="org.admin@example.gr"))
    bld_admin = iam_repo.create_user(IamUserRecord(email="bld.admin@example.gr"))
    unit_owner = iam_repo.create_user(IamUserRecord(email="owner.a1@example.gr"))
    tenant_user = iam_repo.create_user(IamUserRecord(email="tenant.a1@example.gr"))
    assert org_admin.id and bld_admin.id and unit_owner.id and tenant_user.id

    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=org_admin.id,
            scope_type="organization",
            role="building_admin",
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=bld_admin.id,
            scope_type="building",
            scope_id=building.id,
            role="building_admin",
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=unit_owner.id,
            scope_type="unit",
            scope_id=apt.id,
            role="unit_owner",
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=tenant_user.id,
            scope_type="unit",
            scope_id=apt.id,
            role="tenant",
        )
    )
    bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=apt.id,
            user_id=unit_owner.id,
            owner_name="Ιδιοκτήτης Α1",
            ownership_type="full_ownership",
            ownership_share_pct=Decimal("100.00"),
        )
    )
    db_session.flush()
    return {
        "building": building,
        "apartment": apt,
        "org_admin": org_admin,
        "bld_admin": bld_admin,
        "unit_owner": unit_owner,
        "tenant_user": tenant_user,
    }


def _make_harness(
    db_session: Session,
    tmp_path: Path,
    *,
    registry: BillConnectorRegistry | None = None,
    now: datetime | None = None,
    notify_events: list[SupplyAccountNotification] | None = None,
) -> tuple[SupplyAccountService, FieldCryptoService, list[datetime]]:
    clock = [now or datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)]
    crypto = FieldCryptoService(TEST_MASTER_KEY)
    ing_repo = SQLAlchemyIngestionRepository(db_session)
    bld_repo = SQLAlchemyBuildingRepository(db_session)
    led_repo = SQLAlchemyLedgerRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)

    ing_service = IngestionService(
        ingestion_repo=ing_repo,
        ledger_repo=led_repo,
        iam_repo=iam_repo,
        building_repo=bld_repo,
        ocr_provider=DisabledOcrProvider(),
        data_dir=tmp_path,
        now_fn=lambda: clock[0],
    )
    svc = SupplyAccountService(
        ingestion_repo=ing_repo,
        building_repo=bld_repo,
        iam_repo=iam_repo,
        crypto_service=crypto,
        ingestion_service=ing_service,
        connector_registry=registry,
        now_fn=lambda: clock[0],
        notify_callback=notify_events.append if notify_events is not None else None,
    )
    return svc, crypto, clock


# ---------------------------------------------------------------------------
# 1. AST Purity & Module Cohesion Guards
# ---------------------------------------------------------------------------


_SOFT_LIMIT_ALLOWLIST: frozenset[str] = frozenset(
    {
        "_expense_allocations.py",
        "_payment_allocations.py",
        "_payment_auth.py",
        "_payment_recording.py",
        "advance_service.py",
        "credit_service.py",
        "inter_silo_settlement.py",
        "meter_service.py",
        "payment_service.py",
        "rent_billing_service.py",
    }
)


def test_services_package_has_no_top_level_framework_imports_and_respects_line_limits() -> None:
    py_files = sorted(SERVICES_DIR.glob("*.py"))
    assert py_files, "Expected Python modules in app/services/"

    for py_file in py_files:
        source = py_file.read_text(encoding="utf-8")
        line_count = len(source.splitlines())
        if py_file.name not in _SOFT_LIMIT_ALLOWLIST:
            assert line_count <= 500, f"{py_file.name} exceeded 500 lines ({line_count})"

        tree = ast.parse(source, filename=str(py_file))
        for node in tree.body:
            mods: list[str] = []
            if isinstance(node, ast.Import):
                mods = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module]
            for mod in mods:
                for forbidden in FORBIDDEN_TOP_LEVEL_PREFIXES:
                    assert not (mod == forbidden or mod.startswith(f"{forbidden}.")), (
                        f"{py_file.name}:{node.lineno} has top-level import {mod!r}"
                    )


# ---------------------------------------------------------------------------
# 2. CRUD, FieldCryptoService Encryption, Country Guard & Audit Logs
# ---------------------------------------------------------------------------


def test_supply_account_crud_encrypts_config_masks_output_and_writes_audits(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
    tmp_path: Path,
) -> None:
    seeded = _seed_property_and_users(db_session, default_org.id)
    building: BuildingRecord = seeded["building"]
    apt: ApartmentRecord = seeded["apartment"]
    bld_admin: IamUserRecord = seeded["bld_admin"]
    unit_owner: IamUserRecord = seeded["unit_owner"]

    reg = BillConnectorRegistry()
    reg.register(GrDeiCommonConnector)
    reg.register(GrEydapCommonConnector)
    reg.register(EmailImapConnector)
    reg.register(_DeOnlyConnector)

    svc, crypto, _ = _make_harness(db_session, tmp_path, registry=reg)
    iam_repo = SQLAlchemyIAMRepository(db_session)

    # Create building-scoped DEI account
    created_dei = svc.create_supply_account(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=building.id,
        provider_code="gr_dei_common",
        config={"contract_number": " 123456789012 "},
        polling_interval_hours=48,
        notify_user_id=bld_admin.id,
        actor_user_id=bld_admin.id,
        ip_address="192.168.1.25",
    )
    # Create apartment-scoped IMAP account
    created_imap = svc.create_supply_account(
        organization_id=default_org.id,
        scope_type="apartment",
        scope_id=apt.id,
        provider_code="email_imap",
        config={
            "imap_host": "imap.example.gr",
            "imap_port": 993,
            "username": "bills.a1@example.gr",
            "password": "SuperSecretPassword!99",
        },
        notify_user_id=unit_owner.id,
        actor_user_id=unit_owner.id,
    )
    db_session.commit()

    # Verify masked config (never plaintext) & HKDF supply_credentials ciphertext
    assert created_dei.masked_config == {"contract_number": "1234********"}
    assert created_dei.account.supply_category == "electricity"
    assert created_dei.account.notify_target_role == "building_admin"
    assert created_dei.account.identifier_config_enc is not None
    assert "123456789012" not in created_dei.account.identifier_config_enc
    assert crypto.decrypt_supply_config(created_dei.account.identifier_config_enc) == {
        "contract_number": "123456789012"
    }

    assert created_imap.masked_config["username"] == "****@example.gr"
    assert created_imap.masked_config["password"] == "********"
    assert "SuperSecretPassword!99" not in str(created_imap.masked_config)
    assert created_imap.account.identifier_config_enc is not None
    assert "SuperSecretPassword!99" not in created_imap.account.identifier_config_enc

    # Cross-org isolation on get/list/delete
    with pytest.raises(SupplyAccountNotFoundError):
        svc.get_supply_account(
            organization_id=second_org.id,
            account_uuid=created_dei.account.public_uuid,
        )
    assert svc.list_supply_accounts(organization_id=second_org.id) == []

    listed = svc.list_supply_accounts(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=building.id,
    )
    assert len(listed) == 1
    assert listed[0].masked_config == {"contract_number": "1234********"}

    # Update credentials + disable polling -> writes updated, credentials_rotated, disabled audits
    updated_dei = svc.update_supply_account(
        organization_id=default_org.id,
        account_uuid=created_dei.account.public_uuid,
        config={"contract_number": "987654321098"},
        polling_enabled=False,
        polling_interval_hours=72,
        actor_user_id=bld_admin.id,
    )
    db_session.commit()
    assert updated_dei.masked_config == {"contract_number": "9876********"}
    assert updated_dei.account.polling_enabled is False
    assert updated_dei.account.last_status == "disabled"
    assert updated_dei.is_paused is True

    # Delete IMAP account
    assert svc.delete_supply_account(
        organization_id=default_org.id,
        account_uuid=created_imap.account.public_uuid,
        actor_user_id=unit_owner.id,
    )
    db_session.commit()
    with pytest.raises(SupplyAccountNotFoundError):
        svc.get_supply_account(
            organization_id=default_org.id,
            account_uuid=created_imap.account.public_uuid,
        )

    dei_audits = iam_repo.list_audit_logs(default_org.id, entity_uuid=created_dei.account.public_uuid)
    dei_actions = [a.action for a in dei_audits]
    assert "supply_account_created" in dei_actions
    assert "supply_account_updated" in dei_actions
    assert "supply_account_credentials_rotated" in dei_actions
    assert "supply_account_disabled" in dei_actions
    for audit in dei_audits:
        assert audit.action in SUPPLY_ACCOUNT_AUDIT_EVENTS
        assert "123456789012" not in str(audit.new_value_json)
        assert "987654321098" not in str(audit.new_value_json)

    imap_audits = iam_repo.list_audit_logs(default_org.id, entity_uuid=created_imap.account.public_uuid)
    assert {a.action for a in imap_audits} == {"supply_account_created", "supply_account_deleted"}
    for audit in imap_audits:
        assert "SuperSecretPassword!99" not in str(audit.new_value_json)


def test_country_validation_silo_role_boundaries_and_crypto_error_handling(
    db_session: Session,
    default_org: IamOrganization,
    tmp_path: Path,
) -> None:
    seeded = _seed_property_and_users(db_session, default_org.id)
    building: BuildingRecord = seeded["building"]
    apt: ApartmentRecord = seeded["apartment"]
    bld_admin: IamUserRecord = seeded["bld_admin"]
    tenant_user: IamUserRecord = seeded["tenant_user"]

    reg = BillConnectorRegistry()
    reg.register(GrDeiCommonConnector)
    reg.register(_DeOnlyConnector)
    svc, _, _ = _make_harness(db_session, tmp_path, registry=reg)

    # 1. DE-only connector rejected for GR building
    with pytest.raises(SupplyAccountCountryMismatchError):
        svc.create_supply_account(
            organization_id=default_org.id,
            scope_type="building",
            scope_id=building.id,
            provider_code="de_strom_portal",
            config={},
        )

    # 2. Invalid polling interval (<24 or >72 or bool)
    for bad_interval in (12, 96, True):
        with pytest.raises(SupplyAccountValidationError):
            svc.create_supply_account(
                organization_id=default_org.id,
                scope_type="building",
                scope_id=building.id,
                provider_code="gr_dei_common",
                config={"contract_number": "123456789012"},
                polling_interval_hours=bad_interval,  # type: ignore[arg-type]
            )

    # 3. Silo role violation: tenant cannot be notify_target_role, building_admin cannot receive apartment Silo
    with pytest.raises(SupplyAccountValidationError):
        svc.create_supply_account(
            organization_id=default_org.id,
            scope_type="apartment",
            scope_id=apt.id,
            provider_code="gr_dei_common",
            config={"contract_number": "123456789012"},
            notify_target_role="tenant",
        )
    with pytest.raises(SupplyAccountValidationError):
        svc.create_supply_account(
            organization_id=default_org.id,
            scope_type="apartment",
            scope_id=apt.id,
            provider_code="gr_dei_common",
            config={"contract_number": "123456789012"},
            notify_target_role="building_admin",
        )
    with pytest.raises(SupplyAccountValidationError):
        svc.create_supply_account(
            organization_id=default_org.id,
            scope_type="apartment",
            scope_id=apt.id,
            provider_code="gr_dei_common",
            config={"contract_number": "123456789012"},
            notify_user_id=tenant_user.id,
        )
    with pytest.raises(SupplyAccountValidationError):
        svc.create_supply_account(
            organization_id=default_org.id,
            scope_type="apartment",
            scope_id=apt.id,
            provider_code="gr_dei_common",
            config={"contract_number": "123456789012"},
            notify_user_id=bld_admin.id,
        )

    # 4. Wrong master key raises SupplyAccountCryptoError (never leaks raw traceback token)
    view = svc.create_supply_account(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=building.id,
        provider_code="gr_dei_common",
        config={"contract_number": "123456789012"},
    )
    db_session.commit()

    wrong_crypto_svc = SupplyAccountService(
        ingestion_repo=SQLAlchemyIngestionRepository(db_session),
        building_repo=SQLAlchemyBuildingRepository(db_session),
        iam_repo=SQLAlchemyIAMRepository(db_session),
        crypto_service=FieldCryptoService("completely-different-master-key"),
        connector_registry=reg,
    )
    with pytest.raises(SupplyAccountCryptoError):
        wrong_crypto_svc.get_supply_account(
            organization_id=default_org.id,
            account_uuid=view.account.public_uuid,
        )


# ---------------------------------------------------------------------------
# 3. Manual Sync Cooldown (15m -> 429), Ingestion Forwarding & State Machine
# ---------------------------------------------------------------------------


def test_sync_supply_account_15m_cooldown_and_attachment_ingestion_pipeline(
    db_session: Session,
    default_org: IamOrganization,
    tmp_path: Path,
) -> None:
    seeded = _seed_property_and_users(db_session, default_org.id)
    building: BuildingRecord = seeded["building"]
    org_admin: IamUserRecord = seeded["org_admin"]
    bld_admin: IamUserRecord = seeded["bld_admin"]

    pdf_bill = _build_dei_pdf(amount="145.80")
    results_queue: list[ConnectorResult] = [
        ConnectorResult(
            status="ok",
            external_bill_id="DEI-2026-12",
            attachments=(
                ConnectorAttachment(
                    filename="dei_dec_2026.pdf",
                    content=pdf_bill,
                    content_type="application/pdf",
                    external_bill_id="DEI-2026-12",
                ),
            ),
        ),
        ConnectorResult(
            status="ok",
            external_bill_id="DEI-2026-12",
            attachments=(
                ConnectorAttachment(
                    filename="dei_dec_2026_dup.pdf",
                    content=pdf_bill,
                    content_type="application/pdf",
                ),
            ),
        ),
    ]
    scripted = _ScriptedConnector(handler=lambda _cfg, _last: results_queue.pop(0))
    reg = BillConnectorRegistry()
    reg.register(scripted)

    emitted: list[SupplyAccountNotification] = []
    svc, _, clock = _make_harness(db_session, tmp_path, registry=reg, notify_events=emitted)
    iam_repo = SQLAlchemyIAMRepository(db_session)

    created = svc.create_supply_account(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=building.id,
        provider_code="gr_dei_common",
        config={"contract_number": "123456789012"},
        actor_user_id=bld_admin.id,
    )
    db_session.commit()

    # 1st manual sync succeeds, creates pending_review job via IngestionService, emits BUILDING_SILO notification
    sync_1 = svc.sync_supply_account(
        organization_id=default_org.id,
        account_uuid=created.account.public_uuid,
        manual=True,
        actor_user_id=bld_admin.id,
        ip_address="10.10.0.5",
    )
    db_session.commit()

    assert sync_1.connector_status == "ok"
    assert sync_1.auto_paused is False
    assert len(sync_1.ingested_jobs) == 1
    assert sync_1.ingested_jobs[0].status == "pending_review"
    assert sync_1.ingested_jobs[0].source_type == "provider_api"
    assert sync_1.ingested_jobs[0].extracted_payload_json["amount"] == "145.80"
    assert sync_1.view.account.last_external_bill_id == "DEI-2026-12"
    assert sync_1.view.account.last_checked_at == clock[0]

    assert len(emitted) == 1
    notif = emitted[0]
    assert notif.silo == "BUILDING_SILO"
    assert notif.event_type == "new_bill_pending_review"
    assert notif.target_role == "building_admin"
    assert set(notif.recipient_user_ids) == {org_admin.id, bld_admin.id}

    # Immediate 2nd manual sync (5 minutes later) MUST raise 429 SupplyAccountCooldownError
    clock[0] = clock[0] + timedelta(minutes=5)
    with pytest.raises(SupplyAccountCooldownError) as exc_info:
        svc.sync_supply_account(
            organization_id=default_org.id,
            account_uuid=created.account.public_uuid,
            manual=True,
            actor_user_id=bld_admin.id,
        )
    assert exc_info.value.http_status == 429
    assert exc_info.value.retry_after_seconds == MANUAL_SYNC_COOLDOWN_SECONDS - 300
    assert len(scripted.calls) == 1  # Connector was not hit during cooldown

    # After 15 minutes cooldown expires; duplicate SHA-256 attachment transitions gracefully to no_new_bill
    clock[0] = clock[0] + timedelta(minutes=10, seconds=1)
    sync_2 = svc.sync_supply_account(
        organization_id=default_org.id,
        account_uuid=created.account.public_uuid,
        manual=True,
        actor_user_id=bld_admin.id,
    )
    db_session.commit()
    assert sync_2.connector_status == "no_new_bill"
    assert sync_2.duplicate_count == 1
    assert sync_2.ingested_jobs == ()
    assert scripted.calls[-1][1] == "DEI-2026-12"

    audits = iam_repo.list_audit_logs(default_org.id, entity_uuid=created.account.public_uuid)
    actions = [a.action for a in audits]
    assert actions.count("supply_account_manual_sync") == 2
    assert actions.count("supply_account_credentials_decrypted") == 2


def test_auto_pause_on_blocked_captcha_and_five_consecutive_failures_plus_unpause(
    db_session: Session,
    default_org: IamOrganization,
    tmp_path: Path,
) -> None:
    seeded = _seed_property_and_users(db_session, default_org.id)
    apt: ApartmentRecord = seeded["apartment"]
    unit_owner: IamUserRecord = seeded["unit_owner"]
    tenant_user: IamUserRecord = seeded["tenant_user"]

    mode = {"response": ConnectorResult(status="blocked_captcha", error_message="Cloudflare Turnstile detected")}

    def _handler(_cfg: Mapping[str, Any], _last: str | None) -> ConnectorResult:
        res = mode["response"]
        if isinstance(res, Exception):
            raise res
        return res

    scripted = _ScriptedConnector(
        provider_code="email_imap",
        supported_countries=("*",),
        source_type="email_inbox",
        handler=_handler,
    )
    reg = BillConnectorRegistry()
    reg.register(scripted)

    emitted: list[SupplyAccountNotification] = []
    svc, _, clock = _make_harness(db_session, tmp_path, registry=reg, notify_events=emitted)
    iam_repo = SQLAlchemyIAMRepository(db_session)

    acc_view = svc.create_supply_account(
        organization_id=default_org.id,
        scope_type="apartment",
        scope_id=apt.id,
        provider_code="email_imap",
        config={"contract_number": "123456789012"},
        actor_user_id=unit_owner.id,
    )
    acc_uuid = acc_view.account.public_uuid
    db_session.commit()

    # A. blocked_captcha immediately auto-pauses and notifies ONLY OWNERSHIP_SILO (never tenant!)
    captcha_res = svc.sync_supply_account(
        organization_id=default_org.id,
        account_uuid=acc_uuid,
        manual=False,
    )
    db_session.commit()
    assert captcha_res.connector_status == "blocked_captcha"
    assert captcha_res.auto_paused is True
    assert captcha_res.view.account.polling_enabled is False
    assert captcha_res.view.account.consecutive_failures == 1
    assert emitted[-1].silo == "OWNERSHIP_SILO"
    assert emitted[-1].event_type == "blocked_captcha"
    assert unit_owner.id in emitted[-1].recipient_user_ids
    assert tenant_user.id not in emitted[-1].recipient_user_ids

    # Syncing while paused must raise 409 SupplyAccountConflictError
    with pytest.raises(SupplyAccountConflictError):
        svc.sync_supply_account(organization_id=default_org.id, account_uuid=acc_uuid, manual=False)

    # Unpause resets consecutive_failures=0, polling_enabled=True, last_status='ok' & audits
    unpaused = svc.unpause_supply_account(
        organization_id=default_org.id,
        account_uuid=acc_uuid,
        actor_user_id=unit_owner.id,
    )
    db_session.commit()
    assert unpaused.account.polling_enabled is True
    assert unpaused.account.last_status == "ok"
    assert unpaused.account.consecutive_failures == 0
    assert unpaused.is_paused is False

    # B. 5 consecutive parse_error / SSRF failures -> auto-pause on the 5th failure
    for attempt in range(1, AUTO_PAUSE_FAILURE_THRESHOLD + 1):
        clock[0] = clock[0] + timedelta(hours=25)
        if attempt == 2:
            mode["response"] = SsrfBlockedError("Blocked private redirect 10.0.0.1")  # type: ignore[assignment]
        else:
            mode["response"] = ConnectorResult(status="parse_error", error_message=f"Timeout #{attempt}")

        step_res = svc.sync_supply_account(
            organization_id=default_org.id,
            account_uuid=acc_uuid,
            manual=False,
        )
        db_session.commit()
        assert step_res.view.account.consecutive_failures == attempt
        if attempt < AUTO_PAUSE_FAILURE_THRESHOLD:
            assert step_res.auto_paused is False
            assert step_res.view.account.polling_enabled is True
            assert emitted[-1].event_type == "poll_error"
        else:
            assert step_res.auto_paused is True
            assert step_res.view.account.polling_enabled is False
            assert emitted[-1].event_type == "auto_paused"

    audits = iam_repo.list_audit_logs(default_org.id, entity_uuid=acc_uuid)
    actions = [a.action for a in audits]
    assert "supply_account_unpaused" in actions
    assert actions.count("supply_account_auto_paused") == 2


# ---------------------------------------------------------------------------
# 4. Standalone Deterministic Scheduler Polling (`run_due_connector_polls`)
# ---------------------------------------------------------------------------


def test_is_supply_account_due_and_run_due_connector_polls_deterministic(
    db_engine: Engine,
    db_session: Session,
    default_org: IamOrganization,
    tmp_path: Path,
) -> None:
    seeded = _seed_property_and_users(db_session, default_org.id)
    building: BuildingRecord = seeded["building"]
    apt: ApartmentRecord = seeded["apartment"]

    t0 = datetime(2026, 12, 13, 8, 0, tzinfo=timezone.utc)
    sample_acc = UtilitySupplyAccountRecord(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=building.id,
        provider_code="gr_dei_common",
        polling_interval_hours=24,
        last_checked_at=t0,
    )
    jitter_s = compute_account_jitter_seconds(sample_acc.public_uuid, last_checked_at=t0, max_jitter_minutes=60)
    assert 0 <= jitter_s <= 3600
    assert compute_account_jitter_seconds(sample_acc.public_uuid, last_checked_at=t0, max_jitter_minutes=60) == jitter_s

    just_before = t0 + timedelta(hours=24, seconds=jitter_s - 1) if jitter_s > 0 else t0 + timedelta(hours=23, minutes=59)
    exact_due = t0 + timedelta(hours=24, seconds=jitter_s)
    assert is_supply_account_due(sample_acc, now=just_before, jitter_seconds=jitter_s) is False
    assert is_supply_account_due(sample_acc, now=exact_due, jitter_seconds=jitter_s) is True

    # Setup 3 accounts in DB:
    # 1) Never checked -> DUE
    # 2) Checked 10h ago (interval 24h) -> NOT DUE
    # 3) Disabled -> IGNORED
    pdf_bytes = _build_dei_pdf(amount="67.20")
    scripted = _ScriptedConnector(
        handler=lambda _cfg, _last: ConnectorResult(
            status="ok",
            external_bill_id="SCHED-BILL-1",
            attachments=(ConnectorAttachment(filename="sched.pdf", content=pdf_bytes),),
        )
    )
    reg = BillConnectorRegistry()
    reg.register(scripted)

    svc, crypto, _ = _make_harness(db_session, tmp_path, registry=reg, now=t0)
    due_acc = svc.create_supply_account(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=building.id,
        provider_code="gr_dei_common",
        config={"contract_number": "111122223333"},
        polling_interval_hours=24,
    )
    recent_acc = svc.create_supply_account(
        organization_id=default_org.id,
        scope_type="apartment",
        scope_id=apt.id,
        provider_code="gr_dei_common",
        config={"contract_number": "444455556666"},
        polling_interval_hours=24,
    )
    svc.create_supply_account(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=building.id,
        provider_code="gr_dei_common",
        config={"contract_number": "777788889999"},
        polling_enabled=False,
    )
    # Mark recent_acc as checked 10 hours before eval_now
    eval_now = t0 + timedelta(hours=12)
    ing_repo = SQLAlchemyIngestionRepository(db_session)
    from dataclasses import replace

    ing_repo.update_supply_account(
        replace(recent_acc.account, last_checked_at=t0 + timedelta(hours=2)),
        organization_id=default_org.id,
    )
    db_session.commit()

    session_factory = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    collected_notifs: list[SupplyAccountNotification] = []
    report = run_due_connector_polls(
        session_factory,
        now=eval_now,
        crypto_service=crypto,
        connector_registry=reg,
        ocr_provider=DisabledOcrProvider(),
        data_dir=tmp_path,
        jitter_fn=lambda _acc: 300,
        notify_callback=collected_notifs.append,
    )

    assert report.organizations_scanned >= 1
    assert report.accounts_evaluated == 2  # only polling_enabled=True accounts
    assert report.due_accounts_polled == 1
    assert report.skipped_not_due == 1
    assert report.ingested_jobs_count == 1
    assert report.error_count == 0
    assert len(collected_notifs) == 1
    assert collected_notifs[0].account_uuid == due_acc.account.public_uuid

    # Re-running 1 hour later must skip both because due_acc was updated to last_checked_at=eval_now
    report_2 = run_due_connector_polls(
        session_factory,
        now=eval_now + timedelta(hours=1),
        crypto_service=crypto,
        connector_registry=reg,
        ocr_provider=DisabledOcrProvider(),
        data_dir=tmp_path,
        jitter_fn=lambda _acc: 300,
    )
    assert report_2.due_accounts_polled == 0
    assert report_2.skipped_not_due == 2

    # Advancing 24h + 300s jitter makes due_acc mature again
    report_3 = run_due_connector_polls(
        session_factory,
        now=eval_now + timedelta(hours=24, seconds=300),
        crypto_service=crypto,
        connector_registry=reg,
        ocr_provider=DisabledOcrProvider(),
        data_dir=tmp_path,
        jitter_fn=lambda _acc: 300,
    )
    assert report_3.due_accounts_polled == 2
