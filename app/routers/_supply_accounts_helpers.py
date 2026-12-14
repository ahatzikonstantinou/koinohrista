"""Silo authorization, exception mapping, and UUID mappers for Bill Connectors & Supply Accounts."""

from __future__ import annotations

import re
from typing import Any

from fastapi import HTTPException, status

from app.domain.building import ApartmentRecord, BuildingRecord
from app.domain.iam import IamUserRecord
from app.domain.ingestion import UtilitySupplyAccountRecord
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import DataSilo, PolicyTarget, SiloPolicyEngine
from app.plugins.bill_connectors import BaseBillConnector, BillConnectorRegistry
from app.presenters._helpers import normalize_utc_datetime
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.ingestion_interfaces import IngestionRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.routers._ingestion_helpers import (
    AuthorizedIngestionContext,
    _evaluate_write_silo,
    _require_allowed_actor,
    _try_evaluate_write,
    job_to_out,
    normalize_uuid_or_404,
)
from app.schemas.ingestion import (
    ConnectorOut,
    SupplyAccountOut,
    SupplyAccountSyncResponse,
)
from app.services.supply_account_service import (
    SupplyAccountCooldownError,
    SupplyAccountCryptoError,
    SupplyAccountError,
    SupplyAccountService,
    SupplyAccountSyncResult,
    SupplyAccountView,
)

_COUNTRY_CODE_RE = re.compile(r"^[A-Za-z]{2,4}$")


def supply_account_http_exception(exc: SupplyAccountError) -> HTTPException:
    """Map a ``SupplyAccountError`` to an HTTPException (preserving 429 Retry-After)."""
    if isinstance(exc, SupplyAccountCooldownError):
        return HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        )
    if isinstance(exc, SupplyAccountCryptoError):
        return HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Supply account encryption configuration error.",
        )
    return HTTPException(status_code=exc.http_status, detail=str(exc))


def resolve_scope_filter_param(
    primary: str | None,
    alias: str | None,
    *,
    primary_name: str,
    alias_name: str,
) -> str | None:
    """Normalize paired filter query parameters (e.g. ``building_id`` / ``building_uuid``)."""
    clean_primary = primary.strip() if isinstance(primary, str) and primary.strip() else None
    clean_alias = alias.strip() if isinstance(alias, str) and alias.strip() else None
    if clean_primary and clean_alias and clean_primary != clean_alias:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"{primary_name} and {alias_name} do not match.",
        )
    return clean_primary or clean_alias


def resolve_notify_user_id_or_404(
    notify_user_uuid: str | None,
    *,
    iam_repo: IAMRepositoryPort,
) -> int | None:
    """Resolve an optional ``notify_user_uuid`` to an active internal user ID or raise 404."""
    if notify_user_uuid is None or not notify_user_uuid.strip():
        return None
    norm_uuid = normalize_uuid_or_404(notify_user_uuid)
    user = iam_repo.get_user_by_uuid(norm_uuid)
    if user is None or user.id is None or not user.is_active:
        raise SiloAccessDeniedError("Target not found.")
    return user.id


def _ensure_writable_org_admin(*, org_id: int, user: IamUserRecord | None, iam_repo: IAMRepositoryPort) -> None:
    if user is None or user.id is None:
        raise SiloAccessDeniedError("Target not found.")
    now = normalize_utc_datetime(None)
    org_roles = [
        r
        for r in iam_repo.list_active_user_roles(user.id, organization_id=org_id, as_of=now)
        if r.role == "org_admin" and r.scope_type == "organization"
    ]
    if not org_roles or all(r.is_read_only for r in org_roles):
        raise SiloAccessDeniedError("Target not found.")


