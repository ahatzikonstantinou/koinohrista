"""Payment profile management scoped to a building or an individual owner."""

from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, model_validator
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.database import get_db
from app.domain.iam import IamUserRecord
from app.domain.rent import PaymentProfileRecord
from app.engines._common import EngineValidationError
from app.iam._auth_helpers import Argon2PasswordService
from app.iam.crypto import CryptoConfigurationError, FieldCryptoService, get_field_crypto_service
from app.iam.dependencies import (
    get_building_repository, get_current_actor, get_iam_repository, get_rent_repository, get_silo_policy_engine,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.iam.step_up import StepUpCryptoError, StepUpRequiredError, verify_step_up_auth
from app.presenters._helpers import resolve_org_and_user
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort
from app.services.payment_profiles import (
    MAX_IRIS_PNG_BASE64, MAX_IRIS_PNG_BYTES, PaymentProfileApproval, PaymentProfileConflictError,
    PaymentProfileDestination, PaymentProfileError, PaymentProfileService,
)

Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
_NO_STORE = {"Cache-Control": "no-store"}


class PaymentProfileApprovalIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    beneficiary_name: str = Field(min_length=1, max_length=200)
    verified: Literal[True]
    iban: SecretStr = Field(min_length=5, max_length=80)
    bank_method: Literal["bank_transfer", "epc_sct"] = "bank_transfer"
    iris_mode: Literal["keep", "replace", "remove"] = "keep"
    iris_png: SecretStr | None = Field(default=None, max_length=MAX_IRIS_PNG_BASE64)
    iris_verified: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def check_iris_fields(self):
        if self.iris_mode != "replace" and (self.iris_png is not None or self.iris_verified):
            raise ValueError("IRIS evidence requires replacement")
        return self


class PaymentProfileUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    currency: Currency
    approval: PaymentProfileApprovalIn | None
    current_password: SecretStr | None = Field(default=None, max_length=1024)
    totp_code: SecretStr | None = Field(default=None, max_length=16)


class PaymentProfileOut(BaseModel):
    currency: Currency
    method: Literal["bank_transfer", "epc_sct", "iris_static"]
    beneficiary_name: str
    approved_at: datetime
    covers_all: bool


class PaymentProfileTargetOut(BaseModel):
    target_uuid: str
    beneficiary_name: str | None
    currency: Currency
    iban_masked: str | None
    can_edit: bool
    requires_totp: bool
    iris_available: bool
    max_iris_png_bytes: int = MAX_IRIS_PNG_BYTES
    profiles: tuple[PaymentProfileOut, ...]


class _RedactedValidationRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def redact_invalid_request(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                raise HTTPException(422, "payment_profiles.error_request", headers=_NO_STORE) from exc

        return redact_invalid_request


router = APIRouter(route_class=_RedactedValidationRoute)
RENT_PROFILE_ROLES = frozenset({"org_admin", "unit_owner", "co_owner"})

Actor = Annotated[ActorContext, Depends(get_current_actor)]
Buildings = Annotated[BuildingRepositoryPort, Depends(get_building_repository)]
Iam = Annotated[IAMRepositoryPort, Depends(get_iam_repository)]
Rent = Annotated[RentRepositoryPort, Depends(get_rent_repository)]
Policy = Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)]


def _payment_destination(
    target_uuid: str, actor: ActorContext, iam: IAMRepositoryPort, buildings: BuildingRepositoryPort,
    policy: SiloPolicyEngine, *, mode: AccessMode, now: datetime, rent_only: bool = False,
) -> tuple[PaymentProfileDestination, IamUserRecord, bool]:
    try:
        target_uuid = str(UUID(target_uuid))
    except ValueError as exc:
        raise SiloAccessDeniedError("Target not found.") from exc
    org, user = resolve_org_and_user(iam_repo=iam, actor=actor)
    if actor.is_magic_link or actor.active_role == "emergency_delegate" or user is None:
        raise SiloAccessDeniedError("Target not found.")
    if rent_only:
        roles = tuple(role for role in actor.active_roles if role in RENT_PROFILE_ROLES)
        if not roles:
            raise SiloAccessDeniedError("Target not found.")
        actor = actor.model_copy(update={"active_roles": roles})
    building = buildings.get_building_by_uuid(target_uuid, organization_id=org.id)
    if building is not None and building.is_active:
        if rent_only or actor.active_role == "field_staff":
            raise SiloAccessDeniedError("Target not found.")
        record = building
        silo, target = DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=building.public_uuid)
        manager_roles = {"org_admin", "building_admin"}
    else:
        record = buildings.get_unit_owner_by_uuid(target_uuid, organization_id=org.id)
        if record is None or not record.is_active:
            raise SiloAccessDeniedError("Target not found.")
        if record.user_id != user.id:
            eligible_roles = tuple(role for role in actor.active_roles if role not in {"unit_owner", "co_owner"})
            if not eligible_roles:
                raise SiloAccessDeniedError("Target not found.")
            actor = actor.model_copy(update={"active_roles": eligible_roles})
        apartment = buildings.get_apartment_by_id(record.apartment_id, organization_id=org.id)
        if apartment is None or not apartment.is_active:
            raise SiloAccessDeniedError("Target not found.")
        building = buildings.get_building_by_id(apartment.building_id, organization_id=org.id)
        if building is None or not building.is_active:
            raise SiloAccessDeniedError("Target not found.")
        silo, target = DataSilo.OWNERSHIP_SILO, PolicyTarget(
            building_uuid=building.public_uuid, apartment_uuid=apartment.public_uuid,
        )
        manager_roles = {"org_admin", "property_manager", "unit_owner", "co_owner"}
    decision = policy.evaluate(actor, silo, target, mode, as_of=now)
    can_manage = decision.effective_role in manager_roles
    if mode == AccessMode.WRITE and not can_manage:
        raise SiloAccessDeniedError("Target not found.")
    destination = PaymentProfileDestination(
        record, building, rent_only=rent_only, include_rent=decision.effective_role in RENT_PROFILE_ROLES,
    )
    return destination, user, can_manage and not decision.is_read_only


