"""FastAPI v2 Bill Connectors & Utility Supply Accounts sub-router (``/api/v2/ingestion/*``).

All routes are synchronous ``def`` endpoints executed in FastAPI's threadpool,
enforcing 3-Silo RBAC + Zero Enumeration (HTTP 404) and returning only
``public_uuid`` identifiers and ``masked_config`` projections.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.iam.dependencies import (
    get_building_repository,
    get_current_actor,
    get_iam_repository,
    get_silo_policy_engine,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.plugins.bill_connectors import BillConnectorRegistry
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.ingestion_interfaces import IngestionRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.routers._ingestion_deps import (
    get_connector_registry,
    get_ingestion_repository,
    get_supply_account_service,
)
from app.routers._ingestion_helpers import authorize_ingestion_scope, resolve_upload_target_params
from app.routers._supply_accounts_helpers import (
    authorize_supply_account_for_mutation,
    list_authorized_supply_accounts,
    resolve_connectors_for_actor,
    resolve_notify_user_id_or_404,
    resolve_scope_filter_param,
    supply_account_http_exception,
    supply_account_view_to_out,
    sync_result_to_response,
)
from app.schemas.ingestion import (
    ConnectorsListResponse,
    SupplyAccountCreateRequest,
    SupplyAccountDeleteResponse,
    SupplyAccountListResponse,
    SupplyAccountOut,
    SupplyAccountSyncResponse,
    SupplyAccountUpdateRequest,
)
from app.services.supply_account_service import SupplyAccountError, SupplyAccountService

supply_accounts_router = APIRouter()


def _client_ip(request: Request) -> str | None:
    if request.client is not None and request.client.host:
        return request.client.host
    return None


def _not_found_404() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


@supply_accounts_router.get("/connectors", response_model=ConnectorsListResponse)
def list_bill_connectors(
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    connector_registry: Annotated[BillConnectorRegistry, Depends(get_connector_registry)],
    building_id: str | None = Query(default=None),
    building_uuid: str | None = Query(default=None),
    country_code: str | None = Query(default=None),
) -> ConnectorsListResponse:
    """List country-compatible bill connector plugins (optionally filtered by ``building_id``)."""
    building_ref = resolve_scope_filter_param(
        building_id,
        building_uuid,
        primary_name="building_id",
        alias_name="building_uuid",
    )
    try:
        resolved_country, items, via_break_glass = resolve_connectors_for_actor(
            actor=actor,
            building_ref=building_ref,
            country_code=country_code,
            iam_repo=iam_repo,
            building_repo=building_repo,
            policy_engine=policy_engine,
            connector_registry=connector_registry,
            ip_address=_client_ip(request),
        )
    except SiloAccessDeniedError as exc:
        db.rollback()
        raise _not_found_404() from exc

    if via_break_glass:
        db.commit()

    return ConnectorsListResponse(
        country_code=resolved_country,
        items=items,
        total_count=len(items),
    )


@supply_accounts_router.get("/supply-accounts", response_model=SupplyAccountListResponse)
def list_supply_accounts(
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    service: Annotated[SupplyAccountService, Depends(get_supply_account_service)],
    building_id: str | None = Query(default=None),
    building_uuid: str | None = Query(default=None),
    apartment_id: str | None = Query(default=None),
    apartment_uuid: str | None = Query(default=None),
    provider_code: str | None = Query(default=None),
    polling_enabled: bool | None = Query(default=None),
) -> SupplyAccountListResponse:
    """List Silo-scoped utility supply accounts with masked configurations only."""
    building_ref = resolve_scope_filter_param(
        building_id,
        building_uuid,
        primary_name="building_id",
        alias_name="building_uuid",
    )
    apartment_ref = resolve_scope_filter_param(
        apartment_id,
        apartment_uuid,
        primary_name="apartment_id",
        alias_name="apartment_uuid",
    )
    try:
        org_id, views, via_break_glass = list_authorized_supply_accounts(
            actor=actor,
            building_ref=building_ref,
            apartment_ref=apartment_ref,
            provider_code=provider_code,
            polling_enabled=polling_enabled,
            iam_repo=iam_repo,
            building_repo=building_repo,
            policy_engine=policy_engine,
            service=service,
            ip_address=_client_ip(request),
        )
    except SiloAccessDeniedError as exc:
        db.rollback()
        raise _not_found_404() from exc
    except SupplyAccountError as exc:
        db.rollback()
        raise supply_account_http_exception(exc) from exc

    if via_break_glass:
        db.commit()

    bld_cache: dict[int, Any] = {}
    apt_cache: dict[int, Any] = {}
    user_cache: dict[int, Any] = {}
    items = [
        supply_account_view_to_out(
            view,
            org_id=org_id,
            building_repo=building_repo,
            iam_repo=iam_repo,
            bld_cache=bld_cache,
            apt_cache=apt_cache,
            user_cache=user_cache,
        )
        for view in views
    ]
    return SupplyAccountListResponse(items=items, total_count=len(items))


@supply_accounts_router.post(
    "/supply-accounts",
    response_model=SupplyAccountOut,
    status_code=status.HTTP_201_CREATED,
)
def create_supply_account(
    payload: SupplyAccountCreateRequest,
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    service: Annotated[SupplyAccountService, Depends(get_supply_account_service)],
) -> SupplyAccountOut:
    """Create and encrypt a Silo-scoped utility supply account (returns ``masked_config`` only)."""
    resolved_scope_type, resolved_scope_uuid = resolve_upload_target_params(
        scope_type=payload.scope_type,
        scope_uuid=payload.scope_uuid,
        building_uuid=payload.building_uuid,
        apartment_uuid=payload.apartment_uuid,
    )
    ip_address = _client_ip(request)
    try:
        ctx = authorize_ingestion_scope(
            actor=actor,
            scope_type=resolved_scope_type,
            scope_uuid=resolved_scope_uuid,
            iam_repo=iam_repo,
            building_repo=building_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        assert ctx.org.id is not None and ctx.scope_type is not None and ctx.scope_id is not None
        notify_user_id = resolve_notify_user_id_or_404(payload.notify_user_uuid, iam_repo=iam_repo)
        view = service.create_supply_account(
            organization_id=ctx.org.id,
            scope_type=ctx.scope_type,
            scope_id=ctx.scope_id,
            provider_code=payload.provider_code,
            config=payload.config,
            supply_category=payload.supply_category,
            polling_enabled=payload.polling_enabled,
            polling_interval_hours=payload.polling_interval_hours,
            notify_target_role=payload.notify_target_role,
            notify_user_id=notify_user_id,
            actor_user_id=ctx.actor_user_id,
            ip_address=ip_address,
        )
    except SiloAccessDeniedError as exc:
        db.rollback()
        raise _not_found_404() from exc
    except SupplyAccountError as exc:
        db.rollback()
        raise supply_account_http_exception(exc) from exc
    except Exception:
        db.rollback()
        raise

    db.commit()
    return supply_account_view_to_out(
        view,
        org_id=ctx.org.id,
        building_repo=building_repo,
        iam_repo=iam_repo,
    )


@supply_accounts_router.patch("/supply-accounts/{account_uuid}", response_model=SupplyAccountOut)
def update_supply_account(
    account_uuid: str,
    payload: SupplyAccountUpdateRequest,
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ingestion_repo: Annotated[IngestionRepositoryPort, Depends(get_ingestion_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    service: Annotated[SupplyAccountService, Depends(get_supply_account_service)],
) -> SupplyAccountOut:
    """Update supply account settings or rotate encrypted credentials (returns ``masked_config`` only)."""
    ip_address = _client_ip(request)
    try:
        ctx, account = authorize_supply_account_for_mutation(
            actor=actor,
            account_uuid=account_uuid,
            iam_repo=iam_repo,
            building_repo=building_repo,
            ingestion_repo=ingestion_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        assert ctx.org.id is not None
        fields_set = payload.model_fields_set
        optional_kwargs: dict[str, Any] = {}
        if "notify_target_role" in fields_set:
            optional_kwargs["notify_target_role"] = payload.notify_target_role
        if "notify_user_uuid" in fields_set:
            optional_kwargs["notify_user_id"] = resolve_notify_user_id_or_404(
                payload.notify_user_uuid, iam_repo=iam_repo
            )
        view = service.update_supply_account(
            organization_id=ctx.org.id,
            account_uuid=account.public_uuid,
            config=payload.config,
            supply_category=payload.supply_category,
            polling_enabled=payload.polling_enabled,
            polling_interval_hours=payload.polling_interval_hours,
            actor_user_id=ctx.actor_user_id,
            ip_address=ip_address,
            **optional_kwargs,
        )
    except SiloAccessDeniedError as exc:
        db.rollback()
        raise _not_found_404() from exc
    except SupplyAccountError as exc:
        db.rollback()
        raise supply_account_http_exception(exc) from exc
    except Exception:
        db.rollback()
        raise

    db.commit()
    return supply_account_view_to_out(
        view,
        org_id=ctx.org.id,
        building_repo=building_repo,
        iam_repo=iam_repo,
    )


@supply_accounts_router.delete("/supply-accounts/{account_uuid}", response_model=SupplyAccountDeleteResponse)
def delete_supply_account(
    account_uuid: str,
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ingestion_repo: Annotated[IngestionRepositoryPort, Depends(get_ingestion_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    service: Annotated[SupplyAccountService, Depends(get_supply_account_service)],
) -> SupplyAccountDeleteResponse:
    """Delete a Silo-authorized supply account and append an immutable audit entry."""
    ip_address = _client_ip(request)
    try:
        ctx, account = authorize_supply_account_for_mutation(
            actor=actor,
            account_uuid=account_uuid,
            iam_repo=iam_repo,
            building_repo=building_repo,
            ingestion_repo=ingestion_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        assert ctx.org.id is not None
        service.delete_supply_account(
            organization_id=ctx.org.id,
            account_uuid=account.public_uuid,
            actor_user_id=ctx.actor_user_id,
            ip_address=ip_address,
        )
    except SiloAccessDeniedError as exc:
        db.rollback()
        raise _not_found_404() from exc
    except SupplyAccountError as exc:
        db.rollback()
        raise supply_account_http_exception(exc) from exc
    except Exception:
        db.rollback()
        raise

    db.commit()
    return SupplyAccountDeleteResponse(account_uuid=account.public_uuid, deleted=True)


@supply_accounts_router.post("/supply-accounts/{account_uuid}/sync", response_model=SupplyAccountSyncResponse)
def sync_supply_account(
    account_uuid: str,
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ingestion_repo: Annotated[IngestionRepositoryPort, Depends(get_ingestion_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    service: Annotated[SupplyAccountService, Depends(get_supply_account_service)],
) -> SupplyAccountSyncResponse:
    """Manually trigger connector polling for a supply account (15m cooldown -> HTTP 429)."""
    ip_address = _client_ip(request)
    try:
        ctx, account = authorize_supply_account_for_mutation(
            actor=actor,
            account_uuid=account_uuid,
            iam_repo=iam_repo,
            building_repo=building_repo,
            ingestion_repo=ingestion_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        assert ctx.org.id is not None
        result = service.sync_supply_account(
            organization_id=ctx.org.id,
            account_uuid=account.public_uuid,
            manual=True,
            actor_user_id=ctx.actor_user_id,
            ip_address=ip_address,
        )
    except SiloAccessDeniedError as exc:
        db.rollback()
        raise _not_found_404() from exc
    except SupplyAccountError as exc:
        db.rollback()
        raise supply_account_http_exception(exc) from exc
    except Exception:
        db.rollback()
        raise

    db.commit()
    return sync_result_to_response(
        result,
        org_id=ctx.org.id,
        building_repo=building_repo,
        iam_repo=iam_repo,
    )


@supply_accounts_router.post("/supply-accounts/{account_uuid}/unpause", response_model=SupplyAccountOut)
def unpause_supply_account(
    account_uuid: str,
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ingestion_repo: Annotated[IngestionRepositoryPort, Depends(get_ingestion_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    service: Annotated[SupplyAccountService, Depends(get_supply_account_service)],
) -> SupplyAccountOut:
    """Re-enable a paused/blocked supply account, resetting failures to zero."""
    ip_address = _client_ip(request)
    try:
        ctx, account = authorize_supply_account_for_mutation(
            actor=actor,
            account_uuid=account_uuid,
            iam_repo=iam_repo,
            building_repo=building_repo,
            ingestion_repo=ingestion_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        assert ctx.org.id is not None
        view = service.unpause_supply_account(
            organization_id=ctx.org.id,
            account_uuid=account.public_uuid,
            actor_user_id=ctx.actor_user_id,
            ip_address=ip_address,
        )
    except SiloAccessDeniedError as exc:
        db.rollback()
        raise _not_found_404() from exc
    except SupplyAccountError as exc:
        db.rollback()
        raise supply_account_http_exception(exc) from exc
    except Exception:
        db.rollback()
        raise

    db.commit()
    return supply_account_view_to_out(
        view,
        org_id=ctx.org.id,
        building_repo=building_repo,
        iam_repo=iam_repo,
    )


__all__ = ["supply_accounts_router"]
