"""FastAPI dependency factories for Bill Ingestion & Supply Accounts."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.iam.crypto import CryptoConfigurationError, FieldCryptoService, get_field_crypto_service
from app.iam.dependencies import get_building_repository, get_iam_repository
from app.ingestion import IngestionService
from app.plugins.bill_connectors import DEFAULT_CONNECTOR_REGISTRY, BillConnectorRegistry
from app.plugins.ocr import BaseOcrProvider, create_ocr_provider
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.ingestion_interfaces import IngestionRepositoryPort
from app.repositories.ingestion_repo import SQLAlchemyIngestionRepository
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from app.services.supply_account_service import SupplyAccountService


def get_ingestion_repository(db: Session = Depends(get_db)) -> IngestionRepositoryPort:
    """Provide a request-scoped ``IngestionRepositoryPort`` backed by SQLAlchemy."""
    return SQLAlchemyIngestionRepository(db)


def get_ledger_repository(db: Session = Depends(get_db)) -> LedgerRepositoryPort:
    """Provide a request-scoped ``LedgerRepositoryPort`` backed by SQLAlchemy."""
    return SQLAlchemyLedgerRepository(db)


def get_ocr_provider() -> BaseOcrProvider:
    """Instantiate the configured Tier 2 OCR provider plugin (``OCR_PROVIDER`` env)."""
    return create_ocr_provider()


def get_connector_registry() -> BillConnectorRegistry:
    """Return the active ``BillConnectorRegistry`` plugin registry."""
    return DEFAULT_CONNECTOR_REGISTRY


def get_supply_crypto_service() -> FieldCryptoService | None:
    """Return ``FieldCryptoService`` when configured via env, or ``None`` otherwise."""
    try:
        return get_field_crypto_service()
    except CryptoConfigurationError:
        return None


def get_ingestion_service(
    ingestion_repo: Annotated[IngestionRepositoryPort, Depends(get_ingestion_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ocr_provider: Annotated[BaseOcrProvider, Depends(get_ocr_provider)],
) -> IngestionService:
    """Instantiate ``IngestionService`` wired to repository ports and OCR plugin."""
    return IngestionService(
        ingestion_repo=ingestion_repo,
        ledger_repo=ledger_repo,
        iam_repo=iam_repo,
        building_repo=building_repo,
        ocr_provider=ocr_provider,
    )


def get_supply_account_service(
    ingestion_repo: Annotated[IngestionRepositoryPort, Depends(get_ingestion_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    crypto_service: Annotated[FieldCryptoService | None, Depends(get_supply_crypto_service)],
    ingestion_service: Annotated[IngestionService, Depends(get_ingestion_service)],
    connector_registry: Annotated[BillConnectorRegistry, Depends(get_connector_registry)],
) -> SupplyAccountService:
    """Instantiate ``SupplyAccountService`` wired to ports, crypto, ingestion, and connector registry."""
    return SupplyAccountService(
        ingestion_repo=ingestion_repo,
        building_repo=building_repo,
        iam_repo=iam_repo,
        crypto_service=crypto_service,
        ingestion_service=ingestion_service,
        connector_registry=connector_registry,
    )


__all__ = [
    "get_connector_registry",
    "get_ingestion_repository",
    "get_ingestion_service",
    "get_ledger_repository",
    "get_ocr_provider",
    "get_supply_account_service",
    "get_supply_crypto_service",
]
