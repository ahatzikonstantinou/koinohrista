"""Edit oil settlements and synchronize or reverse their ledger movements."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Any

from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeaseRecord,
    OilTankSettlementPayerRecord,
    OilTankSettlementRecord,
)
from app.engines._common import EngineValidationError, quantize_money, to_decimal
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode
from app.services._oil_bill_helpers import inspect_linked_oil_payments
from app.services._oil_helpers import (
    OilConflictError,
    OilValidationError,
    clean_optional_text,
)
from app.services._oil_settlement_debts import (
    revert_move_out_side_effects,
    upsert_settlement_bill_and_allocations,
)
from app.services._oil_settlement_helpers import (
    OIL_SETTLEMENT_DESYNC_WARNING,
    OilSettlementView,
    settlement_audit_snapshot,
)
from app.services._property_auth import normalize_uuid_or_404
from app.services._property_helpers import UNSET


_ZERO = Decimal("0.00")
_VALID_SETTLEMENT_STATUSES: frozenset[str] = frozenset({"confirmed", "settled", "void"})


class _OilSettlementUpdatesMixin:
    """Edit oil settlements and synchronize or reverse their ledger movements."""

    def update_settlement(
        self, actor: ActorContext, building_uuid: str, settlement_uuid: str, *,
        settlement_date: Any = UNSET, level_cm: Any = UNSET, remaining_liters: Any = UNSET,
        share_pct: Any = UNSET, move_in_date: Any = UNSET, default_share_pct: Any = UNSET,
        allocation_profile_uuid: Any = UNSET, valuation_method: Any = UNSET, unit_price: Any = UNSET,
        fallback_unit_price: Any = UNSET, override_gross_amount: Any = UNSET, gross_amount: Any = UNSET,
        offset_amount: Any = UNSET, net_amount: Any = UNSET, effective_unit_price: Any = UNSET,
        allow_offset: Any = UNSET, prioritize_oil_debts: Any = UNSET, selected_offsets: Any = UNSET,
        due_date: Any = UNSET, status: Any = UNSET, notes: Any = UNSET,
        manual_override: bool = False, ip_address: str | None = None,
    ) -> OilSettlementView:
        """Edit an existing Move-In or Move-Out settlement (auto-sync 3 entities or manual_override=True)."""
        org_id, org_uuid, user_id, bld, config = self._require_building(actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert bld.id is not None
        with self._ledger_tx(org_uuid):
            existing = self._building_repo.get_oil_tank_settlement_by_uuid(normalize_uuid_or_404(settlement_uuid), organization_id=org_id)
            if existing is None or existing.building_id != bld.id or existing.id is None:
                raise SiloAccessDeniedError("Target not found.")
            if existing.settlement_type == "move_out" and any(
                value is not UNSET and value is not None
                for value in (allocation_profile_uuid, share_pct, default_share_pct, move_in_date)
            ):
                raise OilValidationError("Move-Out uses recorded oil purchase and Move-In participation.")
            apt = self._building_repo.get_apartment_by_id(existing.apartment_id, organization_id=org_id)
            lease = self._building_repo.get_lease_by_id(existing.lease_id, organization_id=org_id)
            if apt is None or lease is None:
                raise SiloAccessDeniedError("Target not found.")
            new_status = existing.status if status is UNSET or status is None else str(status)
            if new_status not in _VALID_SETTLEMENT_STATUSES:
                raise OilValidationError(f"Unsupported settlement status {new_status!r}.")
            new_notes = existing.notes if notes is UNSET else clean_optional_text(notes)
            new_date = existing.settlement_date if settlement_date is UNSET or settlement_date is None else settlement_date
            gross_arg = override_gross_amount if override_gross_amount is not UNSET else gross_amount

            if manual_override:
                return self._apply_manual_override_update(
                    org_id=org_id, user_id=user_id, bld=bld, apt=apt, lease=lease, existing=existing,
                    new_date=new_date, new_status=new_status, new_notes=new_notes, remaining_liters=remaining_liters,
                    share_pct=share_pct, effective_unit_price=effective_unit_price, gross_amount=gross_arg,
                    offset_amount=offset_amount, net_amount=net_amount, ip_address=ip_address,
                )
            return self._apply_synced_update(
                org_id=org_id, user_id=user_id, bld=bld, config=config, apt=apt, lease=lease, existing=existing,
                new_date=new_date, new_status=new_status, new_notes=new_notes, level_cm=level_cm,
                remaining_liters=remaining_liters, share_pct=share_pct, move_in_date=move_in_date,
                default_share_pct=default_share_pct, allocation_profile_uuid=allocation_profile_uuid,
                valuation_method=valuation_method, unit_price=unit_price, fallback_unit_price=fallback_unit_price,
                override_gross_amount=gross_arg, allow_offset=allow_offset, prioritize_oil_debts=prioritize_oil_debts,
                selected_offsets=selected_offsets, due_date=due_date, ip_address=ip_address,
            )

    def _apply_manual_override_update(
        self, *, org_id: int, user_id: int, bld: BuildingRecord, apt: ApartmentRecord, lease: LeaseRecord,
        existing: OilTankSettlementRecord, new_date: date, new_status: str, new_notes: str | None,
        remaining_liters: Any, share_pct: Any, effective_unit_price: Any, gross_amount: Any,
        offset_amount: Any, net_amount: Any, ip_address: str | None,
    ) -> OilSettlementView:
        cur = existing.currency
        try:
            new_liters = existing.remaining_liters if remaining_liters is UNSET or remaining_liters is None else quantize_money(to_decimal(remaining_liters, field_name="remaining_liters"), decimals=2)
            new_share = existing.share_pct if share_pct is UNSET or share_pct is None else quantize_money(to_decimal(share_pct, field_name="share_pct"), decimals=4)
            new_unit_price = existing.effective_unit_price if effective_unit_price is UNSET or effective_unit_price is None else quantize_money(to_decimal(effective_unit_price, field_name="effective_unit_price"), decimals=4)
            new_gross = existing.gross_amount if gross_amount is UNSET or gross_amount is None else quantize_money(to_decimal(gross_amount, field_name="gross_amount"), currency=cur)
            new_offset = existing.offset_amount if offset_amount is UNSET or offset_amount is None else quantize_money(to_decimal(offset_amount, field_name="offset_amount"), currency=cur)
            new_net = quantize_money(to_decimal(net_amount, field_name="net_amount"), currency=cur) if (net_amount is not UNSET and net_amount is not None) else quantize_money(new_gross - new_offset, currency=cur)
        except EngineValidationError as exc:
            raise OilValidationError(str(exc)) from exc

        if new_liters < 0 or new_unit_price < 0 or new_gross < 0 or new_offset < 0 or new_net < 0:
            raise OilValidationError("Settlement quantities and monetary amounts must be non-negative.")
        if new_share < 0 or new_share > Decimal("100"):
            raise OilValidationError("share_pct must be between 0 and 100.")
        if existing.settlement_type == "move_in" and new_offset != _ZERO:
            raise OilValidationError("Move-In oil settlements must have offset_amount = 0.")
        if existing.settlement_type == "move_out" and new_offset > new_gross:
            raise OilValidationError("offset_amount cannot exceed gross_amount.")

        saved = self._building_repo.update_oil_tank_settlement(
            replace(
                existing, settlement_date=new_date, remaining_liters=new_liters, effective_unit_price=new_unit_price,
                share_pct=new_share, gross_amount=new_gross, offset_amount=new_offset, net_amount=new_net,
                status=new_status, manual_override=True, notes=new_notes,
            ),
            organization_id=org_id,
        )
        if saved is None:
            raise SiloAccessDeniedError("Target not found.")
        if existing.expense_bill_id is not None:
            bill = self._ledger_repo.get_expense_bill_by_id(existing.expense_bill_id, organization_id=org_id)
            if bill is not None and not bill.manual_override:
                self._ledger_repo.update_expense_bill(replace(bill, manual_override=True), organization_id=org_id)

        new_snap = settlement_audit_snapshot(saved, building_uuid=bld.public_uuid)
        new_snap["sync_mode"] = "manual_override"
        new_snap["warning"] = OIL_SETTLEMENT_DESYNC_WARNING
        self._audit(
            org_id=org_id, user_id=user_id, action="oil_settlement.update", entity_type="oil_tank_settlement",
            entity_uuid=saved.public_uuid, ip=ip_address,
            old_val=settlement_audit_snapshot(existing, building_uuid=bld.public_uuid), new_val=new_snap,
        )
        return self._build_settlement_view(saved, org_id=org_id, bld=bld, apt=apt, lease=lease)

    def _apply_synced_update(
        self, *, org_id: int, user_id: int, bld: BuildingRecord, config: Any, apt: ApartmentRecord,
        lease: LeaseRecord, existing: OilTankSettlementRecord, new_date: date, new_status: str,
        new_notes: str | None, level_cm: Any, remaining_liters: Any, share_pct: Any, move_in_date: Any,
        default_share_pct: Any, allocation_profile_uuid: Any, valuation_method: Any, unit_price: Any,
        fallback_unit_price: Any, override_gross_amount: Any, allow_offset: Any, prioritize_oil_debts: Any,
        selected_offsets: Any, due_date: Any, ip_address: str | None,
    ) -> OilSettlementView:
        assert bld.id is not None and existing.id is not None
        if new_status == "void":
            if existing.expense_bill_id is not None:
                verified_paid, has_pa = inspect_linked_oil_payments(
                    ledger_repo=self._ledger_repo, org_id=org_id, bill_ids=[existing.expense_bill_id]
                )
                if has_pa or (existing.settlement_type == "move_in" and verified_paid > 0):
                    raise OilConflictError("Cannot void oil settlement with linked payment allocations.")
            if existing.settlement_type == "move_out":
                revert_move_out_side_effects(
                    building_repo=self._building_repo, ledger_repo=self._ledger_repo,
                    org_id=org_id, bld=bld, existing=existing,
                )
            bill_to_del = (
                self._ledger_repo.get_expense_bill_by_id(existing.expense_bill_id, organization_id=org_id)
                if existing.expense_bill_id is not None else None
            )
            saved = self._building_repo.update_oil_tank_settlement(
                replace(existing, expense_bill_id=None, offset_amount=_ZERO, net_amount=existing.gross_amount, status="void", manual_override=False, notes=new_notes),
                organization_id=org_id,
            )
            assert saved is not None
            saved = self._building_repo.replace_oil_tank_settlement_payers(saved.id, (), organization_id=org_id) or saved
            if bill_to_del is not None:
                self._ledger_repo.delete_expense_bill(bill_to_del.public_uuid, organization_id=org_id)
            self._audit(
                org_id=org_id, user_id=user_id, action="oil_settlement.update", entity_type="oil_tank_settlement",
                entity_uuid=saved.public_uuid, ip=ip_address,
                old_val=settlement_audit_snapshot(existing, building_uuid=bld.public_uuid),
                new_val=settlement_audit_snapshot(saved, building_uuid=bld.public_uuid),
            )
            return self._build_settlement_view(saved, org_id=org_id, bld=bld, apt=apt, lease=lease)

        balances = self._building_repo.list_oil_tank_balances(bld.id, organization_id=org_id)
        old_bal = next((b for b in balances if b.id == existing.oil_tank_balance_id), None)
        old_bill = self._ledger_repo.get_expense_bill_by_id(existing.expense_bill_id, organization_id=org_id) if existing.expense_bill_id is not None else None

        if level_cm is not UNSET and remaining_liters is UNSET:
            eff_cm, eff_liters = level_cm, None
        elif remaining_liters is not UNSET and level_cm is UNSET:
            eff_cm, eff_liters = None, remaining_liters
        elif level_cm is UNSET and remaining_liters is UNSET:
            eff_cm = old_bal.level_cm if old_bal is not None else None
            eff_liters = existing.remaining_liters if eff_cm is None else None
        else:
            eff_cm, eff_liters = level_cm, remaining_liters

        eff_method = existing.valuation_method if valuation_method is UNSET or valuation_method is None else valuation_method
        if eff_method == "fifo":
            eff_method = "fifo_layers"
        eff_share = None
        if existing.settlement_type == "move_in":
            eff_share = existing.share_pct if share_pct is UNSET and allocation_profile_uuid is UNSET else share_pct
            if eff_share is UNSET:
                eff_share = None
        eff_unit_price = (existing.effective_unit_price if eff_method == "manual" else None) if unit_price is UNSET else unit_price
        eff_due_date = (old_bill.due_date if old_bill is not None else None) if due_date is UNSET else due_date
        eff_allow_offset = (existing.offset_amount > _ZERO or not any(sp.offset_details for sp in existing.payers)) if allow_offset is UNSET else bool(allow_offset)

        if existing.settlement_type == "move_out":
            revert_move_out_side_effects(
                building_repo=self._building_repo, ledger_repo=self._ledger_repo,
                org_id=org_id, bld=bld, existing=existing,
            )

        plan, _ = self._build_plan(
            settlement_type="move_in" if existing.settlement_type == "move_in" else "move_out",
            org_id=org_id, bld=bld, config=config, apt=apt, lease=lease, settlement_date=new_date,
            level_cm=eff_cm, remaining_liters=eff_liters, share_pct=eff_share,
            move_in_date=None if move_in_date is UNSET else move_in_date,
            default_share_pct=None if default_share_pct is UNSET else default_share_pct,
            allocation_profile_uuid=None if allocation_profile_uuid is UNSET else allocation_profile_uuid,
            valuation_method=eff_method, unit_price=eff_unit_price,
            fallback_unit_price=None if fallback_unit_price is UNSET else fallback_unit_price,
            override_gross_amount=None if override_gross_amount is UNSET else override_gross_amount,
            due_date=eff_due_date, allow_offset=eff_allow_offset,
            prioritize_oil_debts=True if prioritize_oil_debts is UNSET else bool(prioritize_oil_debts),
            selected_offsets=None if selected_offsets is UNSET else selected_offsets,
            notes=new_notes, exclude_bill_id=existing.expense_bill_id,
        )

        if existing.settlement_type == "move_in" and existing.expense_bill_id is not None and old_bill is not None:
            verified_paid, _ = inspect_linked_oil_payments(
                ledger_repo=self._ledger_repo, org_id=org_id, bill_ids=[existing.expense_bill_id]
            )
            if verified_paid > 0 and plan.gross_amount < old_bill.amount_base:
                raise OilConflictError("Cannot reduce Move-In settlement amount when verified payments exist on linked expense allocations.")

        if old_bal is not None:
            self._building_repo.update_oil_tank_balance(
                replace(
                    old_bal, measured_at=datetime.combine(new_date, time.min, tzinfo=timezone.utc),
                    level_cm=plan.level_cm, liters=plan.remaining_liters, unit_price=plan.effective_unit_price,
                    estimated_value=plan.tank_total_value, reference_purchase_id=plan.reference_purchase_id, notes=new_notes,
                ),
                organization_id=org_id,
            )

        saved_bill, _ = upsert_settlement_bill_and_allocations(
            ledger_repo=self._ledger_repo, org_id=org_id, bld=bld, apt=apt, lease=lease,
            plan=plan, due_date=eff_due_date, notes=new_notes, existing_bill=old_bill,
        )
        assert saved_bill.id is not None
        saved = self._building_repo.update_oil_tank_settlement(
            replace(
                existing, expense_bill_id=saved_bill.id, settlement_date=new_date, currency=plan.currency,
                valuation_method=plan.valuation_method, remaining_liters=plan.remaining_liters,
                effective_unit_price=plan.effective_unit_price, tank_total_value=plan.tank_total_value,
                share_pct=plan.effective_share_pct, gross_amount=plan.gross_amount, offset_amount=plan.offset_amount,
                net_amount=plan.net_amount, status=new_status, manual_override=False,
                valuation_snapshot=plan.to_valuation_snapshot(), notes=new_notes,
            ),
            organization_id=org_id,
        )
        assert saved is not None
        new_payers = [
            OilTankSettlementPayerRecord(
                organization_id=org_id, settlement_id=saved.id, lease_payer_id=p.lease_payer_id,
                payer_name=p.payer_name, split_pct=p.split_pct, gross_amount=p.gross_amount,
                offset_amount=p.offset_amount, net_amount=p.net_amount,
                offset_details=[o.to_dict() for o in p.offsets],
            )
            for p in plan.payers if p.lease_payer_id is not None
        ]
        saved = self._building_repo.replace_oil_tank_settlement_payers(saved.id, new_payers, organization_id=org_id) or saved
        if existing.settlement_type == "move_out":
            self._commit_move_out_side_effects(org_id=org_id, user_id=user_id, bld=bld, settlement_id=saved.id, plan=plan)

        new_snap = settlement_audit_snapshot(saved, building_uuid=bld.public_uuid)
        new_snap["sync_mode"] = "auto"
        self._audit(
            org_id=org_id, user_id=user_id, action="oil_settlement.update", entity_type="oil_tank_settlement",
            entity_uuid=saved.public_uuid, ip=ip_address,
            old_val=settlement_audit_snapshot(existing, building_uuid=bld.public_uuid), new_val=new_snap,
        )
        return self._build_settlement_view(saved, org_id=org_id, bld=bld, apt=apt, lease=lease)
