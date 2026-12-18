from __future__ import annotations

import hashlib
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.db.models import IamOrganization
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.iam import (
    ActorContext,
    BaseAuthProvider,
    EmergencyDelegationError,
    InvalidCredentialsError,
    InvalidTokenError,
    LocalBuiltInAuthProvider,
)
from app.iam._auth_helpers import TEST_ARGON2_MEMORY_COST, TEST_ARGON2_PARALLELISM, TEST_ARGON2_TIME_COST, Argon2PasswordService
from app.iam.crypto import FieldCryptoService
from app.iam.step_up import (
    StepUpRequiredError,
    verify_step_up_auth,
)
from app.repositories import SQLAlchemyIAMRepository


def test_password_step_up_does_not_load_crypto(monkeypatch: pytest.MonkeyPatch) -> None:
    passwords = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    password_hash = passwords.hash_password("CorrectPass!1")
    user = IamUserRecord(email="step-up@example.com", password_hash=password_hash)

    def fail_crypto_load() -> FieldCryptoService:
        raise AssertionError("crypto must not be loaded for password-only step-up")

    monkeypatch.setattr("app.iam.step_up.get_field_crypto_service", fail_crypto_load)

    verify_step_up_auth(
        user,
        crypto_service=None,
        password_service=passwords,
        totp_code=None,
        current_password="CorrectPass!1",
        now=datetime.now(timezone.utc),
    )

    with pytest.raises(StepUpRequiredError):
        verify_step_up_auth(
            user,
            crypto_service=None,
            password_service=passwords,
            totp_code=None,
            current_password="WrongPass!1",
            now=datetime.now(timezone.utc),
        )


def test_missing_totp_code_does_not_load_crypto(monkeypatch: pytest.MonkeyPatch) -> None:
    passwords = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    user = IamUserRecord(
        email="totp-step-up@example.com",
        password_hash=passwords.hash_password("CorrectPass!1"),
        totp_secret_enc="encrypted-secret",
    )

    def fail_crypto_load() -> FieldCryptoService:
        raise AssertionError("crypto must not be loaded before validating the TOTP code")

    monkeypatch.setattr("app.iam.step_up.get_field_crypto_service", fail_crypto_load)

    with pytest.raises(StepUpRequiredError, match="TOTP code is required"):
        verify_step_up_auth(
            user,
            crypto_service=None,
            password_service=passwords,
            totp_code=None,
            current_password="CorrectPass!1",
            now=datetime.now(timezone.utc),
        )


