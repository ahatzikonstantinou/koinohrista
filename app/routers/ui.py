"""FastAPI v2 Thin UI Router (Context, Dashboard, Units, Workspace Switch, Preferences).

All endpoints are synchronous ``def`` routes executed in FastAPI's threadpool,
delegating all presentation logic to pure hexagonal ``app/presenters/``,
enforcing 3-Silo RBAC + Zero Enumeration (HTTP 404), and exposing only ``public_uuid``.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from app.database import get_db
from app.engines._common import EngineError
from app.iam.dependencies import (
    get_auth_provider,
    get_building_repository,
    get_current_actor,
    get_iam_repository,
    get_rent_repository,
    get_silo_policy_engine,
)
from app.iam.interfaces import (
    ActorContext,
    BaseAuthProvider,
    InvalidCredentialsError,
    InvalidTokenError,
    SiloAccessDeniedError,
)
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters import (
    DashboardPresenter,
    DashboardViewModel,
    HeatingOilWhatIfPresenter,
    OilWhatIfRequest,
    OilWhatIfViewModel,
    PaymentsViewModel,
    TenantPortalPresenter,
    TenantPortalViewModel,
    UIContextPresenter,
    UIContextViewModel,
    UnitCardViewModel,
    UnitsListViewModel,
    UnitSortMode,
    UnitsPresenter,
)
from app.routers._ui_payments import (
    QuickPaymentRequest,
    QuickPaymentResponse,
    UncollectedKindLiteral,
    execute_quick_payment,
    normalize_idempotency_key,
    present_ui_payments,
)
from app.presenters.context import (
    HEX_COLOR_RE,
    AccentPreset,
    DensityMode,
    FontScalePct,
    ThemeMode,
)
from app.presenters._portal_payments import PaymentInstructionPreview
from app.repositories.finance_repo import SQLAlchemyFinanceRepository
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import (
    BuildingRepositoryPort,
    FinanceLedgerRepositoryPort,
    LedgerRepositoryPort,
)
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from app.repositories.rent_interfaces import RentRepositoryPort
from app.services._payment_auth import TENANT_PAYMENT_ROLES
from app.services.payment_instructions import PaymentDomain, PaymentInstruction

router = APIRouter(prefix="/api/v2/ui", tags=["ui-v2"])

_LANG_CODE_RE = re.compile(r"^[a-z]{2}(?:-[a-z0-9]{2,8})?$")


def get_ledger_repository(db: Session = Depends(get_db)) -> LedgerRepositoryPort:
    """Provide a request-scoped ``LedgerRepositoryPort`` backed by SQLAlchemy."""
    return SQLAlchemyLedgerRepository(db)


def get_finance_repository(db: Session = Depends(get_db)) -> FinanceLedgerRepositoryPort:
    """Provide a request-scoped ``FinanceLedgerRepositoryPort`` backed by SQLAlchemy."""
    return SQLAlchemyFinanceRepository(db)


def get_ui_context_presenter(
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> UIContextPresenter:
    """Instantiate the pure ``UIContextPresenter``."""
    return UIContextPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        policy_engine=policy_engine,
    )


def get_dashboard_presenter(
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
) -> DashboardPresenter:
    """Instantiate the pure ``DashboardPresenter``."""
    return DashboardPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        policy_engine=policy_engine,
        rent_repo=rent_repo,
        finance_repo=finance_repo,
    )


def get_units_presenter(
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
) -> UnitsPresenter:
    """Instantiate the pure ``UnitsPresenter``."""
    return UnitsPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        policy_engine=policy_engine,
        rent_repo=rent_repo,
        finance_repo=finance_repo,
    )


def get_tenant_portal_presenter(
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
) -> TenantPortalPresenter:
    """Instantiate the pure ``TenantPortalPresenter``."""
    return TenantPortalPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        policy_engine=policy_engine,
        rent_repo=rent_repo,
        finance_repo=finance_repo,
    )


def get_heating_oil_whatif_presenter(
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> HeatingOilWhatIfPresenter:
    """Instantiate the pure ``HeatingOilWhatIfPresenter``."""
    return HeatingOilWhatIfPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        policy_engine=policy_engine,
    )


class WorkspaceSwitchRequest(BaseModel):
    """Request payload for switching the active session role."""

    model_config = ConfigDict(extra="forbid")

    target_role: str = Field(..., min_length=1, max_length=64)
    building_uuid: str | None = None
    screen: str = Field(default="units", min_length=1, max_length=64)

    @field_validator("target_role", "screen")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Value must not be empty.")
        return cleaned


class DensityPreferenceUpdate(BaseModel):
    """Per-screen, per-building adaptive density override update."""

    model_config = ConfigDict(extra="forbid")

    screen: str = Field(..., min_length=1, max_length=64)
    building_uuid: str = Field(..., min_length=1, max_length=64)
    density: DensityMode

    @field_validator("screen", "building_uuid")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Value must not be empty.")
        return cleaned


class UIPreferencesPatchRequest(BaseModel):
    """Partial update payload for user theme, typography, accent, and density preferences."""

    model_config = ConfigDict(extra="forbid")

    theme_mode: ThemeMode | None = None
    font_scale_pct: FontScalePct | None = None
    accent_preset: AccentPreset | None = None
    accent_custom_hex: str | None = None
    ui_language: str | None = None
    density: DensityPreferenceUpdate | None = None
    building_uuid: str | None = None
    screen: str | None = None

    @field_validator("accent_custom_hex")
    @classmethod
    def _validate_custom_hex(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not HEX_COLOR_RE.fullmatch(cleaned):
            raise ValueError("accent_custom_hex must match ^#[0-9A-Fa-f]{6}$")
        return cleaned.upper()

    @field_validator("ui_language")
    @classmethod
    def _validate_ui_language(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().lower()
        if not _LANG_CODE_RE.fullmatch(cleaned):
            raise ValueError("ui_language must be a valid ISO language tag (e.g. 'el', 'en').")
        return cleaned

    @field_validator("screen", "building_uuid")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


def _not_found_from_silo(exc: SiloAccessDeniedError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


@router.get("/context", response_model=UIContextViewModel)
def get_ui_context(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    presenter: Annotated[UIContextPresenter, Depends(get_ui_context_presenter)],
    building_uuid: str | None = Query(default=None),
    screen: str = Query(default="units"),
) -> UIContextViewModel:
    """Return resolved UI shell, navigation, enabled modules, density, and accessibility state."""
    try:
        return presenter.present(actor, building_uuid=building_uuid, screen=screen)
    except SiloAccessDeniedError as exc:
        raise _not_found_from_silo(exc) from exc


@router.get("/dashboard", response_model=DashboardViewModel)
def get_ui_dashboard(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    presenter: Annotated[DashboardPresenter, Depends(get_dashboard_presenter)],
    building_uuid: str = Query(...),
    year: int | None = Query(default=None, ge=1900, le=2200),
    month: int | None = Query(default=None, ge=1, le=12),
) -> DashboardViewModel:
    """Return Silo-scoped Bento KPIs, pending actions, and conditional oil summary."""
    try:
        return presenter.present(actor, building_uuid=building_uuid, year=year, month=month)
    except SiloAccessDeniedError as exc:
        raise _not_found_from_silo(exc) from exc
    except EngineError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc


@router.get("/units", response_model=UnitsListViewModel)
def get_ui_units(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    presenter: Annotated[UnitsPresenter, Depends(get_units_presenter)],
    building_uuid: str = Query(...),
    year: int | None = Query(default=None, ge=1900, le=2200),
    month: int | None = Query(default=None, ge=1, le=12),
    sort: UnitSortMode = Query(default="default"),
    overdue_only: bool = Query(default=False),
) -> UnitsListViewModel:
    """Return adaptive units list (bento_cards vs compact_grid) with smart quick actions."""
    try:
        return presenter.present_units_list(
            actor,
            building_uuid=building_uuid,
            year=year,
            month=month,
            sort=sort,
            overdue_only=overdue_only,
        )
    except SiloAccessDeniedError as exc:
        raise _not_found_from_silo(exc) from exc
    except EngineError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc


@router.get("/units/{apartment_uuid}", response_model=UnitCardViewModel)
def get_ui_unit_card(
    apartment_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    presenter: Annotated[UnitsPresenter, Depends(get_units_presenter)],
    year: int | None = Query(default=None, ge=1900, le=2200),
    month: int | None = Query(default=None, ge=1, le=12),
) -> UnitCardViewModel:
    """Return Tenant / Co-Owner Unit Card with separated period assessments and specific bills."""
    try:
        return presenter.present_unit_card(
            actor,
            apartment_uuid=apartment_uuid,
            year=year,
            month=month,
        )
    except SiloAccessDeniedError as exc:
        raise _not_found_from_silo(exc) from exc
    except EngineError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc


@router.post("/workspace/switch", response_model=UIContextViewModel)
def switch_ui_workspace(
    payload: WorkspaceSwitchRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    auth_provider: Annotated[BaseAuthProvider, Depends(get_auth_provider)],
    presenter: Annotated[UIContextPresenter, Depends(get_ui_context_presenter)],
) -> UIContextViewModel:
    """Switch the authenticated session's active role and return the updated UI context."""
    if actor.is_magic_link or not actor.session_uuid:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Magic-link actors cannot switch workspace roles.",
        )

    switch_fn = getattr(auth_provider, "switch_session_role", None)
    if not callable(switch_fn):
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Active auth provider does not support session role switching.",
        )

    try:
        new_actor: ActorContext = switch_fn(
            actor.session_uuid,
            payload.target_role,
            organization_uuid=actor.organization_uuid,
        )
    except InvalidCredentialsError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except InvalidTokenError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

    try:
        view_model = presenter.present(
            new_actor,
            building_uuid=payload.building_uuid,
            screen=payload.screen,
        )
    except SiloAccessDeniedError:
        try:
            view_model = presenter.present(
                new_actor,
                building_uuid=None,
                screen=payload.screen,
            )
        except SiloAccessDeniedError as exc:
            db.rollback()
            raise _not_found_from_silo(exc) from exc

    db.commit()
    return view_model


