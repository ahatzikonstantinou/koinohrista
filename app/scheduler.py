"""Periodic synchronous jobs coordinated by the application lifespan."""

from __future__ import annotations

import asyncio
from calendar import monthrange
from collections.abc import AsyncIterator, Callable, Collection, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import logging
import math

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.countries.registry import CountryPackError, CountryRegistry
from app.countries.rental_policy import IndicatorSourceProfile
from app.db.models.building import Lease
from app.db.models.iam import IamAuditLog, IamOrganization
from app.domain.iam import IamAuditLogRecord
from app.engines._billing_rules import property_local_date, resolve_property_time_zone
from app.engines._common import EngineValidationError
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.rent_repo import SQLAlchemyIndicatorRepository, SQLAlchemyRentRepository
from app.services.indicator_fetcher import IndicatorFetcher
from app.services.indicator_service import IndicatorService, expected_indicator_periods
from app.services.rent_billing_service import (
    RentBillingNotFoundError,
    RentBillingResult,
    RentBillingService,
    SkippedRentCycle,
)
from app.services.rent_review_service import RentReviewService


logger = logging.getLogger("koinohrista")
DEFAULT_RENT_BILLING_BATCH_SIZE = 50
RENT_REMINDER_WINDOW = timedelta(days=30)


@dataclass(frozen=True, slots=True)
class PeriodicJob:
    """A synchronous callable that opens and closes its own database sessions."""

    name: str
    interval_seconds: float
    run: Callable[[], None]
    enabled: bool = True
    independent: bool = False

    def __post_init__(self) -> None:
        if not math.isfinite(self.interval_seconds) or self.interval_seconds <= 0:
            raise ValueError("A periodic job interval must be finite and positive")


async def _run_cycle(job: PeriodicJob) -> None:
    try:
        await asyncio.to_thread(job.run)
    except Exception:
        logger.exception("Periodic job %s failed", job.name)


async def _run_periodic_job(
    job: PeriodicJob,
    stop: asyncio.Event,
    semaphore: asyncio.Semaphore,
) -> None:
    while not stop.is_set():
        async with semaphore:
            if stop.is_set():
                return

            cycle = asyncio.create_task(_run_cycle(job))
            try:
                await asyncio.shield(cycle)
            except asyncio.CancelledError:
                # The worker thread keeps running after cancellation. Hold the
                # permit until it has finished and closed its database sessions.
                while not cycle.done():
                    try:
                        await asyncio.shield(cycle)
                    except asyncio.CancelledError:
                        continue
                raise

        try:
            await asyncio.wait_for(stop.wait(), timeout=job.interval_seconds)
        except asyncio.TimeoutError:
            continue


@asynccontextmanager
async def run_periodic_jobs(
    *jobs: PeriodicJob,
) -> AsyncIterator[dict[str, asyncio.Task[None]]]:
    """Start enabled jobs immediately and wait for active work on shutdown."""
    enabled = [job for job in jobs if job.enabled]
    if len({job.name for job in enabled}) != len(enabled):
        raise ValueError("Enabled periodic jobs must have unique names")

    stop = asyncio.Event()
    semaphore = asyncio.Semaphore(1)
    tasks = {
        job.name: asyncio.create_task(
            _run_periodic_job(job, stop, asyncio.Semaphore(1) if job.independent else semaphore), name=job.name,
        )
        for job in enabled
    }
    try:
        yield tasks
    finally:
        stop.set()
        await asyncio.gather(*tasks.values(), return_exceptions=True)


