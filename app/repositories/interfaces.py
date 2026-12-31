"""Hexagonal repository ports (interfaces) using typing.Protocol.

These contracts depend exclusively on pure ``app.domain`` dataclasses and standard-library
primitives so that domain engines and services remain completely decoupled from SQLAlchemy
or any specific database backend.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from app.importer.schema import WorkbookBundle

from app.domain.ledger import (
    AdvanceCommitmentRecord,
    AdvanceRequestRecord,
    AdvanceSettlementRecord,
    CreditEntryRecord,
    CreditSourceRecord,
    FinancialRelationshipKey,
    InterSiloSettlementRecord,
    ProviderPaymentRecord,
    ReversalEntryRecord,
)
from app.domain import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentOccupancyPeriodRecord,
    ApartmentRecord,
    BuildingLinkRequestRecord,
    BuildingRecord,
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    LeasePayerRecord,
    LeaseRecord,
    BuildingTaskRecord,
    OilPurchaseAllocationRecord,
    OilPurchaseRecord,
    OilTankBalanceRecord,
    OilTankSettlementPayerRecord,
    OilTankSettlementRecord,
    PaymentAllocationRecord,
    PaymentRecord,
    ReserveFundEntryRecord,
    UnitJoinCodeRecord,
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
        expected_updated_at: datetime | None = None,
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

    def list_lease_payers_by_lease_ids(
        self,
        lease_ids: Sequence[int],
        *,
        organization_id: int | None = None,
        active_only: bool = False,
    ) -> list[LeasePayerRecord]: ...

    def update_lease_payer(
        self,
        record: LeasePayerRecord,
        *,
        organization_id: int | None = None,
    ) -> LeasePayerRecord | None: ...

    def referenced_lease_payer_ids(self, payers: Sequence[LeasePayerRecord]) -> set[int]: ...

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

    def list_oil_tank_balances_for_purchase(
        self,
        purchase_id: int,
        *,
        organization_id: int,
    ) -> list[OilTankBalanceRecord]: ...

    def list_oil_tank_balances_for_purchases(
        self,
        purchase_ids: Sequence[int],
        *,
        organization_id: int,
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

    def get_oil_purchase_by_expense_bill_id(
        self,
        expense_bill_id: int,
        *,
        organization_id: int,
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

    # --- Oil Purchase Allocations ---
    def create_oil_purchase_allocation(
        self,
        record: OilPurchaseAllocationRecord,
    ) -> OilPurchaseAllocationRecord: ...

    def replace_oil_purchase_allocations(
        self,
        oil_purchase_id: int,
        allocations: Sequence[OilPurchaseAllocationRecord],
        *,
        organization_id: int,
    ) -> list[OilPurchaseAllocationRecord] | None: ...

    def list_oil_purchase_allocations(
        self,
        oil_purchase_id: int,
        *,
        organization_id: int,
    ) -> list[OilPurchaseAllocationRecord]: ...

    def list_oil_purchase_allocations_for_purchases(
        self,
        oil_purchase_ids: Sequence[int],
        *,
        organization_id: int,
        apartment_id: int | None = None,
    ) -> list[OilPurchaseAllocationRecord]: ...

    def delete_oil_purchase_allocations(
        self,
        oil_purchase_id: int,
        *,
        organization_id: int,
    ) -> int: ...

    # --- Oil Tank Settlements & Payers ---
    def create_oil_tank_settlement(
        self,
        record: OilTankSettlementRecord,
    ) -> OilTankSettlementRecord: ...

    def get_oil_tank_settlement_by_id(
        self,
        settlement_id: int,
        *,
        organization_id: int,
    ) -> OilTankSettlementRecord | None: ...

    def get_oil_tank_settlement_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> OilTankSettlementRecord | None: ...

    def list_oil_tank_settlements(
        self,
        *,
        organization_id: int,
        building_id: int | None = None,
        lease_id: int | None = None,
        lease_ids: Sequence[int] | None = None,
        apartment_id: int | None = None,
        expense_bill_ids: Sequence[int] | None = None,
        settlement_type: str | None = None,
        status: str | None = None,
    ) -> list[OilTankSettlementRecord]: ...

    def update_oil_tank_settlement(
        self,
        record: OilTankSettlementRecord,
        *,
        organization_id: int,
    ) -> OilTankSettlementRecord | None: ...

    def replace_oil_tank_settlement_payers(
        self,
        settlement_id: int,
        payers: Sequence[OilTankSettlementPayerRecord],
        *,
        organization_id: int,
    ) -> OilTankSettlementRecord | None: ...

    def delete_oil_tank_settlement(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> bool: ...

    # --- Reserve Fund Entries ---
    def create_reserve_fund_entry(
        self,
        record: ReserveFundEntryRecord,
    ) -> ReserveFundEntryRecord: ...

    def get_reserve_fund_entry_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> ReserveFundEntryRecord | None: ...

    def list_reserve_fund_entries(
        self,
        *,
        organization_id: int,
        building_id: int | None = None,
        building_ids: Sequence[int] | None = None,
        oil_tank_settlement_id: int | None = None,
        payment_id: int | None = None,
        lease_id: int | None = None,
        source_type: str | None = None,
        entry_type: str | None = None,
        currency: str | None = None,
    ) -> list[ReserveFundEntryRecord]: ...

    def update_reserve_fund_entry(
        self,
        record: ReserveFundEntryRecord,
        *,
        organization_id: int,
    ) -> ReserveFundEntryRecord | None: ...

    def delete_reserve_fund_entry(
        self,
        public_uuid: str,
        *,
        organization_id: int,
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

    # --- Opt-in Address Discovery, Occupancy Periods, Unit Join Codes & Link Requests ---
    def find_discoverable_buildings_by_address_key(
        self,
        normalized_address_key: str,
        *,
        country_code: str | None = None,
        exclude_organization_id: int | None = None,
    ) -> list[BuildingRecord]: ...

    def create_occupancy_period(
        self,
        record: ApartmentOccupancyPeriodRecord,
    ) -> ApartmentOccupancyPeriodRecord: ...

    def get_occupancy_period_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
        building_id: int | None = None,
        apartment_id: int | None = None,
    ) -> ApartmentOccupancyPeriodRecord | None: ...

    def list_occupancy_periods_for_apartment(
        self,
        apartment_id: int,
        *,
        organization_id: int,
        building_id: int | None = None,
        on_date: date | None = None,
    ) -> list[ApartmentOccupancyPeriodRecord]: ...

    def list_occupancy_periods_for_building(
        self,
        building_id: int,
        *,
        organization_id: int,
        on_date: date | None = None,
    ) -> list[ApartmentOccupancyPeriodRecord]: ...

    def update_occupancy_period(
        self,
        record: ApartmentOccupancyPeriodRecord,
        *,
        organization_id: int,
    ) -> ApartmentOccupancyPeriodRecord | None: ...

    def delete_occupancy_period(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> bool: ...

    def create_unit_join_code(
        self,
        record: UnitJoinCodeRecord,
    ) -> UnitJoinCodeRecord: ...

    def get_unit_join_code_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
        building_id: int | None = None,
    ) -> UnitJoinCodeRecord | None: ...

    def get_unit_join_code_by_hash(
        self,
        code_hash: str,
        *,
        organization_id: int | None = None,
    ) -> UnitJoinCodeRecord | None: ...

    def list_unit_join_codes_for_apartment(
        self,
        apartment_id: int,
        *,
        organization_id: int,
        building_id: int | None = None,
        active_only: bool = False,
        as_of: datetime | None = None,
    ) -> list[UnitJoinCodeRecord]: ...

    def consume_unit_join_code(
        self,
        public_uuid: str,
        *,
        used_by_user_id: int,
        used_at: datetime | None = None,
        organization_id: int | None = None,
    ) -> UnitJoinCodeRecord | None: ...

    def revoke_unit_join_code(
        self,
        public_uuid: str,
        *,
        organization_id: int,
        revoked_at: datetime | None = None,
    ) -> UnitJoinCodeRecord | None: ...

    def create_building_link_request(
        self,
        record: BuildingLinkRequestRecord,
    ) -> BuildingLinkRequestRecord: ...

    def get_building_link_request_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
        building_id: int | None = None,
    ) -> BuildingLinkRequestRecord | None: ...

    def list_building_link_requests(
        self,
        building_id: int,
        *,
        organization_id: int,
        status: str | None = None,
    ) -> list[BuildingLinkRequestRecord]: ...

    def list_building_link_requests_by_requester(
        self,
        requester_user_id: int,
        *,
        status: str | None = None,
    ) -> list[BuildingLinkRequestRecord]: ...

    def update_building_link_request(
        self,
        record: BuildingLinkRequestRecord,
        *,
        organization_id: int | None = None,
    ) -> BuildingLinkRequestRecord | None: ...


@runtime_checkable
class LedgerRepositoryPort(Protocol):
    """Port for common-charge statements/assessments, expense bills, payments, and allocations."""

    def payment_transaction(self, organization_uuid: str) -> AbstractContextManager[None]: ...

    def archive_confirmed_lines(self, statement_id: int, *, organization_id: int) -> None: ...

    def load_oil_workbook_rows(self, organization_id: int, bundle: WorkbookBundle) -> dict[str, tuple]: ...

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
        revision_number: int | None = None,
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

    def refresh_draft_assessments(
        self,
        statement_id: int,
        assessments: Sequence[CommonChargeAssessmentRecord],
        *,
        organization_id: int,
    ) -> list[CommonChargeAssessmentRecord]: ...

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

    def lock_expense_bill(self, bill_id: int, *, organization_id: int) -> ExpenseBillRecord | None:
        """Lock and reload one expense before a financial change."""
        ...

    def expense_has_advance(self, bill_id: int, *, organization_id: int) -> bool:
        """Return whether an advance reserves or has settled this bill."""
        ...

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
        collection_mode: str | None = None,
        status: str | None = None,
        silo: str | None = None,
        apartment_id: int | None = None,
        organization_id: int | None = None,
    ) -> list[ExpenseBillRecord]: ...

    def list_expense_bills_by_ids(
        self,
        bill_ids: Sequence[int],
        *,
        organization_id: int,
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

    # --- Expense Allocations ---
    def create_expense_allocation(
        self,
        record: ExpenseAllocationRecord,
    ) -> ExpenseAllocationRecord: ...

    def get_expense_allocation_by_id(
        self,
        allocation_id: int,
        *,
        organization_id: int,
    ) -> ExpenseAllocationRecord | None: ...

    def get_expense_allocation_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> ExpenseAllocationRecord | None: ...

    def list_expense_allocations(
        self,
        *,
        organization_id: int,
        expense_bill_id: int | None = None,
        expense_bill_ids: Sequence[int] | None = None,
        apartment_id: int | None = None,
        lease_id: int | None = None,
        lease_ids: Sequence[int] | None = None,
        lease_payer_id: int | None = None,
        lease_payer_ids: Sequence[int] | None = None,
        unit_owner_id: int | None = None,
        collection_mode: str | None = None,
        common_charge_assessment_id: int | None = None,
        common_charge_assessment_ids: Sequence[int] | None = None,
        status: str | None = None,
        unpaid_only: bool = False,
    ) -> list[ExpenseAllocationRecord]: ...

    def update_expense_allocation(
        self,
        record: ExpenseAllocationRecord,
        *,
        organization_id: int,
    ) -> ExpenseAllocationRecord | None: ...

    def update_expense_allocation_settlement(
        self,
        public_uuid: str,
        *,
        amount_paid: Decimal,
        status: str,
        organization_id: int,
    ) -> ExpenseAllocationRecord | None: ...

    def replace_expense_allocations_for_bill(
        self,
        expense_bill_id: int,
        allocations: Sequence[ExpenseAllocationRecord],
        *,
        organization_id: int,
    ) -> list[ExpenseAllocationRecord] | None: ...

    def delete_expense_allocation(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> bool: ...

    def get_expense_allocation_outstanding(
        self,
        expense_allocation_id: int,
        *,
        organization_id: int,
    ) -> Decimal: ...

    # --- Provider Payments ---
    def record_provider_payment(
        self,
        record: ProviderPaymentRecord,
    ) -> ProviderPaymentRecord: ...

    def get_provider_payment_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> ProviderPaymentRecord | None: ...

    def list_provider_payments(
        self,
        *,
        organization_id: int,
        building_id: int | None = None,
        expense_bill_id: int | None = None,
        expense_bill_ids: Sequence[int] | None = None,
    ) -> list[ProviderPaymentRecord]: ...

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

    def payment_snapshot(self, public_uuid: str, *, organization_id: int) -> dict[str, Any] | None: ...

    def list_allocations_for_payment(
        self,
        payment_id: int,
        *,
        organization_id: int | None = None,
    ) -> list[PaymentAllocationRecord]: ...

    def list_allocations_for_payments(
        self,
        payment_ids: Sequence[int],
        *,
        organization_id: int,
    ) -> list[PaymentAllocationRecord]: ...

    def list_allocations_for_target(
        self,
        *,
        common_charge_assessment_id: int | None = None,
        expense_bill_id: int | None = None,
        expense_allocation_id: int | None = None,
        organization_id: int | None = None,
    ) -> list[PaymentAllocationRecord]: ...

    def rent_targets(self, payer_ids: Sequence[int], *, organization_id: int) -> dict[int, str]: ...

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


@runtime_checkable
class FinanceLedgerRepositoryPort(Protocol):
    """Port for provider payments, receipts, relationship-scoped credits, advances, and reversals."""

    def finance_transaction(self, organization_id: int) -> Iterator[None]: ...

    # --- Provider Payments ---
    def record_provider_payment(
        self,
        record: ProviderPaymentRecord,
    ) -> ProviderPaymentRecord: ...

    def get_provider_payment_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> ProviderPaymentRecord | None: ...

    def list_provider_payments(
        self,
        *,
        organization_id: int,
        building_id: int | None = None,
        expense_bill_id: int | None = None,
        expense_bill_ids: Sequence[int] | None = None,
    ) -> list[ProviderPaymentRecord]: ...

    # --- Receipts (Payments & Allocations) ---
    def record_payment(
        self,
        record: PaymentRecord,
        allocations: Sequence[PaymentAllocationRecord] = (),
    ) -> tuple[PaymentRecord, list[PaymentAllocationRecord]]: ...

    def get_payment_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> PaymentRecord | None: ...

    def list_payments_for_relationship(
        self,
        *,
        organization_id: int,
        relationship: FinancialRelationshipKey,
        verification_status: str | None = None,
    ) -> list[PaymentRecord]: ...

    # --- Credit Sources & Entries ---
    def lock_credit_source(
        self,
        credit_source_id: int,
        *,
        organization_id: int,
    ) -> CreditSourceRecord | None: ...

    def create_credit_source(
        self,
        record: CreditSourceRecord,
    ) -> CreditSourceRecord: ...

    def get_credit_source_by_id(
        self,
        credit_source_id: int,
        *,
        organization_id: int,
    ) -> CreditSourceRecord | None: ...

    def get_credit_source_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> CreditSourceRecord | None: ...

    def list_credit_sources(
        self,
        *,
        organization_id: int,
        relationship: FinancialRelationshipKey | None = None,
        currency: str | None = None,
        include_restricted: bool = False,
    ) -> list[CreditSourceRecord]: ...

    def create_credit_entry(
        self,
        record: CreditEntryRecord,
        *,
        allow_inter_silo: bool = False,
        allow_restricted: bool = False,
    ) -> CreditEntryRecord: ...

    def list_credit_entries(
        self,
        *,
        organization_id: int,
        credit_source_id: int | None = None,
        credit_source_ids: Sequence[int] | None = None,
    ) -> list[CreditEntryRecord]: ...

    def get_credit_source_available_balance(
        self,
        credit_source_id: int,
        *,
        organization_id: int,
    ) -> Decimal: ...

    def get_available_credit_balance(
        self,
        *,
        organization_id: int,
        relationship: FinancialRelationshipKey,
        include_restricted: bool = False,
    ) -> Decimal: ...

    # --- Inter-Silo Settlements ---
    def create_inter_silo_settlement(
        self,
        record: InterSiloSettlementRecord,
    ) -> InterSiloSettlementRecord: ...

    def get_inter_silo_settlement_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> InterSiloSettlementRecord | None: ...

    def list_inter_silo_settlements(
        self,
        *,
        organization_id: int,
        relationship: FinancialRelationshipKey | None = None,
        counterpart_group_uuid: str | None = None,
        cash_status: str | None = None,
    ) -> list[InterSiloSettlementRecord]: ...

    def update_inter_silo_cash_status(
        self,
        public_uuid: str,
        *,
        organization_id: int,
        cash_status: str,
        cash_settled_at: datetime | None = None,
        cash_settlement_reference: str | None = None,
        cash_settled_by_user_id: int | None = None,
    ) -> InterSiloSettlementRecord | None: ...

    # --- Advance Requests, Commitments & Settlements ---
    def lock_advance_request(
        self,
        advance_request_id: int,
        *,
        organization_id: int,
    ) -> AdvanceRequestRecord | None: ...

    def create_advance_request(
        self,
        record: AdvanceRequestRecord,
    ) -> AdvanceRequestRecord: ...

    def get_advance_request_by_id(
        self,
        advance_request_id: int,
        *,
        organization_id: int,
    ) -> AdvanceRequestRecord | None: ...

    def get_advance_request_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> AdvanceRequestRecord | None: ...

    def list_advance_requests(
        self,
        *,
        organization_id: int,
        building_id: int | None = None,
        status: str | None = None,
    ) -> list[AdvanceRequestRecord]: ...

    def delete_advance_request(self, public_uuid: str, *, organization_id: int) -> bool:
        """Delete a locked, unused request."""
        ...

    def update_advance_request(
        self,
        record: AdvanceRequestRecord,
        *,
        organization_id: int,
    ) -> AdvanceRequestRecord | None: ...

    def upsert_advance_commitment(
        self,
        record: AdvanceCommitmentRecord,
    ) -> AdvanceCommitmentRecord: ...

    def get_advance_commitment_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> AdvanceCommitmentRecord | None: ...

    def list_advance_commitments(
        self,
        *,
        organization_id: int,
        advance_request_id: int,
        relationship: FinancialRelationshipKey | None = None,
    ) -> list[AdvanceCommitmentRecord]: ...

    def create_advance_settlement(
        self,
        record: AdvanceSettlementRecord,
    ) -> AdvanceSettlementRecord: ...

    def get_advance_settlement_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> AdvanceSettlementRecord | None: ...

    def list_advance_settlements(
        self,
        *,
        organization_id: int,
        building_id: int | None = None,
        advance_request_ids: Sequence[int] | None = None,
    ) -> list[AdvanceSettlementRecord]: ...

    # --- Reversals ---
    def create_reversal_entry(
        self,
        record: ReversalEntryRecord,
    ) -> ReversalEntryRecord: ...

    def get_reversal_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> ReversalEntryRecord | None: ...

    def list_reversal_entries(
        self,
        *,
        organization_id: int,
        original_entity_type: str | None = None,
        original_entity_uuid: str | None = None,
        counterpart_group_uuid: str | None = None,
        relationship: FinancialRelationshipKey | None = None,
    ) -> list[ReversalEntryRecord]: ...
