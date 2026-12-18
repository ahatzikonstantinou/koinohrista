from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
import os
from pathlib import Path
import time
import uuid

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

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
    settings_router,
    ui_router,
)
from app.services.supply_account_service import DuePollingRunReport, run_due_connector_polls

logger = setup_logging()
FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"
DEFAULT_SCHEDULER_INTERVAL_SECONDS: float = 900.0


def _is_bill_connector_scheduler_enabled() -> bool:
    raw = (os.getenv("ENABLE_BILL_CONNECTOR_SCHEDULER") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _scheduler_interval_seconds() -> float:
    raw = (os.getenv("BILL_CONNECTOR_SCHEDULER_INTERVAL_SECONDS") or "").strip()
    if not raw:
        return DEFAULT_SCHEDULER_INTERVAL_SECONDS
    try:
        parsed = float(raw)
    except ValueError:
        return DEFAULT_SCHEDULER_INTERVAL_SECONDS
    return parsed if parsed > 0 else DEFAULT_SCHEDULER_INTERVAL_SECONDS


def _run_scheduled_connector_polls() -> DuePollingRunReport:
    return run_due_connector_polls(
        SessionLocal,
        ocr_provider=create_ocr_provider(),
    )


async def _bill_connector_scheduler_loop(
    *,
    stop_event: asyncio.Event,
    semaphore: asyncio.Semaphore,
    interval_seconds: float,
    poll_fn: Callable[[], DuePollingRunReport],
) -> None:
    """Periodically poll mature supply accounts serially via ``asyncio.to_thread``."""
    while not stop_event.is_set():
        async with semaphore:
            if stop_event.is_set():
                break
            try:
                report = await asyncio.to_thread(poll_fn)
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
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Bill connector scheduler poll cycle failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            continue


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
    scheduler_stop_event: asyncio.Event | None = None
    scheduler_task: asyncio.Task[None] | None = None
    if _is_bill_connector_scheduler_enabled():
        scheduler_stop_event = asyncio.Event()
        scheduler_semaphore = asyncio.Semaphore(1)
        interval_seconds = _scheduler_interval_seconds()
        scheduler_task = asyncio.create_task(
            _bill_connector_scheduler_loop(
                stop_event=scheduler_stop_event,
                semaphore=scheduler_semaphore,
                interval_seconds=interval_seconds,
                poll_fn=_run_scheduled_connector_polls,
            ),
            name="bill-connector-scheduler",
        )
        logger.info(
            "Bill connector scheduler started",
            extra={"interval_seconds": interval_seconds},
        )
    app.state.bill_connector_scheduler_task = scheduler_task
    logger.info("Koinohrista v2 application started")
    try:
        yield
    finally:
        if scheduler_stop_event is not None:
            scheduler_stop_event.set()
        if scheduler_task is not None:
            scheduler_task.cancel()
            try:
                await scheduler_task
            except asyncio.CancelledError:
                pass
        app.state.bill_connector_scheduler_task = None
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
