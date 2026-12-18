"""Unit, 3-Silo RBAC, GDPR, Invite/Magic-Link lifecycle, and AST purity tests for ``IamAdminService``."""

from __future__ import annotations

import ast
import hashlib
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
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
from app.iam.interfaces import ActorContext, InvalidTokenError, SiloAccessDeniedError
from app.iam.magic_links import MagicLinkService
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository
from app.services import (
    IamAdminConflictError,
    IamAdminService,
    IamAdminValidationError,
    OnboardingService,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
HELPERS_PATH = PROJECT_ROOT / "app" / "services" / "_iam_admin_helpers.py"
SCOPES_PATH = PROJECT_ROOT / "app" / "services" / "_iam_admin_scopes.py"
LINKS_PATH = PROJECT_ROOT / "app" / "services" / "_iam_admin_links.py"
SERVICE_PATH = PROJECT_ROOT / "app" / "services" / "iam_admin_service.py"
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette")
FIXED_NOW = datetime(2026, 12, 14, 19, 0, tzinfo=timezone.utc)


def _passwords() -> Argon2PasswordService:
    return Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )


def _seed_iam_world(db_session: Session) -> dict:
    iam_repo = SQLAlchemyIAMRepository(db_session)
    b_repo = SQLAlchemyBuildingRepository(db_session)
    pw_hash = _passwords().hash_password("StrongPass123!")

    org1 = iam_repo.create_organization(IamOrganizationRecord(name="Org Alpha"))
    org2 = iam_repo.create_organization(IamOrganizationRecord(name="Org Beta"))
    assert org1.id is not None and org2.id is not None

    org_admin = iam_repo.create_user(IamUserRecord(email="orgadmin@alpha.test", password_hash=pw_hash))
    bld_admin = iam_repo.create_user(IamUserRecord(email="bldadmin@alpha.test", password_hash=pw_hash))
    owner1 = iam_repo.create_user(IamUserRecord(email="owner1@alpha.test", password_hash=pw_hash))
    owner2 = iam_repo.create_user(IamUserRecord(email="owner2@alpha.test", password_hash=pw_hash))
    bare_owner = iam_repo.create_user(IamUserRecord(email="bare@alpha.test", password_hash=pw_hash))
    staff = iam_repo.create_user(IamUserRecord(email="staff@alpha.test", password_hash=pw_hash))
    beta_user = iam_repo.create_user(IamUserRecord(email="user@beta.test", password_hash=pw_hash))
    assert all(u.id is not None for u in (org_admin, bld_admin, owner1, owner2, bare_owner, staff, beta_user))

    bld1 = b_repo.create_building(BuildingRecord(organization_id=org1.id, name="Κτήριο Α", address="Οδός Α 1"))
    bld2 = b_repo.create_building(BuildingRecord(organization_id=org1.id, name="Κτήριο Β", address="Οδός Β 2"))
    assert bld1.id is not None and bld2.id is not None

    apt1 = b_repo.create_apartment(
        ApartmentRecord(organization_id=org1.id, building_id=bld1.id, name="Α1")
    )
    apt2 = b_repo.create_apartment(
        ApartmentRecord(organization_id=org1.id, building_id=bld1.id, name="Α2")
    )
    apt3 = b_repo.create_apartment(
        ApartmentRecord(organization_id=org1.id, building_id=bld2.id, name="Β1")
    )
    assert apt1.id is not None and apt2.id is not None and apt3.id is not None

    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1.id, apartment_id=apt1.id, user_id=owner1.id,
            owner_name="Owner One", ownership_share_pct=Decimal("100.00"), ownership_type="full_ownership",
        )
    )
    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1.id, apartment_id=apt2.id, user_id=owner2.id,
            owner_name="Owner Two", ownership_share_pct=Decimal("100.00"), ownership_type="full_ownership",
        )
    )
    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1.id, apartment_id=apt3.id, user_id=bare_owner.id,
            owner_name="Bare Owner", ownership_share_pct=Decimal("100.00"), ownership_type="bare_ownership",
        )
    )

    lease1 = b_repo.create_lease(
        LeaseRecord(organization_id=org1.id, apartment_id=apt1.id, tenant_name="Tenant One", start_date=date(2026, 1, 1), monthly_rent=Decimal("600"))
    )
    lease2 = b_repo.create_lease(
        LeaseRecord(organization_id=org1.id, apartment_id=apt2.id, tenant_name="Tenant Two", start_date=date(2026, 1, 1), monthly_rent=Decimal("700"))
    )

    iam_repo.grant_user_role(IamUserRoleRecord(organization_id=org1.id, user_id=org_admin.id, scope_type="organization", role="org_admin"))
    iam_repo.grant_user_role(IamUserRoleRecord(organization_id=org1.id, user_id=bld_admin.id, scope_type="building", scope_id=bld1.id, role="building_admin"))
    iam_repo.grant_user_role(IamUserRoleRecord(organization_id=org1.id, user_id=owner1.id, scope_type="unit", scope_id=apt1.id, role="unit_owner"))
    iam_repo.grant_user_role(IamUserRoleRecord(organization_id=org1.id, user_id=owner2.id, scope_type="unit", scope_id=apt2.id, role="unit_owner"))
    iam_repo.grant_user_role(IamUserRoleRecord(organization_id=org1.id, user_id=bare_owner.id, scope_type="unit", scope_id=apt3.id, role="unit_owner"))
    iam_repo.grant_user_role(IamUserRoleRecord(organization_id=org1.id, user_id=staff.id, scope_type="building", scope_id=bld1.id, role="field_staff"))
    iam_repo.grant_user_role(IamUserRoleRecord(organization_id=org2.id, user_id=beta_user.id, scope_type="organization", role="org_admin"))

    svc = IamAdminService.for_testing(iam_repo, b_repo, now_fn=lambda: FIXED_NOW)
    return {
        "iam_repo": iam_repo,
        "b_repo": b_repo,
        "svc": svc,
        "org1": org1,
        "org2": org2,
        "org_admin": org_admin,
        "bld_admin": bld_admin,
        "owner1": owner1,
        "owner2": owner2,
        "bare_owner": bare_owner,
        "staff": staff,
        "beta_user": beta_user,
        "bld1": bld1,
        "bld2": bld2,
        "apt1": apt1,
        "apt2": apt2,
        "apt3": apt3,
        "lease1": lease1,
        "lease2": lease2,
        "actor_org_admin": ActorContext(user_uuid=org_admin.public_uuid, organization_uuid=org1.public_uuid, active_role="org_admin"),
        "actor_bld_admin": ActorContext(user_uuid=bld_admin.public_uuid, organization_uuid=org1.public_uuid, active_role="building_admin"),
        "actor_owner1": ActorContext(user_uuid=owner1.public_uuid, organization_uuid=org1.public_uuid, active_role="unit_owner"),
        "actor_bare": ActorContext(user_uuid=bare_owner.public_uuid, organization_uuid=org1.public_uuid, active_role="unit_owner"),
    }


