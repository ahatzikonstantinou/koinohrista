"""Hexagonal service for Move-In / Move-Out Heating-Oil Settlements & Reserve Fund.

Enforces ``BUILDING_SILO`` authorization with Zero Enumeration, strict
``has_oil_tank`` guard on tank settlements, read-only preview + fingerprinted
commit, single-source-of-truth 3-entity synchronization on edit (with optional
``manual_override=True``), per-``lease_payer_id`` ``BUILDING_SILO`` debt offsets,
coupled reserve-fund entries, and manual reserve-fund ledger CRUD.
Zero SQLAlchemy, zero FastAPI, zero Starlette, and zero Pydantic imports.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4, uuid5

from app.countries import CountryRegistry
from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeaseRecord,
    OilTankBalanceRecord,
    OilTankSettlementPayerRecord,
    OilTankSettlementRecord,
    ReserveFundEntryRecord,
)
from app.domain.iam import IamAuditLogRecord
from app.engines.inventory_settlement_engine import OilSettlementPlanResult, require_oil_tank_enabled
from app.iam._auth_helpers import utcnow
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.services._oil_helpers import OilConflictError, clean_optional_text
from app.services._oil_settlement_debts import (
    apply_or_revert_settlement_offsets,
    upsert_settlement_bill_and_allocations,
)
from app.services._oil_settlement_helpers import (
    OilSettlementPreview,
    OilSettlementView,
    ReserveFundEntryView,
    ReserveFundSummaryView,
    compute_fingerprint,
    settlement_audit_snapshot,
)
from app.services._oil_settlement_reserve import (
    build_reserve_fund_summary,
    create_manual_reserve_entry,
    delete_manual_reserve_entry,
    project_reserve_entries,
    update_manual_reserve_entry,
)
from app.services._property_auth import (
    authorize_silo,
    ensure_utc,
    normalize_uuid_or_404,
    resolve_org_and_user,
)
from app.services._property_helpers import UNSET
from app.services._oil_settlement_planning import _OilSettlementPlanningMixin
from app.services._oil_settlement_updates import _OilSettlementUpdatesMixin

class OilSettlementService(_OilSettlementPlanningMixin, _OilSettlementUpdatesMixin):
    """Hexagonal service for Move-In / Move-Out oil tank settlements and building reserve fund."""

    def __init__(
        self,
        *,
        building_repo: BuildingRepositoryPort,
        ledger_repo: LedgerRepositoryPort,
        iam_repo: IAMRepositoryPort,
        policy_engine: SiloPolicyEngine | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._building_repo = building_repo
        self._ledger_repo = ledger_repo
        self._iam_repo = iam_repo
        self._policy_engine = policy_engine or SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else utcnow
        self._country_registry = CountryRegistry()

    def _now(self) -> datetime:
        return ensure_utc(self._now_fn())

    @contextmanager
    def _ledger_tx(self, org_uuid: str) -> Iterator[None]:
        tx = getattr(self._ledger_repo, "payment_transaction", None)
        if callable(tx):
            with tx(org_uuid):
                yield
        else:
            yield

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

    def _require_building(
        self,
        actor: ActorContext,
        building_uuid: str,
        *,
        mode: AccessMode,
        ip_address: str | None,
        require_oil_tank: bool = True,
    ) -> tuple[int, str, int, BuildingRecord, Any]:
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
        if require_oil_tank:
            require_oil_tank_enabled(config=config, building=bld)
        return org.id, org.public_uuid, user.id, bld, config

    def _require_lease_in_building(
        self, org_id: int, bld: BuildingRecord, lease_uuid: str
    ) -> tuple[ApartmentRecord, LeaseRecord]:
        lease = self._building_repo.get_lease_by_uuid(normalize_uuid_or_404(lease_uuid), organization_id=org_id)
        if lease is None or lease.id is None:
            raise SiloAccessDeniedError("Target not found.")
        apt = self._building_repo.get_apartment_by_id(lease.apartment_id, organization_id=org_id)
        if apt is None or apt.id is None or apt.building_id != bld.id or not apt.is_active:
            raise SiloAccessDeniedError("Target not found.")
        return apt, lease

    def preview_move_in(
        self, actor: ActorContext, building_uuid: str, *, lease_uuid: str, settlement_date: date,
        level_cm: Decimal | int | str | float | None = None, remaining_liters: Decimal | int | str | float | None = None,
        share_pct: Decimal | int | str | float | None = None, allocation_profile_uuid: str | None = None,
        valuation_method: Literal["fifo_layers", "weighted_average", "manual"] = "fifo_layers",
        unit_price: Decimal | int | str | float | None = None, fallback_unit_price: Decimal | int | str | float | None = None,
        override_gross_amount: Decimal | int | str | float | None = None, charge_category: str = "oil",
        due_date: date | None = None, notes: str | None = None, ip_address: str | None = None,
    ) -> OilSettlementPreview:
        org_id, _, _, bld, config = self._require_building(actor, building_uuid, mode=AccessMode.READ, ip_address=ip_address)
        apt, lease = self._require_lease_in_building(org_id, bld, lease_uuid)
        _, preview = self._build_plan(
            settlement_type="move_in", org_id=org_id, bld=bld, config=config, apt=apt, lease=lease,
            settlement_date=settlement_date, level_cm=level_cm, remaining_liters=remaining_liters,
            share_pct=share_pct, allocation_profile_uuid=allocation_profile_uuid, valuation_method=valuation_method,
            unit_price=unit_price, fallback_unit_price=fallback_unit_price, override_gross_amount=override_gross_amount,
            charge_category=charge_category, due_date=due_date, notes=notes,
        )
        return preview

    def preview_move_out(
        self, actor: ActorContext, building_uuid: str, *, lease_uuid: str, settlement_date: date,
        level_cm: Decimal | int | str | float | None = None, remaining_liters: Decimal | int | str | float | None = None,
        share_pct: Decimal | int | str | float | None = None, move_in_date: date | None = None,
        default_share_pct: Decimal | int | str | float | None = None, allocation_profile_uuid: str | None = None,
        valuation_method: Literal["fifo_layers", "weighted_average", "manual"] = "fifo_layers",
        unit_price: Decimal | int | str | float | None = None, fallback_unit_price: Decimal | int | str | float | None = None,
        override_gross_amount: Decimal | int | str | float | None = None, charge_category: str = "oil",
        due_date: date | None = None, allow_offset: bool = True, prioritize_oil_debts: bool = True,
        selected_offsets: Mapping[Any, Decimal | int | str | float] | None = None, notes: str | None = None,
        ip_address: str | None = None,
    ) -> OilSettlementPreview:
        org_id, _, _, bld, config = self._require_building(actor, building_uuid, mode=AccessMode.READ, ip_address=ip_address)
        apt, lease = self._require_lease_in_building(org_id, bld, lease_uuid)
        _, preview = self._build_plan(
            settlement_type="move_out", org_id=org_id, bld=bld, config=config, apt=apt, lease=lease,
            settlement_date=settlement_date, level_cm=level_cm, remaining_liters=remaining_liters,
            share_pct=share_pct, move_in_date=move_in_date, default_share_pct=default_share_pct,
            allocation_profile_uuid=allocation_profile_uuid, valuation_method=valuation_method,
            unit_price=unit_price, fallback_unit_price=fallback_unit_price, override_gross_amount=override_gross_amount,
            charge_category=charge_category, due_date=due_date, allow_offset=allow_offset,
            prioritize_oil_debts=prioritize_oil_debts, selected_offsets=selected_offsets, notes=notes,
        )
        return preview

    def _confirm(
        self, actor: ActorContext, building_uuid: str, *, settlement_type: Literal["move_in", "move_out"],
        lease_uuid: str, settlement_date: date, preview_fingerprint: str,
        level_cm: Any = None, remaining_liters: Any = None, share_pct: Any = None, move_in_date: date | None = None,
        default_share_pct: Any = None, allocation_profile_uuid: str | None = None,
        valuation_method: Literal["fifo_layers", "weighted_average", "manual"] = "fifo_layers",
        unit_price: Any = None, fallback_unit_price: Any = None, override_gross_amount: Any = None,
        charge_category: str = "oil", due_date: date | None = None, allow_offset: bool = True,
        prioritize_oil_debts: bool = True, selected_offsets: Any = None, notes: str | None = None,
        idempotency_key: str | None = None, ip_address: str | None = None,
    ) -> OilSettlementView:
        org_id, org_uuid, user_id, bld, config = self._require_building(actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert bld.id is not None
        with self._ledger_tx(org_uuid):
            apt, lease = self._require_lease_in_building(org_id, bld, lease_uuid)
            assert apt.id is not None and lease.id is not None
            clean_notes = clean_optional_text(notes)
            req_fp = compute_fingerprint(
                settlement_type, lease.public_uuid, settlement_date.isoformat(), level_cm, remaining_liters, share_pct,
                move_in_date.isoformat() if move_in_date else None, default_share_pct, allocation_profile_uuid,
                valuation_method, unit_price, fallback_unit_price, override_gross_amount, charge_category,
                due_date.isoformat() if due_date else None, allow_offset, prioritize_oil_debts,
                sorted((str(k), str(v)) for k, v in (selected_offsets or {}).items()), clean_notes,
            )

            settlement_uuid = str(uuid4())
            if idempotency_key is not None and idempotency_key.strip():
                settlement_uuid = str(uuid5(UUID(lease.public_uuid), f"oil_settlement:{settlement_type}:{idempotency_key.strip()}"))
                existing = self._building_repo.get_oil_tank_settlement_by_uuid(settlement_uuid, organization_id=org_id)
                if existing is not None:
                    logs = self._iam_repo.list_audit_logs(
                        org_id, entity_type="oil_tank_settlement", entity_uuid=settlement_uuid, action="oil_settlement.create", limit=1
                    )
                    audit = (logs[0].new_value_json or {}) if logs else {}
                    if (audit.get("request_fingerprint"), audit.get("preview_fingerprint")) != (req_fp, preview_fingerprint):
                        raise OilConflictError("Idempotency-Key was already used with a different request payload.")
                    return self._build_settlement_view(existing, org_id=org_id, bld=bld, apt=apt, lease=lease)

            if any(
                s.status != "void"
                for s in self._building_repo.list_oil_tank_settlements(
                    organization_id=org_id, lease_id=lease.id, settlement_type=settlement_type
                )
            ):
                raise OilConflictError(f"An active {settlement_type} oil settlement already exists for this lease.")

            plan, preview = self._build_plan(
                settlement_type=settlement_type, org_id=org_id, bld=bld, config=config, apt=apt, lease=lease,
                settlement_date=settlement_date, level_cm=level_cm, remaining_liters=remaining_liters,
                share_pct=share_pct, move_in_date=move_in_date, default_share_pct=default_share_pct,
                allocation_profile_uuid=allocation_profile_uuid, valuation_method=valuation_method,
                unit_price=unit_price, fallback_unit_price=fallback_unit_price,
                override_gross_amount=override_gross_amount, charge_category=charge_category, due_date=due_date,
                allow_offset=allow_offset, prioritize_oil_debts=prioritize_oil_debts,
                selected_offsets=selected_offsets, notes=clean_notes,
            )
            if preview.fingerprint != preview_fingerprint:
                raise OilConflictError("Review and confirm the current oil settlement preview.")

            saved_balance = self._building_repo.record_oil_tank_balance(
                OilTankBalanceRecord(
                    organization_id=org_id, building_id=bld.id,
                    measured_at=datetime.combine(settlement_date, time.min, tzinfo=timezone.utc),
                    level_cm=plan.level_cm, liters=plan.remaining_liters, unit_price=plan.effective_unit_price,
                    estimated_value=plan.tank_total_value, measurement_type=settlement_type,
                    apartment_id=apt.id, lease_id=lease.id, reference_purchase_id=plan.reference_purchase_id,
                    notes=clean_notes,
                )
            )
            assert saved_balance.id is not None
            saved_bill, _ = upsert_settlement_bill_and_allocations(
                ledger_repo=self._ledger_repo, org_id=org_id, bld=bld, apt=apt, lease=lease,
                plan=plan, due_date=due_date, notes=clean_notes,
            )
            assert saved_bill.id is not None

            payer_records = tuple(
                OilTankSettlementPayerRecord(
                    organization_id=org_id, settlement_id=0, lease_payer_id=p.lease_payer_id,
                    payer_name=p.payer_name, split_pct=p.split_pct, gross_amount=p.gross_amount,
                    offset_amount=p.offset_amount, net_amount=p.net_amount,
                    offset_details=[o.to_dict() for o in p.offsets],
                )
                for p in plan.payers
                if p.lease_payer_id is not None
            )
            saved_settlement = self._building_repo.create_oil_tank_settlement(
                OilTankSettlementRecord(
                    public_uuid=settlement_uuid, organization_id=org_id, building_id=bld.id, apartment_id=apt.id,
                    lease_id=lease.id, oil_tank_balance_id=saved_balance.id, expense_bill_id=saved_bill.id,
                    settlement_type=settlement_type, settlement_date=settlement_date, currency=plan.currency,
                    valuation_method=plan.valuation_method, remaining_liters=plan.remaining_liters,
                    effective_unit_price=plan.effective_unit_price, tank_total_value=plan.tank_total_value,
                    share_pct=plan.effective_share_pct, gross_amount=plan.gross_amount,
                    offset_amount=plan.offset_amount, net_amount=plan.net_amount, status="confirmed",
                    manual_override=False, valuation_snapshot=plan.to_valuation_snapshot(), notes=clean_notes,
                    created_by_user_id=user_id, payers=payer_records,
                )
            )
            assert saved_settlement.id is not None
            if settlement_type == "move_out":
                self._commit_move_out_side_effects(org_id=org_id, user_id=user_id, bld=bld, settlement_id=saved_settlement.id, plan=plan)

            audit_val = settlement_audit_snapshot(saved_settlement, building_uuid=bld.public_uuid)
            audit_val["request_fingerprint"] = req_fp
            audit_val["preview_fingerprint"] = preview_fingerprint
            self._audit(
                org_id=org_id, user_id=user_id, action="oil_settlement.create",
                entity_type="oil_tank_settlement", entity_uuid=saved_settlement.public_uuid,
                ip=ip_address, new_val=audit_val,
            )
            return self._build_settlement_view(saved_settlement, org_id=org_id, bld=bld, apt=apt, lease=lease)

    def _commit_move_out_side_effects(
        self, *, org_id: int, user_id: int, bld: BuildingRecord, settlement_id: int, plan: OilSettlementPlanResult
    ) -> None:
        assert bld.id is not None
        deltas = [(o.target_type, o.target_id, o.target_uuid, o.applied_amount) for p in plan.payers for o in p.offsets]
        if deltas:
            apply_or_revert_settlement_offsets(
                ledger_repo=self._ledger_repo, org_id=org_id, building_id=bld.id,
                currency=plan.currency, deltas=deltas, sign=1,
            )
        for mv in plan.reserve_movements:
            self._building_repo.create_reserve_fund_entry(
                ReserveFundEntryRecord(
                    organization_id=org_id, building_id=bld.id, apartment_id=mv.apartment_id,
                    lease_id=mv.lease_id, lease_payer_id=mv.lease_payer_id, oil_tank_settlement_id=settlement_id,
                    entry_date=mv.entry_date, entry_type=mv.entry_type, party_type=mv.party_type,
                    source_type=mv.source_type, currency=mv.currency, amount=mv.amount,
                    manual_override=False, description=mv.description, created_by_user_id=user_id,
                )
            )

    def confirm_move_in(self, actor: ActorContext, building_uuid: str, **kwargs: Any) -> OilSettlementView:
        return self._confirm(actor, building_uuid, settlement_type="move_in", **kwargs)

    def confirm_move_out(self, actor: ActorContext, building_uuid: str, **kwargs: Any) -> OilSettlementView:
        return self._confirm(actor, building_uuid, settlement_type="move_out", **kwargs)

    def list_settlements(
        self, actor: ActorContext, building_uuid: str, *, lease_uuid: str | None = None,
        apartment_uuid: str | None = None, settlement_type: str | None = None,
        status: str | None = None, ip_address: str | None = None,
    ) -> list[OilSettlementView]:
        org_id, _, _, bld, _ = self._require_building(actor, building_uuid, mode=AccessMode.READ, ip_address=ip_address)
        assert bld.id is not None
        lease_id = self._require_lease_in_building(org_id, bld, lease_uuid)[1].id if lease_uuid is not None else None
        apt_id: int | None = None
        if apartment_uuid is not None:
            apt = self._building_repo.get_apartment_by_uuid(normalize_uuid_or_404(apartment_uuid), organization_id=org_id)
            if apt is None or apt.building_id != bld.id:
                raise SiloAccessDeniedError("Target not found.")
            apt_id = apt.id
        rows = self._building_repo.list_oil_tank_settlements(
            organization_id=org_id, building_id=bld.id, lease_id=lease_id,
            apartment_id=apt_id, settlement_type=settlement_type, status=status,
        )
        return [self._build_settlement_view(s, org_id=org_id, bld=bld) for s in rows]

    def get_settlement(
        self, actor: ActorContext, building_uuid: str, settlement_uuid: str, *, ip_address: str | None = None
    ) -> OilSettlementView:
        org_id, _, _, bld, _ = self._require_building(actor, building_uuid, mode=AccessMode.READ, ip_address=ip_address)
        existing = self._building_repo.get_oil_tank_settlement_by_uuid(normalize_uuid_or_404(settlement_uuid), organization_id=org_id)
        if existing is None or existing.building_id != bld.id:
            raise SiloAccessDeniedError("Target not found.")
        return self._build_settlement_view(existing, org_id=org_id, bld=bld)

    # --- Reserve Fund Summary & Manual CRUD ---

    def get_reserve_fund_summary(
        self, actor: ActorContext, building_uuid: str, *, as_of_date: date | None = None,
        target_minimum_balance: Decimal | int | str | float | None = None, ip_address: str | None = None,
    ) -> ReserveFundSummaryView:
        org_id, _, _, bld, _ = self._require_building(actor, building_uuid, mode=AccessMode.READ, ip_address=ip_address, require_oil_tank=False)
        return build_reserve_fund_summary(
            building_repo=self._building_repo, org_id=org_id, bld=bld,
            as_of_date=as_of_date, target_minimum_balance=target_minimum_balance,
        )

    def list_reserve_fund_entries(
        self, actor: ActorContext, building_uuid: str, *, entry_type: str | None = None,
        source_type: str | None = None, currency: str | None = None, ip_address: str | None = None,
    ) -> list[ReserveFundEntryView]:
        org_id, _, _, bld, _ = self._require_building(actor, building_uuid, mode=AccessMode.READ, ip_address=ip_address, require_oil_tank=False)
        assert bld.id is not None
        entries = self._building_repo.list_reserve_fund_entries(
            organization_id=org_id, building_id=bld.id, entry_type=entry_type, source_type=source_type, currency=currency,
        )
        return list(project_reserve_entries(building_repo=self._building_repo, org_id=org_id, bld=bld, entries=entries))

    def create_reserve_fund_entry(
        self, actor: ActorContext, building_uuid: str, *, entry_date: date, entry_type: str,
        amount: Decimal | int | str | float, party_type: str = "building", apartment_uuid: str | None = None,
        lease_uuid: str | None = None, lease_payer_uuid: str | None = None, description: str = "",
        notes: str | None = None, manual_override: bool = True, ip_address: str | None = None,
    ) -> ReserveFundEntryView:
        org_id, _, user_id, bld, _ = self._require_building(actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address, require_oil_tank=False)
        return create_manual_reserve_entry(
            building_repo=self._building_repo, audit_fn=self._audit, org_id=org_id, user_id=user_id, bld=bld,
            entry_date=entry_date, entry_type=entry_type, amount=amount, party_type=party_type,
            apartment_uuid=apartment_uuid, lease_uuid=lease_uuid, lease_payer_uuid=lease_payer_uuid,
            description=description, notes=notes, manual_override=manual_override, ip_address=ip_address,
        )

    def update_reserve_fund_entry(
        self, actor: ActorContext, building_uuid: str, entry_uuid: str, *, entry_date: Any = UNSET,
        entry_type: Any = UNSET, amount: Any = UNSET, party_type: Any = UNSET, description: Any = UNSET,
        notes: Any = UNSET, manual_override: Any = UNSET, force_manual_override: bool = False, ip_address: str | None = None,
    ) -> ReserveFundEntryView:
        org_id, _, user_id, bld, _ = self._require_building(actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address, require_oil_tank=False)
        return update_manual_reserve_entry(
            building_repo=self._building_repo, audit_fn=self._audit, org_id=org_id, user_id=user_id, bld=bld,
            entry_uuid=entry_uuid, entry_date=entry_date, entry_type=entry_type, amount=amount, party_type=party_type,
            description=description, notes=notes, manual_override=manual_override,
            force_manual_override=force_manual_override, ip_address=ip_address,
        )

    def delete_reserve_fund_entry(
        self, actor: ActorContext, building_uuid: str, entry_uuid: str, *,
        force_manual_override: bool = False, ip_address: str | None = None,
    ) -> None:
        org_id, _, user_id, bld, _ = self._require_building(actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address, require_oil_tank=False)
        delete_manual_reserve_entry(
            building_repo=self._building_repo, audit_fn=self._audit, org_id=org_id, user_id=user_id, bld=bld,
            entry_uuid=entry_uuid, force_manual_override=force_manual_override, ip_address=ip_address,
        )
