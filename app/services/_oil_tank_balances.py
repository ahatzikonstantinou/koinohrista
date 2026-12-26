"""Read and maintain physical oil tank measurements."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Any

from app.domain.building import BuildingRecord, OilTankBalanceRecord
from app.engines._common import EngineValidationError
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode
from app.services._oil_helpers import (
    OilTankBalanceView,
    OilValidationError,
    balance_audit_snapshot,
    compute_tank_balance_metrics,
)
from app.services._property_auth import normalize_uuid_or_404
from app.services._property_helpers import UNSET


_VALID_MEASUREMENT_TYPES: frozenset[str] = frozenset({"periodic", "move_out", "move_in", "handover"})


class _OilTankBalancesMixin:
    """Read and maintain physical oil tank measurements."""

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
