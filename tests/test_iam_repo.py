from __future__ import annotations

import inspect
import subprocess
import sys
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from typing import Protocol

import pytest
from sqlalchemy import Engine, delete, event, update
from sqlalchemy.orm import Session

from app.db.models import AuditLogImmutableError, IamAuditLog, IamOrganization
from app.domain.iam import (
    DocumentTemplateRecord,
    IamAuditLogRecord,
    IamEmergencyDelegationRecord,
    IamMagicLinkRecord,
    IamOrganizationRecord,
    IamSessionRecord,
    IamUserRecord,
    IamUserRoleRecord,
)
from app.repositories import IAMRepositoryPort, SQLAlchemyIAMRepository


def _enable_sqlite_fks(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def _fk_pragma(dbapi_conn, _record) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.close()


def test_iam_interfaces_have_zero_framework_dependencies() -> None:
    """Importing app.repositories.iam_interfaces must not load SQLAlchemy, FastAPI, or Pydantic."""
    code = (
        "import sys, app.repositories.iam_interfaces; "
        "forbidden = [m for m in ('sqlalchemy', 'fastapi', 'pydantic') if m in sys.modules]; "
        "assert not forbidden, f'Forbidden imports loaded: {forbidden}'; "
        "print('CLEAN_IAM_PORT_IMPORTS')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CLEAN_IAM_PORT_IMPORTS" in result.stdout


def test_iam_repository_conforms_to_port_and_method_signatures(db_session: Session) -> None:
    repo = SQLAlchemyIAMRepository(db_session)
    assert issubclass(IAMRepositoryPort, Protocol)
    assert getattr(IAMRepositoryPort, "_is_runtime_protocol", False) is True
    assert isinstance(repo, IAMRepositoryPort)

    protocol_methods = {
        name
        for name, value in IAMRepositoryPort.__dict__.items()
        if not name.startswith("_") and callable(value)
    }
    assert len(protocol_methods) == 48
    assert "update_session_active_roles" in protocol_methods
    assert "update_session_organization_and_role" in protocol_methods
    assert {"append_audit_log", "list_audit_logs"}.issubset(protocol_methods)
    assert not any(
        "audit" in name and ("update" in name or "delete" in name or "remove" in name)
        for name in protocol_methods
    )
    repo_methods = {
        name for name, value in SQLAlchemyIAMRepository.__dict__.items() if not name.startswith("_") and callable(value)
    }
    assert not any(
        "audit" in name and ("update" in name or "delete" in name or "remove" in name)
        for name in repo_methods
    )
    for method_name in sorted(protocol_methods):
        port_sig = inspect.signature(getattr(IAMRepositoryPort, method_name))
        impl_sig = inspect.signature(getattr(SQLAlchemyIAMRepository, method_name))
        assert list(impl_sig.parameters.keys()) == list(port_sig.parameters.keys()), method_name
        for param_name, port_param in port_sig.parameters.items():
            impl_param = impl_sig.parameters[param_name]
            assert impl_param.kind == port_param.kind, f"{method_name}.{param_name}"
            assert impl_param.default == port_param.default, f"{method_name}.{param_name}"


def test_organization_and_user_crud_immutability_and_email_lookup(
    db_session: Session,
) -> None:
    repo = SQLAlchemyIAMRepository(db_session)

    org_active = repo.create_organization(
        IamOrganizationRecord(
            name="Ευδόξου Διαχείριση",
            subscription_tier="pro",
            property_country_code="CY",
            property_subdivision="Nicosia",
            property_time_zone="Asia/Nicosia",
            allow_multi_country=True,
        )
    )
    org_inactive = repo.create_organization(
        IamOrganizationRecord(name="Ανενεργός Οργανισμός", is_active=False)
    )
    user = repo.create_user(
        IamUserRecord(
            email="  Admin.User@Example.COM ",
            ui_language="el",
            webauthn_json={"credentials": [{"id": "cred-1"}]},
            ui_preferences_json={"density": "comfortable"},
            emergency_delegate_email=" Heir@Example.COM ",
        )
    )
    db_session.commit()

    assert org_active.id is not None
    assert org_active.created_at is not None
    assert user.id is not None
    assert user.email == "admin.user@example.com"
    assert user.emergency_delegate_email == "heir@example.com"

    with pytest.raises(FrozenInstanceError):
        org_active.name = "Mutated"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        user.email = "other@example.com"  # type: ignore[misc]

    # Returned JSON dicts must be isolated copies
    user.webauthn_json["credentials"].append({"id": "tampered"})
    user.ui_preferences_json["density"] = "compact"
    fetched_user = repo.get_user_by_email("ADMIN.USER@example.com")
    assert fetched_user is not None
    assert fetched_user.webauthn_json == {"credentials": [{"id": "cred-1"}]}
    assert fetched_user.ui_preferences_json == {"density": "comfortable"}
    assert repo.get_user_by_id(user.id) == fetched_user
    assert repo.get_user_by_uuid(user.public_uuid) == fetched_user

    # Organization listing & updates
    assert [o.name for o in repo.list_organizations(active_only=True)] == ["Ευδόξου Διαχείριση"]
    assert len(repo.list_organizations(active_only=False)) >= 2
    assert repo.get_organization_by_id(org_active.id) == org_active
    assert repo.get_organization_by_uuid(org_inactive.public_uuid) == org_inactive
    assert org_active.property_country_code == "CY"
    assert org_active.property_subdivision == "Nicosia"
    assert org_active.property_time_zone == "Asia/Nicosia"
    assert org_active.allow_multi_country is True

    updated_org = repo.update_organization(
        replace(
            org_active,
            subscription_tier="enterprise",
            property_country_code="MT",
            property_subdivision=None,
            property_time_zone="Europe/Malta",
            allow_multi_country=False,
        )
    )
    assert updated_org is not None
    assert updated_org.subscription_tier == "enterprise"
    assert updated_org.property_country_code == "MT"
    assert updated_org.property_subdivision is None
    assert updated_org.property_time_zone == "Europe/Malta"
    assert updated_org.allow_multi_country is False

    # Organization jurisdiction is independent from user locale/currency preferences.
    user_with_other_preferences = repo.create_user(
        IamUserRecord(
            email="cyprus.user@example.com",
            locale_country_code="US",
            reporting_currency="USD",
        )
    )
    assert user_with_other_preferences.locale_country_code == "US"
    assert user_with_other_preferences.reporting_currency == "USD"
    assert repo.get_organization_by_id(org_active.id) == updated_org

    # User update & touch_last_active
    touched_at = datetime(2026, 6, 1, 12, 30, tzinfo=timezone.utc)
    touched_user = repo.touch_user_last_active(user.id, at=touched_at)
    assert touched_user is not None
    assert touched_user.last_active_at == touched_at

    updated_user = repo.update_user(replace(touched_user, font_scale_pct=120, theme_mode="dark"))
    assert updated_user is not None
    assert updated_user.font_scale_pct == 120
    assert updated_user.theme_mode == "dark"
    assert repo.touch_user_last_active(999999) is None


def test_user_roles_active_filtering_revocation_and_tenant_isolation(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyIAMRepository(db_session)
    grantor = repo.create_user(IamUserRecord(email="owner@example.com"))
    manager = repo.create_user(IamUserRecord(email="manager@example.com"))
    db_session.commit()
    assert grantor.id is not None
    assert manager.id is not None

    now = datetime(2026, 6, 15, 10, 0, tzinfo=timezone.utc)
    active_permanent = repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=manager.id,
            scope_type="unit",
            scope_id=42,
            role="property_manager",
            granted_by_user_id=grantor.id,
        )
    )
    active_expiring = repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=manager.id,
            scope_type="organization",
            role="accountant",
            is_read_only=True,
            expires_at=now + timedelta(days=7),
        )
    )
    expired_role = repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=manager.id,
            scope_type="building",
            scope_id=10,
            role="field_staff",
            expires_at=now - timedelta(minutes=1),
        )
    )
    other_org_role = repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=second_org.id,
            user_id=manager.id,
            scope_type="organization",
            role="building_admin",
        )
    )
    db_session.commit()
    assert active_permanent.id is not None
    assert active_expiring.id is not None
    assert expired_role.id is not None
    assert other_org_role.id is not None

    # Tenant isolation on get_user_role_by_id
    assert repo.get_user_role_by_id(active_permanent.id, organization_id=default_org.id) is not None
    assert repo.get_user_role_by_id(active_permanent.id, organization_id=second_org.id) is None

    # Active filtering
    active_default = repo.list_active_user_roles(
        manager.id,
        organization_id=default_org.id,
        as_of=now,
    )
    assert [r.role for r in active_default] == ["property_manager", "accountant"]

    active_all_orgs = repo.list_active_user_roles(manager.id, as_of=now)
    assert len(active_all_orgs) == 3

    # Tenant-isolated revocation returns None when mismatched org
    assert (
        repo.revoke_user_role(
            active_permanent.id,
            organization_id=second_org.id,
            revocation_reason="cross_tenant_attempt",
        )
        is None
    )

    revoked = repo.revoke_user_role(
        active_permanent.id,
        organization_id=default_org.id,
        revocation_reason="ownership_transfer",
        revoked_at=now,
    )
    db_session.commit()
    assert revoked is not None
    assert revoked.revoked_at == now
    assert revoked.revocation_reason == "ownership_transfer"

    active_after_revoke = repo.list_active_user_roles(
        manager.id,
        organization_id=default_org.id,
        as_of=now,
    )
    assert [r.role for r in active_after_revoke] == ["accountant"]

    org_non_revoked = repo.list_user_roles_for_organization(default_org.id, include_revoked=False)
    assert len(org_non_revoked) == 2
    org_all = repo.list_user_roles_for_organization(default_org.id, include_revoked=True)
    assert len(org_all) == 3