def test_iam_admin_service_ast_purity_and_line_limits() -> None:
    for path in (HELPERS_PATH, SCOPES_PATH, LINKS_PATH, SERVICE_PATH):
        source = path.read_text(encoding="utf-8")
        assert len(source.splitlines()) < 450
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(FORBIDDEN_PREFIXES)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(FORBIDDEN_PREFIXES)


def test_create_user_with_password_and_invite_to_claim_lifecycle(db_session: Session) -> None:
    w = _seed_iam_world(db_session)
    svc: IamAdminService = w["svc"]
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    actor = w["actor_org_admin"]

    # Non-org_admin cannot list or create users
    with pytest.raises(SiloAccessDeniedError):
        svc.list_organization_users(w["actor_bld_admin"])
    with pytest.raises(SiloAccessDeniedError):
        svc.create_user(w["actor_owner1"], email="x@alpha.test", password="Password123!", role="tenant")

    # Create password-backed user
    direct = svc.create_user(
        actor,
        email="DirectUser@Alpha.Test",
        password="DirectUserPass1!",
        role="accountant",
        scope_type="building",
        scope_uuid=w["bld1"].public_uuid,
        is_read_only=False,  # accountant forces is_read_only=True
        phone_e164="+30 691 111 2222",
    )
    assert direct.invite_link is None
    assert direct.user.email == "directuser@alpha.test"
    assert direct.user.is_active is True
    assert direct.user.has_password is True
    assert direct.user.phone_e164 == "+306911112222"
    assert len(direct.user.roles) == 1
    assert direct.user.roles[0].is_read_only is True

    # Duplicate email rejected
    with pytest.raises(IamAdminConflictError):
        svc.create_user(actor, email="directuser@alpha.test", password="OtherPassword1!", role="field_staff")

    # Create invited user (no password -> inactive + 7-day invite_claim magic link)
    invited = svc.create_user(
        actor,
        email="invited@alpha.test",
        role="field_staff",
        scope_type="building",
        scope_uuid=w["bld1"].public_uuid,
        ip_address="192.0.2.5",
    )
    assert invited.invite_link is not None
    assert invited.invite_link.is_invite_claim is True
    assert invited.invite_link.magic_link_url == f"/claim?token={invited.invite_link.raw_token}"
    assert invited.invite_link.expires_at == FIXED_NOW + timedelta(days=7)
    assert invited.user.is_active is False
    assert invited.user.has_password is False
    assert len(invited.user.active_magic_links) == 1
    # Metadata view never carries raw_token or token_hash
    assert not hasattr(invited.user.active_magic_links[0], "raw_token")
    assert not hasattr(invited.user.active_magic_links[0], "token_hash")

    pending_org_admin = svc.create_user(
        actor,
        email="pending-admin@alpha.test",
        role="org_admin",
        scope_type="organization",
    )
    assert pending_org_admin.invite_link is not None
    assert pending_org_admin.user.is_active is False

    default_listed = svc.list_organization_users(actor)
    default_emails = {u.email for u in default_listed}
    assert "pending-admin@alpha.test" in default_emails
    assert "invited@alpha.test" not in default_emails

    all_listed = svc.list_organization_users(actor, include_inactive=True)
    all_emails = {u.email for u in all_listed}
    assert "pending-admin@alpha.test" in all_emails
    assert "invited@alpha.test" in all_emails

    assert w["org1"].id is not None
    iam_repo.revoke_magic_link(
        pending_org_admin.invite_link.magic_link_uuid,
        organization_id=w["org1"].id,
        revoked_at=FIXED_NOW,
    )
    revoked_emails = {u.email for u in svc.list_organization_users(actor)}
    assert "pending-admin@alpha.test" not in revoked_emails

    # Rotate invite link revokes first invite and returns a fresh claim URL
    rotated = svc.rotate_user_invite(actor, invited.user.user_uuid)
    assert rotated.revoked_previous_uuid == invited.invite_link.magic_link_uuid
    assert rotated.raw_token != invited.invite_link.raw_token

    # Claiming the new invite works via OnboardingService
    onboarding = OnboardingService.for_testing(iam_repo, w["b_repo"], now_fn=lambda: FIXED_NOW + timedelta(minutes=5))
    claimed = onboarding.claim_invite(rotated.raw_token, "ClaimedPass#2026")
    assert claimed.user.is_active is True
    assert claimed.preferred_role == "field_staff"

    # Once claimed, invite rotation is rejected
    with pytest.raises(IamAdminConflictError):
        svc.rotate_user_invite(actor, invited.user.user_uuid)

    # List users includes all org1 members (and never org2 beta_user)
    listed = svc.list_organization_users(actor, include_inactive=True)
    listed_emails = {u.email for u in listed}
    assert "directuser@alpha.test" in listed_emails
    assert "invited@alpha.test" in listed_emails
    assert "user@beta.test" not in listed_emails


