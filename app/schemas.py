from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ORMResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# Building
class BuildingCreate(BaseModel):
    name: str
    city: str = "Αθήνα"
    includes_utilities: bool = True
    initial_reserve_fund: Decimal = Decimal("0.00")


class BuildingUpdate(BaseModel):
    name: str | None = None
    city: str | None = None
    includes_utilities: bool | None = None
    initial_reserve_fund: Decimal | None = None


class BuildingResponse(ORMResponse):
    id: int
    name: str
    city: str
    includes_utilities: bool
    initial_reserve_fund: Decimal = Decimal("0.00")
    can_delete: bool = True


# Apartment
class ApartmentCreate(BaseModel):
    building_id: int
    name: str
    sort_order: int = 0
    owner_name: str
    general_shares: Decimal = Decimal("0.0000")
    heating_shares: Decimal = Decimal("0.0000")
    rent_period_type: str = "calendar_month"
    extra_doorbell_name: str | None = None
    includes_utilities: bool = True


class ApartmentUpdate(BaseModel):
    building_id: int | None = None
    name: str | None = None
    sort_order: int | None = None
    owner_name: str | None = None
    general_shares: Decimal | None = None
    heating_shares: Decimal | None = None
    rent_period_type: str | None = None
    extra_doorbell_name: str | None = None
    includes_utilities: bool | None = None


class ApartmentResponse(ORMResponse):
    id: int
    building_id: int
    name: str
    sort_order: int
    owner_name: str
    general_shares: Decimal
    heating_shares: Decimal
    rent_period_type: str
    extra_doorbell_name: str | None
    includes_utilities: bool
    can_delete: bool = True


# Lease
class LeaseCreate(BaseModel):
    apartment_id: int
    tenant_name: str
    salutation_gender: str | None = None
    start_date: date
    end_date: date | None = None
    monthly_rent: Decimal = Decimal("0.00")
    is_owner_occupied: bool = False
    opening_balance: Decimal = Decimal("0.00")
    deposit_amount: Decimal = Decimal("0.00")
    deposit_deducted_amount: Decimal = Decimal("0.00")
    deposit_deduction_notes: str | None = None
    deposit_returned_amount: Decimal = Decimal("0.00")
    deposit_status: Literal["held", "transferred", "settled"] = "held"
    oil_refund_amount: Decimal = Decimal("0.00")
    oil_refund_date: date | None = None
    notes: str | None = None


class LeaseUpdate(BaseModel):
    apartment_id: int | None = None
    tenant_name: str | None = None
    salutation_gender: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    monthly_rent: Decimal | None = None
    is_owner_occupied: bool | None = None
    opening_balance: Decimal | None = None
    deposit_amount: Decimal | None = None
    deposit_deducted_amount: Decimal | None = None
    deposit_deduction_notes: str | None = None
    deposit_returned_amount: Decimal | None = None
    deposit_status: Literal["held", "transferred", "settled"] | None = None
    oil_refund_amount: Decimal | None = None
    oil_refund_date: date | None = None
    notes: str | None = None


class LeaseResponse(ORMResponse):
    id: int
    apartment_id: int
    tenant_name: str
    salutation_gender: str | None
    start_date: date
    end_date: date | None
    monthly_rent: Decimal
    is_owner_occupied: bool
    opening_balance: Decimal = Decimal("0.00")
    deposit_amount: Decimal = Decimal("0.00")
    deposit_deducted_amount: Decimal = Decimal("0.00")
    deposit_deduction_notes: str | None = None
    deposit_returned_amount: Decimal = Decimal("0.00")
    deposit_status: str = "held"
    oil_refund_amount: Decimal = Decimal("0.00")
    oil_refund_date: date | None = None
    notes: str | None
    final_end_balance: Decimal | None = None


class LeaseRenewRequest(BaseModel):
    new_start_date: date
    old_end_date: date | None = None
    new_end_date: date | None = None
    monthly_rent: Decimal | None = None
    additional_deposit: Decimal = Decimal("0.00")
    carry_balance: bool = True
    notes: str | None = None


