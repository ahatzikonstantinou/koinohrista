"""Read and maintain physical oil tank measurements and purchase-linked levels."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Any

from app.domain.building import BuildingRecord, OilPurchaseRecord, OilTankBalanceRecord
from app.engines._common import EngineValidationError
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode
from app.services._oil_helpers import (
    OilConflictError,
    OilTankBalanceView,
    OilValidationError,
    balance_audit_snapshot,
    compute_tank_balance_metrics,
    purchase_level_measured_at,
    resolve_purchase_level_action,
)
from app.services._property_auth import normalize_uuid_or_404
from app.services._property_helpers import UNSET


_VALID_MEASUREMENT_TYPES: frozenset[str] = frozenset({"periodic", "move_out", "move_in", "handover"})


def _filter_fifo_purchases(
    all_purchases: list[OilPurchaseRecord],
    *,
    measurement_type: str,
    target_date: date,
    source_purchase_id: int | None,
) -> list[OilPurchaseRecord]:
    if source_purchase_id is None:
        return all_purchases
    if measurement_type == "purchase_before":
        return [
            p for p in all_purchases
            if p.id != source_purchase_id and p.purchase_date <= target_date
        ]
    if measurement_type == "purchase_after":
        return [p for p in all_purchases if p.purchase_date <= target_date]
    return all_purchases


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
        purchase_uuid_by_id: dict[int, str] = {}
        if any(b.source_purchase_id is not None for b in rows):
            purchases = self._building_repo.list_oil_purchases(bld.id, organization_id=org_id)
            purchase_uuid_by_id = {p.id: p.public_uuid for p in purchases if p.id is not None}
        return [
            OilTankBalanceView(
                balance=b,
                building_uuid=bld.public_uuid,
                source_purchase_uuid=(
                    purchase_uuid_by_id.get(b.source_purchase_id)
                    if b.source_purchase_id is not None
                    else None
                ),
            )
            for b in rows
        ]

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
        allow_reverse_cm: bool = False,
        purchases: list[OilPurchaseRecord] | None = None,
    ) -> tuple[Decimal | None, Decimal, Decimal | None, Decimal, int | None]:
        assert bld.id is not None
        fifo_purchases = (
            purchases
            if purchases is not None
            else self._building_repo.list_oil_purchases(bld.id, organization_id=org_id)
        )
        try:
            return compute_tank_balance_metrics(
                bld=bld,
                config=config,
                purchases=fifo_purchases,
                height_cm=height_cm,
                liters=liters,
                allow_reverse_cm=allow_reverse_cm,
            )
        except EngineValidationError as exc:
            raise OilValidationError(str(exc)) from exc

    def _resolve_source_purchase_uuid(
        self,
        *,
        org_id: int,
        bld_id: int,
        source_purchase_id: int | None,
    ) -> str | None:
        if source_purchase_id is None:
            return None
        for p in self._building_repo.list_oil_purchases(bld_id, organization_id=org_id):
            if p.id == source_purchase_id:
                return p.public_uuid
        return None

    def _validate_purchase_level_inputs(
        self,
        *,
        bld: BuildingRecord,
        config: Any,
        level_before_cm: Any,
        liters_before: Any,
        level_after_cm: Any,
        liters_after: Any,
        existing_before: OilTankBalanceRecord | None = None,
        existing_after: OilTankBalanceRecord | None = None,
        is_create: bool,
    ) -> tuple[tuple[str, Any, Any], tuple[str, Any, Any]]:
        before_plan = resolve_purchase_level_action(level_before_cm, liters_before, is_create=is_create)
        after_plan = resolve_purchase_level_action(level_after_cm, liters_after, is_create=is_create)

        before_liters: Decimal | None = existing_before.liters if existing_before is not None else None
        after_liters: Decimal | None = existing_after.liters if existing_after is not None else None

        if before_plan[0] == "delete":
            before_liters = None
        elif before_plan[0] == "upsert":
            try:
                _, before_liters, _, _, _ = compute_tank_balance_metrics(
                    bld=bld,
                    config=config,
                    purchases=[],
                    height_cm=before_plan[1],
                    liters=before_plan[2],
                    allow_reverse_cm=True,
                )
            except EngineValidationError as exc:
                raise OilValidationError(str(exc)) from exc

        if after_plan[0] == "delete":
            after_liters = None
        elif after_plan[0] == "upsert":
            try:
                _, after_liters, _, _, _ = compute_tank_balance_metrics(
                    bld=bld,
                    config=config,
                    purchases=[],
                    height_cm=after_plan[1],
                    liters=after_plan[2],
                    allow_reverse_cm=True,
                )
            except EngineValidationError as exc:
                raise OilValidationError(str(exc)) from exc

        if before_liters is not None and after_liters is not None and after_liters < before_liters:
            raise OilValidationError(
                f"Tank level after purchase ({after_liters} L) must be >= level before ({before_liters} L)."
            )
        return before_plan, after_plan

    def _sync_purchase_tank_balances(
        self,
        *,
        org_id: int,
        user_id: int,
        bld: BuildingRecord,
        config: Any,
        purchase: OilPurchaseRecord,
        before_plan: tuple[str, Any, Any],
        after_plan: tuple[str, Any, Any],
        existing_before: OilTankBalanceRecord | None = None,
        existing_after: OilTankBalanceRecord | None = None,
        ip_address: str | None = None,
    ) -> tuple[OilTankBalanceRecord | None, OilTankBalanceRecord | None]:
        assert bld.id is not None and purchase.id is not None
        all_purchases = self._building_repo.list_oil_purchases(bld.id, organization_id=org_id)
        results: list[OilTankBalanceRecord | None] = []

        for mtype, plan, existing in (
            ("purchase_before", before_plan, existing_before),
            ("purchase_after", after_plan, existing_after),
        ):
            action, cm_in, liters_in = plan
            if action == "delete":
                if existing is not None:
                    self._building_repo.delete_oil_tank_balance(existing.public_uuid, organization_id=org_id)
                    self._audit(
                        org_id=org_id,
                        user_id=user_id,
                        action="oil_tank_balance.delete",
                        entity_type="oil_tank_balance",
                        entity_uuid=existing.public_uuid,
                        ip=ip_address,
                        old_val=balance_audit_snapshot(
                            existing,
                            building_uuid=bld.public_uuid,
                            source_purchase_uuid=purchase.public_uuid,
                        ),
                    )
                results.append(None)
                continue

            if action == "keep" and existing is None:
                results.append(None)
                continue

            fifo_purchases = _filter_fifo_purchases(
                all_purchases,
                measurement_type=mtype,
                target_date=purchase.purchase_date,
                source_purchase_id=purchase.id,
            )
            measured_at = purchase_level_measured_at(purchase.purchase_date, mtype)
            if action == "keep":
                assert existing is not None
                level_cm_val, effective_liters, unit_price, estimated_value, ref_purchase_id = (
                    self._resolve_tank_balance_metrics(
                        org_id=org_id,
                        bld=bld,
                        config=config,
                        height_cm=existing.level_cm,
                        liters=existing.liters,
                        allow_reverse_cm=False,
                        purchases=fifo_purchases,
                    )
                )
            else:
                level_cm_val, effective_liters, unit_price, estimated_value, ref_purchase_id = (
                    self._resolve_tank_balance_metrics(
                        org_id=org_id,
                        bld=bld,
                        config=config,
                        height_cm=cm_in,
                        liters=liters_in,
                        allow_reverse_cm=True,
                        purchases=fifo_purchases,
                    )
                )

            if existing is None:
                created = self._building_repo.record_oil_tank_balance(
                    OilTankBalanceRecord(
                        organization_id=org_id,
                        building_id=bld.id,
                        measured_at=measured_at,
                        level_cm=level_cm_val,
                        liters=effective_liters,
                        unit_price=unit_price,
                        estimated_value=estimated_value,
                        measurement_type=mtype,
                        reference_purchase_id=ref_purchase_id,
                        source_purchase_id=purchase.id,
                        notes=None,
                    )
                )
                self._audit(
                    org_id=org_id,
                    user_id=user_id,
                    action="oil_tank_balance.create",
                    entity_type="oil_tank_balance",
                    entity_uuid=created.public_uuid,
                    ip=ip_address,
                    new_val=balance_audit_snapshot(
                        created,
                        building_uuid=bld.public_uuid,
                        source_purchase_uuid=purchase.public_uuid,
                    ),
                )
                results.append(created)
            else:
                updated_rec = replace(
                    existing,
                    measured_at=measured_at,
                    level_cm=level_cm_val,
                    liters=effective_liters,
                    unit_price=unit_price,
                    estimated_value=estimated_value,
                    reference_purchase_id=ref_purchase_id,
                    measurement_type=mtype,
                    source_purchase_id=purchase.id,
                )
                saved = self._building_repo.update_oil_tank_balance(updated_rec, organization_id=org_id)
                if saved is None:
                    raise SiloAccessDeniedError("Target not found.")
                if (
                    saved.measured_at != existing.measured_at
                    or saved.level_cm != existing.level_cm
                    or saved.liters != existing.liters
                    or saved.estimated_value != existing.estimated_value
                ):
                    self._audit(
                        org_id=org_id,
                        user_id=user_id,
                        action="oil_tank_balance.update",
                        entity_type="oil_tank_balance",
                        entity_uuid=saved.public_uuid,
                        ip=ip_address,
                        old_val=balance_audit_snapshot(existing, source_purchase_uuid=purchase.public_uuid),
                        new_val=balance_audit_snapshot(saved, source_purchase_uuid=purchase.public_uuid),
                    )
                results.append(saved)

        return results[0], results[1]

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

        is_purchase_linked = existing.source_purchase_id is not None
        if liters is not UNSET and liters is not None and height_cm is UNSET and is_purchase_linked:
            h_arg = None
            l_arg = liters
            allow_rev = True
        else:
            h_arg = existing.level_cm if height_cm is UNSET else height_cm
            l_arg = (existing.liters if height_cm is UNSET else None) if liters is UNSET else liters
            allow_rev = is_purchase_linked and h_arg is None and l_arg is not None

        new_date = (
            existing.measured_at.date()
            if measurement_date is UNSET or measurement_date is None
            else measurement_date
        )
        all_purchases = self._building_repo.list_oil_purchases(bld.id, organization_id=org_id)
        fifo_purchases = _filter_fifo_purchases(
            all_purchases,
            measurement_type=existing.measurement_type,
            target_date=new_date,
            source_purchase_id=existing.source_purchase_id,
        )
        level_cm_val, effective_liters, unit_price, estimated_value, ref_purchase_id = (
            self._resolve_tank_balance_metrics(
                org_id=org_id,
                bld=bld,
                config=config,
                height_cm=h_arg,
                liters=l_arg,
                allow_reverse_cm=allow_rev,
                purchases=fifo_purchases,
            )
        )

        if is_purchase_linked:
            assert existing.source_purchase_id is not None
            siblings = self._building_repo.list_oil_tank_balances_for_purchase(
                existing.source_purchase_id, organization_id=org_id
            )
            if existing.measurement_type == "purchase_before":
                after_sib = next((s for s in siblings if s.measurement_type == "purchase_after"), None)
                if after_sib is not None and after_sib.liters < effective_liters:
                    raise OilValidationError(
                        f"Tank level before purchase ({effective_liters} L) cannot exceed level after ({after_sib.liters} L)."
                    )
            elif existing.measurement_type == "purchase_after":
                before_sib = next((s for s in siblings if s.measurement_type == "purchase_before"), None)
                if before_sib is not None and effective_liters < before_sib.liters:
                    raise OilValidationError(
                        f"Tank level after purchase ({effective_liters} L) must be >= level before ({before_sib.liters} L)."
                    )
            new_measured_at = purchase_level_measured_at(new_date, existing.measurement_type)
        else:
            new_measured_at = datetime.combine(new_date, time.min, tzinfo=timezone.utc)

        updated_rec = replace(
            existing,
            measured_at=new_measured_at,
            level_cm=level_cm_val,
            liters=effective_liters,
            unit_price=unit_price,
            estimated_value=estimated_value,
            reference_purchase_id=ref_purchase_id,
            measurement_type=existing.measurement_type,
            source_purchase_id=existing.source_purchase_id,
            notes=existing.notes if notes is UNSET else self._clean_opt(notes),
        )
        saved = self._building_repo.update_oil_tank_balance(updated_rec, organization_id=org_id)
        if saved is None:
            raise SiloAccessDeniedError("Target not found.")

        source_purchase_uuid = (
            next((p.public_uuid for p in all_purchases if p.id == saved.source_purchase_id), None)
            if saved.source_purchase_id is not None
            else None
        )
        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="oil_tank_balance.update",
            entity_type="oil_tank_balance",
            entity_uuid=saved.public_uuid,
            ip=ip_address,
            old_val=balance_audit_snapshot(existing, source_purchase_uuid=source_purchase_uuid),
            new_val=balance_audit_snapshot(saved, source_purchase_uuid=source_purchase_uuid),
        )

        return OilTankBalanceView(
            balance=saved,
            building_uuid=bld.public_uuid,
            source_purchase_uuid=source_purchase_uuid,
        )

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
        if existing.source_purchase_id is not None:
            raise OilConflictError(
                "Cannot delete a tank measurement linked to an oil purchase. Update or delete the purchase instead."
            )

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