def test_emergency_delegations_lifecycle_and_tenant_isolation(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyIAMRepository(db_session)
    grantor = repo.create_user(IamUserRecord(email="grantor@example.com"))
    heir = repo.create_user(IamUserRecord(email="heir@example.com"))
    db_session.commit()
    assert grantor.id is not None
    assert heir.id is not None

    delegation = repo.create_emergency_delegation(
        IamEmergencyDelegationRecord(
            organization_id=default_org.id,
            grantor_user_id=grantor.id,
            delegate_email="Heir@Example.com",
            delegate_user_id=heir.id,
            scope_type="organization",
            inactivity_threshold_days=60,
        )
    )
    db_session.commit()

    assert delegation.delegate_email == "heir@example.com"
    assert repo.get_emergency_delegation_by_uuid(delegation.public_uuid, organization_id=default_org.id) == delegation
    assert repo.get_emergency_delegation_by_uuid(delegation.public_uuid, organization_id=second_org.id) is None

    assert len(repo.list_emergency_delegations_by_grantor(grantor.id, organization_id=default_org.id)) == 1
    assert repo.list_emergency_delegations_by_grantor(grantor.id, organization_id=second_org.id) == []

    assert len(repo.list_emergency_delegations_by_delegate(delegate_user_id=heir.id)) == 1
    assert len(repo.list_emergency_delegations_by_delegate(delegate_email="HEIR@example.com")) == 1
    assert repo.list_emergency_delegations_by_delegate() == []

    triggered_at = datetime(2026, 7, 1, 9, 0, tzinfo=timezone.utc)
    grace_ends_at = triggered_at + timedelta(days=7)
    updated = repo.update_emergency_delegation(
        replace(
            delegation,
            status="pending_grace",
            triggered_at=triggered_at,
            grace_ends_at=grace_ends_at,
        ),
        organization_id=default_org.id,
    )
    assert updated is not None
    assert updated.status == "pending_grace"
    assert updated.grace_ends_at == grace_ends_at
    assert repo.update_emergency_delegation(updated, organization_id=second_org.id) is None


def test_magic_links_and_sessions_lifecycle_revocation_and_isolation(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyIAMRepository(db_session)
    user = repo.create_user(IamUserRecord(email="tenant@example.com"))
    db_session.commit()
    assert user.id is not None

    now = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)
    ml_active = repo.create_magic_link(
        IamMagicLinkRecord(
            token_hash="a" * 64,
            organization_id=default_org.id,
            user_id=user.id,
            scope_type="lease",
            scope_id=7,
            permissions_json={"actions": ["view_balance", "copy_iban"]},
            expires_at=now + timedelta(days=30),
        )
    )
    ml_expired = repo.create_magic_link(
        IamMagicLinkRecord(
            token_hash="b" * 64,
            organization_id=default_org.id,
            scope_type="unit",
            scope_id=3,
            expires_at=now - timedelta(hours=1),
        )
    )
    db_session.commit()

    ml_active.permissions_json["actions"].append("tampered")
    fetched_ml = repo.get_magic_link_by_token_hash("a" * 64)
    assert fetched_ml is not None
    assert fetched_ml.permissions_json == {"actions": ["view_balance", "copy_iban"]}
    assert repo.get_magic_link_by_uuid(ml_active.public_uuid, organization_id=second_org.id) is None
    assert [m.public_uuid for m in repo.list_magic_links_for_organization(default_org.id, active_only=True, as_of=now)] == [
        ml_active.public_uuid
    ]
    assert len(repo.list_magic_links_for_organization(default_org.id, active_only=False)) == 2

    revoked_ml = repo.revoke_magic_link(ml_active.public_uuid, organization_id=default_org.id, revoked_at=now)
    assert revoked_ml is not None
    assert revoked_ml.revoked_at == now
    assert repo.list_magic_links_for_organization(default_org.id, active_only=True, as_of=now) == []
    assert repo.revoke_magic_link(ml_expired.public_uuid, organization_id=second_org.id) is None

    # Sessions
    s1 = repo.create_session(
        IamSessionRecord(
            token_hash="c" * 64,
            organization_id=default_org.id,
            user_id=user.id,
            active_role="tenant",
            ip_address="192.168.1.10",
            user_agent="Mozilla/5.0",
            expires_at=now + timedelta(hours=12),
        )
    )
    s2 = repo.create_session(
        IamSessionRecord(
            token_hash="d" * 64,
            organization_id=default_org.id,
            user_id=user.id,
            active_role="tenant",
            expires_at=now + timedelta(hours=12),
        )
    )
    s_other_org = repo.create_session(
        IamSessionRecord(
            token_hash="e" * 64,
            organization_id=second_org.id,
            user_id=user.id,
            active_role="unit_owner",
            expires_at=now + timedelta(hours=12),
        )
    )
    db_session.commit()

    assert repo.get_session_by_token_hash("c" * 64) == s1
    assert repo.get_session_by_uuid(s1.public_uuid, organization_id=second_org.id) is None
    assert len(repo.list_sessions_for_user(user.id, organization_id=default_org.id, as_of=now)) == 2

    seen_at = now + timedelta(minutes=15)
    touched_s1 = repo.touch_session_last_seen(s1.public_uuid, organization_id=default_org.id, at=seen_at)
    assert touched_s1 is not None
    assert touched_s1.last_seen_at == seen_at

    switched_at = now + timedelta(minutes=20)
    switched_s1 = repo.update_session_active_role(
        s1.public_uuid,
        "unit_owner",
        organization_id=default_org.id,
        at=switched_at,
    )
    assert switched_s1 is not None
    assert switched_s1.active_role == "unit_owner"
    assert switched_s1.last_seen_at == switched_at
    assert (
        repo.update_session_active_role(
            s1.public_uuid,
            "building_admin",
            organization_id=second_org.id,
            at=switched_at,
        )
        is None
    )
    with pytest.raises(ValueError):
        repo.update_session_active_role(s1.public_uuid, "   ", organization_id=default_org.id)

    switched_org_at = now + timedelta(minutes=25)
    switched_org_s1 = repo.update_session_organization_and_role(
        s1.public_uuid,
        second_org.id,
        "unit_owner",
        organization_id=default_org.id,
        at=switched_org_at,
    )
    assert switched_org_s1 is not None
    assert switched_org_s1.organization_id == second_org.id
    assert switched_org_s1.active_role == "unit_owner"
    assert switched_org_s1.last_seen_at == switched_org_at
    assert (
        repo.update_session_organization_and_role(
            s1.public_uuid,
            default_org.id,
            "building_admin",
            organization_id=default_org.id,
            at=switched_org_at,
        )
        is None
    )
    assert repo.get_session_by_uuid(s1.public_uuid, organization_id=second_org.id) == switched_org_s1
    assert repo.get_session_by_uuid(s1.public_uuid, organization_id=default_org.id) is None

    expired_session = repo.create_session(
        IamSessionRecord(
            token_hash="f" * 64,
            organization_id=second_org.id,
            user_id=user.id,
            active_role="tenant",
            expires_at=now,
        )
    )
    db_session.commit()
    assert (
        repo.update_session_organization_and_role(
            expired_session.public_uuid,
            default_org.id,
            "unit_owner",
            organization_id=second_org.id,
            at=now,
        )
        is None
    )

    revoked_s1 = repo.revoke_session(s1.public_uuid, organization_id=second_org.id, revoked_at=seen_at)
    assert revoked_s1 is not None
    assert revoked_s1.revoked_at == seen_at
    assert (
        repo.update_session_organization_and_role(
            s1.public_uuid,
            default_org.id,
            "building_admin",
            organization_id=second_org.id,
            at=switched_org_at,
        )
        is None
    )

    revoked_count = repo.revoke_all_sessions_for_user(
        user.id,
        organization_id=default_org.id,
        revoked_at=seen_at,
    )
    db_session.commit()
    assert revoked_count == 1
    assert repo.list_sessions_for_user(user.id, organization_id=default_org.id, as_of=now) == []
    # Session in second_org must remain active
    assert [s.public_uuid for s in repo.list_sessions_for_user(user.id, organization_id=second_org.id, as_of=now)] == [
        s_other_org.public_uuid
    ]


def test_iam_fk_cascade_and_set_null_behavior(
    db_engine: Engine,
    db_session: Session,
) -> None:
    _enable_sqlite_fks(db_engine)
    repo = SQLAlchemyIAMRepository(db_session)

    org = repo.create_organization(IamOrganizationRecord(name="Cascade Org"))
    grantor = repo.create_user(IamUserRecord(email="grantor.fk@example.com"))
    assignee = repo.create_user(IamUserRecord(email="assignee.fk@example.com"))
    db_session.commit()
    assert org.id is not None
    assert grantor.id is not None
    assert assignee.id is not None

    role = repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org.id,
            user_id=assignee.id,
            scope_type="unit",
            scope_id=1,
            role="property_manager",
            granted_by_user_id=grantor.id,
        )
    )
    ml = repo.create_magic_link(
        IamMagicLinkRecord(
            token_hash="f" * 64,
            organization_id=org.id,
            user_id=grantor.id,
            scope_type="unit",
            scope_id=1,
            expires_at=datetime.now(timezone.utc) + timedelta(days=7),
        )
    )
    session_rec = repo.create_session(
        IamSessionRecord(
            token_hash="1" * 64,
            organization_id=org.id,
            user_id=assignee.id,
            active_role="property_manager",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )
    )
    delegation = repo.create_emergency_delegation(
        IamEmergencyDelegationRecord(
            organization_id=org.id,
            grantor_user_id=assignee.id,
            delegate_email="someone@example.com",
        )
    )
    db_session.commit()
    assert role.id is not None

    # Deleting grantor sets granted_by_user_id and magic_link.user_id to NULL (ON DELETE SET NULL)
    grantor_orm = db_session.get(
        __import__("app.db.models.iam", fromlist=["IamUser"]).IamUser,
        grantor.id,
    )
    assert grantor_orm is not None
    db_session.delete(grantor_orm)
    db_session.commit()
    db_session.expire_all()

    role_after_grantor_del = repo.get_user_role_by_id(role.id, organization_id=org.id)
    ml_after_grantor_del = repo.get_magic_link_by_uuid(ml.public_uuid, organization_id=org.id)
    assert role_after_grantor_del is not None
    assert role_after_grantor_del.granted_by_user_id is None
    assert ml_after_grantor_del is not None
    assert ml_after_grantor_del.user_id is None

    # Deleting organization cascades to roles, magic links, sessions, and emergency delegations
    org_orm = db_session.get(IamOrganization, org.id)
    assert org_orm is not None
    db_session.delete(org_orm)
    db_session.commit()
    db_session.expire_all()

    assert repo.get_user_role_by_id(role.id) is None
    assert repo.get_magic_link_by_uuid(ml.public_uuid) is None
    assert repo.get_session_by_uuid(session_rec.public_uuid) is None
    assert repo.get_emergency_delegation_by_uuid(delegation.public_uuid) is None


