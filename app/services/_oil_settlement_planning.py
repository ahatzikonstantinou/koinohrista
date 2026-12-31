"""Build oil settlement plans and project the persisted settlement view."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from app.domain.building import (
    AllocationProfileRecord,
    ApartmentRecord,
    BuildingRecord,
    LeaseRecord,
    OilTankSettlementRecord,
)
from app.engines._common import EngineValidationError
from app.engines.inventory_settlement_engine import (
    OilSettlementPlanResult,
    calculate_move_in_oil_settlement_plan,
    calculate_move_out_oil_settlement_plan,
)
from app.iam.interfaces import SiloAccessDeniedError
from app.services._oil_helpers import OilValidationError, clean_optional_text
from app.services._oil_settlement_debts import load_open_building_silo_debts, normalize_selected_offsets
from app.services._oil_settlement_helpers import (
    OIL_SETTLEMENT_DESYNC_WARNING,
    OilSettlementEligibleDebtView,
    OilSettlementPayerView,
    OilSettlementPreview,
    OilSettlementPreviewPayer,
    OilSettlementView,
    compute_fingerprint,
    resolve_apartment_heating_share_pct,
)
from app.services._property_auth import normalize_uuid_or_404


class _OilSettlementPlanningMixin:
    """Build oil settlement plans and project the persisted settlement view."""

    def _resolve_profile(
        self, org_id: int, building_id: int, allocation_profile_uuid: str | None
    ) -> AllocationProfileRecord | None:
        if allocation_profile_uuid is None:
            return None
        prof = self._building_repo.get_allocation_profile_by_uuid(
            normalize_uuid_or_404(allocation_profile_uuid), organization_id=org_id
        )
        if prof is None or prof.building_id != building_id:
            raise SiloAccessDeniedError("Target not found.")
        return prof

    def _build_plan(
        self,
        *,
        settlement_type: Literal["move_in", "move_out"],
        org_id: int,
        bld: BuildingRecord,
        config: Any,
        apt: ApartmentRecord,
        lease: LeaseRecord,
        settlement_date: date,
        level_cm: Decimal | int | str | float | None = None,
        remaining_liters: Decimal | int | str | float | None = None,
        share_pct: Decimal | int | str | float | None = None,
        move_in_date: date | None = None,
        default_share_pct: Decimal | int | str | float | None = None,
        allocation_profile_uuid: str | None = None,
        valuation_method: Literal["fifo_layers", "weighted_average", "manual"] = "fifo_layers",
        unit_price: Decimal | int | str | float | None = None,
        fallback_unit_price: Decimal | int | str | float | None = None,
        override_gross_amount: Decimal | int | str | float | None = None,
        charge_category: str = "oil",
        due_date: date | None = None,
        allow_offset: bool = True,
        prioritize_oil_debts: bool = True,
        selected_offsets: Mapping[Any, Decimal | int | str | float] | None = None,
        notes: str | None = None,
        exclude_bill_id: int | None = None,
    ) -> tuple[OilSettlementPlanResult, OilSettlementPreview]:
        assert bld.id is not None and apt.id is not None and lease.id is not None
        currency = bld.base_currency.strip().upper()
        apartments = self._building_repo.list_apartments_for_building(bld.id, organization_id=org_id, active_only=True)
        if settlement_type == "move_out":
            if any(value is not None for value in (allocation_profile_uuid, share_pct, default_share_pct, move_in_date)):
                raise OilValidationError("Move-Out uses recorded oil purchase and Move-In participation.")
            if valuation_method != "fifo_layers" or unit_price is not None:
                raise OilValidationError("Move-Out valuation must be calculated per purchase.")
        purchases = self._building_repo.list_oil_purchases(bld.id, organization_id=org_id)
        purchase_ids = [p.id for p in purchases if p.id is not None]
        purchase_allocs = (
            self._building_repo.list_oil_purchase_allocations_for_purchases(
                purchase_ids, organization_id=org_id, apartment_id=apt.id
            )
            if purchase_ids
            else []
        )
        lease_payers = self._building_repo.list_lease_payers(lease.id, organization_id=org_id, active_only=False)
        payer_uuid_by_id = {p.id: p.public_uuid for p in lease_payers if p.id is not None}

        eligible_debt_views: list[OilSettlementEligibleDebtView] = []
        try:
            if settlement_type == "move_in":
                chosen_prof = self._resolve_profile(org_id, bld.id, allocation_profile_uuid)
                eff_share = share_pct
                if eff_share is None and chosen_prof is not None:
                    eff_share = resolve_apartment_heating_share_pct(
                        apartments=apartments, apartment_id=apt.id, profile=chosen_prof, settlement_date=settlement_date,
                    )
                if eff_share is None:
                    raise OilValidationError("Move-In requires share_pct or a building heating allocation profile.")
                plan = calculate_move_in_oil_settlement_plan(
                    lease=lease, lease_payers=lease_payers, settlement_date=settlement_date, share_pct=eff_share,
                    level_cm=level_cm, remaining_liters=remaining_liters, purchases=purchases, unit_price=unit_price,
                    fallback_unit_price=fallback_unit_price, valuation_method=valuation_method,
                    override_gross_amount=override_gross_amount, currency=currency, building=bld, config=config,
                    charge_category=charge_category, base_due_date=due_date,
                )
            else:
                existing_move_in = next(
                    (
                        s
                        for s in self._building_repo.list_oil_tank_settlements(
                            organization_id=org_id, lease_id=lease.id, settlement_type="move_in"
                        )
                        if s.status != "void"
                    ),
                    None,
                )
                resolved_move_in_pct = existing_move_in.share_pct if existing_move_in else None
                resolved_move_in_date = existing_move_in.settlement_date if existing_move_in else lease.start_date
                open_debts, eligible_debt_views, uuid_to_key = load_open_building_silo_debts(
                    ledger_repo=self._ledger_repo, org_id=org_id, building=bld, lease=lease,
                    lease_payers=lease_payers, currency=currency, exclude_bill_id=exclude_bill_id,
                )
                norm_selected = normalize_selected_offsets(selected_offsets, uuid_to_key=uuid_to_key, currency=currency)
                plan = calculate_move_out_oil_settlement_plan(
                    lease=lease, lease_payers=lease_payers, settlement_date=settlement_date, level_cm=level_cm,
                    remaining_liters=remaining_liters, purchases=purchases, purchase_allocations=purchase_allocs,
                    move_in_share_pct=resolved_move_in_pct, move_in_date=resolved_move_in_date,
                    unit_price=unit_price,
                    fallback_unit_price=fallback_unit_price, valuation_method=valuation_method,
                    override_gross_amount=override_gross_amount, currency=currency, building=bld, config=config,
                    charge_category=charge_category, base_due_date=due_date, open_debts=open_debts,
                    allow_offset=allow_offset, prioritize_oil_debts=prioritize_oil_debts, selected_offsets=norm_selected,
                )
        except EngineValidationError as exc:
            raise OilValidationError(str(exc)) from exc

        preview_payers = tuple(
            OilSettlementPreviewPayer(
                lease_payer_uuid=payer_uuid_by_id.get(p.lease_payer_id) if p.lease_payer_id is not None else None,
                payer_name=p.payer_name, split_pct=p.split_pct, gross_amount=p.gross_amount,
                offset_amount=p.offset_amount, net_amount=p.net_amount, currency=p.currency,
                due_date=p.due_date, offsets=p.offsets,
            )
            for p in plan.payers
        )
        fp = compute_fingerprint(
            settlement_type, bld.public_uuid, apt.public_uuid, lease.public_uuid, settlement_date.isoformat(),
            plan.currency, str(plan.level_cm) if plan.level_cm is not None else None, str(plan.remaining_liters),
            plan.valuation_method, str(plan.effective_unit_price), str(plan.tank_total_value),
            str(plan.effective_share_pct), str(plan.gross_amount), str(plan.offset_amount), str(plan.net_amount),
            [layer.to_dict() for layer in plan.layers],
            [(p.lease_payer_uuid, str(p.split_pct), str(p.gross_amount), str(p.offset_amount), str(p.net_amount), [o.to_dict() for o in p.offsets]) for p in preview_payers],
            [(d.target_type, d.target_uuid, str(d.outstanding_amount)) for d in eligible_debt_views],
            due_date.isoformat() if due_date is not None else None, clean_optional_text(notes),
            allow_offset, prioritize_oil_debts,
        )
        preview = OilSettlementPreview(
            building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid, lease_uuid=lease.public_uuid,
            settlement_type=plan.settlement_type, direction=plan.direction, settlement_date=plan.settlement_date,
            currency=plan.currency, level_cm=plan.level_cm, remaining_liters=plan.remaining_liters,
            valuation_method=plan.valuation_method, effective_unit_price=plan.effective_unit_price,
            tank_total_value=plan.tank_total_value, effective_share_pct=plan.effective_share_pct,
            gross_amount=plan.gross_amount, offset_amount=plan.offset_amount, net_amount=plan.net_amount,
            reference_purchase_id=plan.reference_purchase_id, layers=plan.layers, payers=preview_payers,
            reserve_movements=plan.reserve_movements, eligible_debts=tuple(eligible_debt_views), fingerprint=fp,
        )
        return plan, preview

    def _build_settlement_view(
        self,
        settlement: OilTankSettlementRecord,
        *,
        org_id: int,
        bld: BuildingRecord,
        apt: ApartmentRecord | None = None,
        lease: LeaseRecord | None = None,
    ) -> OilSettlementView:
        assert settlement.id is not None
        apt = apt or self._building_repo.get_apartment_by_id(settlement.apartment_id, organization_id=org_id)
        lease = lease or self._building_repo.get_lease_by_id(settlement.lease_id, organization_id=org_id)
        assert apt is not None and lease is not None
        balances = self._building_repo.list_oil_tank_balances(bld.id, organization_id=org_id) if bld.id else []
        bal = next((b for b in balances if b.id == settlement.oil_tank_balance_id), None)
        bill = (
            self._ledger_repo.get_expense_bill_by_id(settlement.expense_bill_id, organization_id=org_id)
            if settlement.expense_bill_id is not None
            else None
        )
        payers = self._building_repo.list_lease_payers(settlement.lease_id, organization_id=org_id, active_only=False)
        payer_uuid_by_id = {p.id: p.public_uuid for p in payers if p.id is not None}
        payer_views = tuple(
            OilSettlementPayerView(payer=sp, lease_payer_uuid=payer_uuid_by_id.get(sp.lease_payer_id))
            for sp in settlement.payers
        )
        reserve_entries = tuple(
            self._building_repo.list_reserve_fund_entries(organization_id=org_id, oil_tank_settlement_id=settlement.id)
        )
        return OilSettlementView(
            settlement=settlement, building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid,
            lease_uuid=lease.public_uuid, balance_uuid=bal.public_uuid if bal is not None else None,
            expense_bill_uuid=bill.public_uuid if bill is not None else None, payers=payer_views,
            reserve_entries=reserve_entries,
            desync_warning=OIL_SETTLEMENT_DESYNC_WARNING if settlement.manual_override else None,
        )
