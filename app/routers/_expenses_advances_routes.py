"""Static ``/api/v2/expenses/advances*`` routes mounted BEFORE ``/{expense_uuid}``."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.countries import CountryPackError
from app.database import get_db
from app.domain.building import OilPurchaseRecord
from app.engines._common import EngineError, EngineValidationError, quantize_money
from app.engines.inventory_settlement_engine import calculate_oil_purchase_fields
from app.iam._auth_helpers import utcnow
from app.iam.dependencies import (
    get_building_repository,
    get_current_actor,
    get_iam_repository,
    get_silo_policy_engine,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import (
    BuildingRepositoryPort,
    FinanceLedgerRepositoryPort,
    LedgerRepositoryPort,
)
from app.routers._expenses_advances_helpers import (
    AdvanceCancellationOut,
    AdvanceCancelPayload,
    AdvanceCollectionOut,
    AdvanceCollectionRequest,
    AdvanceDraftCreateRequest,
    AdvanceDraftUpdateRequest,
    AdvanceIssueRequest,
    AdvancePurchaseOut,
    AdvancePurchaseRequest,
    AdvanceRequestViewOut,
    AdvanceSettlementPreviewOut,
    AdvanceSettlementViewOut,
    AdvanceSettlePayload,
    advance_view_to_out,
    build_advance_party_maps,
    settlement_plan_to_out,
)
from app.routers._expenses_helpers import (
    _client_ip,
    _get_advance_service,
    _handle_expense_error,
    get_finance_repository,
)
from app.routers._ingestion_deps import get_ledger_repository
from app.services import ExpenseError, OilError, OilService
from app.services._property_auth import normalize_uuid_or_404
from app.services._property_helpers import UNSET
from app.services.advance_service import (
    AdvanceConflictError,
    AdvanceError,
    AdvanceService,
    AdvanceSettlementView,
    AdvanceValidationError,
)

router = APIRouter()
_RO_ROLES = frozenset({"unit_owner", "co_owner", "property_manager", "accountant", "tenant", "co_tenant"})


def _actor_can_write_building(actor: ActorContext) -> bool:
    return not actor.is_magic_link and actor.active_role.strip().lower() not in _RO_ROLES


@router.get("/advances", response_model=list[AdvanceRequestViewOut])
def list_advance_requests(
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    service: Annotated[AdvanceService, Depends(_get_advance_service)],
    building_uuid: str = Query(...),
    status_filter: Annotated[Literal["draft", "issued", "settled", "cancelled"] | None, Query(alias="status")] = None,
) -> list[AdvanceRequestViewOut]:
    """List building advance requests under ``BUILDING_SILO`` READ (hiding drafts from read-only actors)."""
    try:
        views = service.list_advance_requests(
            actor, building_uuid=building_uuid, status=status_filter, ip_address=_client_ip(request)
        )
    except (SiloAccessDeniedError, AdvanceError, EngineError) as exc:
        raise _handle_expense_error(exc) from exc
    if not views:
        return []
    can_write = _actor_can_write_building(actor)
    bld = building_repo.get_building_by_id(views[0].request.building_id, organization_id=views[0].request.organization_id)
    maps = build_advance_party_maps(building_repo, bld) if bld is not None else None
    return [
        advance_view_to_out(v, building_repo=building_repo, ledger_repo=ledger_repo, can_write=can_write, maps=maps)
        for v in views
        if can_write or v.request.status != "draft"
    ]


@router.post("/advances", response_model=AdvanceRequestViewOut, status_code=status.HTTP_201_CREATED)
def create_advance_request(
    request: Request,
    payload: AdvanceDraftCreateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    service: Annotated[AdvanceService, Depends(_get_advance_service)],
    idempotency_key_header: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> AdvanceRequestViewOut:
    """Create a ``draft`` earmarked advance request inside ``BUILDING_SILO``."""
    amount = payload.total_requested if payload.total_requested is not None else payload.amount_base
    assert amount is not None
    try:
        view = service.create_draft(
            actor, building_uuid=payload.building_uuid, title=payload.title, total_requested=amount,
            expense_bill_uuid=payload.expense_bill_uuid, due_date=payload.due_date,
            notes=payload.notes, idempotency_key=payload.idempotency_key or idempotency_key_header,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, AdvanceError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return advance_view_to_out(view, building_repo=building_repo, ledger_repo=ledger_repo)


@router.get("/advances/{advance_uuid}", response_model=AdvanceRequestViewOut)
def get_advance_request(
    request: Request,
    advance_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    service: Annotated[AdvanceService, Depends(_get_advance_service)],
) -> AdvanceRequestViewOut:
    """Fetch one advance request and its per-payer commitments."""
    try:
        view = service.get_advance_request(actor, request_uuid=advance_uuid, ip_address=_client_ip(request))
    except (SiloAccessDeniedError, AdvanceError, EngineError) as exc:
        raise _handle_expense_error(exc) from exc
    can_write = _actor_can_write_building(actor)
    if view.request.status == "draft" and not can_write:
        raise _handle_expense_error(SiloAccessDeniedError("Target not found."))
    return advance_view_to_out(view, building_repo=building_repo, ledger_repo=ledger_repo, can_write=can_write)


@router.patch("/advances/{advance_uuid}", response_model=AdvanceRequestViewOut)
def update_advance_request(
    request: Request,
    advance_uuid: str,
    payload: AdvanceDraftUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    service: Annotated[AdvanceService, Depends(_get_advance_service)],
) -> AdvanceRequestViewOut:
    """Update editable fields of a ``draft`` advance request."""
    f = payload.model_fields_set
    try:
        view = service.update_draft(
            actor, request_uuid=advance_uuid,
            title=payload.title if "title" in f and payload.title is not None else UNSET,
            total_requested=payload.total_requested if "total_requested" in f and payload.total_requested is not None else UNSET,
            expense_bill_uuid=payload.expense_bill_uuid or UNSET,
            due_date=payload.due_date if "due_date" in f else UNSET,
            notes=payload.notes if "notes" in f else UNSET,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, AdvanceError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return advance_view_to_out(view, building_repo=building_repo, ledger_repo=ledger_repo)


@router.delete("/advances/{advance_uuid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_advance_request(
    request: Request,
    advance_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[AdvanceService, Depends(_get_advance_service)],
) -> Response:
    try:
        service.delete_request(actor, request_uuid=advance_uuid, ip_address=_client_ip(request))
    except (SiloAccessDeniedError, AdvanceError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/advances/{advance_uuid}/issue", response_model=AdvanceRequestViewOut)
def issue_advance_request(
    request: Request,
    advance_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    service: Annotated[AdvanceService, Depends(_get_advance_service)],
    payload: AdvanceIssueRequest | None = None,
) -> AdvanceRequestViewOut:
    """Transition a ``draft`` advance request to ``issued`` and persist per-payer commitments."""
    body = payload or AdvanceIssueRequest()
    try:
        view = service.issue(
            actor, request_uuid=advance_uuid, issue_date=body.issue_date,
            amount_by_apartment=body.amount_by_apartment,
            fallback_closed_to_owner=body.fallback_closed_to_owner, ip_address=_client_ip(request),
            confirmed_owner_apartments=body.confirmed_owner_apartments,
        )
    except (SiloAccessDeniedError, AdvanceError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return advance_view_to_out(view, building_repo=building_repo, ledger_repo=ledger_repo)


@router.post("/advances/{advance_uuid}/collections", response_model=AdvanceCollectionOut, status_code=status.HTTP_201_CREATED)
def record_advance_collection(
    request: Request,
    advance_uuid: str,
    payload: AdvanceCollectionRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    service: Annotated[AdvanceService, Depends(_get_advance_service)],
    idempotency_key_header: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> AdvanceCollectionOut:
    """Record a partial or full earmarked collection against an issued commitment."""
    amount = payload.amount if payload.amount is not None else payload.amount_base
    assert amount is not None
    try:
        current = service.get_advance_request(actor, request_uuid=advance_uuid, ip_address=_client_ip(request))
        bld = building_repo.get_building_by_id(current.request.building_id, organization_id=current.request.organization_id)
        assert bld is not None
        maps = build_advance_party_maps(building_repo, bld)
        commit_uuid = payload.commitment_uuid
        if commit_uuid is None:
            out_cur = advance_view_to_out(current, building_repo=building_repo, ledger_repo=ledger_repo, maps=maps)
            matched = next((
                c for c in out_cur.commitments
                if c.apartment_uuid == normalize_uuid_or_404(payload.apartment_uuid or "")
                and (payload.lease_payer_uuid is None or c.lease_payer_uuid == normalize_uuid_or_404(payload.lease_payer_uuid))
                and (payload.unit_owner_uuid is None or c.unit_owner_uuid == normalize_uuid_or_404(payload.unit_owner_uuid))
            ), None)
            if matched is None:
                raise SiloAccessDeniedError("Target not found.")
            commit_uuid = matched.public_uuid
        res = service.record_collection(
            actor, request_uuid=advance_uuid, commitment_uuid=commit_uuid, amount=amount,
            payment_date=payload.payment_date, payment_method=payload.payment_method,
            reference_code=payload.reference_code, notes=payload.notes,
            idempotency_key=payload.idempotency_key or idempotency_key_header,
            ip_address=_client_ip(request),
        )
        updated = service.get_advance_request(actor, request_uuid=advance_uuid, ip_address=_client_ip(request))
    except (SiloAccessDeniedError, AdvanceError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return AdvanceCollectionOut(
        payment_uuid=res.payment.public_uuid,
        allocation_uuid=res.allocation.public_uuid,
        advance=advance_view_to_out(updated, building_repo=building_repo, ledger_repo=ledger_repo, maps=maps),
    )


@router.post("/advances/{advance_uuid}/purchase", response_model=AdvancePurchaseOut, status_code=status.HTTP_201_CREATED)
def record_advance_purchase(
    request: Request,
    advance_uuid: str,
    payload: AdvancePurchaseRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    service: Annotated[AdvanceService, Depends(_get_advance_service)],
    idempotency_key_header: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> AdvancePurchaseOut:
    """Record the actual oil purchase or standalone supplier bill for an issued advance without double-charging."""
    idem = payload.idempotency_key or idempotency_key_header
    ip = _client_ip(request)
    try:
        current = service.get_advance_request(actor, request_uuid=advance_uuid, ip_address=ip)
        req = current.request
        if req.status != "issued":
            raise AdvanceConflictError(f"Advance request must be 'issued' to record purchase, got {req.status!r}.")
        bld = building_repo.get_building_by_id(req.building_id, organization_id=req.organization_id)
        assert bld is not None and bld.id is not None
        maps = build_advance_party_maps(building_repo, bld)
        oil_uuid, bill_uuid = None, None
        if payload.purchase_kind == "oil_purchase":
            oil_svc = OilService(
                building_repo=building_repo, iam_repo=iam_repo, ledger_repo=ledger_repo,
                finance_repo=finance_repo, policy_engine=policy_engine,
            )
            if payload.auto_settle:
                oil_view = oil_svc.create_oil_purchase(
                    actor, bld.public_uuid, purchase_date=payload.purchase_date,
                    confirmed_owner_apartments=payload.confirmed_owner_apartments,
                    allocation_profile_uuid=(
                        maps["profiles"][req.allocation_profile_id].public_uuid
                        if req.allocation_profile_id in maps["profiles"] else None
                    ),
                    liters=payload.liters, price_per_liter=payload.price_per_liter,
                    total_cost=payload.total_cost or payload.amount_base,
                    supplier_name=payload.supplier_name, invoice_number=payload.invoice_number,
                    notes=payload.notes, advance_request_uuid=req.public_uuid,
                    due_date=payload.due_date, idempotency_key=idem, ip_address=ip,
                )
                oil_uuid, actual_total = oil_view.purchase.public_uuid, oil_view.purchase.total_cost
                refreshed = service.get_advance_request(actor, request_uuid=advance_uuid, ip_address=ip)
                plan, _ = service._build_settlement_plan(
                    org_id=req.organization_id, bld=bld, req=refreshed.request, actual_total=actual_total,
                    settlement_date=payload.purchase_date, actual_shares_by_apartment=None, fallback_closed_to_owner=True,
                    confirmed_owner_apartments=payload.confirmed_owner_apartments,
                )
            else:
                org_id, _, _, _ = oil_svc._require_building_with_oil(actor, bld.public_uuid, mode=AccessMode.WRITE, ip_address=ip)
                try:
                    calc = calculate_oil_purchase_fields(
                        liters=payload.liters, price_per_liter=payload.price_per_liter,
                        total_cost=payload.total_cost or payload.amount_base,
                    )
                except EngineValidationError as exc:
                    raise AdvanceValidationError(str(exc)) from exc
                prof = maps["profiles"].get(req.allocation_profile_id) if req.allocation_profile_id is not None else None
                oil_rec = building_repo.create_oil_purchase(OilPurchaseRecord(
                    organization_id=org_id, building_id=bld.id, purchase_date=payload.purchase_date,
                    liters=calc.liters, price_per_liter=calc.price_per_liter, total_cost=calc.total_cost,
                    supplier_name=payload.supplier_name, invoice_number=payload.invoice_number,
                    billing_year=payload.purchase_date.year, billing_month=payload.purchase_date.month,
                    remaining_liters=calc.liters, notes=payload.notes,
                ))
                oil_svc._sync_purchase_allocations_and_bills(
                    org_id=org_id, bld=bld, purchase=oil_rec, profile=prof, custom_weights=None, skip_bills=True,
                )
                oil_uuid, actual_total = oil_rec.public_uuid, calc.total_cost
                plan = service.preview_settlement(
                    actor, request_uuid=advance_uuid, oil_purchase_uuid=oil_uuid,
                    confirmed_owner_apartments=payload.confirmed_owner_apartments,
                    settlement_date=payload.purchase_date, ip_address=ip,
                )
                refreshed = current
        else:
            service._authorize_building(actor, req.organization_id, bld, AccessMode.WRITE, now=utcnow(), ip_address=ip)
            raw_amt = payload.total_cost if payload.total_cost is not None else payload.amount_base
            if raw_amt is None:
                raise AdvanceValidationError("Provide total_cost or amount_base for purchase.")
            actual_total = quantize_money(raw_amt, currency=req.currency)
            if req.expense_bill_id is None:
                raise AdvanceValidationError("Select an expense for this advance.",
                                             error_key="finance_v2.advance_invalid_expense")
            bill = ledger_repo.get_expense_bill_by_id(req.expense_bill_id, organization_id=req.organization_id)
            if bill is None:
                raise SiloAccessDeniedError("Target not found.")
            bill_uuid = bill.public_uuid
            if payload.auto_settle:
                settled = service.settle(
                    actor, request_uuid=advance_uuid, expense_bill_uuid=bill_uuid,
                    confirmed_owner_apartments=payload.confirmed_owner_apartments,
                    actual_total_amount=actual_total,
                    settlement_date=payload.purchase_date, receivable_due_date=payload.due_date,
                    notes=payload.notes, idempotency_key=idem, ip_address=ip,
                )
                plan, refreshed = settled.plan, service.get_advance_request(actor, request_uuid=advance_uuid, ip_address=ip)
            else:
                plan = service.preview_settlement(
                    actor, request_uuid=advance_uuid, expense_bill_uuid=bill_uuid,
                    confirmed_owner_apartments=payload.confirmed_owner_apartments,
                    actual_total_amount=actual_total,
                    settlement_date=payload.purchase_date, ip_address=ip,
                )
                refreshed = current
    except (SiloAccessDeniedError, AdvanceError, ExpenseError, OilError, EngineError, CountryPackError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return AdvancePurchaseOut(
        purchase_kind=payload.purchase_kind, oil_purchase_uuid=oil_uuid, expense_bill_uuid=bill_uuid,
        actual_total_amount=actual_total, currency=req.currency,
        preview=settlement_plan_to_out(plan, req.public_uuid, maps),
        advance=advance_view_to_out(refreshed, building_repo=building_repo, ledger_repo=ledger_repo, maps=maps),
    )


@router.post("/advances/{advance_uuid}/settle/preview", response_model=AdvanceSettlementPreviewOut)
def preview_advance_settlement(
    request: Request,
    advance_uuid: str,
    payload: AdvanceSettlePayload,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    service: Annotated[AdvanceService, Depends(_get_advance_service)],
) -> AdvanceSettlementPreviewOut:
    """Read-only preview of per-payer settlement credits and remaining receivables."""
    try:
        current = service.get_advance_request(actor, request_uuid=advance_uuid, ip_address=_client_ip(request))
        plan = service.preview_settlement(
            actor, request_uuid=advance_uuid, expense_bill_uuid=payload.expense_bill_uuid,
            oil_purchase_uuid=payload.oil_purchase_uuid, actual_total_amount=payload.actual_total_amount,
            actual_shares_by_apartment=payload.actual_shares_by_apartment,
            settlement_date=payload.settlement_date, fallback_closed_to_owner=payload.fallback_closed_to_owner,
            confirmed_owner_apartments=payload.confirmed_owner_apartments,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, AdvanceError, EngineError) as exc:
        raise _handle_expense_error(exc) from exc
    bld = building_repo.get_building_by_id(current.request.building_id, organization_id=current.request.organization_id)
    assert bld is not None
    return settlement_plan_to_out(plan, current.request.public_uuid, build_advance_party_maps(building_repo, bld))


@router.post("/advances/{advance_uuid}/settle", response_model=AdvanceSettlementViewOut)
def settle_advance_request(
    request: Request,
    advance_uuid: str,
    payload: AdvanceSettlePayload,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    service: Annotated[AdvanceService, Depends(_get_advance_service)],
    idempotency_key_header: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> AdvanceSettlementViewOut:
    """Execute immutable single settlement of an issued advance request."""
    try:
        res: AdvanceSettlementView = service.settle(
            actor, request_uuid=advance_uuid, expense_bill_uuid=payload.expense_bill_uuid,
            oil_purchase_uuid=payload.oil_purchase_uuid, actual_total_amount=payload.actual_total_amount,
            actual_shares_by_apartment=payload.actual_shares_by_apartment,
            settlement_date=payload.settlement_date, receivable_due_date=payload.receivable_due_date,
            fallback_closed_to_owner=payload.fallback_closed_to_owner, notes=payload.notes,
            confirmed_owner_apartments=payload.confirmed_owner_apartments,
            idempotency_key=payload.idempotency_key or idempotency_key_header, ip_address=_client_ip(request),
        )
        updated = service.get_advance_request(actor, request_uuid=advance_uuid, ip_address=_client_ip(request))
    except (SiloAccessDeniedError, AdvanceError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    bld = building_repo.get_building_by_id(updated.request.building_id, organization_id=updated.request.organization_id)
    assert bld is not None
    maps = build_advance_party_maps(building_repo, bld)
    return AdvanceSettlementViewOut(
        settlement_uuid=res.settlement.public_uuid,
        advance=advance_view_to_out(updated, building_repo=building_repo, ledger_repo=ledger_repo, maps=maps),
        preview=settlement_plan_to_out(res.plan, updated.request.public_uuid, maps),
        created_credit_source_uuids=[c.public_uuid for c in res.created_credit_sources],
        created_expense_allocation_uuids=[a.public_uuid for a in res.created_expense_allocations],
    )


@router.post("/advances/{advance_uuid}/cancel", response_model=AdvanceCancellationOut)
def cancel_advance_request(
    request: Request,
    advance_uuid: str,
    payload: AdvanceCancelPayload,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    service: Annotated[AdvanceService, Depends(_get_advance_service)],
) -> AdvanceCancellationOut:
    """Cancel a ``draft`` or ``issued`` advance request and release collected funds to free credit."""
    try:
        cancelled = service.cancel(
            actor, request_uuid=advance_uuid, reason=payload.reason,
            cancel_date=payload.cancel_date or payload.cancellation_date, ip_address=_client_ip(request),
        )
        updated = service.get_advance_request(actor, request_uuid=advance_uuid, ip_address=_client_ip(request))
    except (SiloAccessDeniedError, AdvanceError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    zero = quantize_money(Decimal("0"), currency=updated.request.currency)
    released_total = quantize_money(
        sum((c.original_amount for c in cancelled.released_credit_sources), zero), currency=updated.request.currency
    )
    return AdvanceCancellationOut(
        advance=advance_view_to_out(updated, building_repo=building_repo, ledger_repo=ledger_repo),
        released_credit_source_uuids=[c.public_uuid for c in cancelled.released_credit_sources],
        total_released_credit=released_total,
    )