def test_audit_logs_append_only_filters_isolation_and_immutability(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyIAMRepository(db_session)
    actor1 = repo.create_user(IamUserRecord(email="auditor1@example.com"))
    actor2 = repo.create_user(IamUserRecord(email="auditor2@example.com"))
    db_session.flush()
    assert actor1.id is not None and actor2.id is not None

    now = datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc)
    magic_link = repo.create_magic_link(
        IamMagicLinkRecord(
            token_hash="9" * 64,
            organization_id=default_org.id,
            user_id=actor2.id,
            scope_type="lease",
            scope_id=55,
            expires_at=now + timedelta(days=7),
        )
    )
    db_session.flush()
    assert magic_link.id is not None

    new_payload = {"status": "active", "nested": {"count": 1}}
    entry_old = repo.append_audit_log(
        IamAuditLogRecord(
            organization_id=default_org.id,
            actor_user_id=actor1.id,
            ip_address="10.0.0.1",
            action="building_created",
            entity_type="building",
            entity_uuid="b-uuid-1",
            old_value_json=None,
            new_value_json=new_payload,
            created_at=now,
        )
    )
    # Caller mutation after append must not leak
    new_payload["nested"]["count"] = 999

    entry_mid = repo.append_audit_log(
        IamAuditLogRecord(
            organization_id=default_org.id,
            actor_user_id=actor2.id,
            actor_magic_link_id=magic_link.id,
            ip_address="10.0.0.2",
            action="break_glass_access",
            entity_type="unit",
            entity_uuid="u-uuid-1",
            old_value_json={"status": "pending_grace"},
            new_value_json={"status": "active"},
            created_at=now + timedelta(minutes=5),
        )
    )
    entry_new = repo.append_audit_log(
        IamAuditLogRecord(
            organization_id=default_org.id,
            actor_user_id=actor1.id,
            ip_address="10.0.0.3",
            action="break_glass_access",
            entity_type="unit",
            entity_uuid="u-uuid-2",
            old_value_json={"access": "denied"},
            new_value_json={"access": "granted"},
            created_at=now + timedelta(minutes=10),
        )
    )
    other_org_entry = repo.append_audit_log(
        IamAuditLogRecord(
            organization_id=second_org.id,
            actor_user_id=actor1.id,
            action="break_glass_access",
            entity_type="unit",
            entity_uuid="u-uuid-2",
            created_at=now + timedelta(minutes=15),
        )
    )
    db_session.commit()

    assert entry_old.id is not None
    assert entry_old.old_value_json is None
    assert entry_old.new_value_json == {"status": "active", "nested": {"count": 1}}
    with pytest.raises(FrozenInstanceError):
        entry_old.action = "tampered"  # type: ignore[misc]

    # Returned JSON dicts must be isolated copies
    entry_old.new_value_json["nested"]["count"] = 777
    all_default = repo.list_audit_logs(default_org.id)
    assert [e.id for e in all_default] == [entry_new.id, entry_mid.id, entry_old.id]
    assert all_default[-1].new_value_json == {"status": "active", "nested": {"count": 1}}

    # Filters & limit
    assert [
        e.id for e in repo.list_audit_logs(default_org.id, entity_type="unit")
    ] == [entry_new.id, entry_mid.id]
    assert [
        e.id for e in repo.list_audit_logs(default_org.id, entity_uuid="u-uuid-1")
    ] == [entry_mid.id]
    assert [
        e.id for e in repo.list_audit_logs(default_org.id, action="break_glass_access")
    ] == [entry_new.id, entry_mid.id]
    assert [
        e.id
        for e in repo.list_audit_logs(
            default_org.id, action="break_glass_access", actor_user_id=actor2.id
        )
    ] == [entry_mid.id]
    assert [e.id for e in repo.list_audit_logs(default_org.id, limit=1)] == [entry_new.id]
    assert repo.list_audit_logs(default_org.id, limit=0) == []
    with pytest.raises(ValueError):
        repo.list_audit_logs(default_org.id, limit=-1)

    # Strict tenant isolation
    second_org_logs = repo.list_audit_logs(second_org.id)
    assert [e.id for e in second_org_logs] == [other_org_entry.id]

    # Append-only immutability guards at ORM layer
    orm_log = db_session.get(IamAuditLog, entry_old.id)
    assert orm_log is not None

    orm_log.action = "tampered_action"
    with pytest.raises(AuditLogImmutableError):
        db_session.flush()
    db_session.rollback()

    orm_log = db_session.get(IamAuditLog, entry_old.id)
    assert orm_log is not None
    db_session.delete(orm_log)
    with pytest.raises(AuditLogImmutableError):
        db_session.flush()
    db_session.rollback()

    with pytest.raises(AuditLogImmutableError):
        db_session.execute(
            update(IamAuditLog).where(IamAuditLog.id == entry_old.id).values(action="tampered")
        )
    with pytest.raises(AuditLogImmutableError):
        db_session.execute(delete(IamAuditLog).where(IamAuditLog.id == entry_old.id))


