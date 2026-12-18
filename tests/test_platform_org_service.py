"""Unit tests for the pure platform organization service."""

from __future__ import annotations

import ast
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.domain.building import BuildingRecord
from app.domain.iam import (
    IamOrganizationRecord,
    IamSessionRecord,
    IamUserRecord,
    IamUserRoleRecord,
)
from app.iam._auth_helpers import (
    TEST_ARGON2_MEMORY_COST,
    TEST_ARGON2_PARALLELISM,
    TEST_ARGON2_TIME_COST,
    Argon2PasswordService,
)
from app.iam.crypto import FieldCryptoService
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository
from app.services._platform_org_helpers import (
    PlatformOrgConflictError,
    PlatformOrgNotFoundError,
    PlatformOrgStepUpRequiredError,
    PlatformOrgValidationError,
)
from app.services.platform_org_service import PlatformOrgService

PROJECT_ROOT = Path(__file__).resolve().parents[1]
HELPERS_PATH = PROJECT_ROOT / "app" / "services" / "_platform_org_helpers.py"
SERVICE_PATH = PROJECT_ROOT / "app" / "services" / "platform_org_service.py"
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette")
FIXED_NOW = datetime(2026, 12, 15, 20, 0, tzinfo=timezone.utc)


def _passwords() -> Argon2PasswordService:
    return Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )


def _seed(db_session: Session) -> dict[str, object]:
    iam_repo = SQLAlchemyIAMRepository(db_session)
    building_repo = SQLAlchemyBuildingRepository(db_session)
    passwords = _passwords()
    platform_admin = iam_repo.create_user(
        IamUserRecord(
            email="platform@test.local",
            password_hash=passwords.hash_password("StrongPass123!"),
            is_active=True,
            is_platform_admin=True,
        )
    )
    regular = iam_repo.create_user(IamUserRecord(email="regular@test.local", is_active=True))
    org = iam_repo.create_organization(IamOrganizationRecord(name="Primary"))
    assert org.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org.id,
            user_id=platform_admin.id,
            scope_type="organization",
            role="org_admin",
        )
    )
    building_repo.create_building(
        BuildingRecord(organization_id=org.id, name="Building", address="Main 1")
    )
    service = PlatformOrgService(
        iam_repo,
        building_repo,
        crypto_service=FieldCryptoService("a" * 32),
        password_service=passwords,
        deployment_mode="self_hosted",
        now_fn=lambda: FIXED_NOW,
    )
    return {
        "iam_repo": iam_repo,
        "building_repo": building_repo,
        "service": service,
        "platform_admin": platform_admin,
        "regular": regular,
        "org": org,
    }


def test_platform_org_service_ast_purity_and_line_limits() -> None:
    for path in (HELPERS_PATH, SERVICE_PATH):
        source = path.read_text(encoding="utf-8")
        assert len(source.splitlines()) < 450
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(FORBIDDEN_PREFIXES)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(FORBIDDEN_PREFIXES)


def test_create_list_and_update_platform_org(db_session: Session) -> None:
    world = _seed(db_session)
    service: PlatformOrgService = world["service"]  # type: ignore[assignment]
    iam_repo: SQLAlchemyIAMRepository = world["iam_repo"]  # type: ignore[assignment]
    platform_admin: IamUserRecord = world["platform_admin"]  # type: ignore[assignment]
    regular: IamUserRecord = world["regular"]  # type: ignore[assignment]

    with pytest.raises(PlatformOrgNotFoundError):
        service.list_organizations(regular)

    created = service.create_organization(
        platform_admin,
        name="Created",
        initial_admin_email="new-admin@test.local",
        grant_self_org_admin=True,
    )
    assert created.initial_admin.is_active is False
    assert created.invite_link is not None
    assert created.self_admin_granted is True
    assert iam_repo.count_users_for_organization(created.organization.id) == 2

    existing = service.create_organization(
        platform_admin,
        name="Existing",
        initial_admin_email=regular.email,
        grant_self_org_admin=False,
    )
    assert existing.invite_link is None
    assert existing.self_admin_granted is False

    views = service.list_organizations(platform_admin)
    created_view = next(v for v in views if v.organization_uuid == created.organization.public_uuid)
    assert created_view.user_count == 2
    assert created_view.building_count == 0

    updated = service.update_organization(
        platform_admin,
        created.organization.public_uuid,
        name="Renamed",
        subscription_status="suspended",
        max_buildings=99,
    )
    assert updated.name == "Renamed"
    assert updated.subscription_status == "active"
    assert updated.max_buildings is None


