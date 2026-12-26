"""Hexagonal service for Heating Oil Purchases and Tank Balances.

Enforces ``BUILDING_SILO`` write authorization with Zero Enumeration, strict
``has_oil_tank == False -> HTTP 400`` (``ModuleDisabledError``) guard,
bidirectional Decimal purchase calculations, ``cm -> liters`` tank conversion
and FIFO valuation via ``inventory_settlement_engine``, and append-only
``IamAuditLog`` entries.
Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.countries import CountryRegistry
from app.domain.building import (
    BuildingRecord,
    OilPurchaseAllocationRecord,
    OilPurchaseRecord,
    OilTankBalanceRecord,
)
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
from app.repositories.interfaces import (
    BuildingRepositoryPort,
    FinanceLedgerRepositoryPort,
    LedgerRepositoryPort,
)
from app.services.advance_service import AdvanceConflictError, AdvanceService, AdvanceValidationError
from app.services._oil_helpers import (
    OilConflictError,
    OilError,
    OilPurchaseView,
    OilTankBalanceView,
    OilValidationError,
    clean_optional_text as _clean_text,
    inspect_linked_oil_payments,
    purchase_audit_snapshot,
    resolve_updated_purchase_amounts,
    select_default_oil_profile,
)
from app.services._property_auth import (
    authorize_silo,
    ensure_utc,
    normalize_uuid_or_404,
    resolve_org_and_user,
)
from app.services._property_helpers import UNSET
from app.services._oil_purchase_allocations import _OilPurchaseAllocationsMixin
from app.services._oil_tank_balances import _OilTankBalancesMixin

__all__ = [
    "OilConflictError",
    "OilError",
    "OilPurchaseView",
    "OilService",
    "OilTankBalanceView",
    "OilValidationError",
]

class OilService(_OilPurchaseAllocationsMixin, _OilTankBalancesMixin):
    """Hexagonal CRUD service for building heating-oil purchases and tank balances."""

    def __init__(
        self,
        *,
        building_repo: BuildingRepositoryPort,
        iam_repo: IAMRepositoryPort,
        ledger_repo: LedgerRepositoryPort | None = None,
        finance_repo: FinanceLedgerRepositoryPort | None = None,
        policy_engine: SiloPolicyEngine | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._building_repo = building_repo
        self._iam_repo = iam_repo
        self._ledger_repo = ledger_repo
        self._finance_repo = finance_repo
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
        purchase_ids = [p.id for p in rows if p.id is not None]
        allocs_by_purchase: dict[int, list[OilPurchaseAllocationRecord]] = {}
        balances_by_purchase: dict[int, dict[str, OilTankBalanceRecord]] = {}
        if purchase_ids:
            for alloc in self._building_repo.list_oil_purchase_allocations_for_purchases(
                purchase_ids, organization_id=org_id
            ):
                allocs_by_purchase.setdefault(alloc.oil_purchase_id, []).append(alloc)
            for bal in self._building_repo.list_oil_tank_balances_for_purchases(
                purchase_ids, organization_id=org_id
            ):
                if bal.source_purchase_id is not None:
                    balances_by_purchase.setdefault(bal.source_purchase_id, {})[bal.measurement_type] = bal
        return [
            OilPurchaseView(
                purchase=p,
                building_uuid=bld.public_uuid,
                allocations=tuple(allocs_by_purchase.get(p.id, ())) if p.id is not None else (),
                before_balance=(
                    balances_by_purchase.get(p.id, {}).get("purchase_before")
                    if p.id is not None
                    else None
                ),
                after_balance=(
                    balances_by_purchase.get(p.id, {}).get("purchase_after")
                    if p.id is not None
                    else None
                ),
            )
            for p in rows
        ]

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
        allocation_profile_uuid: str | None = None,
        custom_weights: Mapping[str, Decimal | int | str | float] | None = None,
        level_before_cm: Decimal | int | str | float | None = None,
        liters_before: Decimal | int | str | float | None = None,
        level_after_cm: Decimal | int | str | float | None = None,
        liters_after: Decimal | int | str | float | None = None,
        advance_request_uuid: str | None = None,
        due_date: date | None = None,
        idempotency_key: str | None = None,
        ip_address: str | None = None,
    ) -> OilPurchaseView:
        org_id, user_id, bld, config = self._require_building_with_oil(
            actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert bld.id is not None
        try:
            calc = calculate_oil_purchase_fields(
                liters=liters, price_per_liter=price_per_liter, total_cost=total_cost
            )
        except EngineValidationError as exc:
            raise OilValidationError(str(exc)) from exc

        before_plan, after_plan = self._validate_purchase_level_inputs(
            bld=bld,
            config=config,
            level_before_cm=level_before_cm,
            liters_before=liters_before,
            level_after_cm=level_after_cm,
            liters_after=liters_after,
            is_create=True,
        )

        profile = self._resolve_allocation_profile(
            org_id=org_id, building_id=bld.id,
            allocation_profile_uuid=allocation_profile_uuid, custom_weights=custom_weights,
        )
        adv_req = None
        if advance_request_uuid is not None:
            if self._finance_repo is None or self._ledger_repo is None:
                raise OilValidationError(
                    "Advance settlement requires ledger_repo and finance_repo to be configured."
                )
            adv_req = self._finance_repo.get_advance_request_by_uuid(
                normalize_uuid_or_404(advance_request_uuid), organization_id=org_id
            )
            if adv_req is None or adv_req.building_id != bld.id:
                raise SiloAccessDeniedError("Target not found.")
            if adv_req.purpose_type != "oil_purchase":
                raise OilValidationError(
                    f"Advance request purpose_type must be 'oil_purchase', got {adv_req.purpose_type!r}."
                )
            if adv_req.status != "issued":
                raise OilConflictError(
                    f"Cannot settle advance request in status {adv_req.status!r}."
                )
            if adv_req.oil_purchase_id is not None:
                raise OilConflictError("Advance request is already linked to an oil purchase.")

        def _persist() -> tuple[
            OilPurchaseRecord,
            tuple[OilPurchaseAllocationRecord, ...],
            OilTankBalanceRecord | None,
            OilTankBalanceRecord | None,
        ]:
            created_rec = self._building_repo.create_oil_purchase(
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
            saved_allocs = self._sync_purchase_allocations_and_bills(
                org_id=org_id,
                bld=bld,
                purchase=created_rec,
                profile=profile,
                custom_weights=custom_weights,
                skip_bills=adv_req is not None,
            )
            before_bal, after_bal = self._sync_purchase_tank_balances(
                org_id=org_id,
                user_id=user_id,
                bld=bld,
                config=config,
                purchase=created_rec,
                before_plan=before_plan,
                after_plan=after_plan,
                ip_address=ip_address,
            )
            if adv_req is not None:
                assert self._finance_repo is not None and self._ledger_repo is not None
                adv_service = AdvanceService(
                    building_repo=self._building_repo,
                    ledger_repo=self._ledger_repo,
                    finance_repo=self._finance_repo,
                    iam_repo=self._iam_repo,
                    policy_engine=self._policy_engine,
                    now_fn=self._now_fn,
                )
                try:
                    adv_service.settle(
                        actor,
                        request_uuid=adv_req.public_uuid,
                        oil_purchase_uuid=created_rec.public_uuid,
                        actual_total_amount=created_rec.total_cost,
                        actual_shares_by_apartment={
                            a.apartment_id: a.allocated_amount for a in saved_allocs
                        },
                        settlement_date=purchase_date,
                        receivable_due_date=due_date,
                        notes=self._clean_opt(notes),
                        idempotency_key=idempotency_key,
                        ip_address=ip_address,
                    )
                except AdvanceConflictError as exc:
                    raise OilConflictError(str(exc)) from exc
                except AdvanceValidationError as exc:
                    raise OilValidationError(str(exc)) from exc
            return created_rec, saved_allocs, before_bal, after_bal

        if adv_req is not None and self._finance_repo is not None:
            with self._finance_repo.finance_transaction(org_id):
                created, allocs, before_bal, after_bal = _persist()
        else:
            created, allocs, before_bal, after_bal = _persist()

        audit_val = purchase_audit_snapshot(created, building_uuid=bld.public_uuid)
        if adv_req is not None:
            audit_val["advance_request_uuid"] = adv_req.public_uuid
        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="oil_purchase.create",
            entity_type="oil_purchase",
            entity_uuid=created.public_uuid,
            ip=ip_address,
            new_val=audit_val,
        )
        return OilPurchaseView(
            purchase=created,
            building_uuid=bld.public_uuid,
            allocations=allocs,
            before_balance=before_bal,
            after_balance=after_bal,
        )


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
        allocation_profile_uuid: Any = UNSET,
        custom_weights: Any = UNSET,
        level_before_cm: Any = UNSET,
        liters_before: Any = UNSET,
        level_after_cm: Any = UNSET,
        liters_after: Any = UNSET,
        ip_address: str | None = None,
    ) -> OilPurchaseView:
        org_id, user_id, bld, config = self._require_building_with_oil(
            actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert bld.id is not None
        existing = self._building_repo.get_oil_purchase_by_uuid(
            normalize_uuid_or_404(purchase_uuid), organization_id=org_id
        )
        if existing is None or existing.building_id != bld.id or existing.id is None:
            raise SiloAccessDeniedError("Target not found.")
        if self._linked_advance_request(org_id=org_id, building_id=bld.id, purchase_id=existing.id) is not None:
            raise OilConflictError(
                "Cannot modify oil purchase linked to a settled advance request."
            )

        existing_balances = self._building_repo.list_oil_tank_balances_for_purchase(
            existing.id, organization_id=org_id
        )
        existing_before = next((b for b in existing_balances if b.measurement_type == "purchase_before"), None)
        existing_after = next((b for b in existing_balances if b.measurement_type == "purchase_after"), None)
        before_plan, after_plan = self._validate_purchase_level_inputs(
            bld=bld,
            config=config,
            level_before_cm=level_before_cm,
            liters_before=liters_before,
            level_after_cm=level_after_cm,
            liters_after=liters_after,
            existing_before=existing_before,
            existing_after=existing_after,
            is_create=False,
        )

        try:
            new_liters, new_price, new_total = resolve_updated_purchase_amounts(
                existing, liters=liters, price_per_liter=price_per_liter, total_cost=total_cost
            )
        except EngineValidationError as exc:
            raise OilValidationError(str(exc)) from exc

        existing_allocs = self._building_repo.list_oil_purchase_allocations(existing.id, organization_id=org_id)
        if self._ledger_repo is not None and new_total < existing.total_cost:
            bill_ids = [a.expense_bill_id for a in existing_allocs if a.expense_bill_id is not None]
            verified_paid, _ = inspect_linked_oil_payments(
                ledger_repo=self._ledger_repo, org_id=org_id, bill_ids=bill_ids
            )
            if verified_paid > 0:
                raise OilConflictError(
                    "Cannot reduce oil purchase amount when verified payments exist on linked expense allocations."
                )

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

        prof_arg = None if allocation_profile_uuid is UNSET else allocation_profile_uuid
        weights_arg = None if custom_weights is UNSET else custom_weights
        if allocation_profile_uuid is UNSET and custom_weights is UNSET and existing_allocs:
            saved_prof_id = next((a.allocation_profile_id for a in existing_allocs if a.allocation_profile_id is not None), None)
            if saved_prof_id is not None:
                profiles = self._building_repo.list_allocation_profiles_for_building(bld.id, organization_id=org_id)
                profile = next((p for p in profiles if p.id == saved_prof_id), None) or select_default_oil_profile(profiles)
            else:
                profile = self._resolve_allocation_profile(
                    org_id=org_id, building_id=bld.id, allocation_profile_uuid=None, custom_weights=None
                )
        else:
            profile = self._resolve_allocation_profile(
                org_id=org_id, building_id=bld.id, allocation_profile_uuid=prof_arg, custom_weights=weights_arg
            )

        allocs = self._sync_purchase_allocations_and_bills(
            org_id=org_id, bld=bld, purchase=saved, profile=profile,
            custom_weights=weights_arg, existing_allocs=existing_allocs,
        )
        before_bal, after_bal = self._sync_purchase_tank_balances(
            org_id=org_id,
            user_id=user_id,
            bld=bld,
            config=config,
            purchase=saved,
            before_plan=before_plan,
            after_plan=after_plan,
            existing_before=existing_before,
            existing_after=existing_after,
            ip_address=ip_address,
        )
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

        return OilPurchaseView(
            purchase=saved,
            building_uuid=bld.public_uuid,
            allocations=allocs,
            before_balance=before_bal,
            after_balance=after_bal,
        )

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
        if existing is None or existing.building_id != bld.id or existing.id is None:
            raise SiloAccessDeniedError("Target not found.")
        if self._linked_advance_request(org_id=org_id, building_id=bld.id, purchase_id=existing.id) is not None:
            raise OilConflictError(
                "Cannot delete oil purchase linked to a settled advance request."
            )

        existing_allocs = self._building_repo.list_oil_purchase_allocations(existing.id, organization_id=org_id)
        bill_ids = [a.expense_bill_id for a in existing_allocs if a.expense_bill_id is not None]
        if self._ledger_repo is not None and bill_ids:
            verified_paid, has_pa = inspect_linked_oil_payments(
                ledger_repo=self._ledger_repo, org_id=org_id, bill_ids=bill_ids
            )
            if verified_paid > 0:
                raise OilConflictError(
                    "Cannot delete oil purchase with verified payments on linked expense allocations."
                )
            if has_pa:
                raise OilConflictError(
                    "Cannot delete oil purchase with payment allocations on linked expense allocations."
                )

        self._building_repo.delete_oil_purchase_allocations(existing.id, organization_id=org_id)
        if self._ledger_repo is not None and bill_ids:
            for bill_id in bill_ids:
                bill = self._ledger_repo.get_expense_bill_by_id(bill_id, organization_id=org_id)
                if bill is not None:
                    self._ledger_repo.delete_expense_bill(bill.public_uuid, organization_id=org_id)

        linked_balances = self._building_repo.list_oil_tank_balances_for_purchase(
            existing.id, organization_id=org_id
        )
        for bal in linked_balances:
            self._building_repo.delete_oil_tank_balance(bal.public_uuid, organization_id=org_id)
            self._audit(
                org_id=org_id,
                user_id=user_id,
                action="oil_tank_balance.delete",
                entity_type="oil_tank_balance",
                entity_uuid=bal.public_uuid,
                ip=ip_address,
                old_val={
                    "building_uuid": bld.public_uuid,
                    "measurement_type": bal.measurement_type,
                    "source_purchase_uuid": existing.public_uuid,
                    "measurement_date": bal.measured_at.date().isoformat(),
                    "liters": str(bal.liters),
                    "estimated_value": str(bal.estimated_value),
                },
            )

        if not self._building_repo.delete_oil_purchase(existing.public_uuid, organization_id=org_id):
            raise SiloAccessDeniedError("Target not found.")
        old_val: dict[str, Any] = {
            "building_uuid": bld.public_uuid,
            "purchase_date": existing.purchase_date.isoformat(),
            "liters": str(existing.liters),
            "total_cost": str(existing.total_cost),
        }
        if linked_balances:
            old_val["deleted_balance_uuids"] = [b.public_uuid for b in linked_balances]
        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="oil_purchase.delete",
            entity_type="oil_purchase",
            entity_uuid=existing.public_uuid,
            ip=ip_address,
            old_val=old_val,
        )
