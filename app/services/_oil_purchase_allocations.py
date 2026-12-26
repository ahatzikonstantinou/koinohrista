"""Synchronize oil purchase shares, bills and payer allocations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal
from typing import Any

from app.domain.building import (
    AllocationProfileRecord,
    BuildingRecord,
    OilPurchaseAllocationRecord,
    OilPurchaseRecord,
)
from app.domain.ledger import AdvanceRequestRecord
from app.engines._common import EngineValidationError, quantize_money
from app.iam.interfaces import SiloAccessDeniedError
from app.services._oil_helpers import (
    OilConflictError,
    OilValidationError,
    build_oil_bill_record,
    build_oil_expense_allocations,
    compute_oil_purchase_distribution,
    inspect_linked_oil_payments,
    select_default_oil_profile,
)
from app.services._property_auth import normalize_uuid_or_404


class _OilPurchaseAllocationsMixin:
    """Synchronize oil purchase shares, bills and payer allocations."""

    def _linked_advance_request(
        self,
        *,
        org_id: int,
        building_id: int,
        purchase_id: int,
    ) -> AdvanceRequestRecord | None:
        if self._finance_repo is None:
            return None
        for req in self._finance_repo.list_advance_requests(
            organization_id=org_id, building_id=building_id
        ):
            if req.oil_purchase_id == purchase_id:
                return req
        return None

    def _resolve_allocation_profile(
        self,
        *,
        org_id: int,
        building_id: int,
        allocation_profile_uuid: str | None,
        custom_weights: Mapping[str, Decimal | int | str | float] | None,
    ) -> AllocationProfileRecord | None:
        if custom_weights is not None:
            return None
        if allocation_profile_uuid is not None:
            prof = self._building_repo.get_allocation_profile_by_uuid(
                normalize_uuid_or_404(allocation_profile_uuid), organization_id=org_id
            )
            if prof is None or prof.building_id != building_id:
                raise SiloAccessDeniedError("Target not found.")
            return prof
        profiles = self._building_repo.list_allocation_profiles_for_building(building_id, organization_id=org_id)
        return select_default_oil_profile(profiles)

    def _sync_purchase_allocations_and_bills(
        self,
        *,
        org_id: int,
        bld: BuildingRecord,
        purchase: OilPurchaseRecord,
        profile: AllocationProfileRecord | None,
        custom_weights: Mapping[str, Decimal | int | str | float] | None,
        existing_allocs: list[OilPurchaseAllocationRecord] = (),
        skip_bills: bool = False,
    ) -> tuple[OilPurchaseAllocationRecord, ...]:
        assert bld.id is not None and purchase.id is not None
        apartments = self._building_repo.list_apartments_for_building(bld.id, organization_id=org_id, active_only=True)
        leases = self._building_repo.get_active_leases_for_building(bld.id, organization_id=org_id)
        try:
            dist_lines = compute_oil_purchase_distribution(
                apartments=apartments, leases=leases, purchase_date=purchase.purchase_date,
                liters=purchase.liters, total_cost=purchase.total_cost,
                profile=profile, custom_weights=custom_weights,
            )
        except EngineValidationError as exc:
            raise OilValidationError(str(exc)) from exc

        existing_by_apt = {a.apartment_id: a for a in existing_allocs}
        unit_owners_cache: dict[int, list[Any]] = {}
        lease_payers_cache: dict[int, list[Any]] = {}
        new_oil_allocs: list[OilPurchaseAllocationRecord] = []
        kept_bill_ids: set[int] = set()
        now = self._now()

        for dist in dist_lines:
            apt_id = dist.apartment.id
            assert apt_id is not None
            occ = dist.occupancy
            is_tenant = occ.is_open and occ.active_lease is not None
            lease_id = occ.active_lease.id if is_tenant and occ.active_lease is not None else None
            resp = "tenant" if is_tenant else "owner"
            prev_alloc = existing_by_apt.get(apt_id)
            bill_id: int | None = None

            if self._ledger_repo is not None and not skip_bills:
                existing_bill = (
                    self._ledger_repo.get_expense_bill_by_id(prev_alloc.expense_bill_id, organization_id=org_id)
                    if prev_alloc is not None and prev_alloc.expense_bill_id is not None
                    else None
                )
                if dist.allocation_line.total_charge > 0:
                    bill_rec = replace(
                        build_oil_bill_record(
                            org_id=org_id, bld=bld, dist=dist,
                            purchase_date=purchase.purchase_date, existing_bill=existing_bill,
                        ),
                        collection_mode="standalone",
                        status="issued",
                        issued_at=(existing_bill.issued_at or now) if existing_bill is not None else now,
                        silo="building",
                        beneficiary_type="building",
                        beneficiary_unit_owner_id=None,
                        include_in_monthly_sheet=None,
                        track_settlement=None,
                        entry_direction="charge",
                        origin_type="oil_purchase",
                    )
                    saved_bill = (
                        self._ledger_repo.update_expense_bill(bill_rec, organization_id=org_id)
                        if existing_bill is not None
                        else self._ledger_repo.create_expense_bill(bill_rec)
                    )
                    assert saved_bill is not None and saved_bill.id is not None
                    bill_id = saved_bill.id
                    kept_bill_ids.add(bill_id)
                    if lease_id is not None and lease_id not in lease_payers_cache:
                        lease_payers_cache[lease_id] = self._building_repo.list_lease_payers(lease_id, organization_id=org_id)
                    if lease_id is None and apt_id not in unit_owners_cache:
                        unit_owners_cache[apt_id] = self._building_repo.list_unit_owners_for_apartment(
                            apt_id, organization_id=org_id, active_only=True, on_date=purchase.purchase_date
                        )
                    raw_exp_allocs = build_oil_expense_allocations(
                        bill=saved_bill, dist=dist,
                        lease_payers=lease_payers_cache.get(lease_id, ()) if lease_id is not None else (),
                        unit_owners=unit_owners_cache.get(apt_id, ()) if lease_id is None else (),
                        purchase_date=purchase.purchase_date,
                    )
                    exp_allocs = tuple(
                        replace(
                            ea,
                            building_id=bld.id,
                            collection_mode="standalone",
                            beneficiary_type="building",
                            beneficiary_unit_owner_id=None,
                            common_charge_assessment_id=None,
                        )
                        for ea in raw_exp_allocs
                    )
                    try:
                        self._ledger_repo.replace_expense_allocations_for_bill(bill_id, exp_allocs, organization_id=org_id)
                    except ValueError as exc:
                        raise OilConflictError(str(exc)) from exc

            new_oil_allocs.append(
                OilPurchaseAllocationRecord(
                    organization_id=org_id, oil_purchase_id=purchase.id, apartment_id=apt_id,
                    lease_id=lease_id, allocation_profile_id=profile.id if profile is not None else None,
                    expense_bill_id=bill_id, payer_responsibility=resp,
                    share_pct=quantize_money(dist.allocation_line.effective_share_pct, decimals=4),
                    allocated_liters=dist.allocated_liters,
                    allocated_amount=dist.allocation_line.total_charge,
                    is_closed_unit=occ.is_closed,
                )
            )

        saved_allocs = self._building_repo.replace_oil_purchase_allocations(
            purchase.id, new_oil_allocs, organization_id=org_id
        )
        if self._ledger_repo is not None and not skip_bills:
            for prev in existing_allocs:
                if prev.expense_bill_id is not None and prev.expense_bill_id not in kept_bill_ids:
                    verified_paid, has_pa = inspect_linked_oil_payments(
                        ledger_repo=self._ledger_repo, org_id=org_id, bill_ids=[prev.expense_bill_id]
                    )
                    if verified_paid > 0 or has_pa:
                        raise OilConflictError("Cannot remove oil expense bill with linked payment allocations.")
                    old_bill = self._ledger_repo.get_expense_bill_by_id(prev.expense_bill_id, organization_id=org_id)
                    if old_bill is not None:
                        self._ledger_repo.delete_expense_bill(old_bill.public_uuid, organization_id=org_id)

        return tuple(saved_allocs or ())