def _crypto_service() -> FieldCryptoService | None:
    try:
        return get_field_crypto_service()
    except CryptoConfigurationError:
        return None


def _present(
    destination: PaymentProfileDestination, rent: RentRepositoryPort, crypto: FieldCryptoService | None,
    *, user: IamUserRecord, can_edit: bool,
) -> PaymentProfileTargetOut:
    iban = destination.verified_iban(crypto)
    by_method: dict[tuple[str, str], list[PaymentProfileRecord]] = {}
    for profile in rent.list_approved_payment_profiles(**destination.scope):
        if profile.payment_domain in destination.domains:
            by_method.setdefault((profile.currency, profile.method), []).append(profile)
    profiles = []
    for (currency, method), matching in sorted(by_method.items()):
        latest = max(matching, key=lambda profile: profile.approved_at)
        profiles.append(PaymentProfileOut(
            currency=currency, method=method, beneficiary_name=latest.beneficiary_name,
            approved_at=latest.approved_at, covers_all=(
                {profile.payment_domain for profile in matching} == set(destination.domains)
                and len({profile.beneficiary_name for profile in matching}) == 1
            ),
        ))
    return PaymentProfileTargetOut(
        target_uuid=destination.record.public_uuid,
        beneficiary_name=destination.beneficiary,
        currency=destination.building.base_currency,
        iban_masked=FieldCryptoService.mask_iban(iban) if iban else None,
        can_edit=can_edit,
        requires_totp=bool(user.totp_secret_enc),
        iris_available=destination.supports_iris(iban, "EUR"),
        profiles=tuple(profiles),
    )


@router.get("/payment-profiles/{target_uuid}", response_model=PaymentProfileTargetOut)
def get_payment_profiles(
    target_uuid: str, response: Response, actor: Actor, buildings: Buildings, iam: Iam, rent: Rent, policy: Policy,
    rent_only: bool = False,
) -> PaymentProfileTargetOut:
    destination, user, can_edit = _payment_destination(
        target_uuid, actor, iam, buildings, policy, mode=AccessMode.READ, now=datetime.now(timezone.utc),
        rent_only=rent_only,
    )
    response.headers.update(_NO_STORE)
    return _present(destination, rent, _crypto_service(), user=user, can_edit=can_edit)


@router.put("/payment-profiles/{target_uuid}", response_model=PaymentProfileTargetOut)
def put_payment_profiles(
    target_uuid: str, payload: PaymentProfileUpdateIn, request: Request, response: Response,
    actor: Actor, buildings: Buildings, iam: Iam, rent: Rent, policy: Policy,
    db: Annotated[Session, Depends(get_db)],
    rent_only: bool = False,
) -> PaymentProfileTargetOut:
    now = datetime.now(timezone.utc)
    destination, user, can_edit = _payment_destination(
        target_uuid, actor, iam, buildings, policy, mode=AccessMode.WRITE, now=now, rent_only=rent_only,
    )
    assert user.id is not None
    crypto = _crypto_service()
    try:
        verify_step_up_auth(
            user, crypto_service=crypto, password_service=Argon2PasswordService(),
            current_password=payload.current_password.get_secret_value() if payload.current_password else None,
            totp_code=payload.totp_code.get_secret_value() if payload.totp_code else None, now=now,
        )
        approval = payload.approval
        PaymentProfileService(rent, iam, crypto).update(
            destination, currency=payload.currency, user_id=user.id, now=now,
            ip_address=request.client.host if request.client else None,
            approval=PaymentProfileApproval(
                beneficiary_name=approval.beneficiary_name, verified=approval.verified,
                iban=approval.iban.get_secret_value(), bank_method=approval.bank_method, iris_mode=approval.iris_mode,
                iris_png=approval.iris_png.get_secret_value() if approval.iris_png is not None else None,
                iris_verified=approval.iris_verified,
            ) if approval is not None else None,
        )
        result = _present(destination, rent, crypto, user=user, can_edit=can_edit)
        db.commit()
    except StepUpRequiredError as exc:
        raise HTTPException(403, "payment_profiles.error_step_up", headers=_NO_STORE) from exc
    except StepUpCryptoError as exc:
        raise HTTPException(503, "payment_profiles.error_verification", headers=_NO_STORE) from exc
    except PaymentProfileError as exc:
        db.rollback()
        raise HTTPException(422, str(exc), headers=_NO_STORE) from exc
    except EngineValidationError as exc:
        raise HTTPException(422, "payment_profiles.error_currency", headers=_NO_STORE) from exc
    except (PaymentProfileConflictError, IntegrityError, OperationalError) as exc:
        db.rollback()
        raise HTTPException(409, "payment_profiles.error_conflict", headers=_NO_STORE) from exc
    response.headers.update(_NO_STORE)
    return result