class LeaseRenewResponse(BaseModel):
    old_lease: LeaseResponse
    new_lease: LeaseResponse
    carried_balance: Decimal
    transferred_deposit: Decimal


# UtilityBill (deprecated — retained until /api/bills removal in Step 7)
class UtilityBillCreate(BaseModel):
    building_id: int
    billing_year: int
    billing_month: int
    description: str
    bill_type: str
    bill_date: date | None = None
    amount: Decimal
    sort_order: int = 0


class UtilityBillUpdate(BaseModel):
    building_id: int | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    description: str | None = None
    bill_type: str | None = None
    bill_date: date | None = None
    amount: Decimal | None = None
    sort_order: int | None = None


class UtilityBillResponse(ORMResponse):
    id: int
    building_id: int
    billing_year: int
    billing_month: int
    description: str
    bill_type: str
    bill_date: date | None
    amount: Decimal
    sort_order: int


# OilPurchase
class OilPurchaseCreate(BaseModel):
    building_id: int
    purchase_date: date
    liters: Decimal
    level_before_cm: Decimal | None = None
    level_after_cm: Decimal | None = None
    price_per_liter: Decimal | None = None
    total_cost: Decimal


class OilPurchaseUpdate(BaseModel):
    building_id: int | None = None
    purchase_date: date | None = None
    liters: Decimal | None = None
    level_before_cm: Decimal | None = None
    level_after_cm: Decimal | None = None
    price_per_liter: Decimal | None = None
    total_cost: Decimal | None = None


class OilPurchaseResponse(ORMResponse):
    id: int
    building_id: int
    purchase_date: date
    liters: Decimal
    level_before_cm: Decimal | None
    level_after_cm: Decimal | None
    price_per_liter: Decimal
    total_cost: Decimal


# MonthlySetting
class MonthlySettingCreate(BaseModel):
    building_id: int
    billing_year: int
    billing_month: int
    included_oil_purchase_id: int | None = None


class MonthlySettingResponse(ORMResponse):
    id: int
    building_id: int
    billing_year: int
    billing_month: int
    included_oil_purchase_id: int | None


# TenantPayment
class PaymentPinInput(BaseModel):
    bill_id: int
    amount: Decimal = Field(..., gt=Decimal("0"))
    notes: str | None = None


class PaymentBillAllocationResponse(ORMResponse):
    id: int
    tenant_payment_id: int
    bill_id: int
    amount: Decimal
    allocation_type: str
    is_locked: bool
    notes: str | None = None


class TenantPaymentCreate(BaseModel):
    apartment_id: int
    billing_year: int
    billing_month: int
    rent_payment_date: date | None = None
    rent_amount_paid: Decimal = Decimal("0.00")
    utilities_initial_amount: Decimal | None = None
    utilities_payment_date: date | None = None
    utilities_amount_paid: Decimal = Decimal("0.00")
    reserved_supply_id: int | None = None
    settlement_source: Literal["payment", "deposit_offset", "write_off"] = "payment"
    pins: list[PaymentPinInput] = []
    receipt_printed: bool = False
    notes: str | None = None


class TenantPaymentUpdate(BaseModel):
    apartment_id: int | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    rent_payment_date: date | None = None
    rent_amount_paid: Decimal | None = None
    utilities_initial_amount: Decimal | None = None
    utilities_payment_date: date | None = None
    utilities_amount_paid: Decimal | None = None
    reserved_supply_id: int | None = None
    settlement_source: Literal["payment", "deposit_offset", "write_off"] | None = None
    pins: list[PaymentPinInput] | None = None
    receipt_printed: bool | None = None
    notes: str | None = None


class TenantPaymentResponse(ORMResponse):
    id: int
    apartment_id: int
    billing_year: int
    billing_month: int
    rent_payment_date: date | None
    rent_amount_paid: Decimal
    utilities_initial_amount: Decimal | None
    utilities_payment_date: date | None
    utilities_amount_paid: Decimal
    reserved_supply_id: int | None = None
    settlement_source: str = "payment"
    receipt_printed: bool
    notes: str | None
    source: str = "manual"
    bank_transaction_id: int | None = None
    bill_allocations: list[PaymentBillAllocationResponse] = []