def _indicator_job(
    service: IndicatorService, profile: IndicatorSourceProfile, series_codes: frozenset[str], *,
    now: Callable[[], datetime], lookback_months: int, online: bool,
) -> PeriodicJob:
    interval_hours = profile.schedule.poll_interval_hours
    failures: dict[date, tuple[int, datetime]] = {}

    def run() -> None:
        current = now()
        periods = expected_indicator_periods(profile, now=current, lookback_months=lookback_months)
        for expired in failures.keys() - set(periods):
            del failures[expired]
        for period in periods:
            count, retry_at = failures.get(period, (0, current))
            if current < retry_at:
                continue
            result = service.check_publication(profile, period, series_codes=series_codes, now=current)
            if result.status in {"unavailable", "needs_review"}:
                count = min(count + 1, 3)
                delay = timedelta(hours=interval_hours * 2 ** count)
                failures[period] = count, now() + delay
                logger.warning(
                    "Indicator publication %s/%s for %s: %s",
                    profile.source_code, profile.series_code, period, result.status,
                )
            else:
                failures.pop(period, None)

    return PeriodicJob(
        name=f"indicator:{profile.source_code}:{profile.series_code}",
        interval_seconds=interval_hours * 3600,
        run=run,
        enabled=online,
        independent=True,
    )


