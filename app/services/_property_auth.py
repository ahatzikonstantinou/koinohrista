"""Exceptions, ViewModels, 3-Silo authorization, and IBAN step-up helpers for ``PropertyService``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from app.domain.building import AllocationProfileRecord, ApartmentRecord, BuildingRecord, UnitOwnerRecord
from app.domain.iam import IamOrganizationRecord, IamUserRecord
from app.iam._auth_helpers import Argon2PasswordService
from app.iam.crypto import CryptoError, FieldCryptoService, mask_iban, normalize_iban
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyDecision, PolicyTarget, SiloPolicyEngine
from app.iam.step_up import StepUpCryptoError, StepUpRequiredError, verify_step_up_auth
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort

_FORBIDDEN_BUILDING_WRITE_ROLES: frozenset[str] = frozenset(
    {"field_staff", "accountant", "agent", "tenant", "co_tenant", "magic_link"}
)


class PropertyError(Exception):
    """Base application error for property, unit, owner, and allocation profile CRUD."""

    http_status: int = 400
    error_key: str = "errors.property_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class PropertyNotFoundError(PropertyError):
    """Raised when a requested resource does not exist in scope (HTTP 404)."""

    http_status: int = 404
    error_key: str = "errors.not_found"


class PropertyValidationError(PropertyError):
    """Raised when property inputs fail domain invariants (HTTP 422)."""

    http_status: int = 422
    error_key: str = "errors.property_validation_failed"


class PropertyConflictError(PropertyError):
    """Raised on duplicate names or conflicting state (HTTP 409)."""

    http_status: int = 409
    error_key: str = "errors.property_conflict"


class PropertyStepUpRequiredError(PropertyError):
    """Raised when IBAN mutation lacks valid 2FA TOTP or current password verification (HTTP 403)."""

    http_status: int = 403
    error_key: str = "errors.iban_step_up_required"


class PropertyCryptoError(PropertyError):
    """Raised when FieldCryptoService fails to encrypt or decrypt IBAN/TOTP fields (HTTP 500)."""

    http_status: int = 500
    error_key: str = "errors.property_crypto_failed"


@dataclass(frozen=True, slots=True)
class BuildingView:
    """Redacted Building projection safe for API/UI (never exposes plaintext IBAN)."""

    building: BuildingRecord
    iban_masked: str | None = None
    has_iban: bool = False
    postal_code: str | None = None
    oil_tank_capacity_liters: Decimal | None = None


@dataclass(frozen=True, slots=True)
class AllocationProfileShareView:
    """Public-UUID share projection inside an AllocationProfileView."""

    apartment_uuid: str
    apartment_name: str | None
    share_value: Decimal


@dataclass(frozen=True, slots=True)
class SubmeterParticipantView:
    """Public-UUID submeter participant projection inside an AllocationProfileView."""

    apartment_uuid: str
    apartment_name: str | None
    is_active: bool = True


@dataclass(frozen=True, slots=True)
class AllocationProfileView:
    """AllocationProfile projection with apartment UUIDs."""

    profile: AllocationProfileRecord
    shares: tuple[AllocationProfileShareView, ...] = ()
    participants: tuple[SubmeterParticipantView, ...] = ()


@dataclass(frozen=True, slots=True)
class ApartmentView:
    """Apartment projection with parent building UUID and occupancy status."""

    apartment: ApartmentRecord
    building_uuid: str
    is_closed: bool = True
    can_view_ownership_fields: bool = True


@dataclass(frozen=True, slots=True)
class UnitOwnerView:
    """Redacted UnitOwner projection safe for API/UI (never exposes plaintext payout IBAN)."""

    owner: UnitOwnerRecord
    apartment_uuid: str
    email: str | None = None
    phone: str | None = None
    payout_iban_masked: str | None = None
    has_payout_iban: bool = False


def normalize_uuid_or_404(raw_uuid: str | None) -> str:
    """Canonicalize a public UUID string or raise Zero Enumeration ``SiloAccessDeniedError``."""
    if not isinstance(raw_uuid, str) or not raw_uuid.strip():
        raise SiloAccessDeniedError("Target not found.")
    try:
        return str(uuid.UUID(raw_uuid.strip()))
    except (ValueError, AttributeError, TypeError) as exc:
        raise SiloAccessDeniedError("Target not found.") from exc


def require_building(
    building_repo: BuildingRepositoryPort,
    org_id: int,
    building_uuid: str,
) -> BuildingRecord:
    building = building_repo.get_building_by_uuid(
        normalize_uuid_or_404(building_uuid),
        organization_id=org_id,
    )
    if building is None or building.id is None or not building.is_active:
        raise SiloAccessDeniedError("Target not found.")
    return building


def require_apartment(
    building_repo: BuildingRepositoryPort,
    org_id: int,
    building: BuildingRecord,
    apartment_uuid: str,
) -> ApartmentRecord:
    apartment = building_repo.get_apartment_by_uuid(
        normalize_uuid_or_404(apartment_uuid),
        organization_id=org_id,
    )
    if (
        apartment is None
        or apartment.id is None
        or not apartment.is_active
        or apartment.building_id != building.id
    ):
        raise SiloAccessDeniedError("Target not found.")
    return apartment


def to_profile_view(
    profile: AllocationProfileRecord,
    *,
    building_id: int,
    org_id: int,
    building_repo: BuildingRepositoryPort,
) -> AllocationProfileView:
    apartments = building_repo.list_apartments_for_building(
        building_id,
        organization_id=org_id,
        active_only=True,
    )
    apartment_by_id = {apartment.id: apartment for apartment in apartments if apartment.id is not None}
    shares = tuple(
        AllocationProfileShareView(
            apartment_uuid=apartment_by_id[share.apartment_id].public_uuid,
            apartment_name=apartment_by_id[share.apartment_id].name,
            share_value=share.share_value,
        )
        for share in profile.shares
        if share.apartment_id in apartment_by_id
    )
    participants = tuple(
        SubmeterParticipantView(
            apartment_uuid=apartment_by_id[part.apartment_id].public_uuid,
            apartment_name=apartment_by_id[part.apartment_id].name,
            is_active=part.is_active,
        )
        for part in profile.participants
        if part.apartment_id in apartment_by_id
    )
    return AllocationProfileView(profile=profile, shares=shares, participants=participants)


def ensure_utc(dt: datetime) -> datetime:
    """Normalize a datetime value to timezone-aware UTC."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def resolve_org_and_user(
    *, actor: ActorContext, iam_repo: IAMRepositoryPort
) -> tuple[IamOrganizationRecord, IamUserRecord, str]:
    """Validate non-magic-link actor, active organization, and active user."""
    if actor.is_magic_link:
        raise SiloAccessDeniedError("Magic links cannot manage properties or ownership.")
    org = iam_repo.get_organization_by_uuid(actor.organization_uuid)
    if org is None or org.id is None or not org.is_active:
        raise SiloAccessDeniedError("Target not found.")
    user = iam_repo.get_user_by_uuid(actor.user_uuid or "")
    if user is None or user.id is None or not user.is_active:
        raise SiloAccessDeniedError("Target not found.")
    return org, user, actor.active_role.strip().lower()