def test_iam_package_has_zero_sqlalchemy_or_fastapi_dependencies() -> None:
    """Importing app.iam must not load SQLAlchemy or FastAPI (hexagonal boundary)."""
    code = (
        "import sys, app.iam; "
        "forbidden = [m for m in ('sqlalchemy', 'fastapi') if m in sys.modules]; "
        "assert not forbidden, f'Forbidden imports loaded: {forbidden}'; "
        "print('CLEAN_IAM_PACKAGE_IMPORTS')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CLEAN_IAM_PACKAGE_IMPORTS" in result.stdout


def test_actor_context_immutability_and_invariants() -> None:
    locale_input = {"ui_language": "el", "nested": {"currency": "EUR"}}
    actor = ActorContext(
        user_uuid="user-uuid-1",
        organization_uuid="org-uuid-1",
        active_role="unit_owner",
        user_locale_pack=locale_input,
        session_uuid="sess-uuid-1",
    )
    locale_input["nested"]["currency"] = "USD"
    assert actor.user_locale_pack["nested"]["currency"] == "EUR"

    with pytest.raises(ValidationError):
        actor.active_role = "building_admin"  # type: ignore[misc]

    with pytest.raises(ValidationError):
        ActorContext(
            user_uuid=None,
            organization_uuid="org-uuid-1",
            active_role="unit_owner",
            is_magic_link=False,
        )

    with pytest.raises(ValidationError):
        ActorContext(
            user_uuid="u-1",
            organization_uuid="org-uuid-1",
            active_role="unit_owner",
            unknown_field="x",  # type: ignore[call-arg]
        )

    guest_actor = ActorContext(
        user_uuid=None,
        organization_uuid="org-uuid-1",
        active_role="tenant",
        is_magic_link=True,
        magic_link_scope={"scope_type": "lease", "scope_id": 5},
    )
    assert guest_actor.is_magic_link is True
    assert guest_actor.user_uuid is None


def test_local_provider_conforms_to_base_auth_provider_protocol(db_session: Session) -> None:
    repo = SQLAlchemyIAMRepository(db_session)
    provider = LocalBuiltInAuthProvider.for_testing(repo)
    assert isinstance(provider, BaseAuthProvider)


def test_argon2id_hashing_verification_and_transparent_rehash(
    db_session: Session,
    default_org: IamOrganization,
) -> None:
    repo = SQLAlchemyIAMRepository(db_session)
    legacy_provider = LocalBuiltInAuthProvider(
        repo,
        argon2_time_cost=1,
        argon2_memory_cost=512,
        argon2_parallelism=1,
    )
    modern_provider = LocalBuiltInAuthProvider.for_testing(repo)

    old_hash = legacy_provider.hash_password("Str0ng!Pass#2026")
    assert old_hash.startswith("$argon2id$")
    assert modern_provider.verify_password("Str0ng!Pass#2026", old_hash) is True
    assert modern_provider.verify_password("wrong-password", old_hash) is False
    assert modern_provider.verify_password("", old_hash) is False
    assert modern_provider.verify_password("anything", "not-an-argon2-hash") is False
    assert modern_provider.needs_rehash(old_hash) is True

    with pytest.raises(ValueError):
        modern_provider.hash_password("")
    with pytest.raises(ValueError):
        modern_provider.hash_password("x" * 1025)

    user = repo.create_user(
        IamUserRecord(
            email="rehash@example.com",
            password_hash=old_hash,
            ui_language="en",
            reporting_currency="GBP",
        )
    )
    assert user.id is not None
    repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=user.id,
            scope_type="organization",
            role="unit_owner",
        )
    )
    db_session.commit()

    issued = modern_provider.authenticate_with_password(
        email="REHASH@Example.COM",
        password="Str0ng!Pass#2026",
    )
    db_session.commit()

    assert issued.actor.active_role == "unit_owner"
    assert issued.actor.user_locale_pack["ui_language"] == "en"
    assert issued.actor.user_locale_pack["reporting_currency"] == "GBP"

    refreshed_user = repo.get_user_by_id(user.id)
    assert refreshed_user is not None
    assert refreshed_user.password_hash is not None
    assert refreshed_user.password_hash != old_hash
    assert modern_provider.needs_rehash(refreshed_user.password_hash) is False
    assert modern_provider.verify_password("Str0ng!Pass#2026", refreshed_user.password_hash) is True


