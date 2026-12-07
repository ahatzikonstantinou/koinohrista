from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import uuid

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.database import init_database as init_db
from app.importer import import_file
from app.logging_config import setup_logging
from app.seed import seed_database as seed_db
from app.routers.dashboard_utilities import router as dashboard_utilities_router
from app.routers.payments_receipts import router as payments_receipts_router
from app.routers.oil import router as oil_router
from app.routers.management import router as management_router
from app.routers.templates_pdf import router as templates_pdf_router
from app.routers.buildings_apartments import router as buildings_apartments_router
from app.routers.shared_supplies import router as shared_supplies_router
from app.routers.shared_supply_bills import router as shared_supply_bills_router
from app.routers.open_banking import ENABLE_MOCK_BANKING, router as open_banking_router
from app.routers.export import router as export_router
from app.routers.planning import router as planning_router

logger = setup_logging()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    seed_db()
    logger.info("Koinohrista application started")
    yield
    logger.info("Koinohrista application shutting down")


app = FastAPI(title="Κοινόχρηστα", version="0.1.0", lifespan=lifespan)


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
    log_fn = logger.error if response.status_code >= 500 else (logger.warning if response.status_code >= 400 else logger.info)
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


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.exception(
        f"Internal server error on {request.method} {request.url.path}",
        extra={"method": request.method, "path": request.url.path, "status_code": 500},
    )
    return JSONResponse(status_code=500, content={"detail": "Εσωτερικό σφάλμα διακομιστή."})


@app.get("/api/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/import/excel")
async def import_excel(
    file: UploadFile = File(...),
    dry_run: bool = False,
) -> dict[str, int]:
    """Εισαγωγή ή προεπισκόπηση αρχείου `.ods`, `.xlsx` ή `.xls`."""
    filename = file.filename or ""
    suffix = Path(filename).suffix.casefold()
    if suffix not in {".ods", ".xlsx", ".xls"}:
        raise HTTPException(
            status_code=400,
            detail="Μη υποστηριζόμενη μορφή αρχείου. Χρησιμοποιήστε .ods, .xlsx ή .xls",
        )

    try:
        content = await file.read()
        if not content:
            raise HTTPException(status_code=400, detail="Το αρχείο είναι κενό")

        with TemporaryDirectory(prefix="koinohrista-import-") as temp_dir:
            temp_path = Path(temp_dir) / f"upload{suffix}"
            temp_path.write_bytes(content)
            return import_file(temp_path, dry_run=dry_run)
    except HTTPException:
        raise
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Excel import failed")
        raise HTTPException(status_code=500, detail=f"Αποτυχία εισαγωγής: {exc}") from exc
    finally:
        await file.close()

app.include_router(export_router)
app.include_router(buildings_apartments_router)
app.include_router(dashboard_utilities_router)
app.include_router(payments_receipts_router)
app.include_router(oil_router)
app.include_router(management_router)
app.include_router(templates_pdf_router)
app.include_router(shared_supplies_router)
app.include_router(shared_supply_bills_router)
app.include_router(planning_router)
app.include_router(open_banking_router)
if ENABLE_MOCK_BANKING:
    from app.routers.open_banking_mock import mock_router as open_banking_mock_router
    app.include_router(open_banking_mock_router)

app.mount(
    "/",
    StaticFiles(directory=str(Path(__file__).resolve().parent / "frontend"), html=True),
    name="frontend",
)