def test_set_user_active_last_org_admin_guard_and_gdpr_anonymization(db_session: Session) -> None:
    w = _seed_iam_world(db_session)
    svc: IamAdminService = w["svc"]
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    actor = w["actor_org_admin"]
    org1 = w["org1"]
    org_admin = w["org_admin"]
    staff = w["staff"]
    assert org1.id is not None and org_admin.id is not None and staff.id is not None

    # Cannot deactivate or anonymize the last active org_admin
    with pytest.raises(IamAdminConflictError):
        svc.set_user_active(actor, org_admin.public_uuid, is_active=False)
    with pytest.raises(IamAdminConflictError):
        svc.anonymize_user_gdpr(actor, org_admin.public_uuid)

    # Seed session & magic link for staff user, then deactivate
    sess = iam_repo.create_session(
        IamSessionRecord(
            token_hash=hashlib.sha256(b"staff-sess").hexdigest(),
            organization_id=org1.id, user_id=staff.id,
            active_role="field_staff", expires_at=FIXED_NOW + timedelta(hours=8),
        )
    )
    ml = svc.issue_magic_link(
        actor, scope_type="building", scope_uuid=w["bld1"].public_uuid,
        role="field_staff", user_uuid=staff.public_uuid,
    )
    deactivated = svc.set_user_active(actor, staff.public_uuid, is_active=False)
    assert deactivated.is_active is False
    assert iam_repo.get_session_by_uuid(sess.public_uuid).revoked_at is not None
    assert iam_repo.get_magic_link_by_uuid(ml.magic_link_uuid).revoked_at is not None

    # Re-activate and issue fresh link, then GDPR anonymize
    svc.set_user_active(actor, staff.public_uuid, is_active=True)
    iam_repo.create_session(
        IamSessionRecord(
            token_hash=hashlib.sha256(b"staff-sess-2").hexdigest(),
            organization_id=org1.id, user_id=staff.id,
            active_role="field_staff", expires_at=FIXED_NOW + timedelta(hours=8),
        )
    )
    ml2 = svc.issue_magic_link(
        actor, scope_type="building", scope_uuid=w["bld1"].public_uuid,
        role="field_staff", user_uuid=staff.public_uuid,
    )

    anon = svc.anonymize_user_gdpr(actor, staff.public_uuid, ip_address="198.51.100.4")
    assert anon.anonymized_email == f"deleted_{staff.public_uuid}@anonymized.local"
    assert anon.revoked_roles_count >= 1
    assert anon.revoked_sessions_count >= 1
    assert anon.revoked_magic_links_count >= 1

    stored = iam_repo.get_user_by_uuid(staff.public_uuid)
    assert stored is not None
    assert stored.email == anon.anonymized_email
    assert stored.password_hash is None
    assert stored.totp_secret_enc is None
    assert stored.phone_e164 is None
    assert stored.is_active is False
    assert iam_repo.get_magic_link_by_uuid(ml2.magic_link_uuid).revoked_at is not None

    # Audit log persists immutably with zero raw email leakage in new_value_json
    gdpr_logs = iam_repo.list_audit_logs(org1.id, action="user_gdpr_anonymized")
    assert len(gdpr_logs) == 1
    assert "staff@alpha.test" not in str(gdpr_logs[0].old_value_json)
    assert "staff@alpha.test" not in str(gdpr_logs[0].new_value_json)

    # Cannot reactivate or re-anonymize an anonymized user
    with pytest.raises(IamAdminConflictError):
        svc.set_user_active(actor, staff.public_uuid, is_active=True)
    with pytest.raises(IamAdminConflictError):
        svc.anonymize_user_gdpr(actor, staff.public_uuid)


