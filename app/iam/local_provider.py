"""Local built-in FOSS authentication provider (Argon2id, sessions, magic links, Break-Glass).

Depends solely on ``IAMRepositoryPort`` and ``app.domain.iam`` — zero SQLAlchemy
or FastAPI imports.
"""

from __future__ import annotations

import hmac
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from argon2 import PasswordHasher

from app.domain.iam import (
    IamAuditLogRecord,
    IamEmergencyDelegationRecord,
    IamOrganizationRecord,
    IamSessionRecord,
    IamUserRecord,
)
from app.iam._auth_helpers import (
    DEFAULT_ARGON2_MEMORY_COST,
    DEFAULT_ARGON2_PARALLELISM,
    DEFAULT_ARGON2_TIME_COST,
    TEST_ARGON2_MEMORY_COST,
    TEST_ARGON2_PARALLELISM,
    TEST_ARGON2_TIME_COST,
    Argon2PasswordService,
    build_user_locale_pack,
    ensure_utc,
    generate_raw_token,
    hash_token,
    resolve_optional_org_id,
    select_organization_switch_role,
    utcnow,
)
from app.iam.break_glass import DEFAULT_EMERGENCY_GRACE_DAYS, BreakGlassService
from app.iam.interfaces import (
    ActorContext,
    InvalidCredentialsError,
    InvalidTokenError,
    IssuedMagicLink,
    IssuedSession,
)
from app.iam.magic_links import DEFAULT_MAGIC_LINK_TTL_SECONDS, MagicLinkService
from app.repositories.iam_interfaces import IAMRepositoryPort

DEFAULT_SESSION_TTL_SECONDS = 12 * 3600


