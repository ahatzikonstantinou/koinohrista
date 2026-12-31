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
from app.services._oil_bill_helpers import (
    build_oil_bill_record,
    build_oil_expense_allocations,
    collect_linked_oil_bill_ids,
    inspect_linked_oil_payments,
)
from app.services._oil_helpers import (
    OilConflictError,
    OilValidationError,
    compute_oil_purchase_distribution,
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
    ) -> tuple[OilPurchaseRecord, tuple[OilPurchaseAllocationRecord, ...]]:
        assert bld.id is not None and purchase.id is not None
        apartments = self._building_repo.list_apartments_for_building(bld.id, organization_id=org_id, active_only=True)
        occupancy_periods = self._building_repo.list_occupancy_periods_for_building(bld.id, organization_id=org_id)
        try:
            dist_lines = compute_oil_purchase_distribution(
                apartments=apartments, occupancy_periods=occupancy_periods, purchase_date=purchase.purchase_date,
                liters=purchase.liters, total_cost=purchase.total_cost,
                profile=profile, custom_weights=custom_weights,
            )
        except EngineValidationError as exc:
            raise OilValidationError(str(exc)) from exc

        # Occupancy controls distribution. Rental obligations identify standalone oil payers.
        active_leases = self._building_repo.get_active_leases_for_building(
            bld.id, organization_id=org_id, on_date=purchase.purchase_date,
        )
        tenant_apartments = {line.apartment.id for line in dist_lines if line.occupancy.occupancy_status == "occupied"}
        tenant_leases_by_apartment = {}
        for lease in active_leases:
            if lease.apartment_id in tenant_apartments and not lease.is_owner_occupied:
                tenant_leases_by_apartment.setdefault(lease.apartment_id, lease)

        prior_bill_ids = collect_linked_oil_bill_ids(purchase, existing_allocs)
        bill_id: int | None = None
        now = self._now()

        if self._ledger_repo is not None and not skip_bills and purchase.total_cost > 0:
            existing_bill = (
                self._ledger_repo.get_expense_bill_by_id(purchase.expense_bill_id, organization_id=org_id)
                if purchase.expense_bill_id is not None
                else None
            )
            bill_rec = build_oil_bill_record(
                org_id=org_id,
                bld=bld,
                purchase=purchase,
                profile=profile,
                issued_at=now,
                existing_bill=existing_bill,
            )
            saved_bill = (
                self._ledger_repo.update_expense_bill(bill_rec, organization_id=org_id)
                if existing_bill is not None
                else self._ledger_repo.create_expense_bill(bill_rec)
            )
            assert saved_bill is not None and saved_bill.id is not None
            bill_id = saved_bill.id

            if purchase.expense_bill_id != bill_id:
                updated_purchase = self._building_repo.update_oil_purchase(
                    replace(purchase, expense_bill_id=bill_id),
                    organization_id=org_id,
                )
                assert updated_purchase is not None
                purchase = updated_purchase

            lease_payers_cache: dict[int, list[Any]] = {}
            unit_owners_cache: dict[int, list[Any]] = {}
            for dist in dist_lines:
                if dist.allocation_line.total_charge <= 0:
                    continue
                apt_id = dist.apartment.id
                assert apt_id is not None
                lease = tenant_leases_by_apartment.get(apt_id)
                if lease is not None and lease.id is not None:
                    lid = lease.id
                    if lid not in lease_payers_cache:
                        lease_payers_cache[lid] = self._building_repo.list_lease_payers(
                            lid, organization_id=org_id
                        )
                elif apt_id not in unit_owners_cache:
                    unit_owners_cache[apt_id] = self._building_repo.list_unit_owners_for_apartment(
                        apt_id,
                        organization_id=org_id,
                        active_only=True,
                        on_date=purchase.purchase_date,
                    )

            exp_allocs = build_oil_expense_allocations(
                bill=saved_bill,
                dist_lines=dist_lines,
                tenant_leases_by_apartment=tenant_leases_by_apartment,
                lease_payers_by_lease=lease_payers_cache,
                unit_owners_by_apartment=unit_owners_cache,
                purchase_date=purchase.purchase_date,
            )
            try:
                self._ledger_repo.replace_expense_allocations_for_bill(
                    bill_id, exp_allocs, organization_id=org_id
                )
            except ValueError as exc:
                raise OilConflictError(str(exc)) from exc
        elif self._ledger_repo is not None and not skip_bills and purchase.expense_bill_id is not None:
            updated_purchase = self._building_repo.update_oil_purchase(
                replace(purchase, expense_bill_id=None),
                organization_id=org_id,
            )
            assert updated_purchase is not None
            purchase = updated_purchase

        new_oil_allocs: list[OilPurchaseAllocationRecord] = []
        for dist in dist_lines:
            apt_id = dist.apartment.id
            assert apt_id is not None
            occ = dist.occupancy
            lease = tenant_leases_by_apartment.get(apt_id)
            resp = "tenant" if lease is not None else "owner"
            alloc_bill_id = (
                bill_id if (bill_id is not None and dist.allocation_line.total_charge > 0) else None
            )
            new_oil_allocs.append(
                OilPurchaseAllocationRecord(
                    organization_id=org_id, oil_purchase_id=purchase.id, apartment_id=apt_id,
                    lease_id=lease.id if lease is not None else None, allocation_profile_id=profile.id if profile is not None else None,
                    expense_bill_id=alloc_bill_id, payer_responsibility=resp,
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
            stale_bill_ids = [bid for bid in prior_bill_ids if bid != bill_id]
            for stale_id in stale_bill_ids:
                verified_paid, has_pa = inspect_linked_oil_payments(
                    ledger_repo=self._ledger_repo, org_id=org_id, bill_ids=[stale_id]
                )
                if verified_paid > 0 or has_pa:
                    raise OilConflictError("Cannot remove oil expense bill with linked payment allocations.")
                old_bill = self._ledger_repo.get_expense_bill_by_id(stale_id, organization_id=org_id)
                if old_bill is not None:
                    self._ledger_repo.delete_expense_bill(old_bill.public_uuid, organization_id=org_id)

        return purchase, tuple(saved_allocs or ())
