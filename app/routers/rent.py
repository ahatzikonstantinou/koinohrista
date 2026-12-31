"""Rent ledger card and billing scheduler API.

The router deliberately keeps authorization at the lease boundary.  Services
receive only an already resolved organization, lease and rental policy; no
route accepts internal database identifiers.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import math
import os
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.countries.registry import CountryRegistry
from app.database import SessionLocal, get_db
from app.engines._billing_rules import property_local_date, resolve_property_time_zone
from app.iam.dependencies import (
    get_building_repository,
    get_current_actor,
    get_iam_repository,
    get_rent_repository,
    get_silo_policy_engine,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.presenters._helpers import resolve_building_in_org, resolve_lease_scope, resolve_org_and_user
from app.presenters.rent_presenter import (
    RentPresenter, present_rent_backfill, present_rent_generation, present_rent_review,
)
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, FinanceLedgerRepositoryPort, LedgerRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort
from app.repositories.rent_repo import SQLAlchemyIndicatorRepository
from app.routers._ingestion_deps import get_ledger_repository
from app.routers._payments_credits_routes import get_finance_repository
from app.routers._payment_profile_routes import RENT_PROFILE_ROLES, router as payment_profile_router
from app.routers._rent_indicator_routes import router as indicator_router
from app.schemas.rent import (
    RentBillingLeaseRunOut,
    RentBillingRunOut,
    RentBillingRunRequest,
    RentBillingStatusOut,
    RentBillingStatusQuery,
    RentBackfillCommitOut,
    RentBackfillCommitRequest,
    RentBackfillPreviewOut,
    RentBackfillPreviewRequest,
    RentGenerateRequest,
    RentGenerateOut,
    RentHistoryOut,
    RentReviewDecisionRequest,
    RentReviewOut,
    RentReviewsOut,
    RentTabOverviewOut,
    RentTabProfileDestinationOut,
    RentWindow,
)
from app.scheduler import DEFAULT_RENT_BILLING_BATCH_SIZE, run_scheduled_rent_billing
from app.services.rent_billing_service import RentBillingService, RentBillingNotFoundError
from app.services._lease_rules import LeaseConflictError, LeaseValidationError
from app.services.rent_backfill_service import RentBackfillService, RentBackfillTarget
from app.services.rent_review_service import RentReviewEvidence, RentReviewService
from app.engines._common import EngineValidationError

router = APIRouter(prefix="/api/v2", tags=["rent-v2"])
router.include_router(indicator_router)
router.include_router(payment_profile_router)


def _review_service(
    db: Annotated[Session, Depends(get_db)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
) -> RentReviewService:
    return RentReviewService(
        rent_repo=rent_repo, indicator_repo=SQLAlchemyIndicatorRepository(db),
        building_repo=building_repo, iam_repo=iam_repo,
    )


@router.get("/leases/{lease_uuid}/rent-reviews", response_model=RentReviewsOut)
def list_rent_reviews(
    lease_uuid: str,
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[RentReviewService, Depends(_review_service)],
) -> RentReviewsOut:
    reviews, can_decide = service.list_reviews(
        actor, lease_uuid, ip_address=request.client.host if request.client else None,
    )
    return RentReviewsOut(
        lease_uuid=lease_uuid,
        reviews=tuple(present_rent_review(review, can_decide=can_decide) for review in reviews),
    )


@router.post("/leases/{lease_uuid}/rent-reviews/{review_uuid}/decision", response_model=RentReviewOut)
def decide_rent_review(
    lease_uuid: str,
    review_uuid: str,
    payload: RentReviewDecisionRequest,
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[RentReviewService, Depends(_review_service)],
) -> RentReviewOut:
    evidence = RentReviewEvidence(**payload.evidence.model_dump()) if payload.evidence else None
    try:
        review = service.decide(
            actor, lease_uuid, review_uuid, decision=payload.decision,
            effective_from=payload.effective_from, confirmed_version=payload.confirmed_version,
            evidence=evidence, reason=payload.reason, ip_address=request.client.host if request.client else None,
        )
        response = present_rent_review(review, can_decide=True)
        db.commit()
    except LeaseConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LeaseValidationError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if review.decision == "stale":
        raise HTTPException(status_code=409, detail="review_inputs_changed")
    return response


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


def _bad_request(exc: Exception) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _org_and_lease(
    actor: ActorContext,
    lease_uuid: str,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    policy: SiloPolicyEngine,
    *,
    mode: AccessMode = AccessMode.READ,
    silo: DataSilo = DataSilo.TENANCY_SILO,
) -> tuple[object, object]:
    org, user = resolve_org_and_user(iam_repo=iam_repo, actor=actor)
    lease = building_repo.get_lease_by_uuid(lease_uuid, organization_id=org.id)
    if lease is None or lease.id is None:
        raise SiloAccessDeniedError("Target not found.")
    policy.evaluate(
        actor, silo, PolicyTarget(lease_uuid=lease.public_uuid), mode,
    )
    return org, lease


def _effective_config(building_repo: BuildingRepositoryPort, rent_repo: RentRepositoryPort, lease, org_id: int):
    apartment = building_repo.get_apartment_by_id(lease.apartment_id, organization_id=org_id)
    building = apartment and building_repo.get_building_by_id(apartment.building_id, organization_id=org_id)
    if building is None:
        raise RentBillingNotFoundError("Lease property was not found")
    terms = rent_repo.list_rent_terms(org_id, lease_id=lease.id)
    category = terms[0].snapshot.get("contract_category", "residential") if terms else "residential"
    return CountryRegistry.resolve(
        building.country_code,
        subdivision=building.subdivision,
        locality=building.locality,
        contract_category=category,
        reference_date=property_local_date(
            datetime.now(timezone.utc), resolve_property_time_zone({"time_zone": building.time_zone})
        ),
    )


def _visible_payers(actor: ActorContext, user, building_repo: BuildingRepositoryPort, lease) -> set[int] | None:
    if actor.active_role not in {"tenant", "co_tenant"} and not actor.is_magic_link:
        return None
    user_id = user.id if user is not None else None
    return {p.id for p in building_repo.list_lease_payers(lease.id, organization_id=lease.organization_id, active_only=False)
            if p.id is not None and (user_id is None or p.user_id == user_id)}


@router.get("/buildings/{building_uuid}/rent-tab", response_model=RentTabOverviewOut)
def building_rent_tab_overview(
    building_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    policy: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    apartment_uuid: str | None = Query(default=None),
    window_start: date | None = Query(default=None),
    window_end: date | None = Query(default=None),
) -> RentTabOverviewOut:
    """Batch-load rent charges, totals, payable currencies, and reviews for all authorized leases in one building."""
    try:
        org, user = resolve_org_and_user(iam_repo=iam_repo, actor=actor)
        assert org.id is not None
        building = resolve_building_in_org(
            building_repo=building_repo, org_id=org.id, building_uuid=building_uuid,
        )
        now = datetime.now(timezone.utc)
        scope = resolve_lease_scope(
            actor=actor, org_id=org.id, building=building,
            building_repo=building_repo, policy_engine=policy, as_of=now,
        )

        apartments = {apt.id: apt for apt in scope.visible_apartments if apt.id is not None}
        if apartment_uuid is not None and apartment_uuid.strip():
            target_uuid = apartment_uuid.strip().lower()
            apartments = {apt_id: apt for apt_id, apt in apartments.items() if apt.public_uuid.lower() == target_uuid}
            if not apartments:
                raise SiloAccessDeniedError("Target not found.")

        leases = [lease for lease in scope.accessible_leases if lease.apartment_id in apartments]

        lease_ids = tuple(lease.id for lease in leases if lease.id is not None)
        reviews_by_lease: dict[int, list] = {}
        if lease_ids and hasattr(rent_repo, "list_review_proposals_by_lease_ids"):
            for proposal in rent_repo.list_review_proposals_by_lease_ids(
                organization_id=org.id, lease_ids=lease_ids,
            ):
                reviews_by_lease.setdefault(proposal.lease_id, []).append(proposal)

        can_decide_by_lease = {
            lease.id: lease.apartment_id in scope.writable_apartment_ids
            for lease in leases
            if lease.id is not None
        }
        profile_destinations: list[RentTabProfileDestinationOut] = []
        profile_roles = tuple(role for role in actor.active_roles if role in RENT_PROFILE_ROLES)
        if user is not None and profile_roles and not actor.is_magic_link and actor.active_role != "emergency_delegate":
            profile_actor = actor.model_copy(update={"active_roles": profile_roles})
            for apt_id, apt in apartments.items():
                if apt_id not in scope.writable_apartment_ids:
                    continue
                try:
                    decision = policy.evaluate(profile_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(
                        building_uuid=building.public_uuid, apartment_uuid=apt.public_uuid,
                    ), AccessMode.WRITE, as_of=now)
                except SiloAccessDeniedError:
                    continue
                for owner in building_repo.list_unit_owners_for_apartment(apt_id, organization_id=org.id):
                    if owner.is_active and (decision.effective_role == "org_admin" or owner.user_id == user.id):
                        profile_destinations.append(RentTabProfileDestinationOut(
                            owner_uuid=owner.public_uuid, owner_name=owner.owner_name, apartment_uuid=apt.public_uuid,
                        ))
        presenter = RentPresenter(rent_repo, building_repo)
        overview = presenter.overview(
            organization_id=org.id,
            leases=leases,
            apartments=apartments,
            reviews_by_lease=reviews_by_lease,
            can_decide_by_lease=can_decide_by_lease,
            as_of=now.date(),
            can_pay=not actor.is_magic_link,
            window=RentWindow(window_start=window_start, window_end=window_end),
        )
        return overview.model_copy(update={"profile_destinations": tuple(profile_destinations)})
    except (SiloAccessDeniedError, RentBillingNotFoundError):
        raise _not_found()
    except (ValueError, TypeError) as exc:
        raise _bad_request(exc) from exc


@router.get("/leases/{lease_uuid}/rent-charges", response_model=RentHistoryOut)
def rent_history(
    lease_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    policy: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    window_start: date | None = Query(default=None),
    window_end: date | None = Query(default=None),
) -> RentHistoryOut:
    try:
        org, lease = _org_and_lease(actor, lease_uuid, iam_repo, building_repo, policy)
        _, user = resolve_org_and_user(iam_repo=iam_repo, actor=actor)
        can_pay = actor.active_role in {"tenant", "co_tenant"} and not actor.is_magic_link
        if not actor.has_any_role(("tenant", "co_tenant")) and not actor.is_magic_link:
            apartment = building_repo.get_apartment_by_id(lease.apartment_id, organization_id=org.id)
            if apartment is not None:
                try:
                    policy.evaluate_payment_write(
                        actor, DataSilo.OWNERSHIP_SILO,
                        PolicyTarget(apartment_uuid=apartment.public_uuid, lease_uuid=lease.public_uuid),
                    )
                except SiloAccessDeniedError:
                    pass
                else:
                    can_pay = True
        presenter = RentPresenter(rent_repo, building_repo)
        return presenter.history(
            lease, as_of=datetime.now(timezone.utc).date(),
            visible_payer_ids=_visible_payers(actor, user, building_repo, lease),
            can_pay=can_pay,
            window=RentWindow(window_start=window_start, window_end=window_end),
        )
    except (SiloAccessDeniedError, RentBillingNotFoundError):
        raise _not_found()
    except (ValueError, TypeError) as exc:
        raise _bad_request(exc) from exc


@router.post("/leases/{lease_uuid}/rent-charges/generate", response_model=RentGenerateOut)
def generate_rent_charges(
    lease_uuid: str,
    payload: RentGenerateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
    policy: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> RentGenerateOut:
    try:
        org, lease = _org_and_lease(actor, lease_uuid, iam_repo, building_repo, policy, mode=AccessMode.WRITE)
        config = _effective_config(building_repo, rent_repo, lease, org.id)
        result = RentBillingService(
            rent_repo, building_repo, finance_repo=finance_repo, ledger_repo=ledger_repo,
        ).generate_missing(
            org.id, lease.public_uuid, config=config, dry_run=payload.dry_run,
            window_start=payload.window_start, window_end=payload.window_end,
            actor_user_id=None,
        )
        if payload.dry_run:
            db.rollback()
        else:
            db.commit()
        return present_rent_generation(lease.public_uuid, result)
    except SiloAccessDeniedError:
        db.rollback()
        raise _not_found()
    except (RentBillingNotFoundError, ValueError, TypeError) as exc:
        db.rollback()
        raise _bad_request(exc) from exc


def _backfill_targets(payload) -> tuple[RentBackfillTarget, ...]:
    return tuple(
        RentBackfillTarget(selection.period_start, str(selection.payer_uuid))
        for selection in payload.selected_payers
    )


@router.post("/leases/{lease_uuid}/backfill/preview", response_model=RentBackfillPreviewOut)
def preview_rent_backfill(
    lease_uuid: str,
    payload: RentBackfillPreviewRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    policy: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> RentBackfillPreviewOut:
    try:
        org, lease = _org_and_lease(
            actor, lease_uuid, iam_repo, building_repo, policy,
            mode=AccessMode.WRITE, silo=DataSilo.OWNERSHIP_SILO,
        )
        config = _effective_config(building_repo, rent_repo, lease, org.id)
        preview = RentBackfillService(rent_repo, building_repo).preview(
            org.id, lease.public_uuid, config=config, window_start=payload.window_start,
            window_end=payload.window_end, settled_through_period=payload.settled_through_period,
            selected_payers=_backfill_targets(payload),
        )
        db.rollback()
        return present_rent_backfill(preview)
    except SiloAccessDeniedError:
        db.rollback()
        raise _not_found()
    except (RentBillingNotFoundError, EngineValidationError, ValueError, TypeError) as exc:
        db.rollback()
        raise _bad_request(exc) from exc


@router.post("/leases/{lease_uuid}/backfill/commit", response_model=RentBackfillCommitOut)
def commit_rent_backfill(
    lease_uuid: str,
    payload: RentBackfillCommitRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    policy: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
) -> RentBackfillCommitOut:
    try:
        org, lease = _org_and_lease(
            actor, lease_uuid, iam_repo, building_repo, policy,
            mode=AccessMode.WRITE, silo=DataSilo.OWNERSHIP_SILO,
        )
        _, user = resolve_org_and_user(iam_repo=iam_repo, actor=actor)
        config = _effective_config(building_repo, rent_repo, lease, org.id)
        result = RentBackfillService(rent_repo, building_repo).commit(
            org.id, lease.public_uuid, config=config, window_start=payload.window_start,
            window_end=payload.window_end, settled_through_period=payload.settled_through_period,
            selected_payers=_backfill_targets(payload), preview_fingerprint=payload.preview_fingerprint,
            idempotency_key=idempotency_key, actor_user_id=user.id if user is not None else None,
        )
        db.commit()
        return RentBackfillCommitOut.model_validate(result)
    except SiloAccessDeniedError:
        db.rollback()
        raise _not_found()
    except LeaseConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (RentBillingNotFoundError, EngineValidationError, ValueError, TypeError) as exc:
        db.rollback()
        raise _bad_request(exc) from exc


def _batch_size() -> int:
    try:
        value = int(os.getenv("RENT_BILLING_SCHEDULER_BATCH_SIZE", ""))
    except ValueError:
        return DEFAULT_RENT_BILLING_BATCH_SIZE
    return value if value > 0 else DEFAULT_RENT_BILLING_BATCH_SIZE


def _interval() -> float:
    try:
        value = float(os.getenv("RENT_BILLING_SCHEDULER_INTERVAL_SECONDS", "3600"))
    except ValueError:
        return 3600.0
    return value if math.isfinite(value) and value > 0 else 3600.0


def _enabled() -> bool:
    return (os.getenv("ENABLE_RENT_BILLING_SCHEDULER") or "").lower() in {"1", "true", "yes", "on"}


@router.post("/rent-billing/run", response_model=RentBillingRunOut)
def run_rent_billing(
    payload: RentBillingRunRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    policy: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    db: Annotated[Session, Depends(get_db)],
) -> RentBillingRunOut:
    try:
        org, _ = resolve_org_and_user(iam_repo=iam_repo, actor=actor)
        requested = str(payload.organization_uuid) if payload.organization_uuid else actor.organization_uuid
        if requested != actor.organization_uuid or requested != org.public_uuid:
            raise SiloAccessDeniedError("Target not found.")
        policy.evaluate(actor, DataSilo.TENANCY_SILO, mode=AccessMode.WRITE)
        # Authentication flushes activity timestamps. Release the request's write lock before billing.
        db.commit()
        reports = run_scheduled_rent_billing(SessionLocal, batch_size=_batch_size(), organization_id=org.id)
        report = next((row for row in reports if row.organization_uuid == org.public_uuid), None)
        if report is None:
            raise SiloAccessDeniedError("Target not found.")
        return RentBillingRunOut(
            organization_uuid=report.organization_uuid,
            leases=tuple(RentBillingLeaseRunOut(
                lease_uuid=row.lease_uuid,
                created_periods=row.created_periods,
                skipped=row.skipped,
                error=row.error,
            ) for row in report.leases),
            scan_failed=report.scan_failed,
        )
    except SiloAccessDeniedError:
        raise _not_found()


@router.get("/rent-billing/status", response_model=RentBillingStatusOut)
def rent_billing_status(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    payload: Annotated[RentBillingStatusQuery, Depends()],
) -> RentBillingStatusOut:
    org, _ = resolve_org_and_user(iam_repo=iam_repo, actor=actor)
    requested = str(payload.organization_uuid) if payload.organization_uuid else actor.organization_uuid
    if requested != actor.organization_uuid or requested != org.public_uuid:
        raise _not_found()
    return RentBillingStatusOut(
        organization_uuid=org.public_uuid, enabled=_enabled(),
        interval_seconds=_interval(), batch_size=_batch_size(), last_run=None,
    )