@router.get("/portal/tenant", response_model=TenantPortalViewModel)
def get_ui_tenant_portal(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    presenter: Annotated[TenantPortalPresenter, Depends(get_tenant_portal_presenter)],
    response: Response,
    building_uuid: str | None = Query(default=None),
    lease_uuid: str | None = Query(default=None),
    year: int | None = Query(default=None, ge=1900, le=2200),
    month: int | None = Query(default=None, ge=1, le=12),
) -> TenantPortalViewModel:
    """Return strict ``TENANCY_SILO`` Tenant Portal ViewModel with Trust Banner & Copy-Helpers."""
    response.headers["Cache-Control"] = "no-store"
    try:
        return presenter.present(
            actor,
            building_uuid=building_uuid,
            lease_uuid=lease_uuid,
            year=year,
            month=month,
        )
    except SiloAccessDeniedError as exc:
        raise _not_found_from_silo(exc) from exc
    except EngineError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc


@router.get("/portal/tenant/payment-instructions", response_model=tuple[PaymentInstruction, ...])
def preview_tenant_payment_instructions(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    presenter: Annotated[TenantPortalPresenter, Depends(get_tenant_portal_presenter)],
    response: Response,
    lease_uuid: Annotated[str, Query(min_length=1, max_length=64)],
    year: Annotated[int, Query(ge=1900, le=2200)],
    month: Annotated[int, Query(ge=1, le=12)],
    payment_domain: PaymentDomain,
    target_uuid: Annotated[str, Query(min_length=1, max_length=64)],
    payer_uuid: Annotated[str, Query(min_length=1, max_length=64)],
    amount: Annotated[Decimal, Query(max_digits=18)],
) -> tuple[PaymentInstruction, ...]:
    """Re-resolve the approved destinations for an amount within one visible share."""
    response.headers["Cache-Control"] = "no-store"
    try:
        vm = presenter.present(
            actor, lease_uuid=lease_uuid, year=year, month=month,
            payment_preview=PaymentInstructionPreview(payment_domain, target_uuid, payer_uuid, amount),
        )
    except SiloAccessDeniedError as exc:
        raise _not_found_from_silo(exc) from exc
    except EngineError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc
    return vm.payment_instructions


