"""Unit, Silo security, Zero Dead UI, schema, and AST purity tests for SettingsPresenter & schemas."""

from __future__ import annotations

import ast
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.domain.building import ApartmentRecord, BuildingRecord, LeaseRecord, UnitOwnerRecord
from app.domain.iam import IamOrganizationRecord, IamUserRecord, IamUserRoleRecord
from app.iam.crypto import FieldCryptoService
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters import (
    SettingsContextViewModel,
    SettingsPresenter,
)
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.schemas import (
    GrantGracePeriodRequest,
    IamMagicLinkIssueRequest,
    IamRoleGrantRequest,
    IamUserCreateRequest,
    SettingsPasswordChangeRequest,
    SettingsProfileUpdateRequest,
    TemplatePreviewRequest,
    TemplateUpdateRequest,
    TotpConfirmRequest,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
SETTINGS_PRESENTER_PATH = ROOT_DIR / "app" / "presenters" / "settings_presenter.py"
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette", "app.db", "app.database")


def test_settings_presenter_has_no_forbidden_imports() -> None:
    """settings_presenter.py must remain free of SQLAlchemy, FastAPI, and DB imports."""
    tree = ast.parse(SETTINGS_PRESENTER_PATH.read_text(encoding="utf-8"), filename=str(SETTINGS_PRESENTER_PATH))
    for node in ast.walk(tree):
        modules: list[str] = []
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules = [node.module]
        for mod in modules:
            for forbidden in FORBIDDEN_PREFIXES:
                assert not (mod == forbidden or mod.startswith(f"{forbidden}.")), (
                    f"settings_presenter.py imports forbidden module '{mod}'"
                )


def _crypto() -> FieldCryptoService:
    return FieldCryptoService(master_keys=["test-master-key-settings-presenter-v2-32bytes"])


def _setup(
    db_session: Session,
    *,
    deployment_mode: str = "self_hosted",
    subscription_status: str = "active",
    is_platform_admin: bool = False,
):
    iam_repo = SQLAlchemyIAMRepository(db_session)
    building_repo = SQLAlchemyBuildingRepository(db_session)
    policy_engine = SiloPolicyEngine(iam_repo, building_repo)
    crypto = _crypto()
    presenter = SettingsPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        policy_engine=policy_engine,
        crypto_service=crypto,
        deployment_mode=deployment_mode,
    )
    org = iam_repo.create_organization(
        IamOrganizationRecord(name="Settings Org", subscription_status=subscription_status)
    )
    assert org.id is not None
    user = iam_repo.create_user(
        IamUserRecord(
            email=f"user-{uuid.uuid4().hex[:6]}@example.com",
            phone_e164="+306912345678",
            ui_language="el",
            reporting_currency="EUR",
            locale_country_code="GR",
            tax_residence_country="GR",
            preferred_messaging="viber",
            font_scale_pct=120,
            theme_mode="dark",
            ui_preferences_json={"accent_preset": "custom", "accent_custom_hex": "#112233"},
            totp_secret_enc="encrypted-totp-placeholder",
            is_platform_admin=is_platform_admin,
        )
    )
    assert user.id is not None
    return iam_repo, building_repo, crypto, presenter, org, user


def _actor(org: IamOrganizationRecord, user: IamUserRecord, active_role: str) -> ActorContext:
    return ActorContext(
        organization_uuid=org.public_uuid,
        user_uuid=user.public_uuid,
        active_role=active_role,
        is_magic_link=False,
    )


def test_settings_presenter_empty_db_no_building(db_session: Session) -> None:
    """SettingsPresenter works with zero buildings and building_uuid=None."""
    iam_repo, _, _, presenter, org, user = _setup(db_session, is_platform_admin=True)
    assert org.id is not None and user.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org.id,
            user_id=user.id,
            scope_type="organization",
            role="org_admin",
        )
    )

    vm = presenter.present(_actor(org, user, "org_admin"), building_uuid=None)
    assert isinstance(vm, SettingsContextViewModel)
    assert vm.organization_uuid == org.public_uuid
    assert vm.user_uuid == user.public_uuid
    assert vm.building_uuid is None
    assert vm.totp_enabled is True
    assert vm.profile.preferred_messaging == "viber"
    assert vm.profile.is_platform_admin is True
    assert vm.accessibility.theme_mode == "dark"
    assert vm.accessibility.font_scale_pct == 120
    assert vm.accessibility.accent_preset == "custom"
    assert vm.accessibility.accent_custom_hex == "#112233"
    assert vm.capabilities.can_edit_notice_template is True
    assert vm.capabilities.can_edit_receipt_template is True
    assert vm.capabilities.is_dual_role_template_editor is True
    assert vm.capabilities.can_manage_org_users is True
    assert vm.capabilities.can_manage_delegations is True
    assert vm.capabilities.can_manage_magic_links is True
    assert vm.capabilities.can_grant_grace_period is True
    assert vm.capabilities.can_manage_platform_orgs is True
    assert vm.iban_summaries == ()
    assert len(vm.placeholder_catalog) > 10
    assert vm.deployment_mode == "self_hosted"
    assert vm.subscription_status is None