class LocalBuiltInAuthProvider:
    """Built-in FOSS IAM provider backed by ``IAMRepositoryPort`` and Argon2id."""

    def __init__(
        self,
        repo: IAMRepositoryPort,
        *,
        password_hasher: PasswordHasher | None = None,
        argon2_time_cost: int = DEFAULT_ARGON2_TIME_COST,
        argon2_memory_cost: int = DEFAULT_ARGON2_MEMORY_COST,
        argon2_parallelism: int = DEFAULT_ARGON2_PARALLELISM,
        default_session_ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS,
        default_magic_link_ttl_seconds: int = DEFAULT_MAGIC_LINK_TTL_SECONDS,
    ) -> None:
        if default_session_ttl_seconds <= 0:
            raise ValueError("default_session_ttl_seconds must be positive")
        self._repo = repo
        self._passwords = Argon2PasswordService(
            password_hasher=password_hasher,
            time_cost=argon2_time_cost,
            memory_cost=argon2_memory_cost,
            parallelism=argon2_parallelism,
        )
        self._magic_links = MagicLinkService(repo, default_ttl_seconds=default_magic_link_ttl_seconds)
        self._break_glass = BreakGlassService(repo)
        self._default_session_ttl_seconds = default_session_ttl_seconds

    @classmethod
    def for_testing(
        cls,
        repo: IAMRepositoryPort,
        *,
        default_session_ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS,
        default_magic_link_ttl_seconds: int = DEFAULT_MAGIC_LINK_TTL_SECONDS,
    ) -> LocalBuiltInAuthProvider:
        """Create a provider with lightweight Argon2id parameters for fast tests."""
        return cls(
            repo,
            argon2_time_cost=TEST_ARGON2_TIME_COST,
            argon2_memory_cost=TEST_ARGON2_MEMORY_COST,
            argon2_parallelism=TEST_ARGON2_PARALLELISM,
            default_session_ttl_seconds=default_session_ttl_seconds,
            default_magic_link_ttl_seconds=default_magic_link_ttl_seconds,
        )

    # --- Password Hashing & Verification ---

    def hash_password(self, password: str) -> str:
        """Hash a non-empty password using Argon2id."""
        return self._passwords.hash_password(password)

    def verify_password(self, password: str, password_hash: str) -> bool:
        """Verify a candidate password against a stored Argon2 hash."""
        return self._passwords.verify_password(password, password_hash)

    def needs_rehash(self, password_hash: str) -> bool:
        """Return True if the stored Argon2 hash uses outdated parameters."""
        return self._passwords.needs_rehash(password_hash)

    # --- Sessions & Password Authentication ---

    def authenticate_with_password(
        self,
        *,
        email: str,
        password: str,
        organization_uuid: str | None = None,
        preferred_role: str | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
        ttl_seconds: int | None = None,
        as_of: datetime | None = None,
    ) -> IssuedSession:
        """Verify email/password, perform transparent Argon2 rehash, and issue a session."""
        normalized_email = email.strip().lower()
        user = self._repo.get_user_by_email(normalized_email) if normalized_email else None
        if user is None or user.id is None or not user.password_hash:
            self._passwords.run_dummy_verify(password)
            raise InvalidCredentialsError("Invalid email or password.")
        if not self.verify_password(password, user.password_hash):
            raise InvalidCredentialsError("Invalid email or password.")
        if not user.is_active:
            raise InvalidCredentialsError("User account is inactive.")

        now = ensure_utc(as_of or utcnow())
        org, selected_role = self._resolve_user_org_and_role(
            user=user, organization_uuid=organization_uuid, preferred_role=preferred_role, as_of=now
        )
        if self.needs_rehash(user.password_hash):
            updated = self._repo.update_user(replace(user, password_hash=self.hash_password(password)))
            if updated is not None:
                user = updated

        return self._touch_and_issue_session(
            user=user,
            org=org,
            active_role=selected_role,
            ip_address=ip_address,
            user_agent=user_agent,
            ttl_seconds=ttl_seconds,
            now=now,
        )

    def create_session_for_user(
        self,
        *,
        user_uuid: str,
        organization_uuid: str,
        active_role: str | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
        ttl_seconds: int | None = None,
        as_of: datetime | None = None,
    ) -> IssuedSession:
        """Issue a session for an already-verified user (e.g. Passkey/2FA/tests)."""
        user = self._repo.get_user_by_uuid(user_uuid)
        if user is None or user.id is None or not user.is_active:
            raise InvalidCredentialsError("User account not found or inactive.")

        now = ensure_utc(as_of or utcnow())
        org, selected_role = self._resolve_user_org_and_role(
            user=user, organization_uuid=organization_uuid, preferred_role=active_role, as_of=now
        )
        return self._touch_and_issue_session(
            user=user,
            org=org,
            active_role=selected_role,
            ip_address=ip_address,
            user_agent=user_agent,
            ttl_seconds=ttl_seconds,
            now=now,
        )

    def resolve_session(
        self,
        raw_token: str,
        *,
        as_of: datetime | None = None,
        touch_last_seen: bool = True,
    ) -> ActorContext:
        """Resolve a raw 256-bit session token into an immutable ActorContext."""
        if not isinstance(raw_token, str) or not raw_token.strip():
            raise InvalidTokenError("Missing session token.")

        token_hash = hash_token(raw_token.strip())
        session = self._repo.get_session_by_token_hash(token_hash)
        if session is None or not hmac.compare_digest(session.token_hash, token_hash):
            raise InvalidTokenError("Invalid session token.")
        if session.revoked_at is not None:
            raise InvalidTokenError("Session has been revoked.")

        now = ensure_utc(as_of or utcnow())
        if ensure_utc(session.expires_at) <= now:
            raise InvalidTokenError("Session has expired.")

        org = self._repo.get_organization_by_id(session.organization_id)
        if org is None or org.id is None or not org.is_active:
            raise InvalidTokenError("Organization is inactive.")

        user = self._repo.get_user_by_id(session.user_id)
        if user is None or user.id is None or not user.is_active:
            raise InvalidTokenError("User account is inactive.")

        if not self._user_holds_active_role(
            user=user, organization_id=org.id, role_name=session.active_role, as_of=now
        ):
            raise InvalidTokenError("Session role is no longer active.")

        if touch_last_seen:
            self._repo.touch_session_last_seen(session.public_uuid, organization_id=org.id, at=now)
            self._repo.touch_user_last_active(user.id, at=now)

        return ActorContext(
            user_uuid=user.public_uuid,
            organization_uuid=org.public_uuid,
            active_role=session.active_role,
            user_locale_pack=build_user_locale_pack(user),
            is_magic_link=False,
            magic_link_scope=None,
            session_uuid=session.public_uuid,
        )

    def switch_session_role(
        self,
        session_uuid: str,
        target_role: str,
        *,
        organization_uuid: str | None = None,
        as_of: datetime | None = None,
    ) -> ActorContext:
        """Switch an active non-magic-link session's ``active_role`` and append an audit log."""
        if not isinstance(session_uuid, str) or not session_uuid.strip():
            raise InvalidTokenError("Missing session identifier.")
        stripped_session_uuid = session_uuid.strip()

        ok, org_id = resolve_optional_org_id(self._repo, organization_uuid)
        if not ok:
            raise InvalidTokenError("Session not found.")

        if self._repo.get_magic_link_by_uuid(stripped_session_uuid, organization_id=org_id) is not None:
            raise InvalidTokenError("Magic-link actors cannot switch session roles.")

        session = self._repo.get_session_by_uuid(stripped_session_uuid, organization_id=org_id)
        if session is None:
            raise InvalidTokenError("Session not found.")
        if session.revoked_at is not None:
            raise InvalidTokenError("Session has been revoked.")

        now = ensure_utc(as_of or utcnow())
        if ensure_utc(session.expires_at) <= now:
            raise InvalidTokenError("Session has expired.")

        org = self._repo.get_organization_by_id(session.organization_id)
        if org is None or org.id is None or not org.is_active:
            raise InvalidTokenError("Organization is inactive.")

        user = self._repo.get_user_by_id(session.user_id)
        if user is None or user.id is None or not user.is_active:
            raise InvalidTokenError("User account is inactive.")

        normalized_target = target_role.strip() if isinstance(target_role, str) else ""
        if not normalized_target:
            raise InvalidCredentialsError("Target role must not be empty.")

        if not self._user_holds_active_role(
            user=user,
            organization_id=org.id,
            role_name=normalized_target,
            as_of=now,
        ):
            raise InvalidCredentialsError("Requested role is not granted to user.")

        previous_role = session.active_role
        updated_session = self._repo.update_session_active_role(
            session.public_uuid,
            normalized_target,
            organization_id=org.id,
            at=now,
        )
        if updated_session is None:
            raise InvalidTokenError("Session not found.")

        self._repo.touch_user_last_active(user.id, at=now)
        self._repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org.id,
                actor_user_id=user.id,
                actor_magic_link_id=None,
                ip_address=session.ip_address,
                action="session_role_switched",
                entity_type="session",
                entity_uuid=updated_session.public_uuid,
                old_value_json={"active_role": previous_role},
                new_value_json={"active_role": updated_session.active_role},
                created_at=now,
            )
        )

        return ActorContext(
            user_uuid=user.public_uuid,
            organization_uuid=org.public_uuid,
            active_role=updated_session.active_role,
            user_locale_pack=build_user_locale_pack(user),
            is_magic_link=False,
            magic_link_scope=None,
            session_uuid=updated_session.public_uuid,
        )

    def switch_session_organization(
        self,
        session_uuid: str,
        target_organization_uuid: str,
        *,
        organization_uuid: str | None = None,
        as_of: datetime | None = None,
    ) -> ActorContext:
        """Move an active non-magic-link session to a granted target organization."""
        if not isinstance(session_uuid, str) or not session_uuid.strip():
            raise InvalidTokenError("Missing session identifier.")
        stripped_session_uuid = session_uuid.strip()

        ok, current_org_id = resolve_optional_org_id(self._repo, organization_uuid)
        if not ok:
            raise InvalidTokenError("Session not found.")

        if self._repo.get_magic_link_by_uuid(
            stripped_session_uuid,
            organization_id=current_org_id,
        ) is not None:
            raise InvalidTokenError("Magic-link actors cannot switch organizations.")

        session = self._repo.get_session_by_uuid(
            stripped_session_uuid,
            organization_id=current_org_id,
        )
        if session is None:
            raise InvalidTokenError("Session not found.")
        if session.revoked_at is not None:
            raise InvalidTokenError("Session has been revoked.")

        now = ensure_utc(as_of or utcnow())
        if ensure_utc(session.expires_at) <= now:
            raise InvalidTokenError("Session has expired.")

        current_org = self._repo.get_organization_by_id(session.organization_id)
        if current_org is None or current_org.id is None or not current_org.is_active:
            raise InvalidTokenError("Organization is inactive.")

        try:
            target_uuid = target_organization_uuid.strip()
            UUID(target_uuid)
        except (AttributeError, ValueError) as exc:
            raise InvalidCredentialsError("Target organization is unavailable.") from exc
        target_org = self._repo.get_organization_by_uuid(target_uuid)
        if target_org is None or target_org.id is None or not target_org.is_active:
            raise InvalidCredentialsError("Target organization is unavailable.")

        user = self._repo.get_user_by_id(session.user_id)
        if user is None or user.id is None or not user.is_active:
            raise InvalidTokenError("User account is inactive.")

        target_roles = self._repo.list_active_user_roles(
            user.id,
            organization_id=target_org.id,
            as_of=now,
        )
        selected_role = select_organization_switch_role(
            (role.role for role in target_roles),
            session.active_role,
        )
        if selected_role is None:
            raise InvalidCredentialsError("User has no active role in target organization.")

        updated_session = self._repo.update_session_organization_and_role(
            session.public_uuid,
            target_org.id,
            selected_role,
            organization_id=current_org.id,
            at=now,
        )
        if updated_session is None:
            raise InvalidTokenError("Session not found.")

        self._repo.touch_user_last_active(user.id, at=now)
        self._repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=target_org.id,
                actor_user_id=user.id,
                actor_magic_link_id=None,
                ip_address=session.ip_address,
                action="session_organization_switched",
                entity_type="session",
                entity_uuid=updated_session.public_uuid,
                old_value_json={
                    "organization_uuid": current_org.public_uuid,
                    "active_role": session.active_role,
                },
                new_value_json={
                    "organization_uuid": target_org.public_uuid,
                    "active_role": updated_session.active_role,
                },
                created_at=now,
            )
        )

        return ActorContext(
            user_uuid=user.public_uuid,
            organization_uuid=target_org.public_uuid,
            active_role=updated_session.active_role,
            user_locale_pack=build_user_locale_pack(user),
            is_magic_link=False,
            magic_link_scope=None,
            session_uuid=updated_session.public_uuid,
        )

    def revoke_session(
        self,
        session_uuid: str,
        *,
        organization_uuid: str | None = None,
        as_of: datetime | None = None,
    ) -> bool:
        """Revoke a session by its public_uuid."""
        ok, org_id = resolve_optional_org_id(self._repo, organization_uuid)
        if not ok:
            return False
        revoked = self._repo.revoke_session(
            session_uuid, organization_id=org_id, revoked_at=ensure_utc(as_of or utcnow())
        )
        return revoked is not None

    def revoke_session_by_token(self, raw_token: str, *, as_of: datetime | None = None) -> bool:
        """Revoke a session given its raw cookie secret token."""
        if not isinstance(raw_token, str) or not raw_token.strip():
            return False
        session = self._repo.get_session_by_token_hash(hash_token(raw_token.strip()))
        if session is None:
            return False
        revoked = self._repo.revoke_session(
            session.public_uuid,
            organization_id=session.organization_id,
            revoked_at=ensure_utc(as_of or utcnow()),
        )
        return revoked is not None

    def revoke_all_user_sessions(
        self,
        user_uuid: str,
        *,
        organization_uuid: str | None = None,
        as_of: datetime | None = None,
    ) -> int:
        """Revoke all active sessions for a user (optionally scoped to one organization)."""
        user = self._repo.get_user_by_uuid(user_uuid)
        if user is None or user.id is None:
            return 0
        ok, org_id = resolve_optional_org_id(self._repo, organization_uuid)
        if not ok:
            return 0
        return self._repo.revoke_all_sessions_for_user(
            user.id, organization_id=org_id, revoked_at=ensure_utc(as_of or utcnow())
        )

    # --- 256-bit Magic Links ---

    def issue_magic_link(
        self,
        *,
        organization_uuid: str,
        scope_type: str,
        scope_id: int | None = None,
        user_uuid: str | None = None,
        permissions: dict[str, Any] | None = None,
        ttl_seconds: int | None = None,
        as_of: datetime | None = None,
    ) -> IssuedMagicLink:
        """Issue a scoped 256-bit magic link, persisting only its SHA-256 token_hash."""
        return self._magic_links.issue(
            organization_uuid=organization_uuid, scope_type=scope_type, scope_id=scope_id,
            user_uuid=user_uuid, permissions=permissions, ttl_seconds=ttl_seconds, as_of=as_of,
        )

    def resolve_magic_link(self, raw_token: str, *, as_of: datetime | None = None) -> ActorContext:
        """Resolve a 256-bit magic link token into a scoped ActorContext."""
        return self._magic_links.resolve(raw_token, as_of=as_of)

    def revoke_magic_link(
        self,
        magic_link_uuid: str,
        *,
        organization_uuid: str | None = None,
        as_of: datetime | None = None,
    ) -> bool:
        """Revoke a magic link by its public_uuid."""
        return self._magic_links.revoke(
            magic_link_uuid, organization_uuid=organization_uuid, as_of=as_of
        )

    # --- Break-Glass Emergency Delegation State Machine ---

    def create_emergency_delegation(
        self,
        *,
        organization_uuid: str,
        grantor_user_uuid: str,
        delegate_email: str,
        scope_type: str = "organization",
        scope_id: int | None = None,
        inactivity_threshold_days: int | None = None,
    ) -> IamEmergencyDelegationRecord:
        """Register an inactive Break-Glass emergency delegation for a grantor."""
        return self._break_glass.create_delegation(
            organization_uuid=organization_uuid, grantor_user_uuid=grantor_user_uuid,
            delegate_email=delegate_email, scope_type=scope_type, scope_id=scope_id,
            inactivity_threshold_days=inactivity_threshold_days,
        )

    def trigger_emergency_delegation(
        self,
        delegation_uuid: str,
        *,
        organization_uuid: str,
        grace_period_days: int = DEFAULT_EMERGENCY_GRACE_DAYS,
        grace_ends_at: datetime | None = None,
        as_of: datetime | None = None,
    ) -> IamEmergencyDelegationRecord:
        """Transition ``inactive -> pending_grace`` after verifying grantor inactivity threshold."""
        return self._break_glass.trigger_delegation(
            delegation_uuid, organization_uuid=organization_uuid,
            grace_period_days=grace_period_days, grace_ends_at=grace_ends_at, as_of=as_of,
        )

    def activate_emergency_delegation(
        self,
        delegation_uuid: str,
        *,
        organization_uuid: str,
        as_of: datetime | None = None,
    ) -> IamEmergencyDelegationRecord:
        """Transition ``pending_grace -> active`` once grace_ends_at has elapsed."""
        return self._break_glass.activate_delegation(
            delegation_uuid, organization_uuid=organization_uuid, as_of=as_of
        )

    def revoke_emergency_delegation(
        self,
        delegation_uuid: str,
        *,
        organization_uuid: str,
        reason: str | None = None,
        as_of: datetime | None = None,
    ) -> IamEmergencyDelegationRecord:
        """Transition ``inactive | pending_grace | active -> revoked``."""
        return self._break_glass.revoke_delegation(
            delegation_uuid, organization_uuid=organization_uuid, reason=reason, as_of=as_of
        )

    def expire_emergency_delegation(
        self, delegation_uuid: str, *, organization_uuid: str
    ) -> IamEmergencyDelegationRecord:
        """Transition ``inactive | pending_grace | active -> expired``."""
        return self._break_glass.expire_delegation(delegation_uuid, organization_uuid=organization_uuid)

    # --- Internal Helpers ---

    def _resolve_user_org_and_role(
        self,
        *,
        user: IamUserRecord,
        organization_uuid: str | None,
        preferred_role: str | None,
        as_of: datetime,
    ) -> tuple[IamOrganizationRecord, str]:
        assert user.id is not None
        org_filter_id: int | None = None
        org_cache: dict[int, IamOrganizationRecord] = {}
        if organization_uuid is not None:
            org = self._repo.get_organization_by_uuid(organization_uuid)
            if org is None or org.id is None or not org.is_active:
                raise InvalidCredentialsError("Organization not available.")
            org_filter_id = org.id
            org_cache[org.id] = org

        candidates: list[tuple[IamOrganizationRecord, str]] = []
        for role_rec in self._repo.list_active_user_roles(user.id, organization_id=org_filter_id, as_of=as_of):
            org = org_cache.get(role_rec.organization_id)
            if org is None:
                fetched = self._repo.get_organization_by_id(role_rec.organization_id)
                if fetched is not None:
                    org_cache[role_rec.organization_id] = fetched
                    org = fetched
            if org is not None and org.is_active:
                candidates.append((org, role_rec.role))

        if preferred_role is not None:
            for org, role_name in candidates:
                if role_name == preferred_role:
                    return org, role_name
            if preferred_role == "emergency_delegate":
                deleg_org = self._first_active_delegation_org(user, organization_id=org_filter_id)
                if deleg_org is not None:
                    return deleg_org, "emergency_delegate"
            raise InvalidCredentialsError("Requested role is not granted to user.")

        if candidates:
            return candidates[0]
        deleg_org = self._first_active_delegation_org(user, organization_id=org_filter_id)
        if deleg_org is not None:
            return deleg_org, "emergency_delegate"
        raise InvalidCredentialsError("User has no active role in target organization.")

    def _first_active_delegation_org(
        self, user: IamUserRecord, *, organization_id: int | None = None
    ) -> IamOrganizationRecord | None:
        for delegation in self._break_glass.active_delegations_for_user(user, organization_id=organization_id):
            org = self._repo.get_organization_by_id(delegation.organization_id)
            if org is not None and org.is_active:
                return org
        return None

    def _user_holds_active_role(
        self, *, user: IamUserRecord, organization_id: int, role_name: str, as_of: datetime
    ) -> bool:
        assert user.id is not None
        if role_name == "emergency_delegate":
            return bool(self._break_glass.active_delegations_for_user(user, organization_id=organization_id))
        active_roles = self._repo.list_active_user_roles(user.id, organization_id=organization_id, as_of=as_of)
        return any(r.role == role_name for r in active_roles)

    def _touch_and_issue_session(
        self,
        *,
        user: IamUserRecord,
        org: IamOrganizationRecord,
        active_role: str,
        ip_address: str | None,
        user_agent: str | None,
        ttl_seconds: int | None,
        now: datetime,
    ) -> IssuedSession:
        assert user.id is not None and org.id is not None
        user = self._repo.touch_user_last_active(user.id, at=now) or user
        effective_ttl = self._default_session_ttl_seconds if ttl_seconds is None else ttl_seconds
        if effective_ttl <= 0:
            raise ValueError("ttl_seconds must be positive")

        raw_token = generate_raw_token()
        created = self._repo.create_session(
            IamSessionRecord(
                token_hash=hash_token(raw_token),
                organization_id=org.id,
                user_id=user.id,
                active_role=active_role,
                ip_address=ip_address,
                user_agent=user_agent,
                expires_at=now + timedelta(seconds=effective_ttl),
                last_seen_at=now,
            )
        )
        return IssuedSession(
            raw_token=raw_token,
            session_uuid=created.public_uuid,
            expires_at=created.expires_at,
            actor=ActorContext(
                user_uuid=user.public_uuid,
                organization_uuid=org.public_uuid,
                active_role=created.active_role,
                user_locale_pack=build_user_locale_pack(user),
                is_magic_link=False,
                magic_link_scope=None,
                session_uuid=created.public_uuid,
            ),
        )