# Receipt
class ReceiptCreate(BaseModel):
    apartment_id: int
    tenant_payment_id: int | None = None
    billing_year: int
    billing_month: int
    tenant_name: str
    issue_date: date
    carryover_balance: Decimal = Decimal("0.00")
    notes: str | None = None


class ReceiptUpdate(BaseModel):
    apartment_id: int | None = None
    tenant_payment_id: int | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    tenant_name: str | None = None
    issue_date: date | None = None
    carryover_balance: Decimal | None = None
    notes: str | None = None


class ReceiptResponse(ORMResponse):
    id: int
    apartment_id: int
    tenant_payment_id: int | None
    billing_year: int
    billing_month: int
    tenant_name: str
    issue_date: date
    carryover_balance: Decimal
    notes: str | None


# OilPurchaseAllocation
class OilPurchaseAllocationCreate(BaseModel):
    oil_purchase_id: int
    apartment_id: int
    tenant_or_owner_name: str
    percentage: Decimal
    amount: Decimal
    notes: str | None = None


class OilPurchaseAllocationUpdate(BaseModel):
    oil_purchase_id: int | None = None
    apartment_id: int | None = None
    tenant_or_owner_name: str | None = None
    percentage: Decimal | None = None
    amount: Decimal | None = None
    notes: str | None = None


class OilPurchaseAllocationResponse(ORMResponse):
    id: int
    oil_purchase_id: int
    apartment_id: int
    tenant_or_owner_name: str
    percentage: Decimal
    amount: Decimal
    notes: str | None


# OilPayment
class OilPaymentCreate(BaseModel):
    apartment_id: int
    oil_purchase_id: int | None = None
    payment_type: str
    payment_date: date
    amount: Decimal
    payer_name: str | None = None
    notes: str | None = None


class OilPaymentUpdate(BaseModel):
    apartment_id: int | None = None
    oil_purchase_id: int | None = None
    payment_type: str | None = None
    payment_date: date | None = None
    amount: Decimal | None = None
    payer_name: str | None = None
    notes: str | None = None


class OilPaymentResponse(ORMResponse):
    id: int
    apartment_id: int
    oil_purchase_id: int | None
    payment_type: str
    payment_date: date
    amount: Decimal
    payer_name: str | None
    notes: str | None


# OilTankBalance
class OilTankBalanceCreate(BaseModel):
    oil_purchase_id: int
    measurement_date: date
    remaining_cm: Decimal
    remaining_liters: Decimal
    remaining_value: Decimal
    apartment_id: int
    tenant_name: str
    percentage: Decimal
    charge_amount: Decimal
    paid_date: date | None = None


class OilTankBalanceUpdate(BaseModel):
    oil_purchase_id: int | None = None
    measurement_date: date | None = None
    remaining_cm: Decimal | None = None
    remaining_liters: Decimal | None = None
    remaining_value: Decimal | None = None
    apartment_id: int | None = None
    tenant_name: str | None = None
    percentage: Decimal | None = None
    charge_amount: Decimal | None = None
    paid_date: date | None = None


class OilTankBalanceResponse(ORMResponse):
    id: int
    oil_purchase_id: int
    measurement_date: date
    remaining_cm: Decimal
    remaining_liters: Decimal
    remaining_value: Decimal
    apartment_id: int
    tenant_name: str
    percentage: Decimal
    charge_amount: Decimal
    paid_date: date | None


# NaturalGasBill
class NaturalGasBillCreate(BaseModel):
    bill_type: str
    bill_date: date
    period_from: date | None = None
    period_to: date | None = None
    meter_5th: Decimal
    meter_4th: Decimal
    issue_date: date | None = None
    due_date: date | None = None
    amount: Decimal = Decimal("0.00")
    payment_date: date | None = None


class NaturalGasBillUpdate(BaseModel):
    bill_type: str | None = None
    bill_date: date | None = None
    period_from: date | None = None
    period_to: date | None = None
    meter_5th: Decimal | None = None
    meter_4th: Decimal | None = None
    issue_date: date | None = None
    due_date: date | None = None
    amount: Decimal | None = None
    payment_date: date | None = None