def test_settings_presenter_dual_role_vs_single_role_capabilities(db_session: Session) -> None:
    """Dual-Role sees both template editors; single-role sees only its Silo template."""
    iam_repo, building_repo, _, presenter, org, user = _setup(db_session)
    assert org.id is not None and user.id is not None
    bld = building_repo.create_building(BuildingRecord(organization_id=org.id, name="Bld A", country_code="GR"))
    assert bld.id is not None
    apt = building_repo.create_apartment(
        ApartmentRecord(organization_id=org.id, building_id=bld.id, name="A1")
    )
    assert apt.id is not None

    # Single building_admin
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org.id,
            user_id=user.id,
            scope_type="building",
            scope_id=bld.id,
            role="building_admin",
        )
    )
    vm_ba = presenter.present(_actor(org, user, "building_admin"), building_uuid=bld.public_uuid)
    assert vm_ba.capabilities.can_edit_notice_template is True
    assert vm_ba.capabilities.can_edit_receipt_template is False
    assert vm_ba.capabilities.is_dual_role_template_editor is False
    assert vm_ba.capabilities.can_manage_org_users is False
    assert vm_ba.capabilities.can_manage_delegations is True
    assert vm_ba.capabilities.can_manage_magic_links is True
    assert vm_ba.capabilities.can_grant_grace_period is False
    assert vm_ba.capabilities.can_manage_platform_orgs is False

    # Add unit_owner -> Dual-Role (with UnitOwnerRecord linked to user_id)
    building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org.id,
            apartment_id=apt.id,
            user_id=user.id,
            owner_name="Dual Owner",
            ownership_share_pct=Decimal("100.00"),
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org.id,
            user_id=user.id,
            scope_type="unit",
            scope_id=apt.id,
            role="unit_owner",
        )
    )
    vm_dual = presenter.present(ActorContext(
        user_uuid=user.public_uuid, organization_uuid=org.public_uuid,
        active_roles=("building_admin", "unit_owner"),
    ), building_uuid=bld.public_uuid)
    assert vm_dual.capabilities.can_edit_notice_template is True
    assert vm_dual.capabilities.can_edit_receipt_template is True
    assert vm_dual.capabilities.is_dual_role_template_editor is True


