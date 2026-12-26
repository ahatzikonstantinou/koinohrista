from __future__ import annotations

from contextlib import asynccontextmanager
import math
import os
from pathlib import Path
import time
import uuid

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.countries.registry import CountryRegistry
from app.database import SessionLocal, init_database
from app.iam.interfaces import SiloAccessDeniedError
from app.iam.subscription_guard import SubscriptionRequiredError
from app.logging_config import setup_logging
from app.plugins.ocr import create_ocr_provider
from app.routers import (
    auth_router,
    buildings_router,
    common_charges_router,
    data_io_router,
    expenses_router,
    iam_admin_router,
    ingestion_router,
    leases_router,
    pages_router,
    payments_router,
    reports_router,
    rent_router,
    settings_router,
    ui_router,
)
from app.scheduler import (
    DEFAULT_RENT_BILLING_BATCH_SIZE,
    PeriodicJob,
    build_indicator_jobs,
    run_periodic_jobs,
    run_scheduled_rent_billing,
    run_scheduled_rent_reminders,
)
from app.services.supply_account_service import run_due_connector_polls

logger = setup_logging()
FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"
DEFAULT_BILL_CONNECTOR_INTERVAL_SECONDS = 900.0
DEFAULT_RENT_BILLING_INTERVAL_SECONDS = 3600.0
DEFAULT_RENT_REMINDER_INTERVAL_SECONDS = 3600.0


