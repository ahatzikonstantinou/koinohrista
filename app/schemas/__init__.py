"""Pydantic API schemas package for FastAPI v2 endpoints."""

from __future__ import annotations

from app.schemas.ingestion import (
    ConnectorOut,
    ConnectorsListResponse,
    SupplyAccountCreateRequest,
    SupplyAccountDeleteResponse,
    SupplyAccountListResponse,
    SupplyAccountOut,
    SupplyAccountSyncResponse,
    SupplyAccountUpdateRequest,
)

__all__ = [
    "ConnectorOut",
    "ConnectorsListResponse",
    "SupplyAccountCreateRequest",
    "SupplyAccountDeleteResponse",
    "SupplyAccountListResponse",
    "SupplyAccountOut",
    "SupplyAccountSyncResponse",
    "SupplyAccountUpdateRequest",
]
