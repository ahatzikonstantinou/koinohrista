"""FastAPI v2 Reports Router (``/api/v2/reports/*``).

Strictly Read-Only synchronous ``def`` endpoints executed in FastAPI's threadpool,
enforcing 3-Silo RBAC + Zero Enumeration (HTTP 404) via ``SiloPolicyEngine``
for ``accountant``, ``org_admin``, ``building_admin`` (``BUILDING_SILO``) and
``unit_owner`` / ``co_owner`` / ``property_manager`` (``OWNERSHIP_SILO``).
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.engines._common import EngineError
from app.iam.dependencies import (
    get_building_repository,
    get_current_actor,
    get_iam_repository,
    get_rent_repository,
    get_silo_policy_engine,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters import ReportsPresenter, ReportsViewModel
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort
from app.routers._ingestion_deps import get_ledger_repository

router = APIRouter(prefix="/api/v2/reports", tags=["reports-v2"])


@router.get("/summary", response_model=ReportsViewModel)
def get_reports_summary(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    building_uuid: str = Query(...),
    year: int | None = Query(default=None, ge=2000, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    scope: Literal["period", "year"] = Query(default="period"),
    apartment_uuid: str | None = Query(default=None),
) -> ReportsViewModel:
    """Return strictly Read-Only Silo-scoped financial summary for ``building_uuid``."""
    presenter = ReportsPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        rent_repo=rent_repo,
        policy_engine=policy_engine,
    )
    try:
        return presenter.present(
            actor,
            building_uuid=building_uuid,
            year=year,
            month=month,
            scope=scope,
            apartment_uuid=apartment_uuid,
        )
    except SiloAccessDeniedError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found") from exc
    except EngineError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc
