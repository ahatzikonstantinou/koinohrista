"""FastAPI v2 API routers package."""

from __future__ import annotations

from app.routers.auth import router as auth_router
from app.routers.data_io import router as data_io_router
from app.routers.ingestion import router as ingestion_router
from app.routers.pages import router as pages_router
from app.routers.ui import router as ui_router

__all__ = ["auth_router", "data_io_router", "ingestion_router", "pages_router", "ui_router"]
