from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.staticfiles import StaticFiles

from app.database import init_database as init_db
from app.importer import import_file
from app.seed import seed_database as seed_db
from app.routers.dashboard_utilities import router as dashboard_utilities_router
from app.routers.payments_receipts import router as payments_receipts_router
from app.routers.oil import router as oil_router
from app.routers.management import router as management_router
from app.routers.buildings_apartments import router as buildings_apartments_router
from app.routers.export import router as export_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    seed_db()
    yield


app = FastAPI(title="Κοινόχρηστα", version="0.1.0", lifespan=lifespan)

app.include_router(dashboard_utilities_router)
app.include_router(payments_receipts_router)
app.include_router(oil_router)
app.include_router(management_router)
app.include_router(buildings_apartments_router)
app.include_router(export_router)

app.mount("/static", StaticFiles(directory="app/static"), name="static")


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
        raise HTTPException(status_code=500, detail=f"Αποτυχία εισαγωγής: {exc}") from exc
    finally:
        await file.close()


app.mount("/", StaticFiles(directory="app/frontend", html=True), name="frontend")
