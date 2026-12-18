"""Magic-link and invite-rotation mixin for ``IamAdminService``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from app.iam._auth_helpers import ensure_utc
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.magic_links import MagicLinkService, is_invite_claim_permissions
from app.iam.policy_engine import AccessMode
from app.services._iam_admin_helpers import (
    DEFAULT_INVITE_TTL_DAYS,
    DEFAULT_MAGIC_LINK_TTL_DAYS,
    READ_ONLY_FORCED_ROLES,
    SECONDS_PER_DAY,
    IamAdminConflictError,
    IamAdminValidationError,
    IssuedMagicLinkView,
    MagicLinkMetaView,
    is_anonymized_user,
    to_magic_link_meta_view,
    validate_role_name,
    validate_ttl_days,
)
from app.services._iam_admin_scopes import (
    ResolvedScope,
    authorize_actor_for_magic_link,
    resolve_scope_by_id,
    resolve_scope_by_uuid,
)
from app.services._property_auth import normalize_uuid_or_404


class _IamAdminMagicLinksMixin:
    """Invite-rotation and Silo-scoped magic-link CRUD methods for ``IamAdminService``."""

    def rotate_user_invite(
        self, actor: ActorContext, user_uuid: str, *,
        ttl_days: int = DEFAULT_INVITE_TTL_DAYS, ip_address: str | None = None, as_of: datetime | None = None,
    ) -> IssuedMagicLinkView:
        """Revoke existing invite links for an unclaimed user and issue a fresh 7-day invite URL."""
        now = self._now(as_of)
        org, acting_user, _ = self._resolve_actor(actor, now=now, require_write=True, require_org_admin=True)
        assert org.id is not None and acting_user.id is not None
        validate_ttl_days(ttl_days, field_name="ttl_days")

        target = self._require_org_member(org.id, user_uuid)
        assert target.id is not None
        if is_anonymized_user(target):
            raise IamAdminConflictError("Cannot invite an anonymized user.", error_key="errors.user_anonymized")
        if target.password_hash:
            raise IamAdminConflictError("User has already claimed their account.", error_key="errors.user_already_claimed")

        prev_uuid: str | None = None
        for link in self._iam_repo.list_magic_links_for_user(target.id, organization_id=org.id, active_only=True, as_of=now):
            if is_invite_claim_permissions(link.permissions_json):
                if self._iam_repo.revoke_magic_link(link.public_uuid, organization_id=org.id, revoked_at=now) is not None and prev_uuid is None:
                    prev_uuid = link.public_uuid

        roles = self._iam_repo.list_active_user_roles(target.id, organization_id=org.id, as_of=now)
        if not roles:
            raise IamAdminValidationError("Invited user has no active role to claim.")
        primary = roles[0]
        resolved = resolve_scope_by_id(org=org, building_repo=self._building_repo, scope_type=primary.scope_type, scope_id=primary.scope_id)

        issued = MagicLinkService(self._iam_repo).issue(
            organization_uuid=org.public_uuid, scope_type=primary.scope_type, scope_id=primary.scope_id,
            user_uuid=target.public_uuid,
            permissions={"purpose": "invite_claim", "role": primary.role, "is_read_only": primary.is_read_only},
            ttl_seconds=ttl_days * SECONDS_PER_DAY, as_of=now,
        )
        self._audit(
            org_id=org.id, actor_user_id=acting_user.id,
            action="user_invite_rotated", entity_type="magic_link", entity_uuid=issued.magic_link_uuid,
            old_val={"revoked_previous_uuid": prev_uuid} if prev_uuid else None,
            new_val={"user_uuid": target.public_uuid, "expires_at": issued.expires_at.isoformat()},
            ip_address=ip_address, now=now,
        )
        return IssuedMagicLinkView(
            magic_link_uuid=issued.magic_link_uuid, organization_uuid=org.public_uuid,
            user_uuid=target.public_uuid, scope_type=resolved.scope_type,
            scope_uuid=resolved.scope_uuid, scope_label=resolved.scope_label,
            role=primary.role, is_invite_claim=True, is_read_only=primary.is_read_only,
            expires_at=issued.expires_at, raw_token=issued.raw_token,
            magic_link_url=f"/claim?token={issued.raw_token}", revoked_previous_uuid=prev_uuid,
        )

    def list_magic_links(
        self, actor: ActorContext, *,
        user_uuid: str | None = None, include_inactive: bool = False, as_of: datetime | None = None,
    ) -> list[MagicLinkMetaView]:
        """List Silo-authorized magic link metadata (zero token_hash / zero plaintext tokens)."""
        now = self._now(as_of)
        org, _, acting_role = self._resolve_actor(actor, now=now, require_write=False)
        assert org.id is not None

        filter_user_id: int | None = None
        if user_uuid is not None:
            filter_user_id = self._require_org_member(org.id, user_uuid).id

        links = self._iam_repo.list_magic_links_for_organization(org.id, active_only=not include_inactive, as_of=now)
        scope_cache: dict[tuple[str, int | None], ResolvedScope] = {}
        user_uuid_cache: dict[int, str] = {}
        results: list[MagicLinkMetaView] = []
        for link in links:
            if filter_user_id is not None and link.user_id != filter_user_id:
                continue
            perms = link.permissions_json if isinstance(link.permissions_json, Mapping) else {}
            if acting_role != "org_admin" and is_invite_claim_permissions(perms):
                continue
            resolved = self._scope_by_id_cached(org, link.scope_type, link.scope_id, scope_cache)
            declared_role = str(perms.get("role") or "").strip() or None
            try:
                authorize_actor_for_magic_link(
                    actor=actor, acting_role=acting_role, policy_engine=self._policy_engine,
                    resolved=resolved, declared_role=declared_role, mode=AccessMode.READ, now=now, ip_address=None,
                )
            except SiloAccessDeniedError:
                continue
            linked_uuid: str | None = None
            if link.user_id is not None:
                if link.user_id not in user_uuid_cache:
                    u = self._iam_repo.get_user_by_id(link.user_id)
                    user_uuid_cache[link.user_id] = u.public_uuid if u is not None else ""
                linked_uuid = user_uuid_cache[link.user_id] or None
            results.append(
                to_magic_link_meta_view(
                    link, org=org, user_uuid=linked_uuid,
                    scope_uuid=resolved.scope_uuid, scope_label=resolved.scope_label,
                )
            )
        return results

    def issue_magic_link(
        self, actor: ActorContext, *, scope_type: str, scope_uuid: str | None = None,
        role: str | None = None, user_uuid: str | None = None, is_read_only: bool = False,
        actions: Sequence[str] | None = None, ttl_days: int = DEFAULT_MAGIC_LINK_TTL_DAYS,
        ip_address: str | None = None, as_of: datetime | None = None,
    ) -> IssuedMagicLinkView:
        """Issue a Silo-authorized 256-bit magic link, returning the raw URL once."""
        now = self._now(as_of)
        org, acting_user, acting_role = self._resolve_actor(actor, now=now, require_write=True)
        assert org.id is not None and acting_user.id is not None
        validate_ttl_days(ttl_days, field_name="ttl_days")

        resolved = resolve_scope_by_uuid(
            org=org, building_repo=self._building_repo, scope_type=scope_type, scope_uuid=scope_uuid
        )
        clean_role = role.strip().lower() if isinstance(role, str) and role.strip() else None
        if clean_role is not None and clean_role != "magic_link":
            clean_role = validate_role_name(clean_role)
        authorize_actor_for_magic_link(
            actor=actor, acting_role=acting_role, policy_engine=self._policy_engine,
            resolved=resolved, declared_role=clean_role, mode=AccessMode.WRITE, now=now, ip_address=ip_address,
        )

        linked_uuid: str | None = None
        if user_uuid is not None:
            linked = self._require_org_member(org.id, user_uuid)
            if not linked.is_active or is_anonymized_user(linked):
                raise IamAdminValidationError("Linked user account is inactive or anonymized.")
            linked_uuid = linked.public_uuid

        effective_role = clean_role or ("tenant" if resolved.scope_type == "lease" else "magic_link")
        if resolved.scope_type == "organization" and linked_uuid is None and effective_role != "accountant":
            raise IamAdminValidationError("Organization-scoped magic links require a linked user (except accountant).")
        eff_ro = True if effective_role in READ_ONLY_FORCED_ROLES else bool(is_read_only)
        perms: dict[str, Any] = {"role": effective_role, "is_read_only": eff_ro}
        if actions is not None:
            perms["actions"] = [str(a).strip() for a in actions if str(a).strip()]

        issued = MagicLinkService(self._iam_repo).issue(
            organization_uuid=org.public_uuid, scope_type=resolved.scope_type, scope_id=resolved.scope_id,
            user_uuid=linked_uuid, permissions=perms, ttl_seconds=ttl_days * SECONDS_PER_DAY, as_of=now,
        )
        self._audit(
            org_id=org.id, actor_user_id=acting_user.id,
            action="magic_link_issued", entity_type="magic_link", entity_uuid=issued.magic_link_uuid,
            new_val={
                "scope_type": resolved.scope_type, "scope_uuid": resolved.scope_uuid,
                "role": effective_role, "user_uuid": linked_uuid, "expires_at": issued.expires_at.isoformat(),
            },
            ip_address=ip_address, now=now,
        )
        return IssuedMagicLinkView(
            magic_link_uuid=issued.magic_link_uuid, organization_uuid=org.public_uuid,
            user_uuid=linked_uuid, scope_type=resolved.scope_type, scope_uuid=resolved.scope_uuid,
            scope_label=resolved.scope_label, role=effective_role, is_invite_claim=False,
            is_read_only=eff_ro, expires_at=issued.expires_at,
            raw_token=issued.raw_token, magic_link_url=f"/m/{issued.raw_token}",
        )

    def rotate_magic_link(
        self, actor: ActorContext, magic_link_uuid: str, *,
        ttl_days: int | None = None, ip_address: str | None = None, as_of: datetime | None = None,
    ) -> IssuedMagicLinkView:
        """1-click revoke of old magic link + issuance of fresh replacement link with raw URL."""
        now = self._now(as_of)
        org, acting_user, acting_role = self._resolve_actor(actor, now=now, require_write=True)
        assert org.id is not None and acting_user.id is not None

        existing = self._iam_repo.get_magic_link_by_uuid(normalize_uuid_or_404(magic_link_uuid), organization_id=org.id)
        if existing is None:
            raise SiloAccessDeniedError("Target not found.")
        perms = copy.deepcopy(dict(existing.permissions_json)) if isinstance(existing.permissions_json, Mapping) else {}
        is_invite = is_invite_claim_permissions(perms)
        if is_invite and acting_role != "org_admin":
            raise SiloAccessDeniedError("Target not found.")

        resolved = resolve_scope_by_id(
            org=org, building_repo=self._building_repo, scope_type=existing.scope_type, scope_id=existing.scope_id
        )
        declared_role = str(perms.get("role") or "").strip() or None
        authorize_actor_for_magic_link(
            actor=actor, acting_role=acting_role, policy_engine=self._policy_engine,
            resolved=resolved, declared_role=declared_role, mode=AccessMode.WRITE, now=now, ip_address=ip_address,
        )

        linked_uuid: str | None = None
        if existing.user_id is not None:
            linked = self._iam_repo.get_user_by_id(existing.user_id)
            if linked is None or is_anonymized_user(linked) or (not linked.is_active and not is_invite):
                raise IamAdminConflictError("Linked user account is inactive or anonymized.")
            linked_uuid = linked.public_uuid

        if ttl_days is not None:
            ttl_seconds = validate_ttl_days(ttl_days, field_name="ttl_days") * SECONDS_PER_DAY
        elif existing.created_at is not None:
            ttl_seconds = max(3600, int((ensure_utc(existing.expires_at) - ensure_utc(existing.created_at)).total_seconds()))
        else:
            ttl_seconds = (DEFAULT_INVITE_TTL_DAYS if is_invite else DEFAULT_MAGIC_LINK_TTL_DAYS) * SECONDS_PER_DAY

        if existing.revoked_at is None:
            self._iam_repo.revoke_magic_link(existing.public_uuid, organization_id=org.id, revoked_at=now)

        issued = MagicLinkService(self._iam_repo).issue(
            organization_uuid=org.public_uuid, scope_type=existing.scope_type, scope_id=existing.scope_id,
            user_uuid=linked_uuid, permissions=perms, ttl_seconds=ttl_seconds, as_of=now,
        )
        self._audit(
            org_id=org.id, actor_user_id=acting_user.id,
            action="magic_link_rotated", entity_type="magic_link", entity_uuid=issued.magic_link_uuid,
            old_val={"revoked_previous_uuid": existing.public_uuid},
            new_val={"scope_type": resolved.scope_type, "scope_uuid": resolved.scope_uuid, "expires_at": issued.expires_at.isoformat()},
            ip_address=ip_address, now=now,
        )
        url_prefix = "/claim?token=" if is_invite else "/m/"
        return IssuedMagicLinkView(
            magic_link_uuid=issued.magic_link_uuid, organization_uuid=org.public_uuid,
            user_uuid=linked_uuid, scope_type=resolved.scope_type, scope_uuid=resolved.scope_uuid,
            scope_label=resolved.scope_label, role=declared_role, is_invite_claim=is_invite,
            is_read_only=bool(perms.get("is_read_only", False)), expires_at=issued.expires_at,
            raw_token=issued.raw_token, magic_link_url=f"{url_prefix}{issued.raw_token}",
            revoked_previous_uuid=existing.public_uuid,
        )

    def revoke_magic_link(
        self, actor: ActorContext, magic_link_uuid: str, *,
        ip_address: str | None = None, as_of: datetime | None = None,
    ) -> MagicLinkMetaView:
        """Revoke an active magic link or invite link within the actor's authorized Silo scope."""
        now = self._now(as_of)
        org, acting_user, acting_role = self._resolve_actor(actor, now=now, require_write=True)
        assert org.id is not None and acting_user.id is not None

        existing = self._iam_repo.get_magic_link_by_uuid(normalize_uuid_or_404(magic_link_uuid), organization_id=org.id)
        if existing is None:
            raise SiloAccessDeniedError("Target not found.")
        perms = existing.permissions_json if isinstance(existing.permissions_json, Mapping) else {}
        if is_invite_claim_permissions(perms) and acting_role != "org_admin":
            raise SiloAccessDeniedError("Target not found.")

        resolved = resolve_scope_by_id(
            org=org, building_repo=self._building_repo, scope_type=existing.scope_type, scope_id=existing.scope_id
        )
        declared_role = str(perms.get("role") or "").strip() or None
        authorize_actor_for_magic_link(
            actor=actor, acting_role=acting_role, policy_engine=self._policy_engine,
            resolved=resolved, declared_role=declared_role, mode=AccessMode.WRITE, now=now, ip_address=ip_address,
        )
        if existing.revoked_at is not None:
            raise IamAdminConflictError("Magic link is already revoked.")

        revoked = self._iam_repo.revoke_magic_link(existing.public_uuid, organization_id=org.id, revoked_at=now)
        assert revoked is not None
        linked_uuid: str | None = None
        if revoked.user_id is not None:
            u = self._iam_repo.get_user_by_id(revoked.user_id)
            linked_uuid = u.public_uuid if u is not None else None
        self._audit(
            org_id=org.id, actor_user_id=acting_user.id,
            action="magic_link_revoked", entity_type="magic_link", entity_uuid=revoked.public_uuid,
            old_val={"revoked_at": None}, new_val={"revoked_at": now.isoformat()},
            ip_address=ip_address, now=now,
        )
        return to_magic_link_meta_view(
            revoked, org=org, user_uuid=linked_uuid,
            scope_uuid=resolved.scope_uuid, scope_label=resolved.scope_label,
        )
