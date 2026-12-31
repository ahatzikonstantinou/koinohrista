"""FastAPI v2 Buildings, Allocation Profiles, Apartments, Owners & Oil Router (``/api/v2/buildings/*``).

All routes are synchronous ``def`` endpoints executed in FastAPI's threadpool,
enforcing 3-Silo RBAC + Zero Enumeration (HTTP 404) via ``SiloPolicyEngine``
and exposing only ``public_uuid`` identifiers and masked IBANs.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.countries import CountryPackError
from app.database import get_db
from app.domain.building import ApartmentOccupancyPeriodRecord, OilTankBalanceRecord, SubmeterRecord
from app.engines._common import EngineError
from app.iam.crypto import CryptoConfigurationError, FieldCryptoService, get_field_crypto_service
from app.iam.dependencies import (
    get_building_repository,
    get_current_actor,
    get_iam_repository,
    get_silo_policy_engine,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, SiloPolicyEngine
from app.presenters import BuildingDetailViewModel, BuildingPresenter
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, FinanceLedgerRepositoryPort, LedgerRepositoryPort
from app.routers._building_oil_routes import router as _building_oil_router
from app.routers._ingestion_deps import get_ledger_repository
from app.routers._payments_credits_routes import get_finance_repository
from app.schemas.property import (
    AddressDiscoveryOut,
    AddressDiscoveryRequest,
    AllocationProfileCreateRequest,
    AllocationProfileOut,
    AllocationProfileShareOut,
    AllocationProfileUpdateRequest,
    ApartmentCreateRequest,
    ApartmentOut,
    ApartmentUpdateRequest,
    BuildingCreateRequest,
    BuildingJurisdictionChoice,
    BuildingJurisdictionInput,
    BuildingJurisdictionOut,
    BuildingJurisdictionPreviewOut,
    BuildingLinkRequestCreate,
    BuildingLinkRequestDecisionRequest,
    BuildingLinkRequestOut,
    BuildingLinkRequestReceipt,
    BuildingOut,
    BuildingTaskCreateRequest,
    BuildingTaskOut,
    BuildingTaskUpdateRequest,
    BuildingUpdateRequest,
    OccupancyPeriodCreateRequest,
    OccupancyPeriodOut,
    OccupancyPeriodUpdateRequest,
    OilPurchaseCreateRequest,
    OilPurchaseLinkedBalanceOut,
    OilPurchaseOut,
    OilPurchaseUpdateRequest,
    OilTankBalanceCreateRequest,
    OilTankBalanceOut,
    OilTankBalanceUpdateRequest,
    SubmeterOut,
    SubmeterParticipantOut,
    UnitJoinCodeCreateRequest,
    UnitJoinCodeIssuedOut,
    UnitJoinCodeRedeemOut,
    UnitJoinCodeRedeemRequest,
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
    JurisdictionSelectionRequired,
    OilError,
    OilPurchaseView,
    OilService,
    OilTankBalanceView,
    PropertyError,
    PropertyNotFoundError,
    PropertyService,
    UnitOwnerView,
)
from app.services._expense_files import ExpenseError
from app.services.meter_service import MeterService, authorize_building_meter_op

router = APIRouter(prefix="/api/v2/buildings", tags=["buildings-v2"])
router.include_router(_building_oil_router)


def _client_ip(request: Request) -> str | None:
    if request.client is not None and request.client.host:
        return request.client.host
    return None


def _not_found_404() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


def _handle_domain_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (SiloAccessDeniedError, PropertyNotFoundError)):
        return _not_found_404()
    if isinstance(exc, JurisdictionSelectionRequired):
        return HTTPException(status_code=exc.http_status, detail={
            "code": "building_jurisdiction_selection_required",
            "choices": [choice.model_dump() for choice in _jurisdiction_choices(exc.choices)],
        })
    if isinstance(exc, (PropertyError, OilError, BuildingTaskError, ExpenseError, EngineError, CountryPackError)):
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
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> OilService:
    return OilService(
        building_repo=building_repo,
        iam_repo=iam_repo,
        ledger_repo=ledger_repo,
        finance_repo=finance_repo,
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
        **BuildingJurisdictionOut.model_validate(b, from_attributes=True).model_dump(),
        has_oil_tank=b.has_oil_tank,
        post_issue_correction_mode=b.post_issue_correction_mode,
        reserve_fund_target=b.initial_reserve_fund,
        oil_tank_length_cm=b.oil_tank_length_cm,
        oil_tank_width_cm=b.oil_tank_width_cm,
        oil_tank_capacity_liters=view.oil_tank_capacity_liters,
        oil_tank_height_cm=b.oil_tank_height_cm,
        iban_masked=view.iban_masked,
        has_iban=view.has_iban,
    )


def _jurisdiction_choices(choices: tuple[tuple[str | None, str | None], ...]) -> list[BuildingJurisdictionChoice]:
    return [BuildingJurisdictionChoice(subdivision=region, locality=place) for region, place in choices]


class SubmeterBaselineCreateRequest(BaseModel):
    """Request payload for registering a submeter and its frozen baseline reading."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str = Field(..., min_length=1, max_length=64)
    meter_code: str = Field(..., min_length=1, max_length=64)
    unit: str = Field(default="m3", min_length=1, max_length=32)
    initial_reading: Decimal = Field(..., ge=Decimal("0"))
    initial_reading_date: date
    rollover_max: Decimal | None = Field(default=None, gt=Decimal("0"))
    notes: str | None = Field(default=None, max_length=500)


