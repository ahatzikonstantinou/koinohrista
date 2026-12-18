"""Hexagonal service for Building Tasks (maintenance, repairs, inspections, admin tasks).

Enforces ``BUILDING_SILO`` authorization with Zero Enumeration (HTTP 404 for tenants
and unauthorized actors), Decimal cost quantization, and append-only ``IamAuditLog``.
Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.domain.building import BuildingRecord, BuildingTaskRecord
from app.domain.iam import IamAuditLogRecord
from app.engines._common import EngineValidationError, quantize_money, to_decimal
from app.iam._auth_helpers import utcnow
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.services._property_auth import (
    authorize_silo,
    ensure_utc,
    normalize_uuid_or_404,
    resolve_org_and_user,
)
from app.services._property_helpers import UNSET

_VALID_CATEGORIES: frozenset[str] = frozenset({"maintenance", "repair", "inspection", "cleaning", "legal", "other"})
_VALID_PRIORITIES: frozenset[str] = frozenset({"low", "normal", "high", "urgent"})
_VALID_STATUSES: frozenset[str] = frozenset({"open", "in_progress", "completed", "cancelled"})


class BuildingTaskError(Exception):
    """Base application error for building tasks."""

    http_status: int = 400
    error_key: str = "errors.building_task_failed"


class BuildingTaskValidationError(BuildingTaskError):
    """Raised when building task inputs violate domain rules (HTTP 422)."""

    http_status: int = 422
    error_key: str = "errors.building_task_validation_failed"


@dataclass(frozen=True, slots=True)
class BuildingTaskView:
    """BuildingTask projection with parent building public UUID."""

    task: BuildingTaskRecord
    building_uuid: str


class BuildingTaskService:
    """Hexagonal CRUD service for building-level tasks."""

    def __init__(
        self,
        *,
        building_repo: BuildingRepositoryPort,
        iam_repo: IAMRepositoryPort,
        policy_engine: SiloPolicyEngine | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._building_repo = building_repo
        self._iam_repo = iam_repo
        self._policy_engine = policy_engine or SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else utcnow

    def _now(self) -> datetime:
        return ensure_utc(self._now_fn())

    def _audit(
        self,
        *,
        org_id: int,
        user_id: int | None,
        action: str,
        entity_uuid: str,
        ip: str | None = None,
        old_val: dict[str, Any] | None = None,
        new_val: dict[str, Any] | None = None,
    ) -> None:
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org_id,
                actor_user_id=user_id,
                ip_address=ip,
                action=action,
                entity_type="building_task",
                entity_uuid=entity_uuid,
                old_value_json=old_val,
                new_value_json=new_val,
            )
        )

    def _require_building(
        self,
        actor: ActorContext,
        building_uuid: str,
        *,
        mode: AccessMode,
        ip_address: str | None,
    ) -> tuple[int, int, BuildingRecord]:
        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        bld = self._building_repo.get_building_by_uuid(normalize_uuid_or_404(building_uuid), organization_id=org.id)
        if bld is None or bld.id is None or not bld.is_active:
            raise SiloAccessDeniedError("Target not found.")
        authorize_silo(
            actor=actor,
            org=org,
            user=user,
            normalized_role=role,
            silo=DataSilo.BUILDING_SILO,
            target=PolicyTarget(building_uuid=bld.public_uuid),
            mode=mode,
            iam_repo=self._iam_repo,
            policy_engine=self._policy_engine,
            now=self._now(),
            ip_address=ip_address,
        )
        return org.id, user.id, bld

    @staticmethod
    def _clean_opt(value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @staticmethod
    def _clean_title(title: str) -> str:
        cleaned = title.strip()
        if not cleaned:
            raise BuildingTaskValidationError("Task title must not be empty.")
        return cleaned

    @staticmethod
    def _parse_cost(value: Decimal | int | str | float | None) -> Decimal | None:
        if value is None:
            return None
        try:
            cost = quantize_money(to_decimal(value, field_name="estimated_cost"), decimals=2)
        except EngineValidationError as exc:
            raise BuildingTaskValidationError(str(exc)) from exc
        if cost < 0:
            raise BuildingTaskValidationError("estimated_cost must be non-negative.")
        return cost

    def list_tasks(
        self,
        actor: ActorContext,
        building_uuid: str,
        *,
        status: str | None = None,
        ip_address: str | None = None,
    ) -> list[BuildingTaskView]:
        org_id, _, bld = self._require_building(actor, building_uuid, mode=AccessMode.READ, ip_address=ip_address)
        assert bld.id is not None
        if status is not None and status not in _VALID_STATUSES:
            raise BuildingTaskValidationError(f"Unsupported task status {status!r}.")
        rows = self._building_repo.list_building_tasks(bld.id, status=status, organization_id=org_id)
        return [BuildingTaskView(task=t, building_uuid=bld.public_uuid) for t in rows]

    def create_task(
        self,
        actor: ActorContext,
        building_uuid: str,
        *,
        title: str,
        description: str | None = None,
        category: str = "maintenance",
        priority: str = "normal",
        status: str = "open",
        due_date: date | None = None,
        assignee_name: str | None = None,
        estimated_cost: Decimal | int | str | float | None = None,
        notes: str | None = None,
        ip_address: str | None = None,
    ) -> BuildingTaskView:
        org_id, user_id, bld = self._require_building(actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert bld.id is not None
        if category not in _VALID_CATEGORIES:
            raise BuildingTaskValidationError(f"Unsupported task category {category!r}.")
        if priority not in _VALID_PRIORITIES:
            raise BuildingTaskValidationError(f"Unsupported task priority {priority!r}.")
        if status not in _VALID_STATUSES:
            raise BuildingTaskValidationError(f"Unsupported task status {status!r}.")

        clean_title = self._clean_title(title)
        cost_val = self._parse_cost(estimated_cost)
        completed_at = self._now() if status == "completed" else None

        created = self._building_repo.create_building_task(
            BuildingTaskRecord(
                organization_id=org_id,
                building_id=bld.id,
                created_by_user_id=user_id,
                title=clean_title,
                description=self._clean_opt(description),
                category=category,
                priority=priority,
                status=status,
                due_date=due_date,
                completed_at=completed_at,
                assignee_name=self._clean_opt(assignee_name),
                estimated_cost=cost_val,
                notes=self._clean_opt(notes),
            )
        )
        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="building_task.create",
            entity_uuid=created.public_uuid,
            ip=ip_address,
            new_val={"building_uuid": bld.public_uuid, "title": created.title, "status": created.status},
        )
        return BuildingTaskView(task=created, building_uuid=bld.public_uuid)

    def update_task(
        self,
        actor: ActorContext,
        building_uuid: str,
        task_uuid: str,
        *,
        title: Any = UNSET,
        description: Any = UNSET,
        category: Any = UNSET,
        priority: Any = UNSET,
        status: Any = UNSET,
        due_date: Any = UNSET,
        assignee_name: Any = UNSET,
        estimated_cost: Any = UNSET,
        notes: Any = UNSET,
        ip_address: str | None = None,
    ) -> BuildingTaskView:
        org_id, user_id, bld = self._require_building(actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert bld.id is not None
        existing = self._building_repo.get_building_task_by_uuid(
            normalize_uuid_or_404(task_uuid), organization_id=org_id
        )
        if existing is None or existing.building_id != bld.id:
            raise SiloAccessDeniedError("Target not found.")

        new_title = existing.title if title is UNSET else self._clean_title(title)
        new_category = existing.category if category is UNSET or category is None else category
        new_priority = existing.priority if priority is UNSET or priority is None else priority
        new_status = existing.status if status is UNSET or status is None else status
        if new_category not in _VALID_CATEGORIES:
            raise BuildingTaskValidationError(f"Unsupported task category {new_category!r}.")
        if new_priority not in _VALID_PRIORITIES:
            raise BuildingTaskValidationError(f"Unsupported task priority {new_priority!r}.")
        if new_status not in _VALID_STATUSES:
            raise BuildingTaskValidationError(f"Unsupported task status {new_status!r}.")

        new_cost = existing.estimated_cost if estimated_cost is UNSET else self._parse_cost(estimated_cost)
        if new_status == "completed" and existing.status != "completed":
            new_completed_at: datetime | None = self._now()
        elif new_status != "completed":
            new_completed_at = None
        else:
            new_completed_at = existing.completed_at

        updated_rec = replace(
            existing,
            title=new_title,
            description=existing.description if description is UNSET else self._clean_opt(description),
            category=new_category,
            priority=new_priority,
            status=new_status,
            due_date=existing.due_date if due_date is UNSET else due_date,
            completed_at=new_completed_at,
            assignee_name=existing.assignee_name if assignee_name is UNSET else self._clean_opt(assignee_name),
            estimated_cost=new_cost,
            notes=existing.notes if notes is UNSET else self._clean_opt(notes),
        )
        saved = self._building_repo.update_building_task(updated_rec, organization_id=org_id)
        if saved is None:
            raise SiloAccessDeniedError("Target not found.")

        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="building_task.update",
            entity_uuid=saved.public_uuid,
            ip=ip_address,
            old_val={"title": existing.title, "status": existing.status, "priority": existing.priority},
            new_val={"title": saved.title, "status": saved.status, "priority": saved.priority},
        )
        return BuildingTaskView(task=saved, building_uuid=bld.public_uuid)

    def delete_task(
        self,
        actor: ActorContext,
        building_uuid: str,
        task_uuid: str,
        *,
        ip_address: str | None = None,
    ) -> None:
        org_id, user_id, bld = self._require_building(actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert bld.id is not None
        existing = self._building_repo.get_building_task_by_uuid(
            normalize_uuid_or_404(task_uuid), organization_id=org_id
        )
        if existing is None or existing.building_id != bld.id:
            raise SiloAccessDeniedError("Target not found.")
        if not self._building_repo.delete_building_task(existing.public_uuid, organization_id=org_id):
            raise SiloAccessDeniedError("Target not found.")
        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="building_task.delete",
            entity_uuid=existing.public_uuid,
            ip=ip_address,
            old_val={"building_uuid": bld.public_uuid, "title": existing.title, "status": existing.status},
        )