def _scheduler_enabled(setting: str) -> bool:
    raw = (os.getenv(setting) or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _scheduler_interval_seconds(setting: str, default: float) -> float:
    raw = (os.getenv(setting) or "").strip()
    try:
        parsed = float(raw)
    except ValueError:
        return default
    return parsed if math.isfinite(parsed) and parsed > 0 else default


def _rent_billing_batch_size() -> int:
    try:
        size = int(os.getenv("RENT_BILLING_SCHEDULER_BATCH_SIZE", ""))
    except ValueError:
        return DEFAULT_RENT_BILLING_BATCH_SIZE
    return size if size > 0 else DEFAULT_RENT_BILLING_BATCH_SIZE


def _run_scheduled_connector_polls() -> None:
    report = run_due_connector_polls(
        SessionLocal,
        ocr_provider=create_ocr_provider(),
    )
    logger.info(
        "Bill connector polling cycle finished",
        extra={
            "organizations_scanned": report.organizations_scanned,
            "due_accounts_polled": report.due_accounts_polled,
            "ingested_jobs_count": report.ingested_jobs_count,
            "auto_paused_count": report.auto_paused_count,
            "error_count": report.error_count,
        },
    )


def _run_scheduled_rent_billing() -> None:
    for report in run_scheduled_rent_billing(SessionLocal, batch_size=_rent_billing_batch_size()):
        logger.info(
            "Rent billing cycle for organization %s: leases=%d created=%d skipped=%d failed_leases=%d scan_failed=%s",
            report.organization_uuid,
            len(report.leases),
            sum(len(lease.created_periods) for lease in report.leases),
            sum(len(lease.skipped) for lease in report.leases),
            sum(lease.error is not None for lease in report.leases),
            report.scan_failed,
        )


def _configured_indicator_jobs() -> tuple[PeriodicJob, ...]:
    series = {code.strip() for code in os.getenv("RENT_INDICATOR_SERIES", "").split(",") if code.strip()}
    if not series or _scheduler_enabled("RENT_INDICATORS_OFFLINE"):
        return ()
    profiles = (
        profile
        for country in CountryRegistry.list_available()
        for profile in CountryRegistry.load(country).indicator_source_profiles
    )
    return build_indicator_jobs(SessionLocal, profiles, active_series=series)


class _HardenedStaticFiles(StaticFiles):
    """StaticFiles mount adding security headers on static assets."""

    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_database()
    connector = PeriodicJob(
        name="bill-connector-scheduler",
        interval_seconds=_scheduler_interval_seconds(
            "BILL_CONNECTOR_SCHEDULER_INTERVAL_SECONDS", DEFAULT_BILL_CONNECTOR_INTERVAL_SECONDS,
        ),
        run=_run_scheduled_connector_polls,
        enabled=_scheduler_enabled("ENABLE_BILL_CONNECTOR_SCHEDULER"),
    )
    rent_billing = PeriodicJob(
        name="rent-billing-scheduler",
        interval_seconds=_scheduler_interval_seconds(
            "RENT_BILLING_SCHEDULER_INTERVAL_SECONDS", DEFAULT_RENT_BILLING_INTERVAL_SECONDS,
        ),
        run=_run_scheduled_rent_billing,
        enabled=_scheduler_enabled("ENABLE_RENT_BILLING_SCHEDULER"),
    )
    rent_reminders = PeriodicJob(
        name="rent-reminder-scheduler",
        interval_seconds=_scheduler_interval_seconds(
            "RENT_REMINDER_SCHEDULER_INTERVAL_SECONDS", DEFAULT_RENT_REMINDER_INTERVAL_SECONDS,
        ),
        run=lambda: run_scheduled_rent_reminders(SessionLocal, batch_size=_rent_billing_batch_size()),
        enabled=_scheduler_enabled("ENABLE_RENT_REVIEW_SCHEDULER"),
    )
    indicators = _configured_indicator_jobs()
    try:
        async with run_periodic_jobs(connector, rent_billing, rent_reminders, *indicators) as tasks:
            app.state.bill_connector_scheduler_task = tasks.get(connector.name)
            app.state.rent_billing_scheduler_task = tasks.get(rent_billing.name)
            app.state.rent_reminder_scheduler_task = tasks.get(rent_reminders.name)
            if connector.enabled:
                logger.info(
                    "Bill connector scheduler started",
                    extra={"interval_seconds": connector.interval_seconds},
                )
            if rent_billing.enabled:
                logger.info("Rent billing scheduler started (interval %s seconds)", rent_billing.interval_seconds)
            logger.info("Koinohrista v2 application started")
            yield
    finally:
        app.state.bill_connector_scheduler_task = None
        app.state.rent_billing_scheduler_task = None
        app.state.rent_reminder_scheduler_task = None
        logger.info("Koinohrista v2 application shutting down")


app = FastAPI(title="Κοινόχρηστα", version="2.0.0", lifespan=lifespan)
app.mount(
    "/static",
    _HardenedStaticFiles(directory=str(FRONTEND_DIR)),
    name="static",
)
app.include_router(auth_router)
app.include_router(buildings_router)
app.include_router(common_charges_router)
app.include_router(data_io_router)
app.include_router(expenses_router)
app.include_router(iam_admin_router)
app.include_router(ingestion_router)
app.include_router(leases_router)
app.include_router(payments_router)
app.include_router(reports_router)
app.include_router(rent_router)
app.include_router(settings_router)
app.include_router(ui_router)
app.include_router(pages_router)


@app.middleware("http")
async def structured_request_logger(request: Request, call_next):
    request_id = uuid.uuid4().hex[:8]
    start = time.perf_counter()
    client_ip = request.client.host if request.client else "unknown"
    try:
        response = await call_next(request)
    except Exception:
        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        logger.exception(
            "Unhandled request error",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status_code": 500,
                "duration_ms": duration_ms,
                "client_ip": client_ip,
            },
        )
        raise

    duration_ms = round((time.perf_counter() - start) * 1000, 2)
    log_fn = (
        logger.error
        if response.status_code >= 500
        else (logger.warning if response.status_code >= 400 else logger.info)
    )
    log_fn(
        f"{request.method} {request.url.path} -> {response.status_code}",
        extra={
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "status_code": response.status_code,
            "duration_ms": duration_ms,
            "client_ip": client_ip,
        },
    )
    response.headers["X-Request-ID"] = request_id
    return response


@app.exception_handler(SubscriptionRequiredError)
async def subscription_required_handler(request: Request, exc: SubscriptionRequiredError):
    return JSONResponse(status_code=402, content={"detail": str(exc)})


@app.exception_handler(SiloAccessDeniedError)
async def silo_access_denied_handler(request: Request, exc: SiloAccessDeniedError):
    return JSONResponse(status_code=404, content={"detail": "Not found"})


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.exception(
        f"Internal server error on {request.method} {request.url.path}",
        extra={"method": request.method, "path": request.url.path, "status_code": 500},
    )
    return JSONResponse(status_code=500, content={"detail": "Εσωτερικό σφάλμα διακομιστή."})


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}