def test_settings_presenter_silo_filtered_iban_summaries(db_session: Session) -> None:
    """Building IBAN and owner payout IBANs are strictly Silo-filtered and always masked."""
    iam_repo, building_repo, crypto, presenter, org, owner_user = _setup(db_session)
    assert org.id is not None and owner_user.id is not None

    bld_iban = "GR1601101250000000012300695"
    owner1_iban = "GR9608100010000001234567890"
    owner2_iban = "GR1201400000000009998887776"

    bld = building_repo.create_building(
        BuildingRecord(
            organization_id=org.id,
            name="Eudoxou 26",
            country_code="GR",
            iban_encrypted=crypto.encrypt_iban(bld_iban),
            iban_hmac=crypto.compute_iban_hmac(bld_iban),
        )
    )
    assert bld.id is not None
    apt1 = building_repo.create_apartment(ApartmentRecord(organization_id=org.id, building_id=bld.id, name="A1"))
    apt2 = building_repo.create_apartment(ApartmentRecord(organization_id=org.id, building_id=bld.id, name="A2"))
    assert apt1.id is not None and apt2.id is not None

    building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org.id,
            apartment_id=apt1.id,
            user_id=owner_user.id,
            owner_name="Owner One",
            ownership_share_pct=Decimal("100.00"),
            payout_iban_encrypted=crypto.encrypt_iban(owner1_iban),
            payout_iban_hmac=crypto.compute_iban_hmac(owner1_iban),
        )
    )
    building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org.id,
            apartment_id=apt2.id,
            owner_name="Owner Two",
            ownership_share_pct=Decimal("100.00"),
            payout_iban_encrypted=crypto.encrypt_iban(owner2_iban),
            payout_iban_hmac=crypto.compute_iban_hmac(owner2_iban),
        )
    )

    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org.id,
            user_id=owner_user.id,
            scope_type="unit",
            scope_id=apt1.id,
            role="unit_owner",
        )
    )
    vm_owner = presenter.present(_actor(org, owner_user, "unit_owner"))
    assert len(vm_owner.iban_summaries) == 2
    by_scope = {item.scope_type: item for item in vm_owner.iban_summaries}
    assert set(by_scope) == {"building", "owner"}
    assert by_scope["building"].iban_masked.endswith("0695")
    assert bld_iban not in by_scope["building"].iban_masked
    assert "Owner One" in by_scope["owner"].label
    assert by_scope["owner"].iban_masked.endswith("7890")
    assert owner1_iban not in by_scope["owner"].iban_masked
    assert all("Owner Two" not in item.label for item in vm_owner.iban_summaries)

    # Tenant sees zero IBANs
    tenant_user = iam_repo.create_user(IamUserRecord(email="tenant@example.com"))
    assert tenant_user.id is not None
    lease = building_repo.create_lease(
        LeaseRecord(
            organization_id=org.id,
            apartment_id=apt1.id,
            tenant_name="Tenant",
            start_date=datetime(2026, 1, 1, tzinfo=timezone.utc).date(),
            monthly_rent=Decimal("500.00"),
        )
    )
    assert lease.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org.id,
            user_id=tenant_user.id,
            scope_type="lease",
            scope_id=lease.id,
            role="tenant",
        )
    )
    vm_tenant = presenter.present(_actor(org, tenant_user, "tenant"))
    assert vm_tenant.iban_summaries == ()
    assert vm_tenant.capabilities.can_edit_notice_template is False
    assert vm_tenant.capabilities.can_edit_receipt_template is False
    assert vm_tenant.capabilities.can_manage_delegations is False
    assert vm_tenant.capabilities.can_manage_platform_orgs is False


def test_settings_presenter_saas_subscription_and_guards(db_session: Session) -> None:
    """SaaS mode exposes effective subscription_status; magic links & cross-org buildings get 404."""
    iam_repo, building_repo, _, presenter, org, user = _setup(
        db_session, deployment_mode="saas", subscription_status="expired"
    )
    assert org.id is not None and user.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org.id,
            user_id=user.id,
            scope_type="organization",
            role="org_admin",
        )
    )

    vm = presenter.present(_actor(org, user, "org_admin"))
    assert vm.deployment_mode == "saas"
    assert vm.subscription_status == "expired"

    with pytest.raises(SiloAccessDeniedError):
        presenter.present(
            ActorContext(
                organization_uuid=org.public_uuid,
                user_uuid=None,
                active_role="magic_link",
                is_magic_link=True,
            )
        )

    other_org = iam_repo.create_organization(IamOrganizationRecord(name="Other Org"))
    assert other_org.id is not None
    other_bld = building_repo.create_building(
        BuildingRecord(organization_id=other_org.id, name="Other Bld", country_code="GR")
    )
    with pytest.raises(SiloAccessDeniedError):
        presenter.present(_actor(org, user, "org_admin"), building_uuid=other_bld.public_uuid)


def test_settings_schemas_strict_extra_forbid_and_validation() -> None:
    """All Pydantic v2 settings/IAM schemas forbid extra fields and enforce bounds."""
    with pytest.raises(ValidationError):
        SettingsProfileUpdateRequest(ui_language="en", unknown_field="x")  # type: ignore[call-arg]

    with pytest.raises(ValidationError):
        SettingsPasswordChangeRequest(current_password="old", new_password="short")

    with pytest.raises(ValidationError):
        TotpConfirmRequest(secret_b32="short", totp_code="123456")

    with pytest.raises(ValidationError):
        TemplateUpdateRequest(scope_type="invalid_scope")  # type: ignore[arg-type]

    req = TemplatePreviewRequest(lang="el", combined_mode=True, fmt="pdf")
    assert req.combined_mode is True

    with pytest.raises(ValidationError):
        IamUserCreateRequest(email="a@b.com", invite_ttl_days=0)

    with pytest.raises(ValidationError):
        IamRoleGrantRequest(
            user_uuid=str(uuid.uuid4()),
            role="building_admin",
            scope_type="building",
            organization_id=1,  # type: ignore[call-arg]
        )

    with pytest.raises(ValidationError):
        IamMagicLinkIssueRequest(scope_type="organization", scope_uuid=str(uuid.uuid4()))  # type: ignore[arg-type]

    grace = GrantGracePeriodRequest(days=14, reason="Bank wire pending")
    assert grace.days == 14
