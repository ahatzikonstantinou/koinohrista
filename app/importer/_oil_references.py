"""Model and UUID relationships shared by the oil workbook adapters."""

from app.db.models.building import (
    AllocationProfile, Apartment, Building, Lease, LeasePayer, OilPurchase,
    OilPurchaseAllocation, OilTankBalance, OilTankSettlement, OilTankSettlementPayer,
    ReserveFundEntry, UnitOwner,
)
from app.db.models.ledger import CommonChargeAssessment, ExpenseAllocation, ExpenseBill, Payment, PaymentAllocation


OIL_MODELS = {
    "oil_purchase_allocations": OilPurchaseAllocation,
    "expense_allocations": ExpenseAllocation,
    "oil_tank_settlements": OilTankSettlement,
    "oil_tank_settlement_payers": OilTankSettlementPayer,
    "private_bill_payments": Payment,
    "private_bill_payment_allocations": PaymentAllocation,
    "reserve_fund_entries": ReserveFundEntry,
}

OIL_REFERENCES = {
    "allocation_profile": AllocationProfile,
    "apartment": Apartment,
    "building": Building,
    "expense_allocation": ExpenseAllocation,
    "expense_bill": ExpenseBill,
    "lease": Lease,
    "lease_payer": LeasePayer,
    "oil_purchase": OilPurchase,
    "oil_tank_balance": OilTankBalance,
    "oil_tank_settlement": OilTankSettlement,
    "payment": Payment,
    "settlement": OilTankSettlement,
    "unit_owner": UnitOwner,
}

OFFSET_TARGETS = {
    "expense_allocation": ExpenseAllocation,
    "common_charge_assessment": CommonChargeAssessment,
}