class NaturalGasBillResponse(ORMResponse):
    id: int
    bill_type: str
    bill_date: date
    period_from: date | None
    period_to: date | None
    meter_5th: Decimal
    meter_4th: Decimal
    issue_date: date | None
    due_date: date | None
    amount: Decimal
    payment_date: date | None


# UtilitySupplyType & MeterType
class UtilitySupplyTypeCreate(BaseModel):
    name: str


class UtilitySupplyTypeResponse(ORMResponse):
    id: int
    name: str
    can_delete: bool = True


class MeterTypeCreate(BaseModel):
    name: str
    unit_name: str
    uses_readings: bool = True


class MeterTypeUpdate(BaseModel):
    name: str | None = None
    unit_name: str | None = None
    uses_readings: bool | None = None


class MeterTypeResponse(ORMResponse):
    id: int
    name: str
    unit_name: str
    uses_readings: bool
    can_delete: bool = True


# AllocationProfile
class AllocationProfileMemberIn(BaseModel):
    apartment_id: int
    share_value: Decimal = Decimal("0.0000")
    sort_order: int = 0


class AllocationProfileCreate(BaseModel):
    building_id: int
    name: str
    allocation_mode: str = "fixed_pct"
    closed_owner_pct: Decimal = Field(default=Decimal("30.00"), ge=Decimal("0"), le=Decimal("100"))
    notes: str | None = None
    members: list[AllocationProfileMemberIn] = []


class AllocationProfileUpdate(BaseModel):
    name: str | None = None
    allocation_mode: str | None = None
    closed_owner_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"))
    notes: str | None = None
    members: list[AllocationProfileMemberIn] | None = None


class AllocationProfileMemberResponse(ORMResponse):
    id: int
    apartment_id: int
    apartment_name: str = ""
    share_value: Decimal
    sort_order: int


# SharedSupply
class SharedSupplyMemberIn(BaseModel):
    apartment_id: int
    fixed_percentage: Decimal = Decimal("0.0000")
    sort_order: int = 0


class SharedSupplyCreate(BaseModel):
    building_id: int
    supply_type_id: int | None = None
    meter_type_id: int | None = None
    allocation_profile_id: int | None = None
    name: str
    allocation_mode: str = "fixed_pct"
    include_in_monthly_sheet: bool = False
    is_oil: bool = False
    is_active: bool = True
    sort_order: int = 0
    notes: str | None = None
    members: list[SharedSupplyMemberIn] = []


class SharedSupplyUpdate(BaseModel):
    supply_type_id: int | None = None
    meter_type_id: int | None = None
    allocation_profile_id: int | None = None
    name: str | None = None
    allocation_mode: str | None = None
    include_in_monthly_sheet: bool | None = None
    is_oil: bool | None = None
    is_active: bool | None = None
    sort_order: int | None = None
    notes: str | None = None
    members: list[SharedSupplyMemberIn] | None = None


class SharedSupplyCopyAllocationIn(BaseModel):
    source_supply_id: int | None = None
    source_profile_id: int | None = None


class SharedSupplyReadingIn(BaseModel):
    apartment_id: int
    meter_reading: Decimal = Decimal("0.00")
    paid_date: date | None = None


class SharedSupplyBillAllocationIn(BaseModel):
    apartment_id: int
    tenant_or_owner_name: str | None = None
    percentage: Decimal = Decimal("0.0000")
    amount: Decimal = Decimal("0.00")
    owner_amount: Decimal = Decimal("0.00")
    paid_date: date | None = None
    notes: str | None = None


class SharedSupplyBillCreate(BaseModel):
    building_id: int | None = None
    shared_supply_id: int | None = None
    allocation_target: Literal["profile", "apartments", "owner_only"] = "profile"
    allocation_profile_id: int | None = None
    apartment_split_mode: Literal["equal", "general_shares", "heating_shares", "custom"] | None = None
    owner_apartment_id: int | None = None
    include_in_monthly_sheet: bool | None = None
    track_settlement: bool = False
    recurring_rule_id: int | None = None
    target_apartment_ids: list[int] = []
    bill_type: str = "Τακτικός"
    bill_date: date
    billing_year: int | None = None
    billing_month: int | None = None
    description: str | None = None
    period_from: date | None = None
    period_to: date | None = None
    issue_date: date | None = None
    due_date: date | None = None
    amount: Decimal = Decimal("0.00")
    liters: Decimal | None = None
    level_before_cm: Decimal | None = None
    level_after_cm: Decimal | None = None
    price_per_liter: Decimal | None = None
    payment_date: date | None = None
    readings: list[SharedSupplyReadingIn] = []
    allocations: list[SharedSupplyBillAllocationIn] | None = None


