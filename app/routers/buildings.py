"""FastAPI v2 Buildings, Allocation Profiles, Apartments, Owners & Oil Router (``/api/v2/buildings/*``).

All routes are synchronous ``def`` endpoints executed in FastAPI's threadpool,
enforcing 3-Silo RBAC + Zero Enumeration (HTTP 404) via ``SiloPolicyEngine``
and exposing only ``public_uuid`` identifiers and masked IBANs.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.countries import CountryPackError
from app.database import get_db
from app.engines._common import EngineError
from app.iam.crypto import CryptoConfigurationError, FieldCryptoService, get_field_crypto_service
from app.iam.dependencies import (
    get_building_repository,
    get_current_actor,
    get_iam_repository,
    get_silo_policy_engine,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters import BuildingDetailViewModel, BuildingPresenter
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.schemas.property import (
    AllocationProfileCreateRequest,
    AllocationProfileOut,
    AllocationProfileShareOut,
    AllocationProfileUpdateRequest,
    ApartmentCreateRequest,
    ApartmentOut,
    ApartmentUpdateRequest,
    BuildingCreateRequest,
    BuildingOut,
    BuildingTaskCreateRequest,
    BuildingTaskOut,
    BuildingTaskUpdateRequest,
    BuildingUpdateRequest,
    OilPurchaseCreateRequest,
    OilPurchaseOut,
    OilPurchaseUpdateRequest,
    OilTankBalanceCreateRequest,
    OilTankBalanceOut,
    OilTankBalanceUpdateRequest,
    UnitOwnerCreateRequest,
    UnitOwnerOut,
    UnitOwnerUpdateRequest,
)
from app.services import (
    AllocationProfileView,
    ApartmentView,
    BuildingTaskError,
    BuildingTaskService,
    BuildingTaskView,
    BuildingView,
    OilError,
    OilPurchaseView,
    OilService,
    OilTankBalanceView,
    PropertyError,
    PropertyNotFoundError,
    PropertyService,
    UnitOwnerView,
)

router = APIRouter(prefix="/api/v2/buildings", tags=["buildings-v2"])


def _client_ip(request: Request) -> str | None:
    if request.client is not None and request.client.host:
        return request.client.host
    return None


def _not_found_404() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


def _handle_domain_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (SiloAccessDeniedError, PropertyNotFoundError)):
        return _not_found_404()
    if isinstance(exc, (PropertyError, OilError, BuildingTaskError, EngineError, CountryPackError)):
        http_status = getattr(exc, "http_status", status.HTTP_400_BAD_REQUEST)
        return HTTPException(status_code=http_status, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _get_optional_crypto() -> FieldCryptoService | None:
    try:
        return get_field_crypto_service()
    except CryptoConfigurationError:
        return None


def _get_property_service(
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    crypto_service: Annotated[FieldCryptoService | None, Depends(_get_optional_crypto)],
) -> PropertyService:
    return PropertyService(
        building_repo=building_repo,
        iam_repo=iam_repo,
        policy_engine=policy_engine,
        crypto_service=crypto_service,
    )


def _get_oil_service(
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> OilService:
    return OilService(
        building_repo=building_repo,
        iam_repo=iam_repo,
        policy_engine=policy_engine,
    )


def _get_task_service(
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> BuildingTaskService:
    return BuildingTaskService(
        building_repo=building_repo,
        iam_repo=iam_repo,
        policy_engine=policy_engine,
    )


def _task_to_out(view: BuildingTaskView) -> BuildingTaskOut:
    t = view.task
    return BuildingTaskOut(
        public_uuid=t.public_uuid,
        building_uuid=view.building_uuid,
        title=t.title,
        description=t.description,
        category=t.category,
        priority=t.priority,
        status=t.status,
        due_date=t.due_date,
        completed_at=t.completed_at,
        assignee_name=t.assignee_name,
        estimated_cost=t.estimated_cost,
        notes=t.notes,
        created_at=t.created_at,
        updated_at=t.updated_at,
    )


def _building_to_out(view: BuildingView) -> BuildingOut:
    b = view.building
    return BuildingOut(
        public_uuid=b.public_uuid,
        name=b.name,
        address=b.address or None,
        city=b.city or None,
        postal_code=view.postal_code,
        country_code=b.country_code,
        has_oil_tank=b.has_oil_tank,
        reserve_fund_target=b.initial_reserve_fund,
        oil_tank_length_cm=b.oil_tank_length_cm,
        oil_tank_width_cm=b.oil_tank_width_cm,
        oil_tank_capacity_liters=view.oil_tank_capacity_liters,
        oil_tank_height_cm=b.oil_tank_height_cm,
        iban_masked=view.iban_masked,
        has_iban=view.has_iban,
    )


def _profile_to_out(view: AllocationProfileView) -> AllocationProfileOut:
    p = view.profile
    return AllocationProfileOut(
        public_uuid=p.public_uuid,
        name=p.name,
        allocation_method=p.allocation_method,
        closed_unit_owner_pct=p.closed_unit_owner_pct,
        is_default=p.is_default,
        shares=[
            AllocationProfileShareOut(
                apartment_uuid=s.apartment_uuid,
                apartment_name=s.apartment_name,
                share_value=s.share_value,
                previous_reading=s.previous_reading,
                current_reading=s.current_reading,
                rollover_max=s.rollover_max,
            )
            for s in view.shares
        ],
    )


def _apartment_to_out(view: ApartmentView) -> ApartmentOut:
    a = view.apartment
    return ApartmentOut(
        public_uuid=a.public_uuid,
        building_uuid=view.building_uuid,
        name=a.name,
        floor=a.floor,
        sqm=a.sqm,
        occupant_count=a.occupant_count,
        is_closed=view.is_closed,
        property_identifiers=dict(a.property_identifiers),
    )


def _owner_to_out(view: UnitOwnerView) -> UnitOwnerOut:
    o = view.owner
    return UnitOwnerOut(
        public_uuid=o.public_uuid,
        apartment_uuid=view.apartment_uuid,
        full_name=o.owner_name,
        email=view.email,
        phone=view.phone,
        ownership_type=o.ownership_type,
        ownership_pct=o.ownership_share_pct,
        valid_from=o.valid_from,
        valid_to=o.valid_to,
        is_current=o.is_current,
        payout_iban_masked=view.payout_iban_masked,
        has_payout_iban=view.has_payout_iban,
    )


def _oil_purchase_to_out(view: OilPurchaseView) -> OilPurchaseOut:
    p = view.purchase
    return OilPurchaseOut(
        public_uuid=p.public_uuid,
        building_uuid=view.building_uuid,
        purchase_date=p.purchase_date,
        liters=p.liters,
        price_per_liter=p.price_per_liter,
        total_cost=p.total_cost,
        supplier_name=p.supplier_name,
        invoice_number=p.invoice_number,
        notes=p.notes,
        created_at=p.created_at,
    )


def _oil_balance_to_out(view: OilTankBalanceView) -> OilTankBalanceOut:
    b = view.balance
    return OilTankBalanceOut(
        public_uuid=b.public_uuid,
        building_uuid=view.building_uuid,
        measurement_date=b.measured_at.date(),
        height_cm=b.level_cm,
        liters=b.liters,
        estimated_value=b.estimated_value,
        notes=b.notes,
        created_at=b.created_at,
    )


def _present_building_detail(
    *,
    actor: ActorContext,
    building_uuid: str | None,
    year: int | None,
    month: int | None,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    policy_engine: SiloPolicyEngine,
    crypto_service: FieldCryptoService | None,
) -> BuildingDetailViewModel:
    presenter = BuildingPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        policy_engine=policy_engine,
        crypto_service=crypto_service,
    )
    try:
        return presenter.present(
            actor,
            building_uuid=building_uuid,
            year=year,
            month=month,
        )
    except (SiloAccessDeniedError, PropertyError, EngineError, CountryPackError) as exc:
        raise _handle_domain_error(exc) from exc


@router.get("/detail", response_model=BuildingDetailViewModel)
def get_building_detail_bootstrap(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    crypto_service: Annotated[FieldCryptoService | None, Depends(_get_optional_crypto)],
    building_uuid: str | None = Query(default=None),
    year: int | None = Query(default=None, ge=1900, le=2200),
    month: int | None = Query(default=None, ge=1, le=12),
) -> BuildingDetailViewModel:
    """Return unified Building ViewModel (supports empty-DB bootstrap when ``building_uuid`` is omitted)."""
    return _present_building_detail(
        actor=actor,
        building_uuid=building_uuid,
        year=year,
        month=month,
        iam_repo=iam_repo,
        building_repo=building_repo,
        policy_engine=policy_engine,
        crypto_service=crypto_service,
    )


@router.get("/{building_uuid}/detail", response_model=BuildingDetailViewModel)
def get_building_detail(
    building_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    crypto_service: Annotated[FieldCryptoService | None, Depends(_get_optional_crypto)],
    year: int | None = Query(default=None, ge=1900, le=2200),
    month: int | None = Query(default=None, ge=1, le=12),
) -> BuildingDetailViewModel:
    """Return unified Silo-scoped Building, Allocation Profiles & conditional Oil ViewModel."""
    return _present_building_detail(
        actor=actor,
        building_uuid=building_uuid,
        year=year,
        month=month,
        iam_repo=iam_repo,
        building_repo=building_repo,
        policy_engine=policy_engine,
        crypto_service=crypto_service,
    )


@router.post("", response_model=BuildingOut, status_code=status.HTTP_201_CREATED)
def create_building(
    request: Request,
    payload: BuildingCreateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> BuildingOut:
    """Create a building (1st-building bootstrap allowed for ``org_admin`` & org-level ``unit_owner``)."""
    try:
        view = service.create_building(
            actor,
            name=payload.name,
            address=payload.address,
            city=payload.city,
            postal_code=payload.postal_code,
            country_code=payload.country_code,
            has_oil_tank=payload.has_oil_tank,
            reserve_fund_target=payload.reserve_fund_target,
            oil_tank_length_cm=payload.oil_tank_length_cm,
            oil_tank_width_cm=payload.oil_tank_width_cm,
            oil_tank_capacity_liters=payload.oil_tank_capacity_liters,
            oil_tank_height_cm=payload.oil_tank_height_cm,
            iban=payload.iban,
            totp_code=payload.totp_code,
            current_password=payload.current_password,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError, EngineError, CountryPackError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _building_to_out(view)


@router.patch("/{building_uuid}", response_model=BuildingOut)
def update_building(
    request: Request,
    building_uuid: str,
    payload: BuildingUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> BuildingOut:
    """Update building configuration, ``has_oil_tank``, tank geometry, or step-up IBAN."""
    kwargs: dict[str, Any] = {
        field: getattr(payload, field)
        for field in (
            "name",
            "address",
            "city",
            "postal_code",
            "country_code",
            "has_oil_tank",
            "reserve_fund_target",
            "oil_tank_length_cm",
            "oil_tank_width_cm",
            "oil_tank_capacity_liters",
            "oil_tank_height_cm",
        )
        if field in payload.model_fields_set
    }
    try:
        view = service.update_building(
            actor,
            building_uuid,
            **kwargs,
            iban=payload.iban,
            clear_iban=payload.clear_iban,
            totp_code=payload.totp_code,
            current_password=payload.current_password,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError, EngineError, CountryPackError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _building_to_out(view)


# ---------------------------------------------------------------------------
# Allocation Profiles (1000‰)
# ---------------------------------------------------------------------------


@router.post("/{building_uuid}/allocation-profiles", response_model=AllocationProfileOut, status_code=status.HTTP_201_CREATED)
def create_allocation_profile(
    request: Request,
    building_uuid: str,
    payload: AllocationProfileCreateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> AllocationProfileOut:
    """Create an allocation profile (enforcing ``1000.0000‰`` sum for ``per_mill``)."""
    try:
        view = service.create_allocation_profile(
            actor,
            building_uuid,
            name=payload.name,
            allocation_method=payload.allocation_method,
            closed_unit_owner_pct=payload.closed_unit_owner_pct,
            is_default=payload.is_default,
            shares=[s.model_dump() for s in payload.shares],
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError, EngineError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _profile_to_out(view)


@router.patch("/{building_uuid}/allocation-profiles/{profile_uuid}", response_model=AllocationProfileOut)
def update_allocation_profile(
    request: Request,
    building_uuid: str,
    profile_uuid: str,
    payload: AllocationProfileUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> AllocationProfileOut:
    """Update an allocation profile and/or its shares."""
    kwargs: dict[str, Any] = {
        field: getattr(payload, field)
        for field in ("name", "allocation_method", "closed_unit_owner_pct", "is_default")
        if field in payload.model_fields_set
    }
    if "shares" in payload.model_fields_set and payload.shares is not None:
        kwargs["shares"] = [s.model_dump() for s in payload.shares]
    try:
        view = service.update_allocation_profile(
            actor,
            building_uuid,
            profile_uuid,
            **kwargs,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError, EngineError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _profile_to_out(view)


@router.delete("/{building_uuid}/allocation-profiles/{profile_uuid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_allocation_profile(
    request: Request,
    building_uuid: str,
    profile_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> Response:
    """Delete an allocation profile."""
    try:
        service.delete_allocation_profile(
            actor,
            building_uuid,
            profile_uuid,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Apartments
# ---------------------------------------------------------------------------


@router.post("/{building_uuid}/apartments", response_model=ApartmentOut, status_code=status.HTTP_201_CREATED)
def create_apartment(
    request: Request,
    building_uuid: str,
    payload: ApartmentCreateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> ApartmentOut:
    """Create an apartment inside a building."""
    try:
        view = service.create_apartment(
            actor,
            building_uuid,
            name=payload.name,
            floor=payload.floor,
            sqm=payload.sqm,
            occupant_count=payload.occupant_count,
            property_identifiers=payload.property_identifiers,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError, EngineError, CountryPackError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _apartment_to_out(view)


@router.patch("/{building_uuid}/apartments/{apartment_uuid}", response_model=ApartmentOut)
def update_apartment(
    request: Request,
    building_uuid: str,
    apartment_uuid: str,
    payload: ApartmentUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> ApartmentOut:
    """Update apartment attributes (``BUILDING_SILO``) or identifiers/meters (``OWNERSHIP_SILO``)."""
    kwargs: dict[str, Any] = {
        field: getattr(payload, field)
        for field in (
            "name",
            "floor",
            "sqm",
            "occupant_count",
            "property_identifiers",
        )
        if field in payload.model_fields_set
    }
    try:
        view = service.update_apartment(
            actor,
            building_uuid,
            apartment_uuid,
            **kwargs,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError, EngineError, CountryPackError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _apartment_to_out(view)


@router.delete("/{building_uuid}/apartments/{apartment_uuid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_apartment(
    request: Request,
    building_uuid: str,
    apartment_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> Response:
    """Delete an apartment inside a building."""
    try:
        service.delete_apartment(
            actor,
            building_uuid,
            apartment_uuid,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Unit Owners (OWNERSHIP_SILO)
# ---------------------------------------------------------------------------


@router.get("/{building_uuid}/apartments/{apartment_uuid}/owners", response_model=list[UnitOwnerOut])
def list_unit_owners(
    building_uuid: str,
    apartment_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> list[UnitOwnerOut]:
    """List owners for an apartment (``OWNERSHIP_SILO`` READ)."""
    try:
        views = service.list_unit_owners(actor, building_uuid, apartment_uuid)
    except (SiloAccessDeniedError, PropertyError) as exc:
        raise _handle_domain_error(exc) from exc
    return [_owner_to_out(v) for v in views]


@router.post("/{building_uuid}/apartments/{apartment_uuid}/owners", response_model=UnitOwnerOut, status_code=status.HTTP_201_CREATED)
def create_unit_owner(
    request: Request,
    building_uuid: str,
    apartment_uuid: str,
    payload: UnitOwnerCreateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> UnitOwnerOut:
    """Create a unit owner/co-owner (``OWNERSHIP_SILO`` WRITE + IBAN step-up)."""
    try:
        view = service.create_unit_owner(
            actor,
            building_uuid,
            apartment_uuid,
            full_name=payload.full_name,
            email=payload.email,
            phone=payload.phone,
            ownership_type=payload.ownership_type,
            ownership_pct=payload.ownership_pct,
            valid_from=payload.valid_from,
            valid_to=payload.valid_to,
            payout_iban=payload.payout_iban,
            totp_code=payload.totp_code,
            current_password=payload.current_password,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError, EngineError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _owner_to_out(view)


@router.patch("/{building_uuid}/apartments/{apartment_uuid}/owners/{owner_uuid}", response_model=UnitOwnerOut)
def update_unit_owner(
    request: Request,
    building_uuid: str,
    apartment_uuid: str,
    owner_uuid: str,
    payload: UnitOwnerUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> UnitOwnerOut:
    """Update a unit owner/co-owner (``OWNERSHIP_SILO`` WRITE + IBAN step-up)."""
    kwargs: dict[str, Any] = {
        field: getattr(payload, field)
        for field in (
            "full_name",
            "email",
            "phone",
            "ownership_type",
            "ownership_pct",
            "valid_from",
            "valid_to",
        )
        if field in payload.model_fields_set
    }
    try:
        view = service.update_unit_owner(
            actor,
            building_uuid,
            apartment_uuid,
            owner_uuid,
            **kwargs,
            payout_iban=payload.payout_iban,
            clear_payout_iban=payload.clear_payout_iban,
            totp_code=payload.totp_code,
            current_password=payload.current_password,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError, EngineError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _owner_to_out(view)


@router.delete("/{building_uuid}/apartments/{apartment_uuid}/owners/{owner_uuid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_unit_owner(
    request: Request,
    building_uuid: str,
    apartment_uuid: str,
    owner_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> Response:
    """Delete a unit owner (``OWNERSHIP_SILO`` WRITE)."""
    try:
        service.delete_unit_owner(
            actor,
            building_uuid,
            apartment_uuid,
            owner_uuid,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Heating Oil Purchases & Tank Balances (has_oil_tank == True)
# ---------------------------------------------------------------------------


@router.post("/{building_uuid}/oil-purchases", response_model=OilPurchaseOut, status_code=status.HTTP_201_CREATED)
def create_oil_purchase(
    request: Request,
    building_uuid: str,
    payload: OilPurchaseCreateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[OilService, Depends(_get_oil_service)],
) -> OilPurchaseOut:
    """Record a heating oil purchase (HTTP 400 if ``has_oil_tank == False``)."""
    try:
        view = service.create_oil_purchase(
            actor,
            building_uuid,
            purchase_date=payload.purchase_date,
            liters=payload.liters,
            price_per_liter=payload.price_per_liter,
            total_cost=payload.total_cost,
            supplier_name=payload.supplier_name,
            invoice_number=payload.invoice_number,
            notes=payload.notes,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, EngineError, CountryPackError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _oil_purchase_to_out(view)


@router.patch("/{building_uuid}/oil-purchases/{purchase_uuid}", response_model=OilPurchaseOut)
def update_oil_purchase(
    request: Request,
    building_uuid: str,
    purchase_uuid: str,
    payload: OilPurchaseUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[OilService, Depends(_get_oil_service)],
) -> OilPurchaseOut:
    """Update a heating oil purchase."""
    kwargs: dict[str, Any] = {
        field: getattr(payload, field)
        for field in (
            "purchase_date",
            "liters",
            "price_per_liter",
            "total_cost",
            "supplier_name",
            "invoice_number",
            "notes",
        )
        if field in payload.model_fields_set
    }
    try:
        view = service.update_oil_purchase(
            actor,
            building_uuid,
            purchase_uuid,
            **kwargs,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, EngineError, CountryPackError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _oil_purchase_to_out(view)


@router.delete("/{building_uuid}/oil-purchases/{purchase_uuid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_oil_purchase(
    request: Request,
    building_uuid: str,
    purchase_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[OilService, Depends(_get_oil_service)],
) -> Response:
    """Delete a heating oil purchase."""
    try:
        service.delete_oil_purchase(
            actor,
            building_uuid,
            purchase_uuid,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, CountryPackError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{building_uuid}/oil-balances", response_model=OilTankBalanceOut, status_code=status.HTTP_201_CREATED)
def record_oil_tank_balance(
    request: Request,
    building_uuid: str,
    payload: OilTankBalanceCreateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[OilService, Depends(_get_oil_service)],
) -> OilTankBalanceOut:
    """Record a physical oil tank measurement (``cm -> liters`` + FIFO valuation)."""
    try:
        view = service.record_oil_tank_balance(
            actor,
            building_uuid,
            measurement_date=payload.measurement_date,
            height_cm=payload.height_cm,
            liters=payload.liters,
            notes=payload.notes,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, EngineError, CountryPackError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _oil_balance_to_out(view)


@router.patch("/{building_uuid}/oil-balances/{balance_uuid}", response_model=OilTankBalanceOut)
def update_oil_tank_balance(
    request: Request,
    building_uuid: str,
    balance_uuid: str,
    payload: OilTankBalanceUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[OilService, Depends(_get_oil_service)],
) -> OilTankBalanceOut:
    """Update a physical oil tank measurement."""
    kwargs: dict[str, Any] = {
        field: getattr(payload, field)
        for field in ("measurement_date", "height_cm", "liters", "notes")
        if field in payload.model_fields_set
    }
    try:
        view = service.update_oil_tank_balance(
            actor,
            building_uuid,
            balance_uuid,
            **kwargs,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, EngineError, CountryPackError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _oil_balance_to_out(view)


@router.delete("/{building_uuid}/oil-balances/{balance_uuid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_oil_tank_balance(
    request: Request,
    building_uuid: str,
    balance_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[OilService, Depends(_get_oil_service)],
) -> Response:
    """Delete a physical oil tank measurement."""
    try:
        service.delete_oil_tank_balance(
            actor,
            building_uuid,
            balance_uuid,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, CountryPackError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Building Tasks (BUILDING_SILO: Read for owners/admins, Write for admins)
# ---------------------------------------------------------------------------


@router.get("/{building_uuid}/tasks", response_model=list[BuildingTaskOut])
def list_building_tasks(
    building_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[BuildingTaskService, Depends(_get_task_service)],
    task_status: str | None = Query(default=None, alias="status"),
) -> list[BuildingTaskOut]:
    """List building tasks (``BUILDING_SILO`` READ; 404 for tenants)."""
    try:
        views = service.list_tasks(actor, building_uuid, status=task_status)
    except (SiloAccessDeniedError, BuildingTaskError) as exc:
        raise _handle_domain_error(exc) from exc
    return [_task_to_out(v) for v in views]


@router.post("/{building_uuid}/tasks", response_model=BuildingTaskOut, status_code=status.HTTP_201_CREATED)
def create_building_task(
    request: Request,
    building_uuid: str,
    payload: BuildingTaskCreateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[BuildingTaskService, Depends(_get_task_service)],
) -> BuildingTaskOut:
    """Create a building task (``BUILDING_SILO`` WRITE)."""
    try:
        view = service.create_task(
            actor,
            building_uuid,
            title=payload.title,
            description=payload.description,
            category=payload.category,
            priority=payload.priority,
            status=payload.status,
            due_date=payload.due_date,
            assignee_name=payload.assignee_name,
            estimated_cost=payload.estimated_cost,
            notes=payload.notes,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, BuildingTaskError, EngineError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _task_to_out(view)


@router.patch("/{building_uuid}/tasks/{task_uuid}", response_model=BuildingTaskOut)
def update_building_task(
    request: Request,
    building_uuid: str,
    task_uuid: str,
    payload: BuildingTaskUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[BuildingTaskService, Depends(_get_task_service)],
) -> BuildingTaskOut:
    """Update a building task (``BUILDING_SILO`` WRITE)."""
    kwargs: dict[str, Any] = {
        field: getattr(payload, field)
        for field in (
            "title",
            "description",
            "category",
            "priority",
            "status",
            "due_date",
            "assignee_name",
            "estimated_cost",
            "notes",
        )
        if field in payload.model_fields_set
    }
    try:
        view = service.update_task(
            actor,
            building_uuid,
            task_uuid,
            **kwargs,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, BuildingTaskError, EngineError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _task_to_out(view)


@router.delete("/{building_uuid}/tasks/{task_uuid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_building_task(
    request: Request,
    building_uuid: str,
    task_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[BuildingTaskService, Depends(_get_task_service)],
) -> Response:
    """Delete a building task (``BUILDING_SILO`` WRITE)."""
    try:
        service.delete_task(
            actor,
            building_uuid,
            task_uuid,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, BuildingTaskError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)