def test_silo_scoped_role_delegation_isolation_and_magic_link_auto_revocation(db_session: Session) -> None:
    w = _seed_iam_world(db_session)
    svc: IamAdminService = w["svc"]
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]

    # building_admin can delegate field_staff/accountant on bld1 and apt1 (inside bld1)
    granted_acc = svc.grant_role(
        w["actor_bld_admin"],
        user_uuid=w["staff"].public_uuid,
        role="accountant",
        scope_type="building",
        scope_uuid=w["bld1"].public_uuid,
        is_read_only=False,  # forced True
    )
    assert granted_acc.role == "accountant"
    assert granted_acc.is_read_only is True

    # building_admin gets 404 on bld2, on non-BUILDING_SILO roles, and on cross-org users
    with pytest.raises(SiloAccessDeniedError):
        svc.grant_role(
            w["actor_bld_admin"], user_uuid=w["staff"].public_uuid,
            role="field_staff", scope_type="building", scope_uuid=w["bld2"].public_uuid,
        )
    with pytest.raises(SiloAccessDeniedError):
        svc.grant_role(
            w["actor_bld_admin"], user_uuid=w["staff"].public_uuid,
            role="unit_owner", scope_type="unit", scope_uuid=w["apt1"].public_uuid,
        )
    with pytest.raises(SiloAccessDeniedError):
        svc.grant_role(
            w["actor_bld_admin"], user_uuid=w["beta_user"].public_uuid,
            role="field_staff", scope_type="building", scope_uuid=w["bld1"].public_uuid,
        )

    # unit_owner (owner1) can delegate property_manager on apt1 and tenant on lease1
    pm_role = svc.grant_role(
        w["actor_owner1"],
        user_uuid=w["staff"].public_uuid,
        role="property_manager",
        scope_type="unit",
        scope_uuid=w["apt1"].public_uuid,
        expires_at=FIXED_NOW + timedelta(days=30),
    )
    assert pm_role.role == "property_manager"
    tenant_role = svc.grant_role(
        w["actor_owner1"],
        user_uuid=w["staff"].public_uuid,
        role="tenant",
        scope_type="lease",
        scope_uuid=w["lease1"].public_uuid,
    )
    assert tenant_role.scope_type == "lease"

    # unit_owner gets 404 on owner2's unit/lease, bare_ownership unit, or building_admin role
    with pytest.raises(SiloAccessDeniedError):
        svc.grant_role(
            w["actor_owner1"], user_uuid=w["staff"].public_uuid,
            role="property_manager", scope_type="unit", scope_uuid=w["apt2"].public_uuid,
        )
    with pytest.raises(SiloAccessDeniedError):
        svc.grant_role(
            w["actor_owner1"], user_uuid=w["staff"].public_uuid,
            role="tenant", scope_type="lease", scope_uuid=w["lease2"].public_uuid,
        )
    with pytest.raises(SiloAccessDeniedError):
        svc.grant_role(
            w["actor_bare"], user_uuid=w["staff"].public_uuid,
            role="property_manager", scope_type="unit", scope_uuid=w["apt3"].public_uuid,
        )
    with pytest.raises(SiloAccessDeniedError):
        svc.grant_role(
            w["actor_owner1"], user_uuid=w["staff"].public_uuid,
            role="building_admin", scope_type="building", scope_uuid=w["bld1"].public_uuid,
        )

    # Issue a lease magic link tied to staff, then revoke tenant_role -> auto-revokes magic link!
    ml = svc.issue_magic_link(
        w["actor_owner1"],
        scope_type="lease",
        scope_uuid=w["lease1"].public_uuid,
        role="tenant",
        user_uuid=w["staff"].public_uuid,
    )
    revoke_res = svc.revoke_role(w["actor_owner1"], tenant_role.role_id, reason="lease_ended")
    assert revoke_res.role.revoked_at is not None
    assert revoke_res.revoked_magic_links_count == 1
    assert iam_repo.get_magic_link_by_uuid(ml.magic_link_uuid).revoked_at is not None

    # Past expires_at rejected
    with pytest.raises(IamAdminValidationError):
        svc.grant_role(
            w["actor_owner1"], user_uuid=w["staff"].public_uuid,
            role="agent", scope_type="unit", scope_uuid=w["apt1"].public_uuid,
            expires_at=FIXED_NOW - timedelta(minutes=1),
        )