def test_password_authentication_and_session_lifecycle(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyIAMRepository(db_session)
    provider = LocalBuiltInAuthProvider.for_testing(repo, default_session_ttl_seconds=3600)

    password_hash = provider.hash_password("OwnerSecret#123")
    owner = repo.create_user(
        IamUserRecord(
            email="owner@example.com",
            password_hash=password_hash,
            ui_language="el",
            font_scale_pct=120,
            theme_mode="high_contrast",
        )
    )
    inactive_user = repo.create_user(
        IamUserRecord(
            email="disabled@example.com",
            password_hash=password_hash,
            is_active=False,
        )
    )
    assert owner.id is not None
    assert inactive_user.id is not None

    role_default = repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=owner.id,
            scope_type="building",
            scope_id=1,
            role="building_admin",
        )
    )
    repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=second_org.id,
            user_id=owner.id,
            scope_type="organization",
            role="unit_owner",
        )
    )
    repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=inactive_user.id,
            scope_type="organization",
            role="tenant",
        )
    )
    db_session.commit()
    assert role_default.id is not None

    with pytest.raises(InvalidCredentialsError):
        provider.authenticate_with_password(email="unknown@example.com", password="OwnerSecret#123")
    with pytest.raises(InvalidCredentialsError):
        provider.authenticate_with_password(email="owner@example.com", password="WrongPassword")
    with pytest.raises(InvalidCredentialsError):
        provider.authenticate_with_password(email="disabled@example.com", password="OwnerSecret#123")
    with pytest.raises(InvalidCredentialsError):
        provider.authenticate_with_password(
            email="owner@example.com",
            password="OwnerSecret#123",
            organization_uuid=default_org.public_uuid,
            preferred_role="accountant",
        )

    t0 = datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc)
    issued = provider.authenticate_with_password(
        email="owner@example.com",
        password="OwnerSecret#123",
        organization_uuid=default_org.public_uuid,
        preferred_role="building_admin",
        ip_address="192.168.1.25",
        user_agent="TestBrowser/1.0",
        as_of=t0,
    )
    db_session.commit()

    # Raw token must have 256-bit entropy (~43 urlsafe chars), never appear in repr() or DB
    assert len(issued.raw_token) >= 40
    assert issued.raw_token not in repr(issued)
    expected_hash = hashlib.sha256(issued.raw_token.encode("utf-8")).hexdigest()
    stored_session = repo.get_session_by_uuid(issued.session_uuid, organization_id=default_org.id)
    assert stored_session is not None
    assert stored_session.token_hash == expected_hash
    assert stored_session.token_hash != issued.raw_token

    # Resolve session at t0 + 30m
    t1 = t0 + timedelta(minutes=30)
    actor = provider.resolve_session(issued.raw_token, as_of=t1)
    assert actor.user_uuid == owner.public_uuid
    assert actor.organization_uuid == default_org.public_uuid
    assert actor.active_role == "building_admin"
    assert actor.session_uuid == issued.session_uuid
    assert actor.is_magic_link is False
    assert actor.user_locale_pack["font_scale_pct"] == 120
    assert actor.user_locale_pack["theme_mode"] == "high_contrast"

    seen_session = repo.get_session_by_uuid(issued.session_uuid)
    assert seen_session is not None
    assert seen_session.last_seen_at == t1

    # Expired session fails
    with pytest.raises(InvalidTokenError):
        provider.resolve_session(issued.raw_token, as_of=t0 + timedelta(seconds=3600))

    # Unknown or empty token fails
    with pytest.raises(InvalidTokenError):
        provider.resolve_session("")
    with pytest.raises(InvalidTokenError):
        provider.resolve_session("invalid-token-value")

    # Revoking the underlying role immediately invalidates the active session
    repo.revoke_user_role(
        role_default.id,
        organization_id=default_org.id,
        revocation_reason="handover_complete",
        revoked_at=t1,
    )
    db_session.commit()
    with pytest.raises(InvalidTokenError):
        provider.resolve_session(issued.raw_token, as_of=t1 + timedelta(minutes=1))

    # Issue and revoke session in second_org
    second_session = provider.authenticate_with_password(
        email="owner@example.com",
        password="OwnerSecret#123",
        organization_uuid=second_org.public_uuid,
        as_of=t1,
    )
    assert provider.revoke_session(second_session.session_uuid, organization_uuid=default_org.public_uuid) is False
    assert provider.resolve_session(second_session.raw_token, as_of=t1).active_role == "unit_owner"
    assert provider.revoke_session_by_token(second_session.raw_token, as_of=t1) is True
    with pytest.raises(InvalidTokenError):
        provider.resolve_session(second_session.raw_token, as_of=t1)

    # Issue 2 sessions then revoke_all_user_sessions
    s_a = provider.create_session_for_user(
        user_uuid=owner.public_uuid,
        organization_uuid=second_org.public_uuid,
        as_of=t1,
    )
    s_b = provider.create_session_for_user(
        user_uuid=owner.public_uuid,
        organization_uuid=second_org.public_uuid,
        as_of=t1,
    )
    assert provider.revoke_all_user_sessions(owner.public_uuid, organization_uuid=second_org.public_uuid) == 2
    with pytest.raises(InvalidTokenError):
        provider.resolve_session(s_a.raw_token, as_of=t1)
    with pytest.raises(InvalidTokenError):
        provider.resolve_session(s_b.raw_token, as_of=t1)