def test_v2_0005_org_user_extensions_bulk_revokes_and_templates(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyIAMRepository(db_session)
    assert repo.count_users() == 0

    now = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
    saas_org = repo.create_organization(
        IamOrganizationRecord(
            name="SaaS Org",
            subscription_tier="pro",
            subscription_status="trialing",
            trial_ends_at=now + timedelta(days=14),
            max_buildings=5,
            max_units=50,
            billing_customer_id="cus_123",
        )
    )
    assert saas_org.subscription_status == "trialing"
    assert saas_org.max_buildings == 5
    assert saas_org.max_units == 50
    assert saas_org.billing_customer_id == "cus_123"

    admin = repo.create_user(IamUserRecord(email="plat@example.com", is_platform_admin=True))
    inactive_user = repo.create_user(IamUserRecord(email="inactive@example.com", is_active=False))
    other_user = repo.create_user(IamUserRecord(email="other@example.com"))
    db_session.flush()
    assert repo.count_users() == 3
    assert admin.id is not None and inactive_user.id is not None and other_user.id is not None
    assert admin.is_platform_admin is True

    repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=admin.id,
            scope_type="organization",
            role="org_admin",
        )
    )
    repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=admin.id,
            scope_type="building",
            scope_id=1,
            role="building_admin",
        )
    )
    repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=inactive_user.id,
            scope_type="organization",
            role="accountant",
        )
    )
    repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=second_org.id,
            user_id=other_user.id,
            scope_type="organization",
            role="org_admin",
        )
    )
    db_session.flush()

    assert [u.email for u in repo.list_users_for_organization(default_org.id, include_inactive=False)] == [
        "plat@example.com"
    ]
    assert [u.email for u in repo.list_users_for_organization(default_org.id, include_inactive=True)] == [
        "plat@example.com",
        "inactive@example.com",
    ]

    # Magic links for user & scope revocation
    ml_lease_1 = repo.create_magic_link(
        IamMagicLinkRecord(
            token_hash="m" * 64,
            organization_id=default_org.id,
            user_id=admin.id,
            scope_type="lease",
            scope_id=10,
            expires_at=now + timedelta(days=7),
        )
    )
    ml_lease_2 = repo.create_magic_link(
        IamMagicLinkRecord(
            token_hash="n" * 64,
            organization_id=default_org.id,
            user_id=admin.id,
            scope_type="lease",
            scope_id=20,
            expires_at=now + timedelta(days=7),
        )
    )
    ml_org_scope = repo.create_magic_link(
        IamMagicLinkRecord(
            token_hash="o" * 64,
            organization_id=second_org.id,
            user_id=admin.id,
            scope_type="organization",
            scope_id=None,
            expires_at=now + timedelta(days=7),
        )
    )
    db_session.flush()

    assert len(repo.list_magic_links_for_user(admin.id, organization_id=default_org.id, as_of=now)) == 2
    assert len(repo.list_magic_links_for_user(admin.id, as_of=now)) == 3

    revoked_links = repo.revoke_magic_links_by_scope(
        default_org.id, "lease", 10, revoked_at=now
    )
    assert revoked_links == 1
    assert [
        m.public_uuid
        for m in repo.list_magic_links_for_user(admin.id, organization_id=default_org.id, as_of=now)
    ] == [ml_lease_2.public_uuid]
    assert repo.revoke_magic_links_by_scope(second_org.id, "organization", None, revoked_at=now) == 1
    assert repo.list_magic_links_for_user(admin.id, organization_id=second_org.id, as_of=now) == []

    # Revoke all user roles in default_org
    assert (
        repo.revoke_all_user_roles(
            admin.id,
            organization_id=default_org.id,
            revocation_reason="gdpr_anonymize",
            revoked_at=now,
        )
        == 2
    )
    assert repo.list_active_user_roles(admin.id, organization_id=default_org.id, as_of=now) == []

    # Document templates CRUD & tenant isolation
    created_tmpl = repo.upsert_document_template(
        DocumentTemplateRecord(
            organization_id=default_org.id,
            template_key="receipt",
            scope_type="organization",
            lang="el",
            custom_title="Απόδειξη {{month}}",
            custom_body="<p>Ποσό: {{amount}}</p>",
            custom_css="body { font-size: 12px; }",
            updated_by_user_id=admin.id,
        )
    )
    assert created_tmpl.id is not None
    assert created_tmpl.custom_title == "Απόδειξη {{month}}"

    updated_tmpl = repo.upsert_document_template(
        DocumentTemplateRecord(
            organization_id=default_org.id,
            template_key="receipt",
            scope_type="organization",
            lang="el",
            custom_title="Νέα Απόδειξη",
            custom_body="<p>Updated</p>",
            updated_by_user_id=admin.id,
        )
    )
    assert updated_tmpl.id == created_tmpl.id
    assert updated_tmpl.custom_title == "Νέα Απόδειξη"

    bldg_tmpl = repo.upsert_document_template(
        DocumentTemplateRecord(
            organization_id=default_org.id,
            template_key="notice",
            scope_type="building",
            scope_id=1,
            lang="el",
            custom_title="Ειδοποίηση Κτηρίου",
        )
    )
    assert repo.get_document_template(default_org.id, "notice", scope_type="building", scope_id=1) == bldg_tmpl
    assert repo.get_document_template(second_org.id, "notice", scope_type="building", scope_id=1) is None
    assert len(repo.list_document_templates(default_org.id)) == 2
    assert len(repo.list_document_templates(default_org.id, scope_type="building", scope_id=1)) == 1

    assert repo.delete_document_template(default_org.id, "notice", scope_type="building", scope_id=1) is True
    assert repo.delete_document_template(default_org.id, "notice", scope_type="building", scope_id=1) is False
    assert len(repo.list_document_templates(default_org.id)) == 1
    assert ml_lease_1.public_uuid != ml_org_scope.public_uuid