@router.post("/heating-oil/what-if", response_model=OilWhatIfViewModel)
def preview_ui_heating_oil_what_if(
    payload: OilWhatIfRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    presenter: Annotated[HeatingOilWhatIfPresenter, Depends(get_heating_oil_whatif_presenter)],
) -> OilWhatIfViewModel:
    """Run bidirectional heating-oil calculation & live What-If allocation without DB persistence."""
    try:
        return presenter.preview(actor, payload)
    except SiloAccessDeniedError as exc:
        raise _not_found_from_silo(exc) from exc
    except EngineError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc


@router.get("/payments", response_model=PaymentsViewModel)
def get_ui_payments(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    building_uuid: str = Query(...),
    year: int | None = Query(default=None, ge=1900, le=2200),
    month: int | None = Query(default=None, ge=1, le=12),
    scope: Literal["period", "year", "range", "all"] = Query(default="period"),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    billing_year: int | None = Query(default=None, ge=1900, le=2200),
    billing_month: int | None = Query(default=None, ge=1, le=12),
    verification_status: str | None = Query(default=None),
    apartment_uuid: str | None = Query(default=None),
    lease_payer_uuid: str | None = Query(default=None),
    unit_owner_uuid: str | None = Query(default=None),
    payment_domain: str | None = Query(default=None),
    uncollected_kind: UncollectedKindLiteral | None = Query(default=None),
) -> PaymentsViewModel:
    """Return Silo-scoped Payer Ledger, Uncollected Receivables & Earmarked Advances ViewModel."""
    return present_ui_payments(
        actor=actor,
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        finance_repo=finance_repo,
        policy_engine=policy_engine,
        building_uuid=building_uuid,
        year=year,
        month=month,
        scope=scope,
        date_from=date_from,
        date_to=date_to,
        billing_year=billing_year,
        billing_month=billing_month,
        verification_status=verification_status,
        apartment_uuid=apartment_uuid,
        lease_payer_uuid=lease_payer_uuid,
        unit_owner_uuid=unit_owner_uuid,
        payment_domain=payment_domain,
        uncollected_kind=uncollected_kind,
    )