class SubmeterBaselineUpdateRequest(BaseModel):
    """Request payload for updating a submeter's metadata and unbilled initial baseline."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    meter_code: str | None = Field(default=None, min_length=1, max_length=64)
    unit: str | None = Field(default=None, min_length=1, max_length=32)
    initial_reading: Decimal | None = Field(default=None, ge=Decimal("0"))
    initial_reading_date: date | None = None
    rollover_max: Decimal | None = Field(default=None, gt=Decimal("0"))
    notes: str | None = Field(default=None, max_length=500)


def _profile_to_out(view: AllocationProfileView) -> AllocationProfileOut:
    p = view.profile
    return AllocationProfileOut(
        public_uuid=p.public_uuid,
        name=p.name,
        allocation_method=p.allocation_method,
        default_collection_mode=p.default_collection_mode,
        closed_unit_owner_pct=p.closed_unit_owner_pct,
        is_default=p.is_default,
        shares=[
            AllocationProfileShareOut(
                apartment_uuid=s.apartment_uuid,
                apartment_name=s.apartment_name,
                share_value=s.share_value,
            )
            for s in view.shares
        ],
        participants=[
            SubmeterParticipantOut(
                apartment_uuid=pt.apartment_uuid,
                apartment_name=pt.apartment_name,
                is_active=pt.is_active,
            )
            for pt in view.participants
        ],
    )


def _submeter_to_out(
    meter: SubmeterRecord,
    *,
    profile_uuid: str,
    apartment_uuid: str,
    has_billed_readings: bool = False,
) -> SubmeterOut:
    return SubmeterOut(
        public_uuid=meter.public_uuid,
        profile_uuid=profile_uuid,
        apartment_uuid=apartment_uuid,
        meter_label=meter.meter_code,
        unit_of_measure=meter.unit,
        rollover_max=meter.rollover_max,
        installed_at=meter.initial_reading_date,
        retired_at=meter.final_reading_date,
        is_active=meter.is_active,
        initial_reading=meter.initial_reading,
        initial_reading_date=meter.initial_reading_date,
        has_billed_readings=has_billed_readings,
    )


def _apartment_to_out(view: ApartmentView) -> ApartmentOut:
    a = view.apartment
    return ApartmentOut(
        public_uuid=a.public_uuid,
        building_uuid=view.building_uuid,
        name=a.name,
        floor=a.floor,
        sqm=a.sqm,
        occupant_count=a.occupant_count if view.can_view_ownership_fields else None,
        is_closed=view.is_closed,
        property_identifiers=dict(a.property_identifiers) if view.can_view_ownership_fields else {},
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
        contact_email=o.contact_email,
        contact_phone=o.contact_phone,
        postal_address=o.postal_address,
        preferred_delivery=o.preferred_delivery,
        payout_iban_masked=view.payout_iban_masked,
        has_payout_iban=view.has_payout_iban,
    )


def _occupancy_to_out(
    rec: ApartmentOccupancyPeriodRecord,
    *,
    building_uuid: str,
    apartment_uuid: str,
) -> OccupancyPeriodOut:
    return OccupancyPeriodOut(
        public_uuid=rec.public_uuid,
        building_uuid=building_uuid,
        apartment_uuid=apartment_uuid,
        status=rec.status,
        valid_from=rec.valid_from,
        valid_to=rec.valid_to,
        occupant_display_name=rec.occupant_display_name,
        contact_email=rec.contact_email,
        contact_phone=rec.contact_phone,
        postal_address=rec.postal_address,
        preferred_delivery=rec.preferred_delivery,
        notes=rec.notes,
        created_at=rec.created_at,
        updated_at=rec.updated_at,
    )


def _oil_linked_balance_to_out(b: OilTankBalanceRecord | None) -> OilPurchaseLinkedBalanceOut | None:
    if b is None:
        return None
    return OilPurchaseLinkedBalanceOut(
        public_uuid=b.public_uuid,
        measurement_date=b.measured_at.date(),
        height_cm=b.level_cm,
        liters=b.liters,
        estimated_value=b.estimated_value,
        measurement_type=b.measurement_type,
        notes=b.notes,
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
        before_balance=_oil_linked_balance_to_out(view.before_balance),
        after_balance=_oil_linked_balance_to_out(view.after_balance),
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
        measurement_type=b.measurement_type,
        source_purchase_uuid=view.source_purchase_uuid,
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


@router.post("/jurisdiction/preview", response_model=BuildingJurisdictionPreviewOut)
def preview_building_jurisdiction(
    payload: BuildingJurisdictionInput,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> BuildingJurisdictionPreviewOut:
    """Resolve the proposed jurisdiction before creating a building."""
    try:
        jurisdiction, choices, countries = service.preview_building_creation(actor, **payload.model_dump())
    except (SiloAccessDeniedError, PropertyError, EngineError, CountryPackError) as exc:
        raise _handle_domain_error(exc) from exc
    return BuildingJurisdictionPreviewOut(
        jurisdiction=BuildingJurisdictionOut.model_validate(jurisdiction, from_attributes=True) if jurisdiction else None,
        choices=_jurisdiction_choices(choices),
        exception_countries=countries,
    )


@router.post("/join-by-code", response_model=UnitJoinCodeRedeemOut)
def redeem_unit_join_code(
    request: Request,
    payload: UnitJoinCodeRedeemRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> UnitJoinCodeRedeemOut:
    """Redeem a single-use unit join code to link the current user as ``unit_owner``."""
    try:
        view = service.redeem_unit_join_code(
            actor,
            code=payload.code,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return UnitJoinCodeRedeemOut(
        organization_uuid=view.organization_uuid,
        building_uuid=view.building_uuid,
        apartment_uuid=view.apartment_uuid,
        granted_role=view.granted_role,
        role_created=view.role_created,
    )


@router.post("/address-discovery", response_model=AddressDiscoveryOut)
def discover_building_by_address(
    payload: AddressDiscoveryRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> AddressDiscoveryOut:
    """Zero-enumeration opt-in address check returning only ``match_found`` and an opaque token."""
    try:
        view = service.discover_building_by_address(
            actor,
            address=payload.address,
            city=payload.city,
            postal_code=payload.postal_code,
            country_code=payload.country_code,
        )
    except (SiloAccessDeniedError, PropertyError) as exc:
        raise _handle_domain_error(exc) from exc
    return AddressDiscoveryOut(
        match_found=view.match_found,
        request_token=view.request_token,
    )


@router.post("/link-requests", response_model=BuildingLinkRequestReceipt, status_code=status.HTTP_201_CREATED)
def create_building_link_request(
    request: Request,
    payload: BuildingLinkRequestCreate,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> BuildingLinkRequestReceipt:
    """Submit a link request using an opaque token returned by ``/address-discovery``."""
    try:
        view = service.create_link_request(
            actor,
            request_token=payload.request_token,
            apartment_label=payload.apartment_label,
            notes=payload.notes,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return BuildingLinkRequestReceipt(public_uuid=view.request.public_uuid)


@router.get("/{building_uuid}", response_model=BuildingOut)
def get_building(
    building_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> BuildingOut:
    try:
        return _building_to_out(service.get_building(actor, building_uuid))
    except (SiloAccessDeniedError, PropertyError) as exc:
        raise _handle_domain_error(exc) from exc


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
            subdivision=payload.subdivision,
            locality=payload.locality,
            time_zone=payload.time_zone,
            expected_jurisdiction=payload.expected_jurisdiction.model_dump() if payload.expected_jurisdiction else None,
            has_oil_tank=payload.has_oil_tank,
            post_issue_correction_mode=payload.post_issue_correction_mode,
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
            "post_issue_correction_mode",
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
            default_collection_mode=payload.default_collection_mode,
            closed_unit_owner_pct=payload.closed_unit_owner_pct,
            is_default=payload.is_default,
            shares=[s.model_dump() for s in payload.shares],
            participants=[pt.model_dump() for pt in payload.participants],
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
        for field in ("name", "allocation_method", "default_collection_mode", "closed_unit_owner_pct", "is_default")
        if field in payload.model_fields_set
    }
    if "shares" in payload.model_fields_set and payload.shares is not None:
        kwargs["shares"] = [s.model_dump() for s in payload.shares]
    if "participants" in payload.model_fields_set and payload.participants is not None:
        kwargs["participants"] = [pt.model_dump() for pt in payload.participants]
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


@router.get("/{building_uuid}/allocation-profiles/{profile_uuid}/submeters", response_model=list[SubmeterOut])
def list_profile_submeters(
    request: Request,
    building_uuid: str,
    profile_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> list[SubmeterOut]:
    """List physical submeters and baseline readings for a building allocation profile."""
    try:
        org, _, bld, prof = authorize_building_meter_op(
            actor=actor, iam_repo=iam_repo, building_repo=building_repo,
            policy_engine=policy_engine, now=datetime.now(timezone.utc),
            building_uuid=building_uuid, profile_uuid=profile_uuid,
            mode=AccessMode.READ, ip_address=_client_ip(request),
        )
        assert org.id is not None and bld.id is not None and prof.id is not None
        apts = building_repo.list_apartments_for_building(bld.id, organization_id=org.id, active_only=False)
        apt_uuid_by_id = {a.id: a.public_uuid for a in apts if a.id is not None}
        meters = building_repo.list_submeters_for_building(
            bld.id, organization_id=org.id, profile_id=prof.id, active_only=False
        )
        meter_ids = [m.id for m in meters if m.id is not None]
        snapshots = (
            building_repo.list_meter_readings_for_building(bld.id, organization_id=org.id, meter_ids=meter_ids)
            if meter_ids
            else []
        )
        billed_meter_ids = {
            s.meter_id
            for s in snapshots
            if s.expense_bill_id is not None or s.reading_type != "initial"
        }
    except (SiloAccessDeniedError, PropertyError, ExpenseError) as exc:
        raise _handle_domain_error(exc) from exc
    return [
        _submeter_to_out(
            m,
            profile_uuid=prof.public_uuid,
            apartment_uuid=apt_uuid_by_id[m.apartment_id],
            has_billed_readings=(m.id in billed_meter_ids),
        )
        for m in meters
        if m.apartment_id in apt_uuid_by_id
    ]


@router.post(
    "/{building_uuid}/allocation-profiles/{profile_uuid}/submeters",
    response_model=SubmeterOut,
    status_code=status.HTTP_201_CREATED,
)
def create_profile_submeter_baseline(
    request: Request,
    building_uuid: str,
    profile_uuid: str,
    payload: SubmeterBaselineCreateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> SubmeterOut:
    """Register a physical submeter and its frozen ``initial`` baseline reading (without an expense bill)."""
    try:
        org, _, bld, prof = authorize_building_meter_op(
            actor=actor, iam_repo=iam_repo, building_repo=building_repo,
            policy_engine=policy_engine, now=datetime.now(timezone.utc),
            building_uuid=building_uuid, profile_uuid=profile_uuid,
            mode=AccessMode.WRITE, ip_address=_client_ip(request),
        )
        assert org.id is not None and bld.id is not None and prof.id is not None
        if prof.allocation_method != "submeter":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Submeters can only be registered for submeter allocation profiles.",
            )
        apt = building_repo.get_apartment_by_uuid(payload.apartment_uuid.strip(), organization_id=org.id)
        if apt is None or apt.id is None or apt.building_id != bld.id or not apt.is_active:
            raise SiloAccessDeniedError("Target not found.")
        participant_apt_ids = {pt.apartment_id for pt in prof.participants if pt.is_active}
        if apt.id not in participant_apt_ids:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Apartment must be an active participant of the submeter profile.",
            )
        existing_active = building_repo.list_submeters_for_building(
            bld.id,
            organization_id=org.id,
            profile_id=prof.id,
            apartment_id=apt.id,
            active_only=True,
        )
        if existing_active:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Apartment already has an active submeter in this profile.",
            )
        meter = building_repo.create_submeter(
            SubmeterRecord(
                organization_id=org.id,
                building_id=bld.id,
                profile_id=prof.id,
                apartment_id=apt.id,
                meter_code=payload.meter_code,
                unit=payload.unit,
                initial_reading=payload.initial_reading,
                initial_reading_date=payload.initial_reading_date,
                rollover_max=payload.rollover_max,
                notes=payload.notes,
            )
        )
        MeterService(building_repo=building_repo).record_initial_reading(
            organization_id=org.id,
            building_id=bld.id,
            meter=meter,
            reading_date=payload.initial_reading_date,
            reading_value=payload.initial_reading,
            reading_type="initial",
            notes=payload.notes,
        )
    except HTTPException:
        db.rollback()
        raise
    except (SiloAccessDeniedError, PropertyError, ExpenseError, ValueError) as exc:
        db.rollback()
        if isinstance(exc, ValueError):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _submeter_to_out(meter, profile_uuid=prof.public_uuid, apartment_uuid=apt.public_uuid)


@router.patch(
    "/{building_uuid}/allocation-profiles/{profile_uuid}/submeters/{submeter_uuid}",
    response_model=SubmeterOut,
)
def update_profile_submeter_baseline(
    request: Request,
    building_uuid: str,
    profile_uuid: str,
    submeter_uuid: str,
    payload: SubmeterBaselineUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> SubmeterOut:
    """Update a physical submeter's rollover/metadata and (if unbilled) its initial baseline reading."""
    try:
        org, _, bld, prof = authorize_building_meter_op(
            actor=actor, iam_repo=iam_repo, building_repo=building_repo,
            policy_engine=policy_engine, now=datetime.now(timezone.utc),
            building_uuid=building_uuid, profile_uuid=profile_uuid,
            mode=AccessMode.WRITE, ip_address=_client_ip(request),
        )
        assert org.id is not None and bld.id is not None and prof.id is not None
        meter = building_repo.get_submeter_by_uuid(
            submeter_uuid.strip(), organization_id=org.id, building_id=bld.id
        )
        if meter is None or meter.id is None or meter.profile_id != prof.id:
            raise SiloAccessDeniedError("Target not found.")
        apt = building_repo.get_apartment_by_id(meter.apartment_id, organization_id=org.id)
        if apt is None:
            raise SiloAccessDeniedError("Target not found.")

        fields_set = payload.model_fields_set
        new_code = payload.meter_code.strip() if "meter_code" in fields_set and payload.meter_code else meter.meter_code
        new_unit = payload.unit.strip() if "unit" in fields_set and payload.unit else meter.unit
        new_reading = (
            payload.initial_reading
            if "initial_reading" in fields_set and payload.initial_reading is not None
            else meter.initial_reading
        )
        new_date = (
            payload.initial_reading_date
            if "initial_reading_date" in fields_set and payload.initial_reading_date is not None
            else meter.initial_reading_date
        )
        new_rollover = payload.rollover_max if "rollover_max" in fields_set else meter.rollover_max
        new_notes = payload.notes if "notes" in fields_set else meter.notes

        if new_rollover is not None and new_reading > new_rollover:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Baseline reading ({new_reading}) exceeds rollover_max ({new_rollover}).",
            )

        snapshots = building_repo.list_meter_reading_snapshots(
            meter.id, organization_id=org.id, building_id=bld.id
        )
        has_subsequent = any(s.expense_bill_id is not None or s.reading_type != "initial" for s in snapshots)

        updated_meter = building_repo.update_submeter(
            replace(
                meter,
                meter_code=new_code,
                unit=new_unit,
                initial_reading=new_reading,
                initial_reading_date=new_date,
                rollover_max=new_rollover,
                notes=new_notes,
            ),
            organization_id=org.id,
        )
        if updated_meter is None:
            raise SiloAccessDeniedError("Target not found.")

        initial_snap = next((s for s in snapshots if s.reading_type == "initial" and s.expense_bill_id is None), None)
        if initial_snap is not None:
            building_repo.update_meter_reading_snapshot(
                replace(
                    initial_snap,
                    reading_date=new_date,
                    current_reading=new_reading,
                    rollover_max=new_rollover,
                    unit=new_unit,
                    notes=new_notes,
                ),
                organization_id=org.id,
            )
    except HTTPException:
        db.rollback()
        raise
    except (SiloAccessDeniedError, PropertyError, ExpenseError, ValueError) as exc:
        db.rollback()
        if isinstance(exc, ValueError):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _submeter_to_out(
        updated_meter,
        profile_uuid=prof.public_uuid,
        apartment_uuid=apt.public_uuid,
        has_billed_readings=has_subsequent,
    )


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
    """Update building attributes and ownership fields using their respective silo grants."""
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
            contact_email=payload.contact_email,
            contact_phone=payload.contact_phone,
            postal_address=payload.postal_address,
            preferred_delivery=payload.preferred_delivery,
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
            "contact_email",
            "contact_phone",
            "postal_address",
            "preferred_delivery",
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
            allocation_profile_uuid=payload.allocation_profile_uuid,
            level_before_cm=payload.level_before_cm,
            liters_before=payload.liters_before,
            level_after_cm=payload.level_after_cm,
            liters_after=payload.liters_after,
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
            "allocation_profile_uuid",
            "level_before_cm",
            "liters_before",
            "level_after_cm",
            "liters_after",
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