def test_magic_link_issuance_resolution_scope_and_revocation(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyIAMRepository(db_session)
    provider = LocalBuiltInAuthProvider.for_testing(repo)

    t0 = datetime(2026, 10, 1, 8, 0, tzinfo=timezone.utc)
    tenant_link = provider.issue_magic_link(
        organization_uuid=default_org.public_uuid,
        scope_type="lease",
        scope_id=42,
        permissions={"role": "tenant", "actions": ["view_balance", "copy_iban"]},
        ttl_seconds=7 * 24 * 3600,
        as_of=t0,
    )
    db_session.commit()

    assert len(tenant_link.raw_token) >= 40
    assert tenant_link.raw_token not in repr(tenant_link)
    stored = repo.get_magic_link_by_uuid(tenant_link.magic_link_uuid, organization_id=default_org.id)
    assert stored is not None
    assert stored.token_hash == hashlib.sha256(tenant_link.raw_token.encode("utf-8")).hexdigest()

    actor = provider.resolve_magic_link(tenant_link.raw_token, as_of=t0 + timedelta(days=1))
    assert actor.user_uuid is None
    assert actor.organization_uuid == default_org.public_uuid
    assert actor.active_role == "tenant"
    assert actor.is_magic_link is True
    assert actor.session_uuid is None
    assert actor.magic_link_scope is not None
    assert actor.magic_link_scope["scope_type"] == "lease"
    assert actor.magic_link_scope["scope_id"] == 42
    assert actor.magic_link_scope["permissions"]["actions"] == ["view_balance", "copy_iban"]

    # Expired magic link rejected
    with pytest.raises(InvalidTokenError):
        provider.resolve_magic_link(tenant_link.raw_token, as_of=t0 + timedelta(days=7))

    # Cross-org revocation fails cleanly; same-org revocation works and blocks resolution
    assert provider.revoke_magic_link(tenant_link.magic_link_uuid, organization_uuid=second_org.public_uuid) is False
    assert provider.revoke_magic_link(tenant_link.magic_link_uuid, organization_uuid=default_org.public_uuid, as_of=t0) is True
    with pytest.raises(InvalidTokenError):
        provider.resolve_magic_link(tenant_link.raw_token, as_of=t0 + timedelta(minutes=5))

    # Linked user magic link inherits user_uuid & user_locale_pack, and rejects inactive user
    cleaner = repo.create_user(
        IamUserRecord(
            email="cleaner@example.com",
            ui_language="en",
            preferred_messaging="whatsapp",
        )
    )
    db_session.commit()
    cleaner_link = provider.issue_magic_link(
        organization_uuid=default_org.public_uuid,
        scope_type="unit",
        scope_id=9,
        user_uuid=cleaner.public_uuid,
        as_of=t0,
    )
    cleaner_actor = provider.resolve_magic_link(cleaner_link.raw_token, as_of=t0)
    assert cleaner_actor.user_uuid == cleaner.public_uuid
    assert cleaner_actor.active_role == "magic_link"
    assert cleaner_actor.user_locale_pack["ui_language"] == "en"
    assert cleaner_actor.user_locale_pack["preferred_messaging"] == "whatsapp"

    repo.update_user(replace(cleaner, is_active=False))
    db_session.commit()
    with pytest.raises(InvalidTokenError):
        provider.resolve_magic_link(cleaner_link.raw_token, as_of=t0)


def test_break_glass_emergency_delegation_state_machine(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyIAMRepository(db_session)
    provider = LocalBuiltInAuthProvider.for_testing(repo)

    t0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    grantor = repo.create_user(
        IamUserRecord(
            email="elderly.owner@example.com",
            password_hash=provider.hash_password("GrantorPass!1"),
            emergency_inactivity_days=60,
            last_active_at=t0,
        )
    )
    heir = repo.create_user(
        IamUserRecord(
            email="heir.delegate@example.com",
            password_hash=provider.hash_password("HeirPass!2026"),
        )
    )
    db_session.commit()
    assert grantor.id is not None and heir.id is not None

    # Validation guards on creation
    with pytest.raises(EmergencyDelegationError):
        provider.create_emergency_delegation(
            organization_uuid=default_org.public_uuid,
            grantor_user_uuid=grantor.public_uuid,
            delegate_email="elderly.owner@example.com",
        )
    with pytest.raises(EmergencyDelegationError):
        provider.create_emergency_delegation(
            organization_uuid=default_org.public_uuid,
            grantor_user_uuid=grantor.public_uuid,
            delegate_email="heir.delegate@example.com",
            inactivity_threshold_days=0,
        )

    delegation = provider.create_emergency_delegation(
        organization_uuid=default_org.public_uuid,
        grantor_user_uuid=grantor.public_uuid,
        delegate_email="HEIR.DELEGATE@example.com",
        scope_type="organization",
        inactivity_threshold_days=60,
    )
    db_session.commit()
    assert delegation.status == "inactive"
    assert delegation.delegate_user_id == heir.id

    # Invalid direct jump inactive -> active
    with pytest.raises(EmergencyDelegationError):
        provider.activate_emergency_delegation(
            delegation.public_uuid,
            organization_uuid=default_org.public_uuid,
            as_of=t0 + timedelta(days=90),
        )

    # Cannot trigger before 60 days of inactivity
    with pytest.raises(EmergencyDelegationError):
        provider.trigger_emergency_delegation(
            delegation.public_uuid,
            organization_uuid=default_org.public_uuid,
            as_of=t0 + timedelta(days=59),
        )

    # Trigger at day 60 -> pending_grace (7-day grace window)
    t_trigger = t0 + timedelta(days=60)
    pending = provider.trigger_emergency_delegation(
        delegation.public_uuid,
        organization_uuid=default_org.public_uuid,
        grace_period_days=7,
        as_of=t_trigger,
    )
    assert pending.status == "pending_grace"
    assert pending.triggered_at == t_trigger
    assert pending.grace_ends_at == t_trigger + timedelta(days=7)

    # Cannot activate before grace_ends_at
    with pytest.raises(EmergencyDelegationError):
        provider.activate_emergency_delegation(
            delegation.public_uuid,
            organization_uuid=default_org.public_uuid,
            as_of=t_trigger + timedelta(days=6, hours=23),
        )

    # Simulate grantor activity during grace period -> blocks activation
    repo.touch_user_last_active(grantor.id, at=t_trigger + timedelta(days=2))
    db_session.commit()
    with pytest.raises(EmergencyDelegationError):
        provider.activate_emergency_delegation(
            delegation.public_uuid,
            organization_uuid=default_org.public_uuid,
            as_of=t_trigger + timedelta(days=8),
        )

    # Reset grantor last_active_at back to t0 (simulating no activity since t0) and activate after grace
    repo.touch_user_last_active(grantor.id, at=t0)
    db_session.commit()
    t_activate = t_trigger + timedelta(days=7)
    active_delegation = provider.activate_emergency_delegation(
        delegation.public_uuid,
        organization_uuid=default_org.public_uuid,
        as_of=t_activate,
    )
    assert active_delegation.status == "active"
    assert active_delegation.activated_at == t_activate

    # Heir can now authenticate as emergency_delegate; revoking delegation invalidates session
    heir_session = provider.authenticate_with_password(
        email="heir.delegate@example.com",
        password="HeirPass!2026",
        organization_uuid=default_org.public_uuid,
        preferred_role="emergency_delegate",
        as_of=t_activate,
    )
    assert heir_session.actor.active_role == "emergency_delegate"
    assert provider.resolve_session(heir_session.raw_token, as_of=t_activate).active_role == "emergency_delegate"

    # Cross-org isolation on state transitions
    with pytest.raises(EmergencyDelegationError):
        provider.revoke_emergency_delegation(
            delegation.public_uuid,
            organization_uuid=second_org.public_uuid,
            reason="cross_tenant",
            as_of=t_activate,
        )

    # Revoke active -> revoked immediately invalidates heir's session & locks terminal state
    revoked = provider.revoke_emergency_delegation(
        delegation.public_uuid,
        organization_uuid=default_org.public_uuid,
        reason="grantor_returned",
        as_of=t_activate + timedelta(hours=1),
    )
    assert revoked.status == "revoked"
    assert revoked.revocation_reason == "grantor_returned"
    with pytest.raises(InvalidTokenError):
        provider.resolve_session(heir_session.raw_token, as_of=t_activate + timedelta(hours=2))
    with pytest.raises(EmergencyDelegationError):
        provider.activate_emergency_delegation(
            delegation.public_uuid,
            organization_uuid=default_org.public_uuid,
            as_of=t_activate + timedelta(days=1),
        )

    # Expire transition from inactive -> expired and verify terminal lock
    d2 = provider.create_emergency_delegation(
        organization_uuid=default_org.public_uuid,
        grantor_user_uuid=grantor.public_uuid,
        delegate_email="backup@example.com",
        inactivity_threshold_days=30,
    )
    expired = provider.expire_emergency_delegation(
        d2.public_uuid,
        organization_uuid=default_org.public_uuid,
    )
    assert expired.status == "expired"
    with pytest.raises(EmergencyDelegationError):
        provider.revoke_emergency_delegation(
            d2.public_uuid,
            organization_uuid=default_org.public_uuid,
        )


def test_switch_session_role_lifecycle_and_guards(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyIAMRepository(db_session)
    provider = LocalBuiltInAuthProvider.for_testing(repo, default_session_ttl_seconds=3600)

    t0 = datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)
    user = repo.create_user(
        IamUserRecord(
            email="multirole@example.com",
            password_hash=provider.hash_password("MultiRole#2026"),
            ui_language="el",
        )
    )
    assert user.id is not None

    repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=user.id,
            scope_type="building",
            scope_id=10,
            role="building_admin",
        )
    )
    repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=user.id,
            scope_type="unit",
            scope_id=25,
            role="unit_owner",
        )
    )
    repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=user.id,
            scope_type="organization",
            role="accountant",
            expires_at=t0 - timedelta(minutes=5),
        )
    )
    repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=second_org.id,
            user_id=user.id,
            scope_type="lease",
            scope_id=99,
            role="tenant",
        )
    )
    db_session.commit()

    issued = provider.authenticate_with_password(
        email="multirole@example.com",
        password="MultiRole#2026",
        organization_uuid=default_org.public_uuid,
        preferred_role="building_admin",
        ip_address="10.0.0.5",
        as_of=t0,
    )
    magic_link = provider.issue_magic_link(
        organization_uuid=default_org.public_uuid,
        scope_type="lease",
        scope_id=99,
        as_of=t0,
    )
    db_session.commit()

    # Happy path switch building_admin -> unit_owner
    t_switch = t0 + timedelta(minutes=10)
    switched_actor = provider.switch_session_role(
        issued.session_uuid,
        "unit_owner",
        organization_uuid=default_org.public_uuid,
        as_of=t_switch,
    )
    db_session.commit()

    assert switched_actor.user_uuid == user.public_uuid
    assert switched_actor.organization_uuid == default_org.public_uuid
    assert switched_actor.active_role == "unit_owner"
    assert switched_actor.session_uuid == issued.session_uuid
    assert switched_actor.is_magic_link is False

    resolved_after = provider.resolve_session(issued.raw_token, as_of=t_switch + timedelta(minutes=1))
    assert resolved_after.active_role == "unit_owner"

    # Audit log entry recorded
    audit_entries = repo.list_audit_logs(
        default_org.id,
        entity_type="session",
        entity_uuid=issued.session_uuid,
        action="session_role_switched",
    )
    assert len(audit_entries) == 1
    assert audit_entries[0].actor_user_id == user.id
    assert audit_entries[0].ip_address == "10.0.0.5"
    assert audit_entries[0].old_value_json == {"active_role": "building_admin"}
    assert audit_entries[0].new_value_json == {"active_role": "unit_owner"}

    # Unauthorized / ungranted / expired role rejections
    with pytest.raises(InvalidCredentialsError):
        provider.switch_session_role(issued.session_uuid, "org_admin", as_of=t_switch)
    with pytest.raises(InvalidCredentialsError):
        provider.switch_session_role(issued.session_uuid, "tenant", as_of=t_switch)
    with pytest.raises(InvalidCredentialsError):
        provider.switch_session_role(issued.session_uuid, "accountant", as_of=t_switch)
    with pytest.raises(InvalidCredentialsError):
        provider.switch_session_role(issued.session_uuid, "   ", as_of=t_switch)

    # Magic link & empty session_uuid & cross-org rejections
    with pytest.raises(InvalidTokenError):
        provider.switch_session_role(magic_link.magic_link_uuid, "unit_owner", as_of=t_switch)
    with pytest.raises(InvalidTokenError):
        provider.switch_session_role("", "building_admin", as_of=t_switch)
    with pytest.raises(InvalidTokenError):
        provider.switch_session_role(
            issued.session_uuid,
            "building_admin",
            organization_uuid=second_org.public_uuid,
            as_of=t_switch,
        )

    # Expired session rejection
    with pytest.raises(InvalidTokenError):
        provider.switch_session_role(
            issued.session_uuid,
            "building_admin",
            as_of=t0 + timedelta(seconds=3600),
        )

    # Revoked session rejection
    assert provider.revoke_session(issued.session_uuid, organization_uuid=default_org.public_uuid, as_of=t_switch) is True
    db_session.commit()
    with pytest.raises(InvalidTokenError):
        provider.switch_session_role(
            issued.session_uuid,
            "building_admin",
            as_of=t_switch + timedelta(minutes=2),
        )