class SharedSupplyBillUpdate(BaseModel):
    building_id: int | None = None
    shared_supply_id: int | None = None
    allocation_target: Literal["profile", "apartments", "owner_only"] | None = None
    allocation_profile_id: int | None = None
    apartment_split_mode: Literal["equal", "general_shares", "heating_shares", "custom"] | None = None
    owner_apartment_id: int | None = None
    include_in_monthly_sheet: bool | None = None
    track_settlement: bool | None = None
    recurring_rule_id: int | None = None
    target_apartment_ids: list[int] | None = None
    bill_type: str | None = None
    bill_date: date | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    description: str | None = None
    period_from: date | None = None
    period_to: date | None = None
    issue_date: date | None = None
    due_date: date | None = None
    amount: Decimal | None = None
    liters: Decimal | None = None
    level_before_cm: Decimal | None = None
    level_after_cm: Decimal | None = None
    price_per_liter: Decimal | None = None
    payment_date: date | None = None
    readings: list[SharedSupplyReadingIn] | None = None
    allocations: list[SharedSupplyBillAllocationIn] | None = None


# Recurring Expenses & Planning
class RecurringExpenseWindowIn(BaseModel):
    label: str | None = None
    start_month: int = Field(..., ge=1, le=12)
    end_month: int = Field(..., ge=1, le=12)
    estimated_amount: Decimal | None = None
    is_prepaid_or_free: bool = False
    sort_order: int = 0


class RecurringExpenseWindowResponse(ORMResponse):
    id: int
    rule_id: int
    label: str | None = None
    start_month: int
    end_month: int
    estimated_amount: Decimal | None = None
    is_prepaid_or_free: bool
    sort_order: int


class RecurringExpenseRuleCreate(BaseModel):
    building_id: int
    shared_supply_id: int | None = None
    title: str
    schedule_type: Literal["fixed_cycle", "windowed"] = "windowed"
    interval_months: int | None = Field(default=None, ge=1)
    anchor_month: int | None = Field(default=None, ge=1, le=12)
    estimated_amount: Decimal | None = None
    allocation_target: Literal["profile", "apartments", "owner_only"] = "profile"
    allocation_profile_id: int | None = None
    track_settlement: bool = False
    is_active: bool = True
    notes: str | None = None
    windows: list[RecurringExpenseWindowIn] = []


class RecurringExpenseRuleUpdate(BaseModel):
    shared_supply_id: int | None = None
    title: str | None = None
    schedule_type: Literal["fixed_cycle", "windowed"] | None = None
    interval_months: int | None = Field(default=None, ge=1)
    anchor_month: int | None = Field(default=None, ge=1, le=12)
    estimated_amount: Decimal | None = None
    allocation_target: Literal["profile", "apartments", "owner_only"] | None = None
    allocation_profile_id: int | None = None
    track_settlement: bool | None = None
    is_active: bool | None = None
    notes: str | None = None
    windows: list[RecurringExpenseWindowIn] | None = None


class RecurringExpenseRuleResponse(ORMResponse):
    id: int
    building_id: int
    shared_supply_id: int | None = None
    title: str
    schedule_type: str
    interval_months: int | None = None
    anchor_month: int | None = None
    estimated_amount: Decimal | None = None
    allocation_target: str
    allocation_profile_id: int | None = None
    track_settlement: bool
    is_active: bool
    notes: str | None = None
    created_at: datetime
    windows: list[RecurringExpenseWindowResponse] = []


