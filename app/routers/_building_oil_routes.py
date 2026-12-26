"""FastAPI v2 Oil Tank Move-In/Move-Out Settlements & Building Reserve Fund routes.

Mounted under ``/api/v2/buildings`` by ``app.routers.buildings``. All endpoints
are synchronous ``def`` routes executed in FastAPI's threadpool and enforce
``BUILDING_SILO`` RBAC + Zero Enumeration (HTTP 404).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.countries import CountryPackError
from app.database import get_db
from app.domain.building import ReserveFundEntryRecord
from app.engines._common import EngineError
from app.iam.dependencies import (
    get_building_repository,
    get_current_actor,
    get_iam_repository,
    get_silo_policy_engine,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.routers._ingestion_deps import get_ledger_repository
from app.schemas.property import (
    OilDebtOffsetApplicationOut,
    OilMoveInConfirmRequest,
    OilMoveInPreviewRequest,
    OilMoveOutConfirmRequest,
    OilMoveOutPreviewRequest,
    OilSettlementEligibleDebtOut,
    OilSettlementOut,
    OilSettlementPayerOut,
    OilSettlementPlannedReserveMovementOut,
    OilSettlementPreviewOut,
    OilSettlementPreviewPayerOut,
    OilSettlementUpdateRequest,
    OilSettlementValuationLayerOut,
    ReserveFundBalanceOut,
    ReserveFundEntryCreateRequest,
    ReserveFundEntryOut,
    ReserveFundEntryUpdateRequest,
    ReserveFundSummaryOut,
)
from app.services import (
    OilError,
    OilSettlementPreview,
    OilSettlementService,
    OilSettlementView,
    ReserveFundEntryView,
    ReserveFundSummaryView,
)

router = APIRouter(tags=["buildings-v2"])


def _client_ip(request: Request) -> str | None:
    if request.client is not None and request.client.host:
        return request.client.host
    return None


def _handle_domain_error(exc: Exception) -> HTTPException:
    if isinstance(exc, SiloAccessDeniedError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    if isinstance(exc, (OilError, EngineError, CountryPackError)):
        http_status = getattr(exc, "http_status", status.HTTP_400_BAD_REQUEST)
        return HTTPException(status_code=http_status, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _get_oil_settlement_service(
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> OilSettlementService:
    return OilSettlementService(
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        iam_repo=iam_repo,
        policy_engine=policy_engine,
    )


def _offset_dict_to_out(item: dict[str, Any]) -> OilDebtOffsetApplicationOut:
    return OilDebtOffsetApplicationOut(
        target_type=item["target_type"],
        target_uuid=item.get("target_uuid"),
        origin_type=item["origin_type"],
        due_date=date.fromisoformat(item["due_date"]) if isinstance(item["due_date"], str) else item["due_date"],
        original_outstanding=Decimal(str(item["original_outstanding"])),
        applied_amount=Decimal(str(item["applied_amount"])),
        remaining_outstanding=Decimal(str(item["remaining_outstanding"])),
        description=item.get("description", ""),
    )


def _preview_to_out(preview: OilSettlementPreview) -> OilSettlementPreviewOut:
    return OilSettlementPreviewOut(
        building_uuid=preview.building_uuid,
        apartment_uuid=preview.apartment_uuid,
        lease_uuid=preview.lease_uuid,
        settlement_type=preview.settlement_type,
        direction=preview.direction,
        settlement_date=preview.settlement_date,
        currency=preview.currency,
        level_cm=preview.level_cm,
        remaining_liters=preview.remaining_liters,
        valuation_method=preview.valuation_method,
        effective_unit_price=preview.effective_unit_price,
        tank_total_value=preview.tank_total_value,
        effective_share_pct=preview.effective_share_pct,
        gross_amount=preview.gross_amount,
        offset_amount=preview.offset_amount,
        net_amount=preview.net_amount,
        layers=[
            OilSettlementValuationLayerOut(
                purchase_date=layer.purchase_date,
                liters_used=layer.liters_used,
                unit_price=layer.unit_price,
                layer_tank_value=layer.layer_tank_value,
                share_pct=layer.share_pct,
                share_source=layer.share_source,
                tenant_liters=layer.tenant_liters,
                tenant_amount=layer.tenant_amount,
            )
            for layer in preview.layers
        ],
        payers=[
            OilSettlementPreviewPayerOut(
                lease_payer_uuid=p.lease_payer_uuid,
                payer_name=p.payer_name,
                split_pct=p.split_pct,
                gross_amount=p.gross_amount,
                offset_amount=p.offset_amount,
                net_amount=p.net_amount,
                currency=p.currency,
                due_date=p.due_date,
                offsets=[
                    OilDebtOffsetApplicationOut(
                        target_type=o.target_type,
                        target_uuid=o.target_uuid,
                        origin_type=o.origin_type,
                        due_date=o.due_date,
                        original_outstanding=o.original_outstanding,
                        applied_amount=o.applied_amount,
                        remaining_outstanding=o.remaining_outstanding,
                        description=o.description,
                    )
                    for o in p.offsets
                ],
            )
            for p in preview.payers
        ],
        reserve_movements=[
            OilSettlementPlannedReserveMovementOut(
                entry_date=mv.entry_date,
                entry_type=mv.entry_type,
                source_type=mv.source_type,
                party_type=mv.party_type,
                amount=mv.amount,
                currency=mv.currency,
                description=mv.description,
            )
            for mv in preview.reserve_movements
        ],
        eligible_debts=[
            OilSettlementEligibleDebtOut(
                target_type=d.target_type,
                target_uuid=d.target_uuid,
                expense_bill_uuid=d.expense_bill_uuid,
                lease_payer_uuid=d.lease_payer_uuid,
                payer_name=d.payer_name,
                origin_type=d.origin_type,
                due_date=d.due_date,
                outstanding_amount=d.outstanding_amount,
                currency=d.currency,
                description=d.description,
            )
            for d in preview.eligible_debts
        ],
        fingerprint=preview.fingerprint,
    )


def _reserve_record_to_out(
    entry: ReserveFundEntryRecord,
    *,
    building_uuid: str,
    apartment_uuid: str | None = None,
    lease_uuid: str | None = None,
    lease_payer_uuid: str | None = None,
    settlement_uuid: str | None = None,
) -> ReserveFundEntryOut:
    return ReserveFundEntryOut(
        public_uuid=entry.public_uuid,
        building_uuid=building_uuid,
        apartment_uuid=apartment_uuid,
        lease_uuid=lease_uuid,
        lease_payer_uuid=lease_payer_uuid,
        settlement_uuid=settlement_uuid,
        entry_date=entry.entry_date,
        entry_type=entry.entry_type,
        party_type=entry.party_type,
        source_type=entry.source_type,
        currency=entry.currency,
        amount=entry.amount,
        manual_override=entry.manual_override,
        description=entry.description,
        notes=entry.notes,
        created_at=entry.created_at,
        updated_at=entry.updated_at,
    )


def _reserve_entry_view_to_out(view: ReserveFundEntryView) -> ReserveFundEntryOut:
    return _reserve_record_to_out(
        view.entry,
        building_uuid=view.building_uuid,
        apartment_uuid=view.apartment_uuid,
        lease_uuid=view.lease_uuid,
        lease_payer_uuid=view.lease_payer_uuid,
        settlement_uuid=view.settlement_uuid,
    )


def _settlement_to_out(view: OilSettlementView) -> OilSettlementOut:
    s = view.settlement
    payer_uuid_by_id = {pv.payer.lease_payer_id: pv.lease_payer_uuid for pv in view.payers}
    return OilSettlementOut(
        public_uuid=s.public_uuid,
        building_uuid=view.building_uuid,
        apartment_uuid=view.apartment_uuid,
        lease_uuid=view.lease_uuid,
        balance_uuid=view.balance_uuid,
        expense_bill_uuid=view.expense_bill_uuid,
        settlement_type="move_in" if s.settlement_type == "move_in" else "move_out",
        settlement_date=s.settlement_date,
        currency=s.currency,
        valuation_method=s.valuation_method,
        remaining_liters=s.remaining_liters,
        effective_unit_price=s.effective_unit_price,
        tank_total_value=s.tank_total_value,
        share_pct=s.share_pct,
        gross_amount=s.gross_amount,
        offset_amount=s.offset_amount,
        net_amount=s.net_amount,
        status=s.status,
        manual_override=s.manual_override,
        desync_warning=view.desync_warning,
        notes=s.notes,
        payers=[
            OilSettlementPayerOut(
                public_uuid=pv.payer.public_uuid,
                lease_payer_uuid=pv.lease_payer_uuid,
                payer_name=pv.payer.payer_name,
                split_pct=pv.payer.split_pct,
                gross_amount=pv.payer.gross_amount,
                offset_amount=pv.payer.offset_amount,
                net_amount=pv.payer.net_amount,
                offset_details=[_offset_dict_to_out(item) for item in pv.payer.offset_details],
            )
            for pv in view.payers
        ],
        reserve_entries=[
            _reserve_record_to_out(
                entry,
                building_uuid=view.building_uuid,
                apartment_uuid=view.apartment_uuid,
                lease_uuid=view.lease_uuid,
                lease_payer_uuid=payer_uuid_by_id.get(entry.lease_payer_id) if entry.lease_payer_id is not None else None,
                settlement_uuid=s.public_uuid,
            )
            for entry in view.reserve_entries
        ],
        created_at=s.created_at,
        updated_at=s.updated_at,
    )


def _reserve_summary_to_out(view: ReserveFundSummaryView) -> ReserveFundSummaryOut:
    b = view.balance
    return ReserveFundSummaryOut(
        building_uuid=view.building_uuid,
        currency=view.currency,
        balance=ReserveFundBalanceOut(
            initial_reserve_fund=b.initial_reserve_fund,
            total_contributions=b.total_contributions,
            total_withdrawals=b.total_withdrawals,
            closing_balance=b.closing_balance,
            owner_portion_balance=b.owner_portion_balance,
            tenant_portion_balance=b.tenant_portion_balance,
            building_portion_balance=b.building_portion_balance,
            target_minimum_balance=b.target_minimum_balance,
            replenishment_needed=b.replenishment_needed,
            entries_processed=b.entries_processed,
        ),
        entries=[_reserve_entry_view_to_out(e) for e in view.entries],
    )


# ---------------------------------------------------------------------------
# Oil Tank Move-In / Move-Out Settlements
# ---------------------------------------------------------------------------


@router.post("/{building_uuid}/oil-settlements/move-in/preview", response_model=OilSettlementPreviewOut)
def preview_move_in_oil_settlement(
    request: Request,
    building_uuid: str,
    payload: OilMoveInPreviewRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[OilSettlementService, Depends(_get_oil_settlement_service)],
) -> OilSettlementPreviewOut:
    """Preview a Move-In heating oil tank settlement (read-only, returns fingerprint)."""
    try:
        preview = service.preview_move_in(
            actor,
            building_uuid,
            **payload.model_dump(),
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, EngineError, CountryPackError) as exc:
        raise _handle_domain_error(exc) from exc
    finally:
        db.rollback()
    return _preview_to_out(preview)


@router.post("/{building_uuid}/oil-settlements/move-in", response_model=OilSettlementOut, status_code=status.HTTP_201_CREATED)
def confirm_move_in_oil_settlement(
    request: Request,
    building_uuid: str,
    payload: OilMoveInConfirmRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[OilSettlementService, Depends(_get_oil_settlement_service)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)] = None,
) -> OilSettlementOut:
    """Confirm and persist a Move-In oil tank settlement with fingerprint & optional idempotency."""
    try:
        view = service.confirm_move_in(
            actor,
            building_uuid,
            **payload.model_dump(),
            idempotency_key=idempotency_key,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, EngineError, CountryPackError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _settlement_to_out(view)


@router.post("/{building_uuid}/oil-settlements/move-out/preview", response_model=OilSettlementPreviewOut)
def preview_move_out_oil_settlement(
    request: Request,
    building_uuid: str,
    payload: OilMoveOutPreviewRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[OilSettlementService, Depends(_get_oil_settlement_service)],
) -> OilSettlementPreviewOut:
    """Preview a Move-Out heating oil tank settlement (N -> N-1 layers + BUILDING_SILO offsets)."""
    try:
        preview = service.preview_move_out(
            actor,
            building_uuid,
            **payload.model_dump(),
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, EngineError, CountryPackError) as exc:
        raise _handle_domain_error(exc) from exc
    finally:
        db.rollback()
    return _preview_to_out(preview)


@router.post("/{building_uuid}/oil-settlements/move-out", response_model=OilSettlementOut, status_code=status.HTTP_201_CREATED)
def confirm_move_out_oil_settlement(
    request: Request,
    building_uuid: str,
    payload: OilMoveOutConfirmRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[OilSettlementService, Depends(_get_oil_settlement_service)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)] = None,
) -> OilSettlementOut:
    """Confirm and persist a Move-Out oil tank settlement with offsets & reserve-fund entries."""
    try:
        view = service.confirm_move_out(
            actor,
            building_uuid,
            **payload.model_dump(),
            idempotency_key=idempotency_key,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, EngineError, CountryPackError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _settlement_to_out(view)


@router.get("/{building_uuid}/oil-settlements", response_model=list[OilSettlementOut])
def list_oil_settlements(
    request: Request,
    building_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[OilSettlementService, Depends(_get_oil_settlement_service)],
    lease_uuid: str | None = Query(default=None),
    apartment_uuid: str | None = Query(default=None),
    settlement_type: str | None = Query(default=None),
    settlement_status: str | None = Query(default=None, alias="status"),
) -> list[OilSettlementOut]:
    """List Move-In / Move-Out oil tank settlements for a building."""
    try:
        views = service.list_settlements(
            actor,
            building_uuid,
            lease_uuid=lease_uuid,
            apartment_uuid=apartment_uuid,
            settlement_type=settlement_type,
            status=settlement_status,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, EngineError, CountryPackError) as exc:
        raise _handle_domain_error(exc) from exc
    return [_settlement_to_out(v) for v in views]


@router.get("/{building_uuid}/oil-settlements/{settlement_uuid}", response_model=OilSettlementOut)
def get_oil_settlement(
    request: Request,
    building_uuid: str,
    settlement_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[OilSettlementService, Depends(_get_oil_settlement_service)],
) -> OilSettlementOut:
    """Get a single Move-In / Move-Out oil tank settlement."""
    try:
        view = service.get_settlement(
            actor,
            building_uuid,
            settlement_uuid,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, EngineError, CountryPackError) as exc:
        raise _handle_domain_error(exc) from exc
    return _settlement_to_out(view)


@router.patch("/{building_uuid}/oil-settlements/{settlement_uuid}", response_model=OilSettlementOut)
def update_oil_settlement(
    request: Request,
    building_uuid: str,
    settlement_uuid: str,
    payload: OilSettlementUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[OilSettlementService, Depends(_get_oil_settlement_service)],
) -> OilSettlementOut:
    """Update an oil tank settlement (auto-sync 3 entities or ``manual_override=True``)."""
    kwargs: dict[str, Any] = {
        field: getattr(payload, field)
        for field in payload.model_fields_set
        if field != "manual_override"
    }
    try:
        view = service.update_settlement(
            actor,
            building_uuid,
            settlement_uuid,
            **kwargs,
            manual_override=payload.manual_override,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, EngineError, CountryPackError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _settlement_to_out(view)


# ---------------------------------------------------------------------------
# Building Reserve Fund Ledger
# ---------------------------------------------------------------------------


@router.get("/{building_uuid}/reserve-fund", response_model=ReserveFundSummaryOut)
def get_reserve_fund_summary(
    request: Request,
    building_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[OilSettlementService, Depends(_get_oil_settlement_service)],
    as_of_date: date | None = Query(default=None),
    target_minimum_balance: Decimal | None = Query(default=None, ge=Decimal("0")),
) -> ReserveFundSummaryOut:
    """Get building reserve-fund balance and ledger entries."""
    try:
        view = service.get_reserve_fund_summary(
            actor,
            building_uuid,
            as_of_date=as_of_date,
            target_minimum_balance=target_minimum_balance,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, EngineError, CountryPackError) as exc:
        raise _handle_domain_error(exc) from exc
    return _reserve_summary_to_out(view)


@router.get("/{building_uuid}/reserve-fund/entries", response_model=list[ReserveFundEntryOut])
def list_reserve_fund_entries(
    request: Request,
    building_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[OilSettlementService, Depends(_get_oil_settlement_service)],
    entry_type: str | None = Query(default=None),
    source_type: str | None = Query(default=None),
    currency: str | None = Query(default=None),
) -> list[ReserveFundEntryOut]:
    """List building reserve-fund ledger entries."""
    try:
        views = service.list_reserve_fund_entries(
            actor,
            building_uuid,
            entry_type=entry_type,
            source_type=source_type,
            currency=currency,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, EngineError, CountryPackError) as exc:
        raise _handle_domain_error(exc) from exc
    return [_reserve_entry_view_to_out(v) for v in views]


@router.post("/{building_uuid}/reserve-fund/entries", response_model=ReserveFundEntryOut, status_code=status.HTTP_201_CREATED)
def create_reserve_fund_entry(
    request: Request,
    building_uuid: str,
    payload: ReserveFundEntryCreateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[OilSettlementService, Depends(_get_oil_settlement_service)],
) -> ReserveFundEntryOut:
    """Create a manual building reserve-fund entry."""
    try:
        view = service.create_reserve_fund_entry(
            actor,
            building_uuid,
            **payload.model_dump(),
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, EngineError, CountryPackError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _reserve_entry_view_to_out(view)


@router.patch("/{building_uuid}/reserve-fund/entries/{entry_uuid}", response_model=ReserveFundEntryOut)
def update_reserve_fund_entry(
    request: Request,
    building_uuid: str,
    entry_uuid: str,
    payload: ReserveFundEntryUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[OilSettlementService, Depends(_get_oil_settlement_service)],
) -> ReserveFundEntryOut:
    """Update a building reserve-fund entry (guards coupled entries unless ``force_manual_override=True``)."""
    kwargs: dict[str, Any] = {
        field: getattr(payload, field)
        for field in payload.model_fields_set
        if field != "force_manual_override"
    }
    try:
        view = service.update_reserve_fund_entry(
            actor,
            building_uuid,
            entry_uuid,
            **kwargs,
            force_manual_override=payload.force_manual_override,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, EngineError, CountryPackError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return _reserve_entry_view_to_out(view)


@router.delete("/{building_uuid}/reserve-fund/entries/{entry_uuid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_reserve_fund_entry(
    request: Request,
    building_uuid: str,
    entry_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[OilSettlementService, Depends(_get_oil_settlement_service)],
    force_manual_override: bool = Query(default=False),
) -> Response:
    """Delete a building reserve-fund entry (guards coupled entries unless ``force_manual_override=True``)."""
    try:
        service.delete_reserve_fund_entry(
            actor,
            building_uuid,
            entry_uuid,
            force_manual_override=force_manual_override,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, OilError, EngineError, CountryPackError) as exc:
        db.rollback()
        raise _handle_domain_error(exc) from exc
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
