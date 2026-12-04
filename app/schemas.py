from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class ORMResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# Building
class BuildingCreate(BaseModel):
    name: str
    city: str = "Αθήνα"
    includes_utilities: bool = True


class BuildingUpdate(BaseModel):
    name: str | None = None
    city: str | None = None
    includes_utilities: bool | None = None


class BuildingResponse(ORMResponse):
    id: int
    name: str
    city: str
    includes_utilities: bool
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
    notes: str | None = None


class LeaseUpdate(BaseModel):
    apartment_id: int | None = None
    tenant_name: str | None = None
    salutation_gender: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    monthly_rent: Decimal | None = None
    is_owner_occupied: bool | None = None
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
    notes: str | None


# UtilityBill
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


class MonthlySettingUpdate(BaseModel):
    building_id: int | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    included_oil_purchase_id: int | None = None


class MonthlySettingResponse(ORMResponse):
    id: int
    building_id: int
    billing_year: int
    billing_month: int
    included_oil_purchase_id: int | None


# TenantPayment
class TenantPaymentCreate(BaseModel):
    apartment_id: int
    billing_year: int
    billing_month: int
    rent_payment_date: date | None = None
    rent_amount_paid: Decimal = Decimal("0.00")
    utilities_initial_amount: Decimal | None = None
    utilities_payment_date: date | None = None
    utilities_amount_paid: Decimal = Decimal("0.00")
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
    receipt_printed: bool
    notes: str | None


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


# DocumentTemplate
class DocumentTemplateCreate(BaseModel):
    doc_type: str
    title: str
    template_body: str
    default_body: str


class DocumentTemplateUpdate(BaseModel):
    doc_type: str | None = None
    title: str | None = None
    template_body: str | None = None
    default_body: str | None = None


class DocumentTemplateResponse(ORMResponse):
    id: int
    doc_type: str
    title: str
    template_body: str
    default_body: str
    updated_at: datetime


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


# SharedSupply
class SharedSupplyMemberIn(BaseModel):
    apartment_id: int
    fixed_percentage: Decimal = Decimal("0.0000")
    sort_order: int = 0


class SharedSupplyCreate(BaseModel):
    building_id: int
    supply_type_id: int
    meter_type_id: int
    name: str
    notes: str | None = None
    members: list[SharedSupplyMemberIn]


class SharedSupplyUpdate(BaseModel):
    supply_type_id: int | None = None
    meter_type_id: int | None = None
    name: str | None = None
    notes: str | None = None
    members: list[SharedSupplyMemberIn] | None = None


class SharedSupplyReadingIn(BaseModel):
    apartment_id: int
    meter_reading: Decimal = Decimal("0.00")
    paid_date: date | None = None


class SharedSupplyBillCreate(BaseModel):
    bill_type: str
    bill_date: date
    period_from: date | None = None
    period_to: date | None = None
    issue_date: date | None = None
    due_date: date | None = None
    amount: Decimal = Decimal("0.00")
    payment_date: date | None = None
    readings: list[SharedSupplyReadingIn] = []


class SharedSupplyBillUpdate(BaseModel):
    bill_type: str | None = None
    bill_date: date | None = None
    period_from: date | None = None
    period_to: date | None = None
    issue_date: date | None = None
    due_date: date | None = None
    amount: Decimal | None = None
    payment_date: date | None = None
    readings: list[SharedSupplyReadingIn] | None = None
