"""Hexagonal repository ports and SQLAlchemy 2.0 adapters."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.ingestion_interfaces import IngestionRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort

if TYPE_CHECKING:
    from app.repositories.base import BaseRepository
    from app.repositories.building_repo import SQLAlchemyBuildingRepository
    from app.repositories.iam_repo import SQLAlchemyIAMRepository
    from app.repositories.ingestion_repo import SQLAlchemyIngestionRepository
    from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
    from app.repositories.rent_repo import SQLAlchemyRentRepository

__all__ = [
    "BaseRepository",
    "BuildingRepositoryPort",
    "IAMRepositoryPort",
    "IngestionRepositoryPort",
    "LedgerRepositoryPort",
    "RentRepositoryPort",
    "SQLAlchemyBuildingRepository",
    "SQLAlchemyIAMRepository",
    "SQLAlchemyIngestionRepository",
    "SQLAlchemyLedgerRepository",
    "SQLAlchemyRentRepository",
]


def __getattr__(name: str) -> Any:
    """Lazily expose SQLAlchemy adapters so importing ports stays framework-free."""
    if name == "BaseRepository":
        from app.repositories.base import BaseRepository

        return BaseRepository
    if name == "SQLAlchemyBuildingRepository":
        from app.repositories.building_repo import SQLAlchemyBuildingRepository

        return SQLAlchemyBuildingRepository
    if name == "SQLAlchemyIAMRepository":
        from app.repositories.iam_repo import SQLAlchemyIAMRepository

        return SQLAlchemyIAMRepository
    if name == "SQLAlchemyIngestionRepository":
        from app.repositories.ingestion_repo import SQLAlchemyIngestionRepository

        return SQLAlchemyIngestionRepository
    if name == "SQLAlchemyLedgerRepository":
        from app.repositories.ledger_repo import SQLAlchemyLedgerRepository

        return SQLAlchemyLedgerRepository
    if name == "SQLAlchemyRentRepository":
        from app.repositories.rent_repo import SQLAlchemyRentRepository

        return SQLAlchemyRentRepository
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
