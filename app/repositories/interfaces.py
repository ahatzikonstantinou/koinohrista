"""Hexagonal repository ports (interfaces) using typing.Protocol.

These contracts depend exclusively on pure ``app.domain`` dataclasses and standard-library
primitives so that domain engines and services remain completely decoupled from SQLAlchemy
or any specific database backend.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol, runtime_checkable

from app.domain import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    ExpenseBillRecord,
    LeasePayerRecord,
    LeaseRecord,
    BuildingTaskRecord,
    OilPurchaseRecord,
    OilTankBalanceRecord,
    PaymentAllocationRecord,
    PaymentRecord,
    UnitOwnerRecord,
)


@runtime_checkable
class BuildingRepositoryPort(Protocol):
    """Port for buildings, apartments, co-owners, allocation profiles, leases, and oil inventory."""

    # --- Buildings ---
    def create_building(self, record: BuildingRecord) -> BuildingRecord: ...

    def get_building_by_id(
        self,
        building_id: int,
        *,
        organization_id: int | None = None,
    ) -> BuildingRecord | None: ...

    def get_building_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> BuildingRecord | None: ...

    def list_buildings(
        self,
        *,
        organization_id: int | None = None,
        active_only: bool = True,
    ) -> list[BuildingRecord]: ...

    def count_buildings(
        self,
        organization_id: int,
        *,
        active_only: bool = False,
    ) -> int: ...

    def update_building(
        self,
        record: BuildingRecord,
        *,
        organization_id: int | None = None,
    ) -> BuildingRecord | None: ...

    def delete_building(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool: ...

    # --- Apartments ---
    def create_apartment(self, record: ApartmentRecord) -> ApartmentRecord: ...

    def get_apartment_by_id(
        self,
        apartment_id: int,
        *,
        organization_id: int | None = None,
    ) -> ApartmentRecord | None: ...

    def get_apartment_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> ApartmentRecord | None: ...

    def list_apartments_for_building(
        self,
        building_id: int,
        *,
        organization_id: int | None = None,
        active_only: bool = True,
    ) -> list[ApartmentRecord]: ...

    def update_apartment(
        self,
        record: ApartmentRecord,
        *,
        organization_id: int | None = None,
    ) -> ApartmentRecord | None: ...

    def delete_apartment(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool: ...

    # --- Unit Owners ---
    def create_unit_owner(self, record: UnitOwnerRecord) -> UnitOwnerRecord: ...

    def get_unit_owner_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> UnitOwnerRecord | None: ...

    def list_unit_owners_for_apartment(
        self,
        apartment_id: int,
        *,
        organization_id: int | None = None,
        active_only: bool = True,
        on_date: date | None = None,
    ) -> list[UnitOwnerRecord]: ...

    def update_unit_owner(
        self,
        record: UnitOwnerRecord,
        *,
        organization_id: int | None = None,
    ) -> UnitOwnerRecord | None: ...

    def delete_unit_owner(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool: ...

    # --- Allocation Profiles & Shares ---
    def create_allocation_profile(
        self,
        record: AllocationProfileRecord,
    ) -> AllocationProfileRecord: ...

    def get_allocation_profile_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> AllocationProfileRecord | None: ...

    def list_allocation_profiles_for_building(
        self,
        building_id: int,
        *,
        organization_id: int | None = None,
    ) -> list[AllocationProfileRecord]: ...

    def replace_allocation_profile_shares(
        self,
        profile_id: int,
        shares: Sequence[AllocationProfileShareRecord],
        *,
        organization_id: int | None = None,
    ) -> AllocationProfileRecord | None: ...

    def update_allocation_profile(
        self,
        record: AllocationProfileRecord,
        *,
        organization_id: int | None = None,
    ) -> AllocationProfileRecord | None: ...

    def delete_allocation_profile(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool: ...

    # --- Leases & Lease Payers ---
    def create_lease(self, record: LeaseRecord) -> LeaseRecord: ...

    def get_lease_by_id(
        self,
        lease_id: int,
        *,
        organization_id: int | None = None,
    ) -> LeaseRecord | None: ...

    def get_lease_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> LeaseRecord | None: ...

    def list_leases_for_apartment(
        self,
        apartment_id: int,
        *,
        organization_id: int | None = None,
    ) -> list[LeaseRecord]: ...

    def get_active_leases_for_building(
        self,
        building_id: int,
        *,
        on_date: date | None = None,
        organization_id: int | None = None,
    ) -> list[LeaseRecord]: ...

    def update_lease(
        self,
        record: LeaseRecord,
        *,
        organization_id: int | None = None,
    ) -> LeaseRecord | None: ...

    def delete_lease(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool: ...

    def create_lease_payer(self, record: LeasePayerRecord) -> LeasePayerRecord: ...

    def get_lease_payer_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> LeasePayerRecord | None: ...

    def list_lease_payers(
        self,
        lease_id: int,
        *,
        organization_id: int | None = None,
        active_only: bool = True,
    ) -> list[LeasePayerRecord]: ...

    def update_lease_payer(
        self,
        record: LeasePayerRecord,
        *,
        organization_id: int | None = None,
    ) -> LeasePayerRecord | None: ...

    def delete_lease_payer(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool: ...

    # --- Oil Tank Balances & Oil Purchases ---
    def record_oil_tank_balance(self, record: OilTankBalanceRecord) -> OilTankBalanceRecord: ...

    def get_oil_tank_balance_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> OilTankBalanceRecord | None: ...

    def list_oil_tank_balances(
        self,
        building_id: int,
        *,
        measurement_type: str | None = None,
        organization_id: int | None = None,
    ) -> list[OilTankBalanceRecord]: ...

    def update_oil_tank_balance(
        self,
        record: OilTankBalanceRecord,
        *,
        organization_id: int | None = None,
    ) -> OilTankBalanceRecord | None: ...

    def delete_oil_tank_balance(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool: ...

    def create_oil_purchase(self, record: OilPurchaseRecord) -> OilPurchaseRecord: ...

    def get_oil_purchase_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> OilPurchaseRecord | None: ...

    def list_oil_purchases(
        self,
        building_id: int,
        *,
        billing_year: int | None = None,
        billing_month: int | None = None,
        organization_id: int | None = None,
    ) -> list[OilPurchaseRecord]: ...

    def update_oil_purchase(
        self,
        record: OilPurchaseRecord,
        *,
        organization_id: int | None = None,
    ) -> OilPurchaseRecord | None: ...

    def delete_oil_purchase(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool: ...

    # --- Building Tasks ---
    def create_building_task(self, record: BuildingTaskRecord) -> BuildingTaskRecord: ...

    def get_building_task_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> BuildingTaskRecord | None: ...

    def list_building_tasks(
        self,
        building_id: int,
        *,
        status: str | None = None,
        organization_id: int | None = None,
    ) -> list[BuildingTaskRecord]: ...

    def update_building_task(
        self,
        record: BuildingTaskRecord,
        *,
        organization_id: int | None = None,
    ) -> BuildingTaskRecord | None: ...

    def delete_building_task(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool: ...


@runtime_checkable
class LedgerRepositoryPort(Protocol):
    """Port for common-charge statements/assessments, expense bills, payments, and allocations."""

    # --- Common Charge Statements & Assessments ---
    def get_or_create_statement(
        self,
        building_id: int,
        year: int,
        month: int,
        *,
        organization_id: int | None = None,
        currency: str = "EUR",
        due_date: date | None = None,
    ) -> CommonChargeStatementRecord: ...

    def get_statement_by_period(
        self,
        building_id: int,
        year: int,
        month: int,
        *,
        organization_id: int | None = None,
    ) -> CommonChargeStatementRecord | None: ...

    def get_statement_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> CommonChargeStatementRecord | None: ...

    def list_statements_for_building(
        self,
        building_id: int,
        *,
        year: int | None = None,
        organization_id: int | None = None,
    ) -> list[CommonChargeStatementRecord]: ...

    def update_statement_status(
        self,
        public_uuid: str,
        status: str,
        *,
        total_amount: Decimal | None = None,
        issued_at: datetime | None = None,
        organization_id: int | None = None,
    ) -> CommonChargeStatementRecord | None: ...

    def create_assessment(
        self,
        record: CommonChargeAssessmentRecord,
    ) -> CommonChargeAssessmentRecord: ...

    def get_assessment_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> CommonChargeAssessmentRecord | None: ...

    def list_assessments_for_statement(
        self,
        statement_id: int,
        *,
        organization_id: int | None = None,
    ) -> list[CommonChargeAssessmentRecord]: ...

    def delete_assessments_for_statement(
        self,
        statement_id: int,
        *,
        organization_id: int | None = None,
    ) -> int: ...

    def list_assessments_for_payer(
        self,
        *,
        lease_payer_id: int | None = None,
        unit_owner_id: int | None = None,
        unpaid_only: bool = False,
        organization_id: int | None = None,
    ) -> list[CommonChargeAssessmentRecord]: ...

    def update_assessment_settlement(
        self,
        public_uuid: str,
        *,
        amount_paid: Decimal,
        status: str,
        organization_id: int | None = None,
    ) -> CommonChargeAssessmentRecord | None: ...

    # --- Expense Bills (Monthly Sheet & Tracked specific_bill) ---
    def create_expense_bill(self, record: ExpenseBillRecord) -> ExpenseBillRecord: ...

    def get_expense_bill_by_id(
        self,
        bill_id: int,
        *,
        organization_id: int | None = None,
    ) -> ExpenseBillRecord | None: ...

    def get_expense_bill_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> ExpenseBillRecord | None: ...

    def list_expense_bills(
        self,
        building_id: int,
        *,
        billing_year: int | None = None,
        billing_month: int | None = None,
        include_in_monthly_sheet: bool | None = None,
        track_settlement: bool | None = None,
        apartment_id: int | None = None,
        organization_id: int | None = None,
    ) -> list[ExpenseBillRecord]: ...

    def list_future_expense_bills(
        self,
        building_id: int,
        *,
        as_of_date: date | None = None,
        organization_id: int | None = None,
    ) -> list[ExpenseBillRecord]: ...

    def update_expense_bill(
        self,
        record: ExpenseBillRecord,
        *,
        organization_id: int | None = None,
    ) -> ExpenseBillRecord | None: ...

    def delete_expense_bill(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool: ...

    # --- Payments & Payment Allocations ---
    def create_payment(self, record: PaymentRecord) -> PaymentRecord: ...

    def get_payment_by_id(
        self,
        payment_id: int,
        *,
        organization_id: int | None = None,
    ) -> PaymentRecord | None: ...

    def get_payment_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> PaymentRecord | None: ...

    def list_payments(
        self,
        building_id: int,
        *,
        apartment_id: int | None = None,
        lease_payer_id: int | None = None,
        unit_owner_id: int | None = None,
        verification_status: str | None = None,
        organization_id: int | None = None,
    ) -> list[PaymentRecord]: ...

    def update_payment_verification(
        self,
        public_uuid: str,
        verification_status: str,
        *,
        organization_id: int | None = None,
    ) -> PaymentRecord | None: ...

    def create_payment_allocation(
        self,
        record: PaymentAllocationRecord,
    ) -> PaymentAllocationRecord: ...

    def list_allocations_for_payment(
        self,
        payment_id: int,
        *,
        organization_id: int | None = None,
    ) -> list[PaymentAllocationRecord]: ...

    def list_allocations_for_target(
        self,
        *,
        common_charge_assessment_id: int | None = None,
        expense_bill_id: int | None = None,
        organization_id: int | None = None,
    ) -> list[PaymentAllocationRecord]: ...

    def get_unpaid_assessment_balance(
        self,
        *,
        building_id: int,
        apartment_id: int | None = None,
        lease_payer_id: int | None = None,
        unit_owner_id: int | None = None,
        organization_id: int | None = None,
    ) -> Decimal: ...

    def get_specific_bill_outstanding(
        self,
        expense_bill_id: int,
        *,
        organization_id: int | None = None,
    ) -> Decimal: ...
