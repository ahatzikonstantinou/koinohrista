"""Scoped 256-bit Magic Link issuance, resolution, and revocation service."""

from __future__ import annotations

import copy
import hmac
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from app.domain.iam import IamMagicLinkRecord, IamUserRecord
from app.iam._auth_helpers import (
    build_user_locale_pack,
    default_locale_pack,
    ensure_utc,
    generate_raw_token,
    hash_token,
    resolve_optional_org_id,
    utcnow,
)
from app.iam.break_glass import VALID_SCOPE_TYPES
from app.iam.interfaces import (
    ActorContext,
    AuthenticationError,
    InvalidTokenError,
    IssuedMagicLink,
)
from app.repositories.iam_interfaces import IAMRepositoryPort

DEFAULT_MAGIC_LINK_TTL_SECONDS = 30 * 24 * 3600


def is_invite_claim_permissions(permissions: Mapping[str, Any] | None) -> bool:
    """Return True if a magic-link permissions payload represents a one-time invite claim."""
    if not isinstance(permissions, Mapping):
        return False
    purpose = str(permissions.get("purpose") or "").strip().lower()
    kind = str(permissions.get("kind") or "").strip().lower()
    return (
        purpose == "invite_claim"
        or kind == "invite_claim"
        or permissions.get("invite_claim") is True
    )


class MagicLinkService:
    """Handles 256-bit magic-link issuance, SHA-256 verification, and revocation."""

    def __init__(
        self,
        repo: IAMRepositoryPort,
        *,
        default_ttl_seconds: int = DEFAULT_MAGIC_LINK_TTL_SECONDS,
    ) -> None:
        if default_ttl_seconds <= 0:
            raise ValueError("default_ttl_seconds must be positive")
        self._repo = repo
        self._default_ttl_seconds = default_ttl_seconds

    def issue(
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
        if scope_type not in VALID_SCOPE_TYPES:
            raise ValueError(f"Unsupported scope_type: {scope_type!r}")

        org = self._repo.get_organization_by_uuid(organization_uuid)
        if org is None or org.id is None or not org.is_active:
            raise AuthenticationError("Organization not found or inactive.")

        linked_user: IamUserRecord | None = None
        if user_uuid is not None:
            linked_user = self._repo.get_user_by_uuid(user_uuid)
            if linked_user is None or linked_user.id is None:
                raise AuthenticationError("Linked user account not found or inactive.")
            if linked_user.email.strip().lower().endswith("@anonymized.local"):
                raise AuthenticationError("Linked user account not found or inactive.")
            if not linked_user.is_active and not is_invite_claim_permissions(permissions):
                raise AuthenticationError("Linked user account not found or inactive.")

        effective_ttl = self._default_ttl_seconds if ttl_seconds is None else ttl_seconds
        if effective_ttl <= 0:
            raise ValueError("ttl_seconds must be positive")

        now = ensure_utc(as_of or utcnow())
        raw_token = generate_raw_token()
        created = self._repo.create_magic_link(
            IamMagicLinkRecord(
                token_hash=hash_token(raw_token),
                organization_id=org.id,
                user_id=linked_user.id if linked_user is not None else None,
                scope_type=scope_type,
                scope_id=scope_id,
                permissions_json=copy.deepcopy(permissions) if permissions else {},
                expires_at=now + timedelta(seconds=effective_ttl),
            )
        )
        return IssuedMagicLink(
            raw_token=raw_token,
            magic_link_uuid=created.public_uuid,
            organization_uuid=org.public_uuid,
            scope_type=created.scope_type,
            scope_id=created.scope_id,
            permissions=created.permissions_json,
            expires_at=created.expires_at,
            user_uuid=linked_user.public_uuid if linked_user is not None else None,
        )

    def resolve(self, raw_token: str, *, as_of: datetime | None = None) -> ActorContext:
        """Resolve a 256-bit magic link token into a scoped ActorContext."""
        if not isinstance(raw_token, str) or not raw_token.strip():
            raise InvalidTokenError("Missing magic link token.")

        token_hash = hash_token(raw_token.strip())
        magic_link = self._repo.get_magic_link_by_token_hash(token_hash)
        if magic_link is None or not hmac.compare_digest(magic_link.token_hash, token_hash):
            raise InvalidTokenError("Invalid magic link token.")
        if magic_link.revoked_at is not None:
            raise InvalidTokenError("Magic link has been revoked.")
        if is_invite_claim_permissions(magic_link.permissions_json):
            raise InvalidTokenError("Invite tokens cannot be used for magic-link login.")

        now = ensure_utc(as_of or utcnow())
        if ensure_utc(magic_link.expires_at) <= now:
            raise InvalidTokenError("Magic link has expired.")

        org = self._repo.get_organization_by_id(magic_link.organization_id)
        if org is None or not org.is_active:
            raise InvalidTokenError("Organization is inactive.")

        user_uuid: str | None = None
        locale_pack = default_locale_pack()
        if magic_link.user_id is not None:
            user = self._repo.get_user_by_id(magic_link.user_id)
            if user is None or not user.is_active:
                raise InvalidTokenError("Linked user account is inactive.")
            user_uuid = user.public_uuid
            locale_pack = build_user_locale_pack(user)

        declared_role = (
            magic_link.permissions_json.get("role")
            if isinstance(magic_link.permissions_json, dict)
            else None
        )
        active_role = (
            declared_role.strip()
            if isinstance(declared_role, str) and declared_role.strip()
            else "magic_link"
        )
        return ActorContext(
            user_uuid=user_uuid,
            organization_uuid=org.public_uuid,
            active_role=active_role,
            user_locale_pack=locale_pack,
            is_magic_link=True,
            magic_link_scope={
                "magic_link_uuid": magic_link.public_uuid,
                "scope_type": magic_link.scope_type,
                "scope_id": magic_link.scope_id,
                "permissions": copy.deepcopy(magic_link.permissions_json),
                "expires_at": ensure_utc(magic_link.expires_at).isoformat(),
            },
            session_uuid=None,
        )

    def revoke(
        self,
        magic_link_uuid: str,
        *,
        organization_uuid: str | None = None,
        as_of: datetime | None = None,
    ) -> bool:
        """Revoke a magic link by its public_uuid (with optional tenant isolation)."""
        ok, org_id = resolve_optional_org_id(self._repo, organization_uuid)
        if not ok:
            return False
        revoked = self._repo.revoke_magic_link(
            magic_link_uuid,
            organization_id=org_id,
            revoked_at=ensure_utc(as_of or utcnow()),
        )
        return revoked is not None