def build_indicator_jobs(
    session_factory: Callable[[], Session], profiles: Iterable[IndicatorSourceProfile], *,
    active_series: Collection[str], online: bool = True, lookback_months: int = 3,
    fetcher: IndicatorFetcher | None = None, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> tuple[PeriodicJob, ...]:
    """Schedule each active public publication once, fetching linked series together."""
    if lookback_months < 1:
        raise ValueError("Indicator lookback must be positive")
    requested = set(active_series)
    assigned: set[str] = set()
    service = IndicatorService(session_factory, fetcher=fetcher, online=online)
    jobs = []
    for profile in dict.fromkeys(profiles):
        codes = requested.intersection(metric.series_code for metric in profile.mapping.metrics)
        if codes & assigned:
            raise ValueError("An active indicator series has more than one configured source profile")
        if codes:
            jobs.append(_indicator_job(
                service, profile, frozenset(codes), now=now, lookback_months=lookback_months, online=online,
            ))
            assigned.update(codes)
    if assigned != requested:
        raise ValueError("Active indicator series must have a configured source profile")
    return tuple(jobs)


@dataclass(frozen=True, slots=True)
class RentLeaseRunReport:
    lease_uuid: str
    created_periods: tuple[date, ...] = ()
    skipped: tuple[SkippedRentCycle, ...] = ()
    error: str | None = None


@dataclass(frozen=True, slots=True)
class RentOrganizationRunReport:
    organization_uuid: str
    leases: tuple[RentLeaseRunReport, ...]
    scan_failed: bool = False


def _is_rent_cycle_conflict(error: IntegrityError, dialect: str) -> bool:
    original = error.orig
    if dialect == "sqlite":
        # Python 3.10's sqlite3 exposes the exact column list in the error message.
        return str(original) == (
            "UNIQUE constraint failed: rent_charges.organization_id, "
            "rent_charges.lease_id, rent_charges.period_start"
        )
    diagnostic = getattr(original, "diag", None)
    sqlstate = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
    return sqlstate == "23505" and getattr(diagnostic, "constraint_name", None) == (
        "uq_rent_charges_org_lease_period_start"
    )


def _generate_scheduled_rent(
    session: Session, organization_id: int, lease_uuid: str, now: datetime,
) -> RentBillingResult:
    buildings = SQLAlchemyBuildingRepository(session)
    lease = buildings.get_lease_by_uuid(lease_uuid, organization_id=organization_id)
    if lease is None or lease.id is None:
        raise RentBillingNotFoundError("Lease was not found")
    unit = buildings.get_apartment_by_id(lease.apartment_id, organization_id=organization_id)
    building = unit and buildings.get_building_by_id(unit.building_id, organization_id=organization_id)
    if building is None:
        raise RentBillingNotFoundError("Lease property was not found")

    zone = resolve_property_time_zone({"time_zone": building.time_zone})
    rent = SQLAlchemyRentRepository(session)
    terms = rent.list_rent_terms(organization_id, lease_id=lease.id)
    category = terms[0].snapshot.get("contract_category", "residential") if terms else "residential"
    config = CountryRegistry.resolve(
        building.country_code,
        subdivision=building.subdivision,
        locality=building.locality,
        contract_category=category,
        reference_date=property_local_date(now, zone),
    )
    return RentBillingService(rent, buildings).generate_missing(
        organization_id, lease_uuid, config=config, now=now,
    )


def _run_rent_lease(
    session_factory: Callable[[], Session],
    organization_id: int,
    organization_uuid: str,
    lease_uuid: str,
    now: datetime,
) -> RentLeaseRunReport:
    retry_cycle_conflict = True
    try:
        while True:
            with session_factory() as session:
                try:
                    with session.begin():
                        if not session.scalar(select(IamOrganization.is_active).where(
                            IamOrganization.id == organization_id,
                        )):
                            return RentLeaseRunReport(lease_uuid, error="organization_inactive")
                        result = _generate_scheduled_rent(session, organization_id, lease_uuid, now)
                except IntegrityError as exc:
                    if not retry_cycle_conflict or not _is_rent_cycle_conflict(exc, session.get_bind().dialect.name):
                        raise
                    # The whole lease transaction was rolled back. Re-read issued
                    # cycles in a fresh session and generate any remaining cycles.
                    retry_cycle_conflict = False
                    continue
            return RentLeaseRunReport(
                lease_uuid, tuple(charge.period_start for charge in result.created), result.skipped,
            )
    except Exception as exc:
        kind = type(exc).__name__
        detail = (
            str(exc)
            if isinstance(exc, (CountryPackError, EngineValidationError, RentBillingNotFoundError))
            else kind
        )
        logger.error("Rent billing failed for organization %s, lease %s: %s", organization_uuid, lease_uuid, detail)
        return RentLeaseRunReport(lease_uuid, error=kind)


def _run_rent_organization(
    session_factory: Callable[[], Session],
    organization_id: int,
    organization_uuid: str,
    batch_size: int,
    now: datetime,
) -> RentOrganizationRunReport:
    leases = []
    after_id = 0
    while True:
        try:
            batch = _rent_lease_page(session_factory, organization_id, after_id, batch_size)
        except Exception as exc:
            logger.error("Rent billing scan failed for organization %s: %s", organization_uuid, type(exc).__name__)
            return RentOrganizationRunReport(organization_uuid, tuple(leases), scan_failed=True)
        for lease_id, lease_uuid in batch:
            leases.append(_run_rent_lease(session_factory, organization_id, organization_uuid, lease_uuid, now))
            after_id = lease_id
        if len(batch) < batch_size:
            return RentOrganizationRunReport(organization_uuid, tuple(leases))


def _rent_lease_page(session_factory, organization_id, after_id, batch_size):
    with session_factory() as session:
        return session.execute(
            select(Lease.id, Lease.public_uuid)
            .where(
                Lease.organization_id == organization_id,
                Lease.id > after_id,
                Lease.is_owner_occupied.is_(False),
            )
            .order_by(Lease.id)
            .limit(batch_size)
        ).all()


def _scan_time(now: datetime | None, batch_size: int) -> datetime:
    if batch_size <= 0:
        raise ValueError("Rent billing batch size must be positive")
    now = datetime.now(timezone.utc) if now is None else now
    if now.utcoffset() is None:
        raise ValueError("Rent billing requires a timezone-aware clock")
    return now.astimezone(timezone.utc)


def _active_organizations(session_factory, organization_id=None):
    statement = select(IamOrganization.id, IamOrganization.public_uuid).where(IamOrganization.is_active.is_(True))
    if organization_id is not None:
        statement = statement.where(IamOrganization.id == organization_id)
    with session_factory() as session:
        return session.execute(statement.order_by(IamOrganization.id)).all()


def run_scheduled_rent_billing(
    session_factory: Callable[[], Session],
    *,
    batch_size: int = DEFAULT_RENT_BILLING_BATCH_SIZE,
    now: datetime | None = None,
    organization_id: int | None = None,
) -> tuple[RentOrganizationRunReport, ...]:
    """Catch up rent charges for active organizations using one transaction per lease."""
    now = _scan_time(now, batch_size)
    return tuple(
        _run_rent_organization(session_factory, org_id, org_uuid, batch_size, now)
        for org_id, org_uuid in _active_organizations(session_factory, organization_id)
    )


def _record_closeout_reminder(session, iam, lease, today: date, now: datetime) -> None:
    end = lease.end_date
    if end is None or end - today > RENT_REMINDER_WINDOW:
        return
    action = "rent.lease_expiry_due" if today <= end else "rent.settlement_review_due"
    payload = {"end_date": end.isoformat()}
    # Called under the lease lock so concurrent workers check and write serially.
    existing = session.scalar(select(IamAuditLog.id).where(
        IamAuditLog.organization_id == lease.organization_id,
        IamAuditLog.entity_type == "lease",
        IamAuditLog.entity_uuid == lease.public_uuid,
        IamAuditLog.action == action,
        IamAuditLog.new_value_json["end_date"].as_string() == payload["end_date"],
    ).limit(1))
    if existing is None:
        iam.append_audit_log(IamAuditLogRecord(
            organization_id=lease.organization_id, entity_type="lease", entity_uuid=lease.public_uuid,
            action=action, new_value_json=payload, created_at=now,
        ))


def _check_rent_reminders(session: Session, org: int, lease_uuid: str, now: datetime) -> None:
    rent = SQLAlchemyRentRepository(session)
    with rent.generation_transaction(org, lease_uuid) as found:
        if not found or not session.scalar(select(IamOrganization.is_active).where(IamOrganization.id == org)):
            return
        buildings = SQLAlchemyBuildingRepository(session)
        lease = buildings.get_lease_by_uuid(lease_uuid, organization_id=org)
        if lease is None or lease.is_owner_occupied:
            return
        unit = buildings.get_apartment_by_id(lease.apartment_id, organization_id=org)
        building = unit and buildings.get_building_by_id(unit.building_id, organization_id=org)
        if unit is None or not unit.is_active or building is None or not building.is_active:
            return
        today = property_local_date(now, resolve_property_time_zone({"time_zone": building.time_zone}))
        iam = SQLAlchemyIAMRepository(session)
        _record_closeout_reminder(session, iam, lease, today, now)
        if not lease.is_active or today > (lease.end_date or date.max):
            return
        # An anniversary is a contract-check reminder. The service resolves the
        # terms and any trusted clause before offering a calculated proposal.
        start = lease.start_date
        for year in range(max(start.year + 1, today.year - 1), min(date.max.year, today.year + 1) + 1):
            review = date(year, start.month, min(start.day, monthrange(year, start.month)[1]))
            if abs(today - review) > RENT_REMINDER_WINDOW or review > (lease.end_date or date.max):
                continue
            terms = rent.list_rent_terms(org, lease_id=lease.id)
            if any(term.valid_from < review < (term.valid_to or date.max) for term in terms):
                RentReviewService(
                    rent_repo=rent, indicator_repo=SQLAlchemyIndicatorRepository(session),
                    building_repo=buildings, iam_repo=iam, now_fn=lambda: now,
                ).propose(org, lease_uuid, review_date=review, effective_from=review)


def run_scheduled_rent_reminders(
    session_factory: Callable[[], Session],
    *,
    batch_size: int = DEFAULT_RENT_BILLING_BATCH_SIZE,
    now: datetime | None = None,
) -> None:
    """Check lease events in property-local dates in isolated transactions."""
    now = _scan_time(now, batch_size)
    for org, org_uuid in _active_organizations(session_factory):
        after_id = 0
        while True:
            try:
                page = _rent_lease_page(session_factory, org, after_id, batch_size)
            except Exception:
                logger.exception("Rent reminder scan failed for organization %s", org_uuid)
                break
            for after_id, lease_uuid in page:
                try:
                    with session_factory() as session, session.begin():
                        _check_rent_reminders(session, org, lease_uuid, now)
                except Exception:
                    logger.exception("Rent reminder check failed for organization %s, lease %s", org_uuid, lease_uuid)
            if len(page) < batch_size:
                break
