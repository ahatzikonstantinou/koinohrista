"""Pure hexagonal onboarding service for Invite-to-Claim and Magic-Link-to-Account Upgrade.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import hmac
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime

from app.domain.building import LeasePayerRecord
from app.domain.iam import (
    IamAuditLogRecord,
    IamMagicLinkRecord,
    IamUserRecord,
    IamUserRoleRecord,
)
from app.iam._auth_helpers import (
    DEFAULT_ARGON2_MEMORY_COST,
    DEFAULT_ARGON2_PARALLELISM,
    DEFAULT_ARGON2_TIME_COST,
    TEST_ARGON2_MEMORY_COST,
    TEST_ARGON2_PARALLELISM,
    TEST_ARGON2_TIME_COST,
    Argon2PasswordService,
    ensure_utc,
    hash_token,
    utcnow,
)
from app.iam.interfaces import ActorContext
from app.iam.magic_links import is_invite_claim_permissions
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.services._onboarding_helpers import (
    VALID_ROLE_NAMES,
    ClaimInviteResult,
    OnboardingConflictError,
    OnboardingError,
    OnboardingForbiddenError,
    OnboardingInvalidTokenError,
    OnboardingValidationError,
    UpgradeMagicLinkResult,
    link_lease_payer_if_empty,
    resolve_upgrade_target_role,
    validate_onboarding_email,
    validate_onboarding_password,
)


class OnboardingService:
    """Hexagonal service for one-time Invite-to-Claim and Magic-Link-to-Account upgrades."""

    def __init__(
        self,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort | None = None,
        *,
        password_service: Argon2PasswordService | None = None,
        argon2_time_cost: int = DEFAULT_ARGON2_TIME_COST,
        argon2_memory_cost: int = DEFAULT_ARGON2_MEMORY_COST,
        argon2_parallelism: int = DEFAULT_ARGON2_PARALLELISM,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._passwords = password_service or Argon2PasswordService(
            time_cost=argon2_time_cost,
            memory_cost=argon2_memory_cost,
            parallelism=argon2_parallelism,
        )
        self._now_fn = now_fn or utcnow

    @classmethod
    def for_testing(
        cls,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort | None = None,
        *,
        now_fn: Callable[[], datetime] | None = None,
    ) -> OnboardingService:
        """Create an onboarding service using lightweight Argon2id parameters for fast tests."""
        return cls(
            iam_repo,
            building_repo,
            argon2_time_cost=TEST_ARGON2_TIME_COST,
            argon2_memory_cost=TEST_ARGON2_MEMORY_COST,
            argon2_parallelism=TEST_ARGON2_PARALLELISM,
            now_fn=now_fn,
        )

    def claim_invite(
        self,
        raw_token: str,
        password: str,
        *,
        ip_address: str | None = None,
        as_of: datetime | None = None,
    ) -> ClaimInviteResult:
        """Verify an ``invite_claim`` magic link, set Argon2id password, activate user, and revoke token."""
        if not isinstance(raw_token, str) or not raw_token.strip():
            raise OnboardingInvalidTokenError("Invalid or expired invite token.")

        now = ensure_utc(as_of or self._now_fn())
        token_hash = hash_token(raw_token.strip())
        magic_link = self._iam_repo.get_magic_link_by_token_hash(token_hash)
        if magic_link is None or not hmac.compare_digest(magic_link.token_hash, token_hash):
            raise OnboardingInvalidTokenError("Invalid or expired invite token.")
        if magic_link.revoked_at is not None or ensure_utc(magic_link.expires_at) <= now:
            raise OnboardingInvalidTokenError("Invalid or expired invite token.")
        if magic_link.user_id is None or not is_invite_claim_permissions(magic_link.permissions_json):
            raise OnboardingInvalidTokenError("Invalid or expired invite token.")

        org = self._iam_repo.get_organization_by_id(magic_link.organization_id)
        if org is None or org.id is None or not org.is_active:
            raise OnboardingInvalidTokenError("Organization is inactive.")

        user = self._iam_repo.get_user_by_id(magic_link.user_id)
        if (
            user is None
            or user.id is None
            or user.email.strip().lower().endswith("@anonymized.local")
        ):
            raise OnboardingInvalidTokenError("Invited user account is unavailable.")

        clean_password = validate_onboarding_password(password)
        password_hash = self._passwords.hash_password(clean_password)
        was_active = user.is_active
        had_password = bool(user.password_hash)

        updated_user = self._iam_repo.update_user(
            replace(
                user,
                password_hash=password_hash,
                is_active=True,
                last_active_at=now,
            )
        )
        if updated_user is None or updated_user.id is None:
            raise OnboardingInvalidTokenError("Invited user account is unavailable.")

        self._iam_repo.revoke_magic_link(
            magic_link.public_uuid,
            organization_id=org.id,
            revoked_at=now,
        )

        roles = self._resolve_or_grant_invite_roles(
            org_id=org.id,
            user_id=updated_user.id,
            magic_link=magic_link,
            now=now,
        )
        declared_role = str(magic_link.permissions_json.get("role") or "").strip()
        preferred_role = (
            declared_role
            if declared_role and any(r.role == declared_role for r in roles)
            else roles[0].role
        )

        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org.id,
                actor_user_id=updated_user.id,
                actor_magic_link_id=magic_link.id,
                ip_address=ip_address,
                action="invite_claimed",
                entity_type="user",
                entity_uuid=updated_user.public_uuid,
                old_value_json={
                    "is_active": was_active,
                    "has_password": had_password,
                },
                new_value_json={
                    "user_uuid": updated_user.public_uuid,
                    "email": updated_user.email,
                    "is_active": True,
                    "has_password": True,
                    "magic_link_uuid": magic_link.public_uuid,
                    "roles": [r.role for r in roles],
                },
                created_at=now,
            )
        )
        return ClaimInviteResult(
            organization=org,
            user=updated_user,
            roles=roles,
            magic_link_uuid=magic_link.public_uuid,
            preferred_role=preferred_role,
        )

    def upgrade_magic_link(
        self,
        actor: ActorContext,
        email: str,
        password: str,
        *,
        revoke_magic_link: bool = False,
        ip_address: str | None = None,
        as_of: datetime | None = None,
    ) -> UpgradeMagicLinkResult:
        """Upgrade an active magic-link actor into a password-backed ``IamUser`` without losing history."""
        if not actor.is_magic_link or not isinstance(actor.magic_link_scope, Mapping):
            raise OnboardingForbiddenError("Magic-link authentication is required to upgrade.")

        clean_email = validate_onboarding_email(email)
        clean_password = validate_onboarding_password(password)
        now = ensure_utc(as_of or self._now_fn())

        org = self._iam_repo.get_organization_by_uuid(actor.organization_uuid)
        if org is None or org.id is None or not org.is_active:
            raise OnboardingInvalidTokenError("Organization is inactive.")

        ml_uuid = actor.magic_link_scope.get("magic_link_uuid")
        if not isinstance(ml_uuid, str) or not ml_uuid.strip():
            raise OnboardingInvalidTokenError("Missing magic link identifier.")

        magic_link = self._iam_repo.get_magic_link_by_uuid(ml_uuid.strip(), organization_id=org.id)
        if (
            magic_link is None
            or magic_link.revoked_at is not None
            or ensure_utc(magic_link.expires_at) <= now
            or is_invite_claim_permissions(magic_link.permissions_json)
        ):
            raise OnboardingInvalidTokenError("Magic link is invalid, expired, or revoked.")

        target_role, is_read_only = resolve_upgrade_target_role(
            self._building_repo,
            org_id=org.id,
            magic_link=magic_link,
        )
        user, created_new_user = self._resolve_or_create_upgrade_user(
            actor=actor,
            magic_link=magic_link,
            clean_email=clean_email,
            clean_password=clean_password,
            now=now,
        )
        assert user.id is not None

        assigned_role = self._ensure_scoped_role(
            org_id=org.id,
            user_id=user.id,
            scope_type=magic_link.scope_type,
            scope_id=magic_link.scope_id,
            role_name=target_role,
            is_read_only=is_read_only,
            now=now,
        )

        linked_payer: LeasePayerRecord | None = None
        if magic_link.scope_type == "lease" and magic_link.scope_id is not None:
            linked_payer = link_lease_payer_if_empty(
                self._building_repo,
                org_id=org.id,
                lease_id=magic_link.scope_id,
                user_id=user.id,
                permissions=magic_link.permissions_json,
            )

        magic_link_revoked = False
        if revoke_magic_link:
            revoked = self._iam_repo.revoke_magic_link(
                magic_link.public_uuid,
                organization_id=org.id,
                revoked_at=now,
            )
            magic_link_revoked = revoked is not None

        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org.id,
                actor_user_id=user.id,
                actor_magic_link_id=magic_link.id,
                ip_address=ip_address,
                action="magic_link_upgraded",
                entity_type="user",
                entity_uuid=user.public_uuid,
                new_value_json={
                    "user_uuid": user.public_uuid,
                    "email": user.email,
                    "scope_type": magic_link.scope_type,
                    "scope_id": magic_link.scope_id,
                    "role": assigned_role.role,
                    "created_new_user": created_new_user,
                    "linked_lease_payer_uuid": (
                        linked_payer.public_uuid if linked_payer is not None else None
                    ),
                    "magic_link_uuid": magic_link.public_uuid,
                    "magic_link_revoked": magic_link_revoked,
                },
                created_at=now,
            )
        )
        return UpgradeMagicLinkResult(
            organization=org,
            user=user,
            assigned_role=assigned_role,
            linked_lease_payer=linked_payer,
            magic_link_revoked=magic_link_revoked,
            created_new_user=created_new_user,
        )

    def _resolve_or_grant_invite_roles(
        self,
        *,
        org_id: int,
        user_id: int,
        magic_link: IamMagicLinkRecord,
        now: datetime,
    ) -> tuple[IamUserRoleRecord, ...]:
        roles = self._iam_repo.list_active_user_roles(user_id, organization_id=org_id, as_of=now)
        if roles:
            return tuple(roles)

        declared_role = str(magic_link.permissions_json.get("role") or "").strip()
        if declared_role in VALID_ROLE_NAMES:
            granted = self._iam_repo.grant_user_role(
                IamUserRoleRecord(
                    organization_id=org_id,
                    user_id=user_id,
                    scope_type=magic_link.scope_type,
                    scope_id=magic_link.scope_id,
                    role=declared_role,
                    is_read_only=bool(magic_link.permissions_json.get("is_read_only", False)),
                    granted_by_user_id=user_id,
                )
            )
            return (granted,)

        raise OnboardingValidationError("Invited account has no active roles.")

    def _resolve_or_create_upgrade_user(
        self,
        *,
        actor: ActorContext,
        magic_link: IamMagicLinkRecord,
        clean_email: str,
        clean_password: str,
        now: datetime,
    ) -> tuple[IamUserRecord, bool]:
        existing_by_email = self._iam_repo.get_user_by_email(clean_email)

        if magic_link.user_id is not None:
            linked_user = self._iam_repo.get_user_by_id(magic_link.user_id)
            if linked_user is None or linked_user.id is None or not linked_user.is_active:
                raise OnboardingInvalidTokenError("Linked user account is inactive.")
            if linked_user.password_hash:
                if (
                    linked_user.email.strip().lower() != clean_email
                    or not self._passwords.verify_password(clean_password, linked_user.password_hash)
                ):
                    raise OnboardingConflictError(
                        "An account with this email already exists.",
                        error_key="errors.email_already_exists",
                    )
                touched = self._iam_repo.touch_user_last_active(linked_user.id, at=now)
                return (touched or linked_user), False

            if existing_by_email is not None and existing_by_email.id != linked_user.id:
                raise OnboardingConflictError(
                    "An account with this email already exists.",
                    error_key="errors.email_already_exists",
                )
            updated = self._iam_repo.update_user(
                replace(
                    linked_user,
                    email=clean_email,
                    password_hash=self._passwords.hash_password(clean_password),
                    is_active=True,
                    last_active_at=now,
                )
            )
            assert updated is not None
            return updated, False

        if existing_by_email is not None:
            if (
                existing_by_email.id is None
                or not existing_by_email.is_active
                or not existing_by_email.password_hash
                or not self._passwords.verify_password(clean_password, existing_by_email.password_hash)
            ):
                raise OnboardingConflictError(
                    "An account with this email already exists.",
                    error_key="errors.email_already_exists",
                )
            touched = self._iam_repo.touch_user_last_active(existing_by_email.id, at=now)
            return (touched or existing_by_email), False

        pack = actor.user_locale_pack if isinstance(actor.user_locale_pack, Mapping) else {}
        locale_country = str(pack.get("locale_country_code") or "GR").strip().upper() or "GR"
        ui_language = str(pack.get("ui_language") or "el").strip().lower() or "el"
        if ui_language not in {"el", "en"}:
            ui_language = "el"
        currency = str(pack.get("reporting_currency") or "EUR").strip().upper() or "EUR"
        tax_country = str(pack.get("tax_residence_country") or locale_country).strip().upper() or "GR"
        messaging = str(pack.get("preferred_messaging") or "email").strip().lower() or "email"

        created = self._iam_repo.create_user(
            IamUserRecord(
                email=clean_email,
                password_hash=self._passwords.hash_password(clean_password),
                locale_country_code=locale_country[:4],
                ui_language=ui_language,
                reporting_currency=currency[:3],
                tax_residence_country=tax_country[:4],
                preferred_messaging=messaging[:32],
                last_active_at=now,
                is_active=True,
                is_platform_admin=False,
            )
        )
        return created, True

    def _ensure_scoped_role(
        self,
        *,
        org_id: int,
        user_id: int,
        scope_type: str,
        scope_id: int | None,
        role_name: str,
        is_read_only: bool,
        now: datetime,
    ) -> IamUserRoleRecord:
        existing_roles = self._iam_repo.list_active_user_roles(
            user_id,
            organization_id=org_id,
            as_of=now,
        )
        for existing in existing_roles:
            if (
                existing.scope_type == scope_type
                and existing.scope_id == scope_id
                and existing.role == role_name
            ):
                return existing

        return self._iam_repo.grant_user_role(
            IamUserRoleRecord(
                organization_id=org_id,
                user_id=user_id,
                scope_type=scope_type,
                scope_id=scope_id,
                role=role_name,
                is_read_only=is_read_only,
                granted_by_user_id=user_id,
            )
        )


__all__ = [
    "ClaimInviteResult",
    "OnboardingConflictError",
    "OnboardingError",
    "OnboardingForbiddenError",
    "OnboardingInvalidTokenError",
    "OnboardingService",
    "OnboardingValidationError",
    "UpgradeMagicLinkResult",
]
