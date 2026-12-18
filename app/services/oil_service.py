"""Hexagonal service for Heating Oil Purchases and Tank Balances.

Enforces ``BUILDING_SILO`` write authorization with Zero Enumeration, strict
``has_oil_tank == False -> HTTP 400`` (``ModuleDisabledError``) guard,
bidirectional Decimal purchase calculations, ``cm -> liters`` tank conversion
and FIFO valuation via ``inventory_settlement_engine``, and append-only
``IamAuditLog`` entries.
Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Any

from app.countries import CountryRegistry
from app.domain.building import BuildingRecord, OilPurchaseRecord, OilTankBalanceRecord
from app.domain.iam import IamAuditLogRecord
from app.engines._common import EngineValidationError
from app.engines.inventory_settlement_engine import (
    calculate_oil_purchase_fields,
    require_oil_tank_enabled,
)
from app.iam._auth_helpers import utcnow
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.services._oil_helpers import (
    OilError,
    OilPurchaseView,
    OilTankBalanceView,
    OilValidationError,
    balance_audit_snapshot,
    clean_optional_text as _clean_text,
    compute_tank_balance_metrics,
    purchase_audit_snapshot,
    resolve_updated_purchase_amounts,
)
from app.services._property_auth import (
    authorize_silo,
    ensure_utc,
    normalize_uuid_or_404,
    resolve_org_and_user,
)
from app.services._property_helpers import UNSET

__all__ = [
    "OilError",
    "OilPurchaseView",
    "OilService",
    "OilTankBalanceView",
    "OilValidationError",
]

_VALID_MEASUREMENT_TYPES: frozenset[str] = frozenset({"periodic", "move_out", "move_in", "handover"})


class OilService:
    """Hexagonal CRUD service for building heating-oil purchases and tank balances."""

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
        self._country_registry = CountryRegistry()

    def _now(self) -> datetime:
        return ensure_utc(self._now_fn())

    def _audit(
        self,
        *,
        org_id: int,
        user_id: int | None,
        action: str,
        entity_type: str,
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
                entity_type=entity_type,
                entity_uuid=entity_uuid,
                old_value_json=old_val,
                new_value_json=new_val,
            )
        )

    def _require_building_with_oil(
        self,
        actor: ActorContext,
        building_uuid: str,
        *,
        mode: AccessMode,
        ip_address: str | None,
    ) -> tuple[int, int, BuildingRecord, Any]:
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
        config = self._country_registry.resolve(bld.country_code, building_overrides=bld.module_overrides)
        require_oil_tank_enabled(config=config, building=bld)
        return org.id, user.id, bld, config

    @staticmethod
    def _clean_opt(value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return _clean_text(value)

    # --- Oil Purchases ---

    def list_oil_purchases(
        self,
        actor: ActorContext,
        building_uuid: str,
        *,
        billing_year: int | None = None,
        billing_month: int | None = None,
        ip_address: str | None = None,
    ) -> list[OilPurchaseView]:
        org_id, _, bld, _ = self._require_building_with_oil(
            actor, building_uuid, mode=AccessMode.READ, ip_address=ip_address
        )
        assert bld.id is not None
        rows = self._building_repo.list_oil_purchases(
            bld.id, billing_year=billing_year, billing_month=billing_month, organization_id=org_id
        )
        return [OilPurchaseView(purchase=p, building_uuid=bld.public_uuid) for p in rows]

    def create_oil_purchase(
        self,
        actor: ActorContext,
        building_uuid: str,
        *,
        purchase_date: date,
        liters: Decimal | int | str | float | None = None,
        price_per_liter: Decimal | int | str | float | None = None,
        total_cost: Decimal | int | str | float | None = None,
        supplier_name: str | None = None,
        invoice_number: str | None = None,
        notes: str | None = None,
        ip_address: str | None = None,
    ) -> OilPurchaseView:
        org_id, user_id, bld, _ = self._require_building_with_oil(
            actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert bld.id is not None
        try:
            calc = calculate_oil_purchase_fields(
                liters=liters, price_per_liter=price_per_liter, total_cost=total_cost
            )
        except EngineValidationError as exc:
            raise OilValidationError(str(exc)) from exc

        created = self._building_repo.create_oil_purchase(
            OilPurchaseRecord(
                organization_id=org_id,
                building_id=bld.id,
                purchase_date=purchase_date,
                liters=calc.liters,
                price_per_liter=calc.price_per_liter,
                total_cost=calc.total_cost,
                supplier_name=self._clean_opt(supplier_name),
                invoice_number=self._clean_opt(invoice_number),
                billing_year=purchase_date.year,
                billing_month=purchase_date.month,
                remaining_liters=calc.liters,
                notes=self._clean_opt(notes),
            )
        )
        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="oil_purchase.create",
            entity_type="oil_purchase",
            entity_uuid=created.public_uuid,
            ip=ip_address,
            new_val=purchase_audit_snapshot(created, building_uuid=bld.public_uuid),
        )
        return OilPurchaseView(purchase=created, building_uuid=bld.public_uuid)


    def update_oil_purchase(
        self,
        actor: ActorContext,
        building_uuid: str,
        purchase_uuid: str,
        *,
        purchase_date: Any = UNSET,
        liters: Any = UNSET,
        price_per_liter: Any = UNSET,
        total_cost: Any = UNSET,
        supplier_name: Any = UNSET,
        invoice_number: Any = UNSET,
        notes: Any = UNSET,
        ip_address: str | None = None,
    ) -> OilPurchaseView:
        org_id, user_id, bld, _ = self._require_building_with_oil(
            actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert bld.id is not None
        existing = self._building_repo.get_oil_purchase_by_uuid(
            normalize_uuid_or_404(purchase_uuid), organization_id=org_id
        )
        if existing is None or existing.building_id != bld.id:
            raise SiloAccessDeniedError("Target not found.")

        try:
            new_liters, new_price, new_total = resolve_updated_purchase_amounts(
                existing, liters=liters, price_per_liter=price_per_liter, total_cost=total_cost
            )
        except EngineValidationError as exc:
            raise OilValidationError(str(exc)) from exc

        new_date = existing.purchase_date if purchase_date is UNSET or purchase_date is None else purchase_date
        updated_rec = replace(
            existing,
            purchase_date=new_date,
            billing_year=new_date.year,
            billing_month=new_date.month,
            liters=new_liters,
            price_per_liter=new_price,
            total_cost=new_total,
            remaining_liters=new_liters if existing.remaining_liters == existing.liters else existing.remaining_liters,
            supplier_name=existing.supplier_name if supplier_name is UNSET else self._clean_opt(supplier_name),
            invoice_number=existing.invoice_number if invoice_number is UNSET else self._clean_opt(invoice_number),
            notes=existing.notes if notes is UNSET else self._clean_opt(notes),
        )
        saved = self._building_repo.update_oil_purchase(updated_rec, organization_id=org_id)
        if saved is None:
            raise SiloAccessDeniedError("Target not found.")

        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="oil_purchase.update",
            entity_type="oil_purchase",
            entity_uuid=saved.public_uuid,
            ip=ip_address,
            old_val=purchase_audit_snapshot(existing),
            new_val=purchase_audit_snapshot(saved),
        )

        return OilPurchaseView(purchase=saved, building_uuid=bld.public_uuid)

    def delete_oil_purchase(
        self,
        actor: ActorContext,
        building_uuid: str,
        purchase_uuid: str,
        *,
        ip_address: str | None = None,
    ) -> None:
        org_id, user_id, bld, _ = self._require_building_with_oil(
            actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert bld.id is not None
        existing = self._building_repo.get_oil_purchase_by_uuid(
            normalize_uuid_or_404(purchase_uuid), organization_id=org_id
        )
        if existing is None or existing.building_id != bld.id:
            raise SiloAccessDeniedError("Target not found.")

        if not self._building_repo.delete_oil_purchase(existing.public_uuid, organization_id=org_id):
            raise SiloAccessDeniedError("Target not found.")
        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="oil_purchase.delete",
            entity_type="oil_purchase",
            entity_uuid=existing.public_uuid,
            ip=ip_address,
            old_val={
                "building_uuid": bld.public_uuid,
                "purchase_date": existing.purchase_date.isoformat(),
                "liters": str(existing.liters),
                "total_cost": str(existing.total_cost),
            },
        )

    # --- Oil Tank Balances ---

    def list_oil_tank_balances(
        self,
        actor: ActorContext,
        building_uuid: str,
        *,
        measurement_type: str | None = None,
        ip_address: str | None = None,
    ) -> list[OilTankBalanceView]:
        org_id, _, bld, _ = self._require_building_with_oil(
            actor, building_uuid, mode=AccessMode.READ, ip_address=ip_address
        )
        assert bld.id is not None
        rows = self._building_repo.list_oil_tank_balances(
            bld.id, measurement_type=measurement_type, organization_id=org_id
        )
        return [OilTankBalanceView(balance=b, building_uuid=bld.public_uuid) for b in rows]

    def record_oil_tank_balance(
        self,
        actor: ActorContext,
        building_uuid: str,
        *,
        measurement_date: date,
        height_cm: Decimal | int | str | float | None = None,
        liters: Decimal | int | str | float | None = None,
        measurement_type: str = "periodic",
        notes: str | None = None,
        ip_address: str | None = None,
    ) -> OilTankBalanceView:
        org_id, user_id, bld, config = self._require_building_with_oil(
            actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert bld.id is not None

        if measurement_type not in _VALID_MEASUREMENT_TYPES:
            raise OilValidationError(f"Unsupported measurement_type {measurement_type!r}.")
        level_cm_val, effective_liters, unit_price, estimated_value, ref_purchase_id = (
            self._resolve_tank_balance_metrics(
                org_id=org_id, bld=bld, config=config, height_cm=height_cm, liters=liters
            )
        )
        measured_at = datetime.combine(measurement_date, time.min, tzinfo=timezone.utc)
        created = self._building_repo.record_oil_tank_balance(
            OilTankBalanceRecord(
                organization_id=org_id,
                building_id=bld.id,
                measured_at=measured_at,
                level_cm=level_cm_val,
                liters=effective_liters,
                unit_price=unit_price,
                estimated_value=estimated_value,
                measurement_type=measurement_type,
                reference_purchase_id=ref_purchase_id,
                notes=self._clean_opt(notes),
            )
        )
        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="oil_tank_balance.create",
            entity_type="oil_tank_balance",
            entity_uuid=created.public_uuid,
            ip=ip_address,
            new_val=balance_audit_snapshot(created, building_uuid=bld.public_uuid),
        )
        return OilTankBalanceView(balance=created, building_uuid=bld.public_uuid)


    def _resolve_tank_balance_metrics(
        self,
        *,
        org_id: int,
        bld: BuildingRecord,
        config: Any,
        height_cm: Decimal | int | str | float | None,
        liters: Decimal | int | str | float | None,
    ) -> tuple[Decimal | None, Decimal, Decimal | None, Decimal, int | None]:
        assert bld.id is not None
        purchases = self._building_repo.list_oil_purchases(bld.id, organization_id=org_id)
        try:
            return compute_tank_balance_metrics(
                bld=bld, config=config, purchases=purchases, height_cm=height_cm, liters=liters
            )
        except EngineValidationError as exc:
            raise OilValidationError(str(exc)) from exc


    def update_oil_tank_balance(
        self,
        actor: ActorContext,
        building_uuid: str,
        balance_uuid: str,
        *,
        measurement_date: Any = UNSET,
        height_cm: Any = UNSET,
        liters: Any = UNSET,
        notes: Any = UNSET,
        ip_address: str | None = None,
    ) -> OilTankBalanceView:
        org_id, user_id, bld, config = self._require_building_with_oil(
            actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert bld.id is not None
        existing = self._building_repo.get_oil_tank_balance_by_uuid(
            normalize_uuid_or_404(balance_uuid), organization_id=org_id
        )
        if existing is None or existing.building_id != bld.id:
            raise SiloAccessDeniedError("Target not found.")

        h_arg = existing.level_cm if height_cm is UNSET else height_cm
        l_arg = (existing.liters if height_cm is UNSET else None) if liters is UNSET else liters
        level_cm_val, effective_liters, unit_price, estimated_value, ref_purchase_id = (
            self._resolve_tank_balance_metrics(
                org_id=org_id, bld=bld, config=config, height_cm=h_arg, liters=l_arg
            )
        )
        new_date = (
            existing.measured_at.date()
            if measurement_date is UNSET or measurement_date is None
            else measurement_date
        )
        updated_rec = replace(
            existing,
            measured_at=datetime.combine(new_date, time.min, tzinfo=timezone.utc),
            level_cm=level_cm_val,
            liters=effective_liters,
            unit_price=unit_price,
            estimated_value=estimated_value,
            reference_purchase_id=ref_purchase_id,
            notes=existing.notes if notes is UNSET else self._clean_opt(notes),
        )
        saved = self._building_repo.update_oil_tank_balance(updated_rec, organization_id=org_id)
        if saved is None:
            raise SiloAccessDeniedError("Target not found.")

        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="oil_tank_balance.update",
            entity_type="oil_tank_balance",
            entity_uuid=saved.public_uuid,
            ip=ip_address,
            old_val=balance_audit_snapshot(existing),
            new_val=balance_audit_snapshot(saved),
        )

        return OilTankBalanceView(balance=saved, building_uuid=bld.public_uuid)

    def delete_oil_tank_balance(
        self,
        actor: ActorContext,
        building_uuid: str,
        balance_uuid: str,
        *,
        ip_address: str | None = None,
    ) -> None:
        org_id, user_id, bld, _ = self._require_building_with_oil(
            actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert bld.id is not None
        existing = self._building_repo.get_oil_tank_balance_by_uuid(
            normalize_uuid_or_404(balance_uuid), organization_id=org_id
        )
        if existing is None or existing.building_id != bld.id:
            raise SiloAccessDeniedError("Target not found.")

        if not self._building_repo.delete_oil_tank_balance(existing.public_uuid, organization_id=org_id):
            raise SiloAccessDeniedError("Target not found.")
        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="oil_tank_balance.delete",
            entity_type="oil_tank_balance",
            entity_uuid=existing.public_uuid,
            ip=ip_address,
            old_val={
                "building_uuid": bld.public_uuid,
                "measurement_date": existing.measured_at.date().isoformat(),
                "liters": str(existing.liters),
                "estimated_value": str(existing.estimated_value),
            },
        )