def _org_admin_roles(
    iam_repo: IAMRepositoryPort, *, user_id: int, org_id: int, role: str, as_of: datetime
) -> list[Any]:
    if role not in ("org_admin", "building_admin"):
        return []
    allowed_names = ("org_admin", "building_admin") if role == "org_admin" else ("building_admin",)
    return [
        r
        for r in iam_repo.list_active_user_roles(user_id, organization_id=org_id, as_of=as_of)
        if r.role in allowed_names and r.scope_type == "organization"
    ]


def authorize_building_creation(
    *,
    actor: ActorContext,
    org: IamOrganizationRecord,
    user: IamUserRecord,
    normalized_role: str,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    policy_engine: SiloPolicyEngine,
    now: datetime,
    ip_address: str | None,
) -> None:
    """Authorize building creation (``org_admin``, org-level ``building_admin``, or 1st-building ``unit_owner``)."""
    assert org.id is not None and user.id is not None
    org_admin = _org_admin_roles(iam_repo, user_id=user.id, org_id=org.id, role=normalized_role, as_of=now)
    if org_admin:
        if any(not r.is_read_only for r in org_admin):
            return
        raise SiloAccessDeniedError("Read-only access cannot perform write operations.")

    if normalized_role == "unit_owner":
        roles = iam_repo.list_active_user_roles(user.id, organization_id=org.id, as_of=now)
        if not any(r.role == "unit_owner" and r.scope_type == "organization" and not r.is_read_only for r in roles):
            raise SiloAccessDeniedError("Target not found.")
        if building_repo.list_buildings(organization_id=org.id, active_only=False):
            raise SiloAccessDeniedError("Only org_admin can create additional buildings.")
        return

    if normalized_role in _FORBIDDEN_BUILDING_WRITE_ROLES or normalized_role == "org_admin":
        raise SiloAccessDeniedError("Target not found.")

    decision = policy_engine.evaluate(
        actor, silo=DataSilo.BUILDING_SILO, target=PolicyTarget(), mode=AccessMode.WRITE, as_of=now, ip_address=ip_address
    )
    if decision.effective_role.strip().lower() in _FORBIDDEN_BUILDING_WRITE_ROLES:
        raise SiloAccessDeniedError("Target not found.")