def test_v2_0022_organization_discovery_flag_and_multirole_sessions(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyIAMRepository(db_session)

    # 1. allow_address_discovery default False & update round-trip
    org_default = repo.create_organization(IamOrganizationRecord(name="White-Label Mgmt"))
    org_opt_in = repo.create_organization(
        IamOrganizationRecord(name="Opt-In Self Managed", allow_address_discovery=True)
    )
    db_session.commit()
    assert org_default.allow_address_discovery is False
    assert org_opt_in.allow_address_discovery is True

    toggled = repo.update_organization(replace(org_default, allow_address_discovery=True))
    db_session.commit()
    assert toggled is not None and toggled.allow_address_discovery is True
    assert repo.get_organization_by_uuid(org_default.public_uuid) == toggled

    # 2. Multi-role session creation, update_session_active_roles, single-role sync & org switch
    user = repo.create_user(IamUserRecord(email="multirole@example.com"))
    db_session.flush()
    assert user.id is not None

    now = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)
    session_rec = repo.create_session(
        IamSessionRecord(
            token_hash="7" * 64,
            organization_id=default_org.id,
            user_id=user.id,
            active_role="building_admin",
            active_roles=("building_admin", "unit_owner", "building_admin"),
            expires_at=now + timedelta(hours=12),
        )
    )
    db_session.commit()

    assert session_rec.active_role == "building_admin"
    assert session_rec.active_roles == ("building_admin", "unit_owner")
    assert repo.get_session_by_token_hash("7" * 64) == session_rec

    updated_multi = repo.update_session_active_roles(
        session_rec.public_uuid,
        ["  unit_owner ", "building_admin", "accountant", "unit_owner"],
        organization_id=default_org.id,
        at=now + timedelta(minutes=5),
    )
    db_session.commit()
    assert updated_multi is not None
    assert updated_multi.active_role == "unit_owner"
    assert updated_multi.active_roles == ("unit_owner", "building_admin", "accountant")
    assert repo.get_session_by_uuid(session_rec.public_uuid, organization_id=default_org.id) == updated_multi

    # Cross-org isolation & validation on update_session_active_roles
    assert (
        repo.update_session_active_roles(
            session_rec.public_uuid,
            ["building_admin"],
            organization_id=second_org.id,
            at=now + timedelta(minutes=6),
        )
        is None
    )
    with pytest.raises(ValueError):
        repo.update_session_active_roles(
            session_rec.public_uuid, [], organization_id=default_org.id, at=now
        )
    with pytest.raises(ValueError):
        repo.update_session_active_roles(
            session_rec.public_uuid, ["building_admin", "  "], organization_id=default_org.id, at=now
        )

    # Single-role update syncs active_roles to single tuple
    single = repo.update_session_active_role(
        session_rec.public_uuid,
        "tenant",
        organization_id=default_org.id,
        at=now + timedelta(minutes=10),
    )
    assert single is not None
    assert single.active_role == "tenant"
    assert single.active_roles == ("tenant",)

    # Org switch with multi-role tuple
    switched = repo.update_session_organization_and_role(
        session_rec.public_uuid,
        second_org.id,
        "org_admin",
        active_roles=("org_admin", "unit_owner"),
        organization_id=default_org.id,
        at=now + timedelta(minutes=15),
    )
    db_session.commit()
    assert switched is not None
    assert switched.organization_id == second_org.id
    assert switched.active_role == "org_admin"
    assert switched.active_roles == ("org_admin", "unit_owner")

    # Revoked or expired session rejects update_session_active_roles
    assert (
        repo.update_session_active_roles(
            session_rec.public_uuid,
            ["unit_owner"],
            organization_id=second_org.id,
            at=now + timedelta(hours=13),
        )
        is None
    )
    repo.revoke_session(session_rec.public_uuid, organization_id=second_org.id, revoked_at=now + timedelta(minutes=20))
    assert (
        repo.update_session_active_roles(
            session_rec.public_uuid,
            ["unit_owner"],
            organization_id=second_org.id,
            at=now + timedelta(minutes=25),
        )
        is None
    )