def _collect_writable_scopes_for_building(
    *,
    actor: ActorContext,
    org: Any,
    user: IamUserRecord | None,
    normalized_role: str,
    building: BuildingRecord,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    policy_engine: SiloPolicyEngine,
    ip_address: str | None,
) -> tuple[bool, set[int], bool]:
    assert org.id is not None and building.id is not None
    via_break_glass = False

    bld_dec = _try_evaluate_write(
        actor=actor,
        org=org,
        user=user,
        normalized_role=normalized_role,
        silo=DataSilo.BUILDING_SILO,
        target=PolicyTarget(building_uuid=building.public_uuid),
        iam_repo=iam_repo,
        policy_engine=policy_engine,
        ip_address=ip_address,
    )
    has_bld_write = bld_dec is not None
    if bld_dec is not None:
        via_break_glass = via_break_glass or bld_dec.via_break_glass

    writable_apt_ids: set[int] = set()
    if normalized_role in {"unit_owner", "co_owner", "property_manager", "org_admin", "emergency_delegate"}:
        for apt in building_repo.list_apartments_for_building(
            building.id, organization_id=org.id, active_only=True
        ):
            if apt.id is None:
                continue
            apt_dec = _try_evaluate_write(
                actor=actor,
                org=org,
                user=user,
                normalized_role=normalized_role,
                silo=DataSilo.OWNERSHIP_SILO,
                target=PolicyTarget(building_uuid=building.public_uuid, apartment_uuid=apt.public_uuid),
                iam_repo=iam_repo,
                policy_engine=policy_engine,
                ip_address=ip_address,
            )
            if apt_dec is not None:
                writable_apt_ids.add(apt.id)
                via_break_glass = via_break_glass or apt_dec.via_break_glass

    return has_bld_write, writable_apt_ids, via_break_glass


def connector_to_out(connector: BaseBillConnector) -> ConnectorOut:
    """Serialize a ``BaseBillConnector`` plugin into ``ConnectorOut``."""
    raw_fields = getattr(connector, "config_fields", ())
    return ConnectorOut(
        provider_code=connector.provider_code,
        supported_countries=list(connector.supported_countries),
        default_supply_category=connector.default_supply_category,
        source_type=connector.source_type,
        config_fields=[str(item) for item in raw_fields],
    )


def resolve_connectors_for_actor(
    *,
    actor: ActorContext,
    building_ref: str | None,
    country_code: str | None,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    policy_engine: SiloPolicyEngine,
    connector_registry: BillConnectorRegistry,
    ip_address: str | None = None,
) -> tuple[str | None, list[ConnectorOut], bool]:
    """Authorize caller and list country-compatible bill connectors."""
    org, user, normalized_role = _require_allowed_actor(actor=actor, iam_repo=iam_repo)
    assert org.id is not None
    via_break_glass = False

    explicit_country: str | None = None
    if country_code is not None and country_code.strip():
        cleaned_cc = country_code.strip().upper()
        if not _COUNTRY_CODE_RE.match(cleaned_cc):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="country_code must be a 2-4 letter ISO country code.",
            )
        explicit_country = cleaned_cc

    if building_ref is not None:
        norm_bld_uuid = normalize_uuid_or_404(building_ref)
        building = building_repo.get_building_by_uuid(norm_bld_uuid, organization_id=org.id)
        if building is None or building.id is None or not building.is_active:
            raise SiloAccessDeniedError("Target not found.")
        has_bld_write, writable_apt_ids, via_break_glass = _collect_writable_scopes_for_building(
            actor=actor,
            org=org,
            user=user,
            normalized_role=normalized_role,
            building=building,
            iam_repo=iam_repo,
            building_repo=building_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        if not has_bld_write and not writable_apt_ids:
            raise SiloAccessDeniedError("Target not found.")
        if explicit_country is not None and explicit_country != building.country_code.strip().upper():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="country_code does not match target building country.",
            )
        eff_country = building.country_code.strip().upper()
        connectors = connector_registry.list_for_country(eff_country)
        return eff_country, [connector_to_out(c) for c in connectors], via_break_glass

    # No building specified -> ensure actor actually holds at least one writable ingestion capability
    if normalized_role == "org_admin":
        _ensure_writable_org_admin(org_id=org.id, user=user, iam_repo=iam_repo)
    else:
        has_any_write = False
        for bld in building_repo.list_buildings(organization_id=org.id, active_only=True):
            if bld.id is None:
                continue
            has_bld, apt_ids, bg = _collect_writable_scopes_for_building(
                actor=actor,
                org=org,
                user=user,
                normalized_role=normalized_role,
                building=bld,
                iam_repo=iam_repo,
                building_repo=building_repo,
                policy_engine=policy_engine,
                ip_address=ip_address,
            )
            via_break_glass = via_break_glass or bg
            if has_bld or apt_ids:
                has_any_write = True
                break
        if not has_any_write:
            raise SiloAccessDeniedError("Target not found.")

    connectors = (
        connector_registry.list_for_country(explicit_country)
        if explicit_country is not None
        else connector_registry.list_all()
    )
    return explicit_country, [connector_to_out(c) for c in connectors], via_break_glass