class RecurringOccurrenceAction(BaseModel):
    action: Literal["complete", "skip"]
    occurrence_year: int
    occurrence_month: int | None = Field(default=None, ge=1, le=12)
    window_id: int | None = None
    linked_bill_id: int | None = None
    action_date: date | None = None
    notes: str | None = None


class RecurringOccurrenceLogResponse(ORMResponse):
    id: int
    rule_id: int
    window_id: int | None = None
    occurrence_year: int
    occurrence_month: int | None = None
    status: str
    linked_bill_id: int | None = None
    action_date: date
    notes: str | None = None


# Maintenance Tasks (To-Do)
class MaintenanceTaskCreate(BaseModel):
    building_id: int
    apartment_id: int | None = None
    title: str
    description: str | None = None
    priority: Literal["low", "normal", "high"] = "normal"
    status: Literal["pending", "in_progress", "completed", "cancelled"] = "pending"
    due_date: date | None = None
    estimated_cost: Decimal | None = None


class MaintenanceTaskUpdate(BaseModel):
    apartment_id: int | None = None
    title: str | None = None
    description: str | None = None
    priority: Literal["low", "normal", "high"] | None = None
    status: Literal["pending", "in_progress", "completed", "cancelled"] | None = None
    due_date: date | None = None
    estimated_cost: Decimal | None = None
    linked_bill_id: int | None = None


class MaintenanceTaskResponse(ORMResponse):
    id: int
    building_id: int
    apartment_id: int | None = None
    title: str
    description: str | None = None
    priority: str
    status: str
    due_date: date | None = None
    estimated_cost: Decimal | None = None
    linked_bill_id: int | None = None
    created_at: datetime
    completed_at: datetime | None = None


class MaintenanceTaskConvertToExpenseRequest(BaseModel):
    bill_date: date
    billing_year: int | None = None
    billing_month: int | None = None
    amount: Decimal = Field(..., ge=Decimal("0"))
    description: str | None = None
    shared_supply_id: int | None = None
    allocation_target: Literal["profile", "apartments", "owner_only"] = "profile"
    allocation_profile_id: int | None = None
    apartment_split_mode: Literal["equal", "general_shares", "heating_shares", "custom"] | None = None
    owner_apartment_id: int | None = None
    target_apartment_ids: list[int] = []
    include_in_monthly_sheet: bool | None = None
    track_settlement: bool = False
    payment_date: date | None = None


# Departed Tenant Debts & Oil Departure Refund
class DepartedDebtSettlementRequest(BaseModel):
    lease_id: int
    bill_id: int | None = None
    amount: Decimal = Field(..., gt=Decimal("0"))
    settlement_source: Literal["payment", "deposit_offset", "write_off"]
    settlement_date: date | None = None
    notes: str | None = None


class OilDepartureRefundRequest(BaseModel):
    lease_id: int
    refund_amount: Decimal = Field(..., ge=Decimal("0"))
    refund_date: date
    notes: str | None = None


class OilTankSharePreviewResponse(BaseModel):
    building_id: int
    apartment_id: int
    apartment_name: str
    active_lease_id: int | None = None
    tenant_name: str
    heating_shares: Decimal
    total_heating_shares: Decimal
    percentage: Decimal
    remaining_liters: Decimal
    price_per_liter: Decimal
    remaining_value: Decimal
    share_amount: Decimal
    last_purchase_id: int | None = None
    last_purchase_date: date | None = None
    last_measurement_date: date | None = None


class OilNewTenantParticipationRequest(BaseModel):
    building_id: int
    apartment_id: int
    bill_date: date
    billing_year: int | None = None
    billing_month: int | None = None
    remaining_liters: Decimal | None = None
    price_per_liter: Decimal | None = None
    amount: Decimal | None = Field(default=None, gt=Decimal("0"))
    description: str | None = None
    include_in_monthly_sheet: bool = False
    notes: str | None = None


class OilNewTenantParticipationResponse(BaseModel):
    bill_id: int
    building_id: int
    apartment_id: int
    shared_supply_id: int | None = None
    billing_year: int
    billing_month: int
    description: str
    amount: Decimal
    track_settlement: bool
    allocation_target: str
    preview: OilTankSharePreviewResponse