def test_magic_link_issue_rotate_revoke_and_silo_filtering(db_session: Session) -> None:
    w = _seed_iam_world(db_session)
    svc: IamAdminService = w["svc"]
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    ml_svc = MagicLinkService(iam_repo)

    # owner1 issues lease magic link for lease1; bld_admin issues building link for bld1
    lease_ml = svc.issue_magic_link(
        w["actor_owner1"],
        scope_type="lease",
        scope_uuid=w["lease1"].public_uuid,
        role="tenant",
        ttl_days=14,
    )
    assert lease_ml.magic_link_url == f"/m/{lease_ml.raw_token}"
    resolved_actor = ml_svc.resolve(lease_ml.raw_token, as_of=FIXED_NOW)
    assert resolved_actor.active_role == "tenant"

    bld_ml = svc.issue_magic_link(
        w["actor_bld_admin"],
        scope_type="building",
        scope_uuid=w["bld1"].public_uuid,
        role="field_staff",
        ttl_days=10,
    )

    # Silo-filtered listing: owner1 sees lease_ml only, bld_admin sees bld_ml only
    owner_links = svc.list_magic_links(w["actor_owner1"])
    assert [m.magic_link_uuid for m in owner_links] == [lease_ml.magic_link_uuid]
    bld_links = svc.list_magic_links(w["actor_bld_admin"])
    assert [m.magic_link_uuid for m in bld_links] == [bld_ml.magic_link_uuid]

    # Cross-silo rotate/revoke returns 404
    with pytest.raises(SiloAccessDeniedError):
        svc.rotate_magic_link(w["actor_owner1"], bld_ml.magic_link_uuid)
    with pytest.raises(SiloAccessDeniedError):
        svc.revoke_magic_link(w["actor_bld_admin"], lease_ml.magic_link_uuid)

    # 1-click rotate revokes old token and creates working new token
    rotated = svc.rotate_magic_link(w["actor_owner1"], lease_ml.magic_link_uuid)
    assert rotated.revoked_previous_uuid == lease_ml.magic_link_uuid
    assert rotated.raw_token != lease_ml.raw_token
    with pytest.raises(InvalidTokenError):
        ml_svc.resolve(lease_ml.raw_token, as_of=FIXED_NOW)
    assert ml_svc.resolve(rotated.raw_token, as_of=FIXED_NOW).active_role == "tenant"

    # Revoke rotated link and verify double-revoke raises conflict
    revoked_meta = svc.revoke_magic_link(w["actor_owner1"], rotated.magic_link_uuid)
    assert revoked_meta.revoked_at is not None
    with pytest.raises(IamAdminConflictError):
        svc.revoke_magic_link(w["actor_owner1"], rotated.magic_link_uuid)
