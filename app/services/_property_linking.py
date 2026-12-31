"""Unit join codes, opt-in address discovery and link requests.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import json
import re
import secrets
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from app.domain.building import (
    BuildingLinkRequestRecord,
    UnitJoinCodeRecord,
)
from app.domain.iam import IamUserRoleRecord
from app.iam._auth_helpers import hash_token
from app.iam.crypto import CryptoError
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode
from app.services import _property_auth as _a
from app.services import _property_helpers as _h
from app.services._property_helpers import (
    PropertyConflictError,
    PropertyValidationError,
)

_NON_ALNUM_RE = re.compile(r"[^0-9a-zα-ω]+")
_DISCOVERY_TOKEN_TTL_SECONDS = 3600  # 1 hour
_DEFAULT_JOIN_CODE_TTL_DAYS = 7
_MAX_JOIN_CODE_TTL_DAYS = 90
_VALID_LINK_DECISIONS: frozenset[str] = frozenset({"approved", "rejected"})


def _strip_accents(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalize_address_key(
    address: str | None,
    postal_code: str | None = None,
    city: str | None = None,
) -> str | None:
    """Build a canonical lowercase, accent-free address key for opt-in discovery."""
    parts: list[str] = []
    for raw in (address, postal_code, city):
        if not raw or not isinstance(raw, str):
            continue
        cleaned = _strip_accents(raw.strip().lower())
        cleaned = _NON_ALNUM_RE.sub(" ", cleaned).strip()
        if cleaned:
            parts.append(cleaned)
    if not parts:
        return None
    # Collapse spaces in postal codes by joining all tokens cleanly
    tokens = " ".join(parts).split()
    return " ".join(tokens)[:255]


@dataclass(frozen=True, slots=True)
class UnitJoinCodeIssuedView:
    """Returned once when a building admin issues a join code (contains plaintext code)."""

    public_uuid: str
    building_uuid: str
    apartment_uuid: str
    code: str
    target_role: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class UnitJoinCodeRedeemView:
    """Returned when a user redeems a valid unit join code."""

    organization_uuid: str
    building_uuid: str
    apartment_uuid: str
    granted_role: str
    role_created: bool


@dataclass(frozen=True, slots=True)
class AddressDiscoveryView:
    """Zero-enumeration discovery response: reveals nothing except match boolean + opaque token."""

    match_found: bool
    request_token: str | None = None


@dataclass(frozen=True, slots=True)
class BuildingLinkRequestView:
    """Public view of a building link request."""

    request: BuildingLinkRequestRecord
    building_uuid: str
    requester_email: str | None = None


class _PropertyLinkingMixin:
    # ------------------------------------------------------------------
    # Unit Join Codes (BUILDING_SILO issue, authenticated redeem)
    # ------------------------------------------------------------------

    def create_unit_join_code(
        self,
        actor: ActorContext,
        building_uuid: str,
        apartment_uuid: str,
        *,
        expires_in_days: int = _DEFAULT_JOIN_CODE_TTL_DAYS,
        ip_address: str | None = None,
    ) -> UnitJoinCodeIssuedView:
        """Issue an expiring single-use join code for a unit owner (`BUILDING_SILO` WRITE)."""
        org, user, _, bld, now = self._authorize_building_op(
            actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert org.id is not None and user.id is not None and bld.id is not None
        apt = _a.require_apartment(self._building_repo, org.id, bld, apartment_uuid)
        assert apt.id is not None
        if isinstance(expires_in_days, bool) or not isinstance(expires_in_days, int) or not (1 <= expires_in_days <= _MAX_JOIN_CODE_TTL_DAYS):
            raise PropertyValidationError(
                f"expires_in_days must be an integer between 1 and {_MAX_JOIN_CODE_TTL_DAYS}."
            )
        raw_code = secrets.token_urlsafe(12)
        expires_at = now + timedelta(days=expires_in_days)
        created = self._building_repo.create_unit_join_code(
            UnitJoinCodeRecord(
                organization_id=org.id,
                building_id=bld.id,
                apartment_id=apt.id,
                code_hash=hash_token(raw_code),
                target_role="unit_owner",
                expires_at=expires_at,
                created_by_user_id=user.id,
            )
        )
        self._audit(
            org_id=org.id,
            user_id=user.id,
            action="unit_join_code_created",
            entity_type="unit_join_code",
            entity_uuid=created.public_uuid,
            ip=ip_address,
            new_val={
                "building_uuid": bld.public_uuid,
                "apartment_uuid": apt.public_uuid,
                "target_role": created.target_role,
                "expires_at": created.expires_at.isoformat(),
            },
        )
        return UnitJoinCodeIssuedView(
            public_uuid=created.public_uuid,
            building_uuid=bld.public_uuid,
            apartment_uuid=apt.public_uuid,
            code=raw_code,
            target_role=created.target_role,
            expires_at=created.expires_at,
        )

    def redeem_unit_join_code(
        self,
        actor: ActorContext,
        *,
        code: str,
        ip_address: str | None = None,
    ) -> UnitJoinCodeRedeemView:
        """Redeem a single-use unit join code and grant ``unit_owner`` access to that apartment."""
        _, user, _ = _h.resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert user.id is not None
        cleaned_code = code.strip() if isinstance(code, str) else ""
        if not cleaned_code:
            raise PropertyValidationError("Join code must not be empty.")
        now = self._now()
        code_record = self._building_repo.get_unit_join_code_by_hash(hash_token(cleaned_code))
        if code_record is None:
            raise SiloAccessDeniedError("Target not found.")
        if code_record.revoked_at is not None:
            raise PropertyConflictError("Join code has been revoked.")
        if code_record.used_at is not None:
            raise PropertyConflictError("Join code has already been used.")
        if _h.ensure_utc(code_record.expires_at) <= now:
            raise PropertyConflictError("Join code has expired.")

        consumed = self._building_repo.consume_unit_join_code(
            code_record.public_uuid,
            used_by_user_id=user.id,
            used_at=now,
            organization_id=code_record.organization_id,
        )
        if consumed is None:
            raise PropertyConflictError("Join code is no longer valid.")

        target_org = self._iam_repo.get_organization_by_id(consumed.organization_id)
        target_bld = self._building_repo.get_building_by_id(
            consumed.building_id, organization_id=consumed.organization_id
        )
        target_apt = self._building_repo.get_apartment_by_id(
            consumed.apartment_id, organization_id=consumed.organization_id
        )
        if target_org is None or target_bld is None or target_apt is None:
            raise SiloAccessDeniedError("Target not found.")

        existing_roles = self._iam_repo.list_active_user_roles(
            user.id,
            organization_id=consumed.organization_id,
            as_of=now,
        )
        has_role = any(
            r.role == "unit_owner"
            and r.scope_type == "unit"
            and r.scope_id == consumed.apartment_id
            for r in existing_roles
        )
        role_created = False
        if not has_role:
            self._iam_repo.grant_user_role(
                IamUserRoleRecord(
                    organization_id=consumed.organization_id,
                    user_id=user.id,
                    scope_type="unit",
                    scope_id=consumed.apartment_id,
                    role="unit_owner",
                    is_read_only=False,
                )
            )
            role_created = True

        self._audit(
            org_id=consumed.organization_id,
            user_id=user.id,
            action="unit_join_code_redeemed",
            entity_type="unit_join_code",
            entity_uuid=consumed.public_uuid,
            ip=ip_address,
            new_val={
                "building_uuid": target_bld.public_uuid,
                "apartment_uuid": target_apt.public_uuid,
                "granted_role": "unit_owner",
                "role_created": role_created,
            },
        )
        return UnitJoinCodeRedeemView(
            organization_uuid=target_org.public_uuid,
            building_uuid=target_bld.public_uuid,
            apartment_uuid=target_apt.public_uuid,
            granted_role="unit_owner",
            role_created=role_created,
        )

    # ------------------------------------------------------------------
    # Opt-in Address Discovery & Link Requests (Zero Enumeration)
    # ------------------------------------------------------------------

    def _seal_discovery_token(self, *, organization_id: int, building_uuid: str, now: datetime) -> str:
        payload = json.dumps(
            {
                "o": organization_id,
                "b": building_uuid,
                "exp": int((now + timedelta(seconds=_DISCOVERY_TOKEN_TTL_SECONDS)).timestamp()),
            },
            separators=(",", ":"),
        )
        return self._get_crypto().encrypt_field(payload, domain="field")

    def _unseal_discovery_token(self, token: str, *, now: datetime) -> tuple[int, str]:
        if not isinstance(token, str) or not token.strip():
            raise PropertyValidationError("request_token must not be empty.")
        try:
            raw = self._get_crypto().decrypt_field(token.strip(), domain="field")
            data = json.loads(raw)
        except (CryptoError, ValueError, TypeError) as exc:
            raise SiloAccessDeniedError("Target not found.") from exc
        if not isinstance(data, dict):
            raise SiloAccessDeniedError("Target not found.")
        exp = data.get("exp")
        org_id = data.get("o")
        building_uuid = data.get("b")
        if (
            not isinstance(exp, int)
            or not isinstance(org_id, int)
            or not isinstance(building_uuid, str)
        ):
            raise SiloAccessDeniedError("Target not found.")
        if int(now.astimezone(timezone.utc).timestamp()) > exp:
            raise PropertyConflictError("Discovery request token has expired.")
        return org_id, building_uuid

    def discover_building_by_address(
        self,
        actor: ActorContext,
        *,
        address: str,
        city: str | None = None,
        postal_code: str | None = None,
        country_code: str | None = None,
    ) -> AddressDiscoveryView:
        """Anonymous opt-in address check returning ONLY ``{match_found, request_token}``."""
        org, _, _ = _h.resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        now = self._now()
        key = normalize_address_key(address, postal_code, city)
        if not key:
            return AddressDiscoveryView(match_found=False, request_token=None)
        matches = self._building_repo.find_discoverable_buildings_by_address_key(
            key,
            country_code=country_code,
            exclude_organization_id=org.id,
        )
        if not matches:
            return AddressDiscoveryView(match_found=False, request_token=None)
        first = matches[0]
        token = self._seal_discovery_token(
            organization_id=first.organization_id,
            building_uuid=first.public_uuid,
            now=now,
        )
        return AddressDiscoveryView(match_found=True, request_token=token)

    def create_link_request(
        self,
        actor: ActorContext,
        *,
        request_token: str,
        apartment_label: str,
        notes: str | None = None,
        ip_address: str | None = None,
    ) -> BuildingLinkRequestView:
        """Submit a link request using a valid opaque discovery token."""
        _, user, _ = _h.resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert user.id is not None
        now = self._now()
        target_org_id, target_bld_uuid = self._unseal_discovery_token(request_token, now=now)
        target_org = self._iam_repo.get_organization_by_id(target_org_id)
        if target_org is None or not target_org.is_active or not target_org.allow_address_discovery:
            raise SiloAccessDeniedError("Target not found.")
        target_bld = self._building_repo.get_building_by_uuid(
            target_bld_uuid, organization_id=target_org_id
        )
        if target_bld is None or target_bld.id is None or not target_bld.is_active:
            raise SiloAccessDeniedError("Target not found.")

        clean_label = _h.clean_required_text(apartment_label, field_name="apartment_label", max_length=120)
        created = self._building_repo.create_building_link_request(
            BuildingLinkRequestRecord(
                organization_id=target_org_id,
                building_id=target_bld.id,
                apartment_label=clean_label,
                requester_user_id=user.id,
                status="pending",
                notes=_h.clean_optional_text(notes, field_name="notes", max_length=1000),
            )
        )
        self._audit(
            org_id=target_org_id,
            user_id=user.id,
            action="building_link_request_created",
            entity_type="building_link_request",
            entity_uuid=created.public_uuid,
            ip=ip_address,
            new_val={
                "building_uuid": target_bld.public_uuid,
                "apartment_label": created.apartment_label,
            },
        )
        return BuildingLinkRequestView(
            request=created,
            building_uuid=target_bld.public_uuid,
            requester_email=user.email,
        )

    def list_link_requests(
        self,
        actor: ActorContext,
        building_uuid: str,
        *,
        status: str | None = None,
    ) -> list[BuildingLinkRequestView]:
        """List link requests for a building (`BUILDING_SILO` READ)."""
        org, _, _, bld, _ = self._authorize_building_op(actor, building_uuid, mode=AccessMode.READ)
        assert org.id is not None and bld.id is not None
        rows = self._building_repo.list_building_link_requests(
            bld.id, organization_id=org.id, status=status
        )
        views: list[BuildingLinkRequestView] = []
        for req in rows:
            req_user = self._iam_repo.get_user_by_id(req.requester_user_id)
            views.append(
                BuildingLinkRequestView(
                    request=req,
                    building_uuid=bld.public_uuid,
                    requester_email=req_user.email if req_user is not None else None,
                )
            )
        return views

    def decide_link_request(
        self,
        actor: ActorContext,
        building_uuid: str,
        request_uuid: str,
        *,
        decision: str,
        apartment_uuid: str | None = None,
        notes: str | None = None,
        ip_address: str | None = None,
    ) -> BuildingLinkRequestView:
        """Approve or reject a pending building link request (`BUILDING_SILO` WRITE)."""
        org, user, _, bld, now = self._authorize_building_op(
            actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert org.id is not None and user.id is not None and bld.id is not None
        clean_decision = decision.strip().lower() if isinstance(decision, str) else ""
        if clean_decision not in _VALID_LINK_DECISIONS:
            raise PropertyValidationError(
                f"Invalid decision {decision!r}; expected one of {sorted(_VALID_LINK_DECISIONS)}."
            )
        existing = self._building_repo.get_building_link_request_by_uuid(
            _h.normalize_uuid_or_404(request_uuid),
            organization_id=org.id,
            building_id=bld.id,
        )
        if existing is None:
            raise SiloAccessDeniedError("Target not found.")
        if existing.status != "pending":
            raise PropertyConflictError(f"Link request is already {existing.status!r}.")

        linked_apt_uuid: str | None = None
        if clean_decision == "approved" and apartment_uuid is not None:
            apt = _a.require_apartment(self._building_repo, org.id, bld, apartment_uuid)
            assert apt.id is not None
            linked_apt_uuid = apt.public_uuid
            existing_roles = self._iam_repo.list_active_user_roles(
                existing.requester_user_id,
                organization_id=org.id,
                as_of=now,
            )
            if not any(
                r.role == "unit_owner" and r.scope_type == "unit" and r.scope_id == apt.id
                for r in existing_roles
            ):
                self._iam_repo.grant_user_role(
                    IamUserRoleRecord(
                        organization_id=org.id,
                        user_id=existing.requester_user_id,
                        scope_type="unit",
                        scope_id=apt.id,
                        role="unit_owner",
                        is_read_only=False,
                    )
                )

        updated = self._building_repo.update_building_link_request(
            replace(
                existing,
                status=clean_decision,
                decided_by_user_id=user.id,
                decided_at=now,
                notes=(
                    existing.notes
                    if notes is None
                    else _h.clean_optional_text(notes, field_name="notes", max_length=1000)
                ),
            ),
            organization_id=org.id,
        )
        if updated is None:
            raise SiloAccessDeniedError("Target not found.")
        self._audit(
            org_id=org.id,
            user_id=user.id,
            action="building_link_request_decided",
            entity_type="building_link_request",
            entity_uuid=updated.public_uuid,
            ip=ip_address,
            new_val={
                "building_uuid": bld.public_uuid,
                "decision": clean_decision,
                "apartment_uuid": linked_apt_uuid,
            },
        )
        req_user = self._iam_repo.get_user_by_id(updated.requester_user_id)
        return BuildingLinkRequestView(
            request=updated,
            building_uuid=bld.public_uuid,
            requester_email=req_user.email if req_user is not None else None,
        )