def authorize_silo(
    *,
    actor: ActorContext,
    org: IamOrganizationRecord,
    user: IamUserRecord,
    normalized_role: str,
    silo: DataSilo,
    target: PolicyTarget,
    mode: AccessMode,
    iam_repo: IAMRepositoryPort,
    policy_engine: SiloPolicyEngine,
    now: datetime,
    ip_address: str | None = None,
) -> PolicyDecision:
    """Evaluate silo access and block property writes by non-management roles."""
    assert org.id is not None and user.id is not None
    if silo == DataSilo.BUILDING_SILO:
        org_admin = _org_admin_roles(iam_repo, user_id=user.id, org_id=org.id, role=normalized_role, as_of=now)
        if org_admin:
            is_ro = all(r.is_read_only for r in org_admin)
            if mode == AccessMode.WRITE and is_ro:
                raise SiloAccessDeniedError("Read-only access cannot perform write operations.")
            return PolicyDecision(silo=silo, mode=mode, effective_role="org_admin", is_read_only=is_ro)
        if normalized_role == "org_admin":
            raise SiloAccessDeniedError("Target not found.")

    decision = policy_engine.evaluate(
        actor, silo=silo, target=target, mode=mode, as_of=now, ip_address=ip_address
    )
    if mode == AccessMode.WRITE and decision.effective_role.strip().lower() in _FORBIDDEN_BUILDING_WRITE_ROLES:
        raise SiloAccessDeniedError("Target not found.")
    return decision


def _verify_property_step_up(
    user: IamUserRecord,
    *,
    crypto_service: FieldCryptoService | None,
    password_service: Argon2PasswordService,
    totp_code: str | None,
    current_password: str | None,
    now: datetime,
) -> None:
    try:
        verify_step_up_auth(
            user,
            crypto_service=crypto_service,
            password_service=password_service,
            totp_code=totp_code,
            current_password=current_password,
            now=now,
        )
    except StepUpRequiredError as exc:
        raise PropertyStepUpRequiredError(str(exc)) from exc
    except StepUpCryptoError as exc:
        raise PropertyCryptoError(str(exc)) from exc


def resolve_iban_mutation(
    *,
    user: IamUserRecord,
    incoming_iban: str | None,
    clear_iban: bool,
    existing_encrypted: str | None,
    existing_hmac: str | None,
    totp_code: str | None,
    current_password: str | None,
    get_crypto_fn: Callable[[], FieldCryptoService],
    password_service: Argon2PasswordService,
    now: datetime,
) -> tuple[str | None, str | None, bool]:
    """Validate IBAN, run step-up when adding/changing/clearing, and encrypt via ``FieldCryptoService``."""
    cleaned = incoming_iban.strip() if isinstance(incoming_iban, str) and incoming_iban.strip() else None
    if clear_iban and cleaned is not None:
        raise PropertyValidationError("Cannot both set and clear an IBAN in the same request.")

    if clear_iban:
        if existing_encrypted is None:
            return None, None, False
        crypto = get_crypto_fn() if user.totp_secret_enc else None
        _verify_property_step_up(
            user, crypto_service=crypto, password_service=password_service,
            totp_code=totp_code, current_password=current_password, now=now,
        )
        return None, None, True

    if cleaned is None:
        return existing_encrypted, existing_hmac, False

    if "*" in cleaned:
        if existing_encrypted is not None:
            try:
                if cleaned == mask_iban(get_crypto_fn().decrypt_iban(existing_encrypted)):
                    return existing_encrypted, existing_hmac, False
            except CryptoError as exc:
                raise PropertyCryptoError("Failed to decrypt stored IBAN.") from exc
        raise PropertyValidationError("Invalid IBAN format.")

    try:
        normalized = normalize_iban(cleaned)
    except ValueError as exc:
        raise PropertyValidationError(f"Invalid IBAN format: {exc}") from exc

    crypto = get_crypto_fn()
    if existing_encrypted is not None and existing_hmac is not None and crypto.verify_iban_hmac(normalized, existing_hmac):
        return existing_encrypted, existing_hmac, False

    _verify_property_step_up(
        user, crypto_service=crypto, password_service=password_service,
        totp_code=totp_code, current_password=current_password, now=now,
    )
    try:
        return crypto.encrypt_iban(normalized), crypto.compute_iban_hmac(normalized), True
    except CryptoError as exc:
        raise PropertyCryptoError("Failed to encrypt IBAN.") from exc


def mask_encrypted_iban(encrypted: str | None, *, get_crypto_fn: Callable[[], FieldCryptoService]) -> tuple[str | None, bool]:
    """Decrypt and mask an encrypted IBAN without ever exposing the plaintext."""
    if not encrypted:
        return None, False
    try:
        return mask_iban(get_crypto_fn().decrypt_iban(encrypted)), True
    except CryptoError as exc:
        raise PropertyCryptoError("Failed to decrypt stored IBAN.") from exc