def authorize_supply_account_for_mutation(
    *,
    actor: ActorContext,
    account_uuid: str,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    ingestion_repo: IngestionRepositoryPort,
    policy_engine: SiloPolicyEngine,
    ip_address: str | None = None,
) -> tuple[AuthorizedIngestionContext, UtilitySupplyAccountRecord]:
    """Load a supply account by UUID in the actor's org and enforce 3-Silo write access."""
    org, user, normalized_role = _require_allowed_actor(actor=actor, iam_repo=iam_repo)
    assert org.id is not None
    norm_acc_uuid = normalize_uuid_or_404(account_uuid)

    account = ingestion_repo.get_supply_account_by_uuid(norm_acc_uuid, organization_id=org.id)
    if account is None:
        raise SiloAccessDeniedError("Target not found.")

    if account.scope_type == "building":
        building = building_repo.get_building_by_id(account.scope_id, organization_id=org.id)
        if building is None or building.id is None or not building.is_active:
            raise SiloAccessDeniedError("Target not found.")
        decision = _evaluate_write_silo(
            actor=actor,
            org=org,
            user=user,
            normalized_role=normalized_role,
            silo=DataSilo.BUILDING_SILO,
            target=PolicyTarget(building_uuid=building.public_uuid),
            iam_repo=iam_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        return (
            AuthorizedIngestionContext(
                org=org,
                user=user,
                decision=decision,
                actor_user_id=user.id if user is not None else None,
                scope_type="building",
                scope_id=building.id,
                scope_uuid=building.public_uuid,
                country_code=building.country_code,
            ),
            account,
        )

    apt = building_repo.get_apartment_by_id(account.scope_id, organization_id=org.id)
    if apt is None or apt.id is None or not apt.is_active:
        raise SiloAccessDeniedError("Target not found.")
    building = building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
    if building is None or building.id is None or not building.is_active:
        raise SiloAccessDeniedError("Target not found.")
    decision = _evaluate_write_silo(
        actor=actor,
        org=org,
        user=user,
        normalized_role=normalized_role,
        silo=DataSilo.OWNERSHIP_SILO,
        target=PolicyTarget(building_uuid=building.public_uuid, apartment_uuid=apt.public_uuid),
        iam_repo=iam_repo,
        policy_engine=policy_engine,
        ip_address=ip_address,
    )
    return (
        AuthorizedIngestionContext(
            org=org,
            user=user,
            decision=decision,
            actor_user_id=user.id if user is not None else None,
            scope_type="apartment",
            scope_id=apt.id,
            scope_uuid=apt.public_uuid,
            country_code=building.country_code,
        ),
        account,
    )


def list_authorized_supply_accounts(
    *,
    actor: ActorContext,
    building_ref: str | None,
    apartment_ref: str | None,
    provider_code: str | None,
    polling_enabled: bool | None,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    policy_engine: SiloPolicyEngine,
    service: SupplyAccountService,
    ip_address: str | None = None,
) -> tuple[int, list[SupplyAccountView], bool]:
    """List Silo-authorized utility supply accounts for the current actor."""
    org, user, normalized_role = _require_allowed_actor(actor=actor, iam_repo=iam_repo)
    assert org.id is not None
    via_break_glass = False

    if apartment_ref is not None:
        norm_apt_uuid = normalize_uuid_or_404(apartment_ref)
        apt = building_repo.get_apartment_by_uuid(norm_apt_uuid, organization_id=org.id)
        if apt is None or apt.id is None or not apt.is_active:
            raise SiloAccessDeniedError("Target not found.")
        building = building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
        if building is None or building.id is None or not building.is_active:
            raise SiloAccessDeniedError("Target not found.")
        if building_ref is not None and normalize_uuid_or_404(building_ref) != building.public_uuid:
            raise SiloAccessDeniedError("Target not found.")
        dec = _evaluate_write_silo(
            actor=actor,
            org=org,
            user=user,
            normalized_role=normalized_role,
            silo=DataSilo.OWNERSHIP_SILO,
            target=PolicyTarget(building_uuid=building.public_uuid, apartment_uuid=apt.public_uuid),
            iam_repo=iam_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        views = service.list_supply_accounts(
            organization_id=org.id,
            scope_type="apartment",
            scope_id=apt.id,
            provider_code=provider_code,
            polling_enabled=polling_enabled,
        )
        return org.id, views, dec.via_break_glass

    if building_ref is not None:
        norm_bld_uuid = normalize_uuid_or_404(building_ref)
        building = building_repo.get_building_by_uuid(norm_bld_uuid, organization_id=org.id)
        if building is None or building.id is None or not building.is_active:
            raise SiloAccessDeniedError("Target not found.")
        has_bld_write, writable_apt_ids, via_break_glass = _collect_writable_scopes_for_building(
            actor=actor,
            org=org,
            user=user,
            normalized_role=normalized_role,
            building=building,
            iam_repo=iam_repo,
            building_repo=building_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        if not has_bld_write and not writable_apt_ids:
            raise SiloAccessDeniedError("Target not found.")

        all_views = service.list_supply_accounts(
            organization_id=org.id,
            provider_code=provider_code,
            polling_enabled=polling_enabled,
        )
        filtered = [
            v
            for v in all_views
            if (has_bld_write and v.account.scope_type == "building" and v.account.scope_id == building.id)
            or (v.account.scope_type == "apartment" and v.account.scope_id in writable_apt_ids)
        ]
        return org.id, filtered, via_break_glass

    if normalized_role == "org_admin":
        _ensure_writable_org_admin(org_id=org.id, user=user, iam_repo=iam_repo)

    writable_bld_ids: set[int] = set()
    writable_apt_ids: set[int] = set()
    for bld in building_repo.list_buildings(organization_id=org.id, active_only=True):
        if bld.id is None:
            continue
        has_bld, apt_ids, bg = _collect_writable_scopes_for_building(
            actor=actor,
            org=org,
            user=user,
            normalized_role=normalized_role,
            building=bld,
            iam_repo=iam_repo,
            building_repo=building_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        via_break_glass = via_break_glass or bg
        if has_bld:
            writable_bld_ids.add(bld.id)
        writable_apt_ids.update(apt_ids)

    if not writable_bld_ids and not writable_apt_ids:
        if normalized_role == "org_admin":
            return org.id, [], via_break_glass
        raise SiloAccessDeniedError("Target not found.")

    all_views = service.list_supply_accounts(
        organization_id=org.id,
        provider_code=provider_code,
        polling_enabled=polling_enabled,
    )
    filtered = [
        v
        for v in all_views
        if (v.account.scope_type == "building" and v.account.scope_id in writable_bld_ids)
        or (v.account.scope_type == "apartment" and v.account.scope_id in writable_apt_ids)
    ]
    return org.id, filtered, via_break_glass


def supply_account_view_to_out(
    view: SupplyAccountView,
    *,
    org_id: int,
    building_repo: BuildingRepositoryPort,
    iam_repo: IAMRepositoryPort,
    bld_cache: dict[int, BuildingRecord | None] | None = None,
    apt_cache: dict[int, ApartmentRecord | None] | None = None,
    user_cache: dict[int, IamUserRecord | None] | None = None,
) -> SupplyAccountOut:
    """Serialize ``SupplyAccountView`` using public UUIDs and masked credentials only."""
    b_cache = bld_cache if bld_cache is not None else {}
    a_cache = apt_cache if apt_cache is not None else {}
    u_cache = user_cache if user_cache is not None else {}

    acc = view.account
    scope_uuid: str | None = None
    scope_label: str | None = None
    if acc.scope_type == "building":
        if acc.scope_id not in b_cache:
            b_cache[acc.scope_id] = building_repo.get_building_by_id(acc.scope_id, organization_id=org_id)
        bld = b_cache[acc.scope_id]
        if bld is not None:
            scope_uuid = bld.public_uuid
            scope_label = bld.name
    else:
        if acc.scope_id not in a_cache:
            a_cache[acc.scope_id] = building_repo.get_apartment_by_id(acc.scope_id, organization_id=org_id)
        apt = a_cache[acc.scope_id]
        if apt is not None:
            scope_uuid = apt.public_uuid
            scope_label = apt.name

    notify_user_uuid: str | None = None
    if acc.notify_user_id is not None:
        if acc.notify_user_id not in u_cache:
            u_cache[acc.notify_user_id] = iam_repo.get_user_by_id(acc.notify_user_id)
        n_user = u_cache[acc.notify_user_id]
        if n_user is not None:
            notify_user_uuid = n_user.public_uuid

    return SupplyAccountOut(
        account_uuid=acc.public_uuid,
        scope_type=acc.scope_type,  # type: ignore[arg-type]
        scope_uuid=scope_uuid,
        scope_label=scope_label,
        country_code=view.country_code,
        provider_code=acc.provider_code,
        supply_category=acc.supply_category,
        masked_config=dict(view.masked_config),
        polling_enabled=acc.polling_enabled,
        polling_interval_hours=acc.polling_interval_hours,
        last_checked_at=acc.last_checked_at,
        last_external_bill_id=acc.last_external_bill_id,
        last_status=acc.last_status,
        consecutive_failures=acc.consecutive_failures,
        is_paused=view.is_paused,
        notify_target_role=acc.notify_target_role,
        notify_user_uuid=notify_user_uuid,
        created_at=acc.created_at,
        updated_at=acc.updated_at,
    )


def sync_result_to_response(
    result: SupplyAccountSyncResult,
    *,
    org_id: int,
    building_repo: BuildingRepositoryPort,
    iam_repo: IAMRepositoryPort,
) -> SupplyAccountSyncResponse:
    """Serialize ``SupplyAccountSyncResult`` into ``SupplyAccountSyncResponse``."""
    bld_cache: dict[int, BuildingRecord | None] = {}
    apt_cache: dict[int, ApartmentRecord | None] = {}
    user_cache: dict[int, IamUserRecord | None] = {}

    account_out = supply_account_view_to_out(
        result.view,
        org_id=org_id,
        building_repo=building_repo,
        iam_repo=iam_repo,
        bld_cache=bld_cache,
        apt_cache=apt_cache,
        user_cache=user_cache,
    )
    jobs_out = [
        job_to_out(
            job,
            org_id=org_id,
            building_repo=building_repo,
            bld_cache=bld_cache,
            apt_cache=apt_cache,
        )
        for job in result.ingested_jobs
    ]
    return SupplyAccountSyncResponse(
        account=account_out,
        connector_status=result.connector_status,
        ingested_jobs=jobs_out,
        duplicate_count=result.duplicate_count,
        failed_attachment_count=result.failed_attachment_count,
        auto_paused=result.auto_paused,
        error_message=result.error_message,
    )


__all__ = [
    "authorize_supply_account_for_mutation",
    "connector_to_out",
    "list_authorized_supply_accounts",
    "resolve_connectors_for_actor",
    "resolve_notify_user_id_or_404",
    "resolve_scope_filter_param",
    "supply_account_http_exception",
    "supply_account_view_to_out",
    "sync_result_to_response",
]
