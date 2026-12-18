"""Pure hexagonal IAM Administration Service (Users, GDPR, Silo Delegations & Magic Links).

Enforces strict ``org_admin`` user lifecycle + GDPR anonymization, 3-Silo RBAC role
delegation with 404 Zero Enumeration (``org_admin``, ``building_admin``, ``unit_owner``),
Invite-to-Claim 7-day tokens, 1-click Magic Link rotation, and append-only ``IamAuditLog``.
Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any

from app.domain.iam import (
    IamAuditLogRecord,
    IamMagicLinkRecord,
    IamOrganizationRecord,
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
    utcnow,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.magic_links import MagicLinkService, is_invite_claim_permissions
from app.iam.policy_engine import SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.services._iam_admin_helpers import (
    DEFAULT_INVITE_TTL_DAYS,
    READ_ONLY_FORCED_ROLES,
    SECONDS_PER_DAY,
    AnonymizeUserResult,
    CreateUserResult,
    IamAdminConflictError,
    IamAdminValidationError,
    IssuedMagicLinkView,
    OrganizationUserView,
    RoleGrantSpec,
    build_organization_user_view,
    count_other_active_org_admins,
    is_anonymized_user,
    parse_role_grant_spec,
    validate_admin_email,
    validate_admin_language,
    validate_admin_password,
    validate_optional_phone_e164,
    validate_role_name,
    validate_ttl_days,
)
from app.services._iam_admin_links import _IamAdminMagicLinksMixin
from app.services._iam_admin_scopes import (
    ResolvedScope,
    _IamAdminRolesMixin,
    resolve_scope_by_id,
    resolve_scope_by_uuid,
)
from app.services._property_auth import normalize_uuid_or_404, resolve_org_and_user

class IamAdminService(_IamAdminRolesMixin, _IamAdminMagicLinksMixin):
    """Hexagonal service for organization user lifecycle, Silo delegations, and magic links."""

    def __init__(
        self,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort,
        *,
        policy_engine: SiloPolicyEngine | None = None,
        password_service: Argon2PasswordService | None = None,
        argon2_time_cost: int = DEFAULT_ARGON2_TIME_COST,
        argon2_memory_cost: int = DEFAULT_ARGON2_MEMORY_COST,
        argon2_parallelism: int = DEFAULT_ARGON2_PARALLELISM,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._policy_engine = policy_engine or SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)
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
        building_repo: BuildingRepositoryPort,
        *,
        policy_engine: SiloPolicyEngine | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> IamAdminService:
        """Create an admin service using lightweight Argon2id parameters for fast tests."""
        return cls(
            iam_repo,
            building_repo,
            policy_engine=policy_engine,
            argon2_time_cost=TEST_ARGON2_TIME_COST,
            argon2_memory_cost=TEST_ARGON2_MEMORY_COST,
            argon2_parallelism=TEST_ARGON2_PARALLELISM,
            now_fn=now_fn,
        )

    def _now(self, as_of: datetime | None = None) -> datetime:
        return ensure_utc(as_of or self._now_fn())

    def _resolve_actor(
        self, actor: ActorContext, *, now: datetime, require_write: bool = True, require_org_admin: bool = False,
    ) -> tuple[IamOrganizationRecord, IamUserRecord, str]:
        org, acting_user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and acting_user.id is not None
        active_roles = [
            r for r in self._iam_repo.list_active_user_roles(acting_user.id, organization_id=org.id, as_of=now)
            if r.role == role
        ]
        if not active_roles:
            raise SiloAccessDeniedError("Actor holds no active matching role.")
        if require_org_admin and (role != "org_admin" or not any(r.scope_type == "organization" for r in active_roles)):
            raise SiloAccessDeniedError("Organization admin privileges required.")
        if require_write and all(r.is_read_only for r in active_roles):
            raise SiloAccessDeniedError("Read-only access cannot perform write operations.")
        return org, acting_user, role

    def _require_org_member(self, org_id: int, user_uuid: str) -> IamUserRecord:
        clean_uuid = normalize_uuid_or_404(user_uuid)
        user = self._iam_repo.get_user_by_uuid(clean_uuid)
        if user is None or user.id is None:
            raise SiloAccessDeniedError("Target not found.")
        if not any(r.user_id == user.id for r in self._iam_repo.list_user_roles_for_organization(org_id, include_revoked=True)):
            raise SiloAccessDeniedError("Target not found.")
        return user

    def _scope_by_id_cached(
        self, org: IamOrganizationRecord, scope_type: str, scope_id: int | None,
        cache: dict[tuple[str, int | None], ResolvedScope],
    ) -> ResolvedScope:
        key = (scope_type, scope_id)
        if key not in cache:
            cache[key] = resolve_scope_by_id(
                org=org, building_repo=self._building_repo, scope_type=scope_type, scope_id=scope_id
            )
        return cache[key]

    def _build_user_view(
        self, user: IamUserRecord, *, org: IamOrganizationRecord,
        roles: Sequence[IamUserRoleRecord], links: Sequence[IamMagicLinkRecord],
        scope_cache: dict[tuple[str, int | None], ResolvedScope],
        pending_links: Sequence[IamMagicLinkRecord] | None = None,
        as_of: datetime | None = None,
    ) -> OrganizationUserView:
        def resolve_scope(scope_type: str, scope_id: int | None) -> tuple[str | None, str | None]:
            resolved = self._scope_by_id_cached(org, scope_type, scope_id, scope_cache)
            return resolved.scope_uuid, resolved.scope_label
        return build_organization_user_view(
            user,
            org=org,
            roles=roles,
            links=links,
            scope_resolver=resolve_scope,
            now=self._now(as_of),
            pending_links=pending_links,
        )

    def _audit(
        self, *, org_id: int, actor_user_id: int, action: str, entity_type: str, entity_uuid: str,
        old_val: dict[str, Any] | None = None, new_val: dict[str, Any] | None = None,
        ip_address: str | None = None, now: datetime,
    ) -> None:
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org_id, actor_user_id=actor_user_id, ip_address=ip_address,
                action=action, entity_type=entity_type, entity_uuid=entity_uuid,
                old_value_json=old_val, new_value_json=new_val, created_at=now,
            )
        )

    # --- User Lifecycle (org_admin only) ---

    def list_organization_users(
        self, actor: ActorContext, *, include_inactive: bool = False, as_of: datetime | None = None,
    ) -> list[OrganizationUserView]:
        """List organization members with active roles and active link metadata (never raw tokens)."""
        now = self._now(as_of)
        org, _, _ = self._resolve_actor(actor, now=now, require_write=False, require_org_admin=True)
        assert org.id is not None

        all_roles = self._iam_repo.list_user_roles_for_organization(org.id, include_revoked=False)
        all_links = self._iam_repo.list_magic_links_for_organization(org.id, active_only=False, as_of=now)

        roles_by_user: dict[int, list[IamUserRoleRecord]] = {}
        for r in all_roles:
            if r.expires_at is None or ensure_utc(r.expires_at) > now:
                roles_by_user.setdefault(r.user_id, []).append(r)

        links_by_user: dict[int, list[IamMagicLinkRecord]] = {}
        for link in all_links:
            if link.user_id is not None:
                links_by_user.setdefault(link.user_id, []).append(link)
        active_links_by_user: dict[int, list[IamMagicLinkRecord]] = {
            user_id: [
                link
                for link in user_links
                if link.revoked_at is None and ensure_utc(link.expires_at) > now
            ]
            for user_id, user_links in links_by_user.items()
        }

        users = self._iam_repo.list_users_for_organization(org.id, include_inactive=True)
        if not include_inactive:
            filtered_users: list[IamUserRecord] = []
            for user in users:
                if user.is_active:
                    filtered_users.append(user)
                    continue
                user_roles = roles_by_user.get(user.id or -1, [])
                user_links = links_by_user.get(user.id or -1, [])
                active_user_links = active_links_by_user.get(user.id or -1, [])
                has_pending_org_admin_invite = any(
                    role.role == "org_admin"
                    and role.scope_type == "organization"
                    for role in user_roles
                ) and any(
                    is_invite_claim_permissions(link.permissions_json)
                    and str(link.permissions_json.get("role") or "") == "org_admin"
                    for link in active_user_links
                )
                if has_pending_org_admin_invite:
                    filtered_users.append(user)
            users = filtered_users

        scope_cache: dict[tuple[str, int | None], ResolvedScope] = {}
        return [
            self._build_user_view(
                u, org=org, roles=roles_by_user.get(u.id or -1, []),
                links=active_links_by_user.get(u.id or -1, []),
                pending_links=links_by_user.get(u.id or -1, []),
                scope_cache=scope_cache,
                as_of=now,
            )
            for u in users
        ]

    def create_user(
        self, actor: ActorContext, *, email: str, password: str | None = None,
        roles: Sequence[RoleGrantSpec | Mapping[str, Any]] | None = None,
        role: str | None = None, scope_type: str = "organization", scope_uuid: str | None = None,
        is_read_only: bool = False, expires_at: datetime | None = None,
        ui_language: str = "el", phone_e164: str | None = None,
        invite_ttl_days: int = DEFAULT_INVITE_TTL_DAYS, ip_address: str | None = None, as_of: datetime | None = None,
    ) -> CreateUserResult:
        """Create an org member with password OR inactive Invite-to-Claim 7-day magic link."""
        now = self._now(as_of)
        org, acting_user, _ = self._resolve_actor(actor, now=now, require_write=True, require_org_admin=True)
        assert org.id is not None and acting_user.id is not None

        clean_email = validate_admin_email(email)
        if self._iam_repo.get_user_by_email(clean_email) is not None:
            raise IamAdminConflictError("An account with this email already exists.", error_key="errors.email_already_exists")
        clean_lang = validate_admin_language(ui_language)
        clean_phone = validate_optional_phone_e164(phone_e164)

        if roles is not None:
            raw_specs = [parse_role_grant_spec(item) for item in roles]
        elif role is not None:
            raw_specs = [RoleGrantSpec(role=role, scope_type=scope_type, scope_uuid=scope_uuid, is_read_only=is_read_only, expires_at=expires_at)]
        else:
            raw_specs = []
        if not raw_specs:
            raise IamAdminValidationError("At least one role specification is required.")

        validated_grants: list[tuple[str, ResolvedScope, bool, datetime | None]] = []
        for spec in raw_specs:
            role_name = validate_role_name(spec.role)
            resolved = resolve_scope_by_uuid(org=org, building_repo=self._building_repo, scope_type=spec.scope_type, scope_uuid=spec.scope_uuid)
            if role_name == "org_admin" and resolved.scope_type != "organization":
                raise IamAdminValidationError("org_admin role must be scoped to 'organization'.")
            clean_exp = ensure_utc(spec.expires_at) if spec.expires_at is not None else None
            if clean_exp is not None and clean_exp <= now:
                raise IamAdminValidationError("expires_at must be in the future.")
            eff_ro = True if role_name in READ_ONLY_FORCED_ROLES else bool(spec.is_read_only)
            validated_grants.append((role_name, resolved, eff_ro, clean_exp))

        password_hash = self._passwords.hash_password(validate_admin_password(password)) if password is not None else None
        if password is None:
            validate_ttl_days(invite_ttl_days, field_name="invite_ttl_days")

        created_user = self._iam_repo.create_user(
            IamUserRecord(
                email=clean_email, phone_e164=clean_phone, password_hash=password_hash,
                ui_language=clean_lang, is_active=password is not None, is_platform_admin=False,
            )
        )
        assert created_user.id is not None

        granted_roles = [
            self._iam_repo.grant_user_role(
                IamUserRoleRecord(
                    organization_id=org.id, user_id=created_user.id,
                    scope_type=res.scope_type, scope_id=res.scope_id,
                    role=r_name, is_read_only=eff_ro,
                    granted_by_user_id=acting_user.id, expires_at=clean_exp,
                )
            )
            for r_name, res, eff_ro, clean_exp in validated_grants
        ]

        invite_view: IssuedMagicLinkView | None = None
        created_links: list[IamMagicLinkRecord] = []
        if password is None:
            p_role, p_scope, p_ro, _ = validated_grants[0]
            issued = MagicLinkService(self._iam_repo).issue(
                organization_uuid=org.public_uuid, scope_type=p_scope.scope_type, scope_id=p_scope.scope_id,
                user_uuid=created_user.public_uuid,
                permissions={"purpose": "invite_claim", "role": p_role, "is_read_only": p_ro},
                ttl_seconds=invite_ttl_days * SECONDS_PER_DAY, as_of=now,
            )
            invite_view = IssuedMagicLinkView(
                magic_link_uuid=issued.magic_link_uuid, organization_uuid=org.public_uuid,
                user_uuid=created_user.public_uuid, scope_type=p_scope.scope_type,
                scope_uuid=p_scope.scope_uuid, scope_label=p_scope.scope_label,
                role=p_role, is_invite_claim=True, is_read_only=p_ro,
                expires_at=issued.expires_at, raw_token=issued.raw_token,
                magic_link_url=f"/claim?token={issued.raw_token}",
            )
            created_links = self._iam_repo.list_magic_links_for_user(created_user.id, organization_id=org.id, active_only=True, as_of=now)

        self._audit(
            org_id=org.id, actor_user_id=acting_user.id,
            action="user_created" if password is not None else "user_invited",
            entity_type="user", entity_uuid=created_user.public_uuid,
            new_val={
                "user_uuid": created_user.public_uuid, "email": created_user.email,
                "is_active": created_user.is_active, "roles": [r.role for r in granted_roles],
                "invite_magic_link_uuid": invite_view.magic_link_uuid if invite_view else None,
            },
            ip_address=ip_address, now=now,
        )
        return CreateUserResult(
            user=self._build_user_view(created_user, org=org, roles=granted_roles, links=created_links, scope_cache={}),
            invite_link=invite_view,
        )

    def set_user_active(
        self, actor: ActorContext, user_uuid: str, *,
        is_active: bool, ip_address: str | None = None, as_of: datetime | None = None,
    ) -> OrganizationUserView:
        """Activate or deactivate an organization user, protecting the last active ``org_admin``."""
        now = self._now(as_of)
        org, acting_user, _ = self._resolve_actor(actor, now=now, require_write=True, require_org_admin=True)
        assert org.id is not None and acting_user.id is not None

        target = self._require_org_member(org.id, user_uuid)
        assert target.id is not None
        if is_anonymized_user(target):
            raise IamAdminConflictError("Cannot modify an anonymized user.", error_key="errors.user_anonymized")

        target_active_roles = self._iam_repo.list_active_user_roles(target.id, organization_id=org.id, as_of=now)
        if not is_active and any(r.role == "org_admin" and r.scope_type == "organization" for r in target_active_roles):
            if count_other_active_org_admins(self._iam_repo, org_id=org.id, exclude_user_id=target.id, as_of=now) == 0:
                raise IamAdminConflictError("Cannot deactivate the last active organization admin.", error_key="errors.last_org_admin")

        was_active = target.is_active
        updated = self._iam_repo.update_user(replace(target, is_active=bool(is_active)))
        assert updated is not None
        if not is_active:
            self._iam_repo.revoke_all_sessions_for_user(target.id, organization_id=org.id, revoked_at=now)
            for link in self._iam_repo.list_magic_links_for_user(target.id, organization_id=org.id, active_only=True, as_of=now):
                self._iam_repo.revoke_magic_link(link.public_uuid, organization_id=org.id, revoked_at=now)

        self._audit(
            org_id=org.id, actor_user_id=acting_user.id,
            action="user_activated" if is_active else "user_deactivated",
            entity_type="user", entity_uuid=updated.public_uuid,
            old_val={"is_active": was_active}, new_val={"is_active": bool(is_active)},
            ip_address=ip_address, now=now,
        )
        links = self._iam_repo.list_magic_links_for_user(target.id, organization_id=org.id, active_only=True, as_of=now)
        return self._build_user_view(updated, org=org, roles=target_active_roles, links=links, scope_cache={})

    def anonymize_user_gdpr(
        self, actor: ActorContext, user_uuid: str, *,
        ip_address: str | None = None, as_of: datetime | None = None,
    ) -> AnonymizeUserResult:
        """GDPR-anonymize a user's PII/credentials and revoke all roles, sessions, and links."""
        now = self._now(as_of)
        org, acting_user, _ = self._resolve_actor(actor, now=now, require_write=True, require_org_admin=True)
        assert org.id is not None and acting_user.id is not None

        target = self._require_org_member(org.id, user_uuid)
        assert target.id is not None
        if is_anonymized_user(target):
            raise IamAdminConflictError("User is already anonymized.", error_key="errors.user_already_anonymized")

        target_active_roles = self._iam_repo.list_active_user_roles(target.id, organization_id=org.id, as_of=now)
        if any(r.role == "org_admin" and r.scope_type == "organization" for r in target_active_roles):
            if count_other_active_org_admins(self._iam_repo, org_id=org.id, exclude_user_id=target.id, as_of=now) == 0:
                raise IamAdminConflictError("Cannot anonymize the last active organization admin.", error_key="errors.last_org_admin")

        anonymized_email = f"deleted_{target.public_uuid}@anonymized.local"
        old_meta = {"was_active": target.is_active, "had_phone": bool(target.phone_e164), "had_totp": bool(target.totp_secret_enc)}
        self._iam_repo.update_user(
            replace(
                target, email=anonymized_email, phone_e164=None, password_hash=None,
                totp_secret_enc=None, webauthn_json={}, ui_preferences_json={},
                emergency_delegate_email=None, is_active=False, is_platform_admin=False,
            )
        )
        revoked_roles = self._iam_repo.revoke_all_user_roles(target.id, organization_id=org.id, revocation_reason="gdpr_anonymized", revoked_at=now)
        revoked_sessions = self._iam_repo.revoke_all_sessions_for_user(target.id, organization_id=org.id, revoked_at=now)
        revoked_links = sum(
            1
            for link in self._iam_repo.list_magic_links_for_user(target.id, organization_id=org.id, active_only=True, as_of=now)
            if self._iam_repo.revoke_magic_link(link.public_uuid, organization_id=org.id, revoked_at=now) is not None
        )

        self._audit(
            org_id=org.id, actor_user_id=acting_user.id,
            action="user_gdpr_anonymized", entity_type="user", entity_uuid=target.public_uuid,
            old_val=old_meta,
            new_val={
                "anonymized_email": anonymized_email, "is_active": False,
                "revoked_roles": revoked_roles, "revoked_sessions": revoked_sessions, "revoked_magic_links": revoked_links,
            },
            ip_address=ip_address, now=now,
        )
        return AnonymizeUserResult(
            user_uuid=target.public_uuid, anonymized_email=anonymized_email,
            revoked_roles_count=revoked_roles, revoked_sessions_count=revoked_sessions, revoked_magic_links_count=revoked_links,
        )