# ---------------------------------------------------------------------------
# Apartment Occupancy Periods, Join Codes & Link Requests (BUILDING_SILO)
# ---------------------------------------------------------------------------


@router.get("/{building_uuid}/apartments/{apartment_uuid}/occupancy", response_model=list[OccupancyPeriodOut])
def list_apartment_occupancy(
    building_uuid: str,
    apartment_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> list[OccupancyPeriodOut]:
    """List occupancy history for an apartment (``BUILDING_SILO`` READ)."""
    try:
        rows = service.list_occupancy_periods(actor, building_uuid, apartment_uuid)
    except (SiloAccessDeniedError, PropertyError) as exc:
        raise _handle_domain_error(exc) from exc
    return [_occupancy_to_out(r, building_uuid=building_uuid, apartment_uuid=apartment_uuid) for r in rows]


@router.post(
    "/{building_uuid}/apartments/{apartment_uuid}/occupancy",
    response_model=OccupancyPeriodOut,
    status_code=status.HTTP_201_CREATED,
)
def create_apartment_occupancy(
    request: Request,
    building_uuid: str,
    apartment_uuid: str,
    payload: OccupancyPeriodCreateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> OccupancyPeriodOut:
    """Create a non-overlapping apartment occupancy period (``BUILDING_SILO`` WRITE)."""
    try:
        created = service.create_occupancy_period(
            actor,
            building_uuid,
            apartment_uuid,
            status=payload.status,
            valid_from=payload.valid_from,
            valid_to=payload.valid_to,
            occupant_display_name=payload.occupant_display_name,
            contact_email=payload.contact_email,
            contact_phone=payload.contact_phone,
            postal_address=payload.postal_address,
            preferred_delivery=payload.preferred_delivery,
            notes=payload.notes,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _occupancy_to_out(created, building_uuid=building_uuid, apartment_uuid=apartment_uuid)


@router.patch(
    "/{building_uuid}/apartments/{apartment_uuid}/occupancy/{period_uuid}",
    response_model=OccupancyPeriodOut,
)
def update_apartment_occupancy(
    request: Request,
    building_uuid: str,
    apartment_uuid: str,
    period_uuid: str,
    payload: OccupancyPeriodUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> OccupancyPeriodOut:
    """Update an apartment occupancy period (``BUILDING_SILO`` WRITE)."""
    kwargs: dict[str, Any] = {
        field: getattr(payload, field)
        for field in (
            "status",
            "valid_from",
            "valid_to",
            "occupant_display_name",
            "contact_email",
            "contact_phone",
            "postal_address",
            "preferred_delivery",
            "notes",
        )
        if field in payload.model_fields_set
    }
    try:
        updated = service.update_occupancy_period(
            actor,
            building_uuid,
            apartment_uuid,
            period_uuid,
            **kwargs,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _occupancy_to_out(updated, building_uuid=building_uuid, apartment_uuid=apartment_uuid)


@router.delete(
    "/{building_uuid}/apartments/{apartment_uuid}/occupancy/{period_uuid}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_apartment_occupancy(
    request: Request,
    building_uuid: str,
    apartment_uuid: str,
    period_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> Response:
    """Delete an apartment occupancy period (``BUILDING_SILO`` WRITE)."""
    try:
        service.delete_occupancy_period(
            actor,
            building_uuid,
            apartment_uuid,
            period_uuid,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{building_uuid}/apartments/{apartment_uuid}/join-codes",
    response_model=UnitJoinCodeIssuedOut,
    status_code=status.HTTP_201_CREATED,
)
def create_apartment_join_code(
    request: Request,
    building_uuid: str,
    apartment_uuid: str,
    payload: UnitJoinCodeCreateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> UnitJoinCodeIssuedOut:
    """Issue a single-use expiring join code for a unit owner (``BUILDING_SILO`` WRITE)."""
    try:
        view = service.create_unit_join_code(
            actor,
            building_uuid,
            apartment_uuid,
            expires_in_days=payload.expires_in_days,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return UnitJoinCodeIssuedOut(
        public_uuid=view.public_uuid,
        building_uuid=view.building_uuid,
        apartment_uuid=view.apartment_uuid,
        code=view.code,
        target_role=view.target_role,
        expires_at=view.expires_at,
    )


@router.get("/{building_uuid}/link-requests", response_model=list[BuildingLinkRequestOut])
def list_building_link_requests(
    building_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
    request_status: str | None = Query(default=None, alias="status"),
) -> list[BuildingLinkRequestOut]:
    """List link requests for a building (``BUILDING_SILO`` READ)."""
    try:
        views = service.list_link_requests(actor, building_uuid, status=request_status)
    except (SiloAccessDeniedError, PropertyError) as exc:
        raise _handle_domain_error(exc) from exc
    return [
        BuildingLinkRequestOut(
            public_uuid=v.request.public_uuid,
            building_uuid=v.building_uuid,
            apartment_label=v.request.apartment_label,
            requester_email=v.requester_email,
            status=v.request.status,
            decided_at=v.request.decided_at,
            notes=v.request.notes,
            created_at=v.request.created_at,
            updated_at=v.request.updated_at,
        )
        for v in views
    ]


@router.post(
    "/{building_uuid}/link-requests/{request_uuid}/decision",
    response_model=BuildingLinkRequestOut,
)
def decide_building_link_request(
    request: Request,
    building_uuid: str,
    request_uuid: str,
    payload: BuildingLinkRequestDecisionRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PropertyService, Depends(_get_property_service)],
) -> BuildingLinkRequestOut:
    """Approve or reject a pending building link request (``BUILDING_SILO`` WRITE)."""
    try:
        view = service.decide_link_request(
            actor,
            building_uuid,
            request_uuid,
            decision=payload.decision,
            apartment_uuid=payload.apartment_uuid,
            notes=payload.notes,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PropertyError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    r = view.request
    return BuildingLinkRequestOut(
        public_uuid=r.public_uuid,
        building_uuid=view.building_uuid,
        apartment_label=r.apartment_label,
        requester_email=view.requester_email,
        status=r.status,
        decided_at=r.decided_at,
        notes=r.notes,
        created_at=r.created_at,
        updated_at=r.updated_at,
    )