def test_switch_session_organization_lifecycle_and_role_selection(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyIAMRepository(db_session)
    provider = LocalBuiltInAuthProvider.for_testing(repo, default_session_ttl_seconds=3600)

    t0 = datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)
    user = repo.create_user(
        IamUserRecord(
            email="org-switch@example.com",
            password_hash=provider.hash_password("OrgSwitch#2026"),
        )
    )
    assert user.id is not None

    repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=user.id,
            scope_type="organization",
            role="building_admin",
        )
    )
    repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=second_org.id,
            user_id=user.id,
            scope_type="organization",
            role="building_admin",
        )
    )
    repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=second_org.id,
            user_id=user.id,
            scope_type="organization",
            role="org_admin",
        )
    )
    db_session.commit()

    issued = provider.authenticate_with_password(
        email="org-switch@example.com",
        password="OrgSwitch#2026",
        organization_uuid=default_org.public_uuid,
        preferred_role="building_admin",
        ip_address="10.0.0.5",
        as_of=t0,
    )
    db_session.commit()

    switched = provider.switch_session_organization(
        issued.session_uuid,
        second_org.public_uuid,
        organization_uuid=default_org.public_uuid,
        as_of=t0 + timedelta(minutes=5),
    )
    db_session.commit()

    assert switched.organization_uuid == second_org.public_uuid
    assert switched.active_role == "org_admin"
    assert switched.session_uuid == issued.session_uuid
    assert provider.resolve_session(
        issued.raw_token,
        as_of=t0 + timedelta(minutes=6),
    ).organization_uuid == second_org.public_uuid

    audit_entries = repo.list_audit_logs(
        second_org.id,
        entity_type="session",
        entity_uuid=issued.session_uuid,
        action="session_organization_switched",
    )
    assert len(audit_entries) == 1
    assert audit_entries[0].old_value_json == {
        "organization_uuid": default_org.public_uuid,
        "active_role": "building_admin",
    }
    assert audit_entries[0].new_value_json == {
        "organization_uuid": second_org.public_uuid,
        "active_role": "org_admin",
    }

    provider.switch_session_role(
        issued.session_uuid,
        "building_admin",
        organization_uuid=second_org.public_uuid,
        as_of=t0 + timedelta(minutes=8),
    )
    db_session.commit()
    switched_back = provider.switch_session_organization(
        issued.session_uuid,
        default_org.public_uuid,
        organization_uuid=second_org.public_uuid,
        as_of=t0 + timedelta(minutes=10),
    )
    db_session.commit()
    assert switched_back.organization_uuid == default_org.public_uuid
    assert switched_back.active_role == "building_admin"

    with pytest.raises(InvalidCredentialsError):
        provider.switch_session_organization(
            issued.session_uuid,
            "unknown-org",
            organization_uuid=default_org.public_uuid,
            as_of=t0 + timedelta(minutes=15),
        )
