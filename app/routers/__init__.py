"""FastAPI v2 API routers package."""

from __future__ import annotations

from app.routers.auth import router as auth_router
from app.routers.buildings import router as buildings_router
from app.routers.common_charges import router as common_charges_router
from app.routers.data_io import router as data_io_router
from app.routers.expenses import router as expenses_router
from app.routers.iam_admin import router as iam_admin_router
from app.routers.ingestion import router as ingestion_router
from app.routers.leases import router as leases_router
from app.routers.pages import router as pages_router
from app.routers.payments import router as payments_router
from app.routers.reports import router as reports_router
from app.routers.rent import router as rent_router
from app.routers.settings import router as settings_router
from app.routers.ui import router as ui_router

__all__ = [
    "auth_router",
    "buildings_router",
    "common_charges_router",
    "data_io_router",
    "expenses_router",
    "iam_admin_router",
    "ingestion_router",
    "leases_router",
    "pages_router",
    "payments_router",
    "reports_router",
    "rent_router",
    "settings_router",
    "ui_router",
]
