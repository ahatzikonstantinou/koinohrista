"""Update and remove oil purchases and related financial records."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from app.engines._common import EngineValidationError
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode
from app.services._oil_bill_helpers import (
    collect_linked_oil_bill_ids,
    inspect_linked_oil_payments,
)
from app.services._oil_helpers import (
    OilConflictError,
    OilPurchaseView,
    OilValidationError,
    purchase_audit_snapshot,
    resolve_updated_purchase_amounts,
    select_default_oil_profile,
    validate_purchase_level_inputs,
)
from app.services._property_auth import normalize_uuid_or_404
from app.services._property_helpers import UNSET


class _OilPurchaseEditsMixin:
    """Update and delete issued oil purchases and their linked ledger items."""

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
        before_plan, after_plan = validate_purchase_level_inputs(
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
            bill_ids = collect_linked_oil_bill_ids(existing, existing_allocs)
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

        saved, allocs = self._sync_purchase_allocations_and_bills(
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
        bill_ids = collect_linked_oil_bill_ids(existing, existing_allocs)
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
        if self._ledger_repo is not None and bill_ids:
            for bill_id in bill_ids:
                bill = self._ledger_repo.get_expense_bill_by_id(bill_id, organization_id=org_id)
                if bill is not None:
                    self._ledger_repo.delete_expense_bill(bill.public_uuid, organization_id=org_id)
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