@router.post("/payments/quick", response_model=QuickPaymentResponse)
def record_ui_quick_payment(
    request: Request,
    payload: QuickPaymentRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> QuickPaymentResponse:
    """Record a Quick Payment with Silo write guard, Decimal validation, Idempotency-Key, and audit log."""
    is_tenant = actor.active_role in TENANT_PAYMENT_ROLES
    if (
        actor.is_magic_link or (payload.tenant_declaration and not is_tenant)
        or (is_tenant and payload.lease_payer_uuid is None)
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target not found.")
    normalized_key = normalize_idempotency_key(idempotency_key)
    client_ip = request.client.host if request.client is not None and request.client.host else None
    try:
        response = execute_quick_payment(
            payload=payload,
            actor=actor,
            iam_repo=iam_repo,
            building_repo=building_repo,
            ledger_repo=ledger_repo,
            finance_repo=finance_repo,
            policy_engine=policy_engine,
            rent_repo=rent_repo,
            idempotency_key=normalized_key,
            ip_address=client_ip,
        )
    except SiloAccessDeniedError as exc:
        db.rollback()
        raise _not_found_from_silo(exc) from exc
    except HTTPException:
        db.rollback()
        raise
    except EngineError as exc:
        db.rollback()
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc

    if not response.idempotent_replay:
        db.commit()
    return response


@router.patch("/preferences", response_model=UIContextViewModel)
def update_ui_preferences(
    payload: UIPreferencesPatchRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    presenter: Annotated[UIContextPresenter, Depends(get_ui_context_presenter)],
) -> UIContextViewModel:
    """Persist theme, font scale, accent color, language, and per-screen/building density."""
    if actor.is_magic_link or not actor.user_uuid:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Magic-link actors cannot update user preferences.",
        )

    user = iam_repo.get_user_by_uuid(actor.user_uuid)
    if user is None or user.id is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    canonical_density_building_uuid: str | None = None
    if payload.density is not None:
        try:
            density_ctx = presenter.present(
                actor,
                building_uuid=payload.density.building_uuid,
                screen=payload.density.screen,
            )
        except SiloAccessDeniedError as exc:
            raise _not_found_from_silo(exc) from exc
        canonical_density_building_uuid = density_ctx.building_uuid

    new_prefs: dict[str, Any] = copy.deepcopy(dict(user.ui_preferences_json))
    if payload.accent_preset is not None:
        new_prefs["accent_preset"] = payload.accent_preset
    if payload.accent_custom_hex is not None:
        new_prefs["accent_custom_hex"] = payload.accent_custom_hex

    if new_prefs.get("accent_preset") == "custom":
        raw_hex = new_prefs.get("accent_custom_hex")
        if not isinstance(raw_hex, str) or not HEX_COLOR_RE.fullmatch(raw_hex):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="accent_custom_hex is required when accent_preset is 'custom'.",
            )

    if payload.density is not None and canonical_density_building_uuid is not None:
        density_map = (
            dict(new_prefs["density"])
            if isinstance(new_prefs.get("density"), Mapping)
            else {}
        )
        screen_key = payload.density.screen
        screen_map = (
            dict(density_map[screen_key])
            if isinstance(density_map.get(screen_key), Mapping)
            else {}
        )
        screen_map[canonical_density_building_uuid] = payload.density.density
        density_map[screen_key] = screen_map
        new_prefs["density"] = density_map

    updated_user = replace(
        user,
        theme_mode=payload.theme_mode if payload.theme_mode is not None else user.theme_mode,
        font_scale_pct=(
            payload.font_scale_pct if payload.font_scale_pct is not None else user.font_scale_pct
        ),
        ui_language=payload.ui_language if payload.ui_language is not None else user.ui_language,
        ui_preferences_json=new_prefs,
    )
    persisted = iam_repo.update_user(updated_user)
    if persisted is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    target_building_uuid = payload.building_uuid or canonical_density_building_uuid
    target_screen = payload.screen or (payload.density.screen if payload.density is not None else "units")
    try:
        view_model = presenter.present(
            actor,
            building_uuid=target_building_uuid,
            screen=target_screen,
        )
    except SiloAccessDeniedError as exc:
        db.rollback()
        raise _not_found_from_silo(exc) from exc

    db.commit()
    return view_model