def test_delete_exact_name_step_up_and_active_session_guard(db_session: Session) -> None:
    world = _seed(db_session)
    service: PlatformOrgService = world["service"]  # type: ignore[assignment]
    iam_repo: SQLAlchemyIAMRepository = world["iam_repo"]  # type: ignore[assignment]
    platform_admin: IamUserRecord = world["platform_admin"]  # type: ignore[assignment]

    target = iam_repo.create_organization(IamOrganizationRecord(name="Target"))
    assert target.id is not None
    with pytest.raises(PlatformOrgValidationError):
        service.delete_organization(
            platform_admin,
            target.public_uuid,
            confirm_name="target",
            current_password="StrongPass123!",
        )

    iam_repo.create_session(
        IamSessionRecord(
            token_hash="x" * 64,
            organization_id=target.id,
            user_id=platform_admin.id,
            active_role="org_admin",
            expires_at=FIXED_NOW.replace(year=FIXED_NOW.year + 1),
        )
    )
    with pytest.raises(PlatformOrgConflictError):
        service.delete_organization(
            platform_admin,
            target.public_uuid,
            confirm_name="Target",
            current_password="StrongPass123!",
        )

    iam_repo.revoke_all_sessions_for_user(platform_admin.id, organization_id=target.id, revoked_at=FIXED_NOW)
    deleted = service.delete_organization(
        platform_admin,
        target.public_uuid,
        confirm_name="Target",
        current_password="StrongPass123!",
    )
    assert deleted.organization.is_active is False


def test_reactivate_requires_authorization_step_up_and_audits(db_session: Session) -> None:
    world = _seed(db_session)
    service: PlatformOrgService = world["service"]  # type: ignore[assignment]
    iam_repo: SQLAlchemyIAMRepository = world["iam_repo"]  # type: ignore[assignment]
    platform_admin: IamUserRecord = world["platform_admin"]  # type: ignore[assignment]
    regular: IamUserRecord = world["regular"]  # type: ignore[assignment]
    target = iam_repo.create_organization(IamOrganizationRecord(name="Dormant"))
    assert target.id is not None
    target = iam_repo.update_organization(replace(target, is_active=False))
    assert target is not None

    with pytest.raises(PlatformOrgNotFoundError):
        service.reactivate_organization(regular, target.public_uuid, current_password="StrongPass123!")

    with pytest.raises(PlatformOrgConflictError):
        service.reactivate_organization(
            platform_admin,
            world["org"].public_uuid,
            current_password="StrongPass123!",
        )

    with pytest.raises(PlatformOrgStepUpRequiredError):
        service.reactivate_organization(
            platform_admin,
            target.public_uuid,
            current_password="wrong-password",
        )

    result = service.reactivate_organization(
        platform_admin,
        target.public_uuid,
        current_password="StrongPass123!",
        ip_address="192.0.2.10",
    )
    assert result.organization.is_active is True
    logs = iam_repo.list_audit_logs(target.id, action="platform_org_reactivated")
    assert len(logs) == 1
    assert logs[0].old_value_json == {"is_active": False}
    assert logs[0].new_value_json == {"is_active": True}


def test_grant_self_admin_and_audit(db_session: Session) -> None:
    world = _seed(db_session)
    service: PlatformOrgService = world["service"]  # type: ignore[assignment]
    iam_repo: SQLAlchemyIAMRepository = world["iam_repo"]  # type: ignore[assignment]
    platform_admin: IamUserRecord = world["platform_admin"]  # type: ignore[assignment]
    target = iam_repo.create_organization(IamOrganizationRecord(name="Recovery"))
    assert target.id is not None

    result = service.grant_self_admin(platform_admin, target.public_uuid)
    assert result.role.role == "org_admin"
    assert result.role.scope_type == "organization"
    logs = iam_repo.list_audit_logs(target.id, action="platform_admin_self_granted_org_admin")
    assert len(logs) == 1
