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
    purchase_audit_snapshot,
    validate_purchase_level_inputs,
)
from app.services._property_auth import (
    authorize_silo,
    ensure_utc,
    normalize_uuid_or_404,
    resolve_org_and_user,
)
from app.services._oil_purchase_allocations import _OilPurchaseAllocationsMixin
from app.services._oil_purchase_edits import _OilPurchaseEditsMixin
from app.services._oil_tank_balances import _OilTankBalancesMixin

__all__ = [
    "OilConflictError",
    "OilError",
    "OilPurchaseView",
    "OilService",
    "OilTankBalanceView",
    "OilValidationError",
]


class OilService(_OilPurchaseEditsMixin, _OilPurchaseAllocationsMixin, _OilTankBalancesMixin):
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
        confirmed_owner_apartments: frozenset[str] = frozenset(),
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

        before_plan, after_plan = validate_purchase_level_inputs(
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
            if adv_req.purpose_type != "oil_purchase" and adv_req.expense_bill_id is None:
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
            created_rec, saved_allocs = self._sync_purchase_allocations_and_bills(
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
                        confirmed_owner_apartments=confirmed_owner_apartments,
                        oil_purchase_uuid=created_rec.public_uuid,
                        actual_total_amount=created_rec.total_cost,
                        actual_shares_by_apartment=None if adv_req.expense_bill_id is not None else {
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
