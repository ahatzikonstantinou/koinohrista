from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


MONEY_2 = Numeric(10, 2)
MONEY_4 = Numeric(8, 4)


class Building(Base):
    __tablename__ = "buildings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    city: Mapped[str] = mapped_column(String(50), nullable=False, default="Αθήνα")
    includes_utilities: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    initial_reserve_fund: Mapped[Decimal] = mapped_column(
        MONEY_2, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )

    apartments: Mapped[list["Apartment"]] = relationship(back_populates="building", cascade="all, delete-orphan")
    monthly_settings: Mapped[list["MonthlySetting"]] = relationship(back_populates="building", cascade="all, delete-orphan")
    oil_purchases: Mapped[list["OilPurchase"]] = relationship(back_populates="building", cascade="all, delete-orphan")
    allocation_profiles: Mapped[list["AllocationProfile"]] = relationship(back_populates="building", cascade="all, delete-orphan")
    shared_supply_bills: Mapped[list["SharedSupplyBill"]] = relationship(back_populates="building", cascade="all, delete-orphan")
    recurring_expense_rules: Mapped[list["RecurringExpenseRule"]] = relationship(back_populates="building", cascade="all, delete-orphan")
    maintenance_tasks: Mapped[list["MaintenanceTask"]] = relationship(back_populates="building", cascade="all, delete-orphan")


class Apartment(Base):
    __tablename__ = "apartments"
    __table_args__ = (UniqueConstraint("building_id", "name", name="uq_apartments_building_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    building_id: Mapped[int] = mapped_column(ForeignKey("buildings.id", ondelete="RESTRICT"), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    owner_name: Mapped[str] = mapped_column(String(150), nullable=False)
    general_shares: Mapped[Decimal] = mapped_column(MONEY_4, nullable=False, default=Decimal("0.0000"))
    heating_shares: Mapped[Decimal] = mapped_column(MONEY_4, nullable=False, default=Decimal("0.0000"))
    rent_period_type: Mapped[str] = mapped_column(String(30), nullable=False, default="calendar_month")
    extra_doorbell_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
    includes_utilities: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


    building: Mapped["Building"] = relationship(back_populates="apartments")
    leases: Mapped[list["Lease"]] = relationship(back_populates="apartment", cascade="all, delete-orphan")
    tenant_payments: Mapped[list["TenantPayment"]] = relationship(back_populates="apartment", cascade="all, delete-orphan")
    receipts: Mapped[list["Receipt"]] = relationship(back_populates="apartment", cascade="all, delete-orphan")
    oil_allocations: Mapped[list["OilPurchaseAllocation"]] = relationship(back_populates="apartment", cascade="all, delete-orphan")
    oil_payments: Mapped[list["OilPayment"]] = relationship(back_populates="apartment", cascade="all, delete-orphan")
    oil_tank_balances: Mapped[list["OilTankBalance"]] = relationship(back_populates="apartment", cascade="all, delete-orphan")


class Lease(Base):
    __tablename__ = "leases"
    __table_args__ = (
        Index("idx_leases_apt_dates", "apartment_id", "start_date", "end_date"),
        CheckConstraint("end_date IS NULL OR end_date >= start_date", name="ck_leases_valid_dates"),
        CheckConstraint("deposit_status IN ('held', 'transferred', 'settled')", name="ck_leases_deposit_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    apartment_id: Mapped[int] = mapped_column(ForeignKey("apartments.id", ondelete="RESTRICT"), nullable=False)
    tenant_name: Mapped[str] = mapped_column(String(150), nullable=False)
    salutation_gender: Mapped[str | None] = mapped_column(String(20), nullable=True)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    monthly_rent: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False, default=Decimal("0.00"))
    is_owner_occupied: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    opening_balance: Mapped[Decimal] = mapped_column(
        MONEY_2, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    deposit_amount: Mapped[Decimal] = mapped_column(
        MONEY_2, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    deposit_deducted_amount: Mapped[Decimal] = mapped_column(
        MONEY_2, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    deposit_deduction_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    deposit_returned_amount: Mapped[Decimal] = mapped_column(
        MONEY_2, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    deposit_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="held", server_default="held"
    )
    oil_refund_amount: Mapped[Decimal] = mapped_column(
        MONEY_2, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    oil_refund_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    rent_reference_code: Mapped[str | None] = mapped_column(String(40), nullable=True)

    apartment: Mapped["Apartment"] = relationship(back_populates="leases")


class OilPurchase(Base):
    __tablename__ = "oil_purchases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    building_id: Mapped[int] = mapped_column(ForeignKey("buildings.id", ondelete="RESTRICT"), nullable=False)
    purchase_date: Mapped[date] = mapped_column(Date, nullable=False)
    liters: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False)
    level_before_cm: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    level_after_cm: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    price_per_liter: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=False)
    total_cost: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False)

    building: Mapped["Building"] = relationship(back_populates="oil_purchases")
    allocations: Mapped[list["OilPurchaseAllocation"]] = relationship(back_populates="oil_purchase", cascade="all, delete-orphan")
    payments: Mapped[list["OilPayment"]] = relationship(back_populates="oil_purchase")
    tank_balances: Mapped[list["OilTankBalance"]] = relationship(back_populates="oil_purchase")
    monthly_settings: Mapped[list["MonthlySetting"]] = relationship(back_populates="included_oil_purchase")


class MonthlySetting(Base):
    __tablename__ = "monthly_settings"
    __table_args__ = (
        UniqueConstraint("building_id", "billing_year", "billing_month", name="uq_monthly_settings_period"),
        CheckConstraint("billing_month BETWEEN 1 AND 12", name="ck_monthly_settings_month"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    building_id: Mapped[int] = mapped_column(ForeignKey("buildings.id", ondelete="RESTRICT"), nullable=False)
    billing_year: Mapped[int] = mapped_column(Integer, nullable=False)
    billing_month: Mapped[int] = mapped_column(Integer, nullable=False)
    included_oil_purchase_id: Mapped[int | None] = mapped_column(ForeignKey("oil_purchases.id", ondelete="SET NULL"), nullable=True)

    building: Mapped["Building"] = relationship(back_populates="monthly_settings")
    included_oil_purchase: Mapped["OilPurchase | None"] = relationship(back_populates="monthly_settings")


class TenantPayment(Base):
    __tablename__ = "tenant_payments"
    __table_args__ = (
        Index("idx_payments_apt_period", "apartment_id", "billing_year", "billing_month"),
        CheckConstraint("billing_month BETWEEN 1 AND 12", name="ck_tenant_payments_month"),
        CheckConstraint(
            "settlement_source IN ('payment', 'deposit_offset', 'write_off')",
            name="ck_tenant_payments_settlement_source",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    apartment_id: Mapped[int] = mapped_column(ForeignKey("apartments.id", ondelete="RESTRICT"), nullable=False)
    billing_year: Mapped[int] = mapped_column(Integer, nullable=False)
    billing_month: Mapped[int] = mapped_column(Integer, nullable=False)
    rent_payment_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    rent_amount_paid: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False, default=Decimal("0.00"))
    utilities_initial_amount: Mapped[Decimal | None] = mapped_column(MONEY_2, nullable=True)
    utilities_payment_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    utilities_amount_paid: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False, default=Decimal("0.00"))
    reserved_supply_id: Mapped[int | None] = mapped_column(
        ForeignKey("shared_supplies.id", ondelete="SET NULL"), nullable=True
    )
    settlement_source: Mapped[str] = mapped_column(
        String(20), nullable=False, default="payment", server_default="payment"
    )
    receipt_printed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="manual", server_default="manual", nullable=False)
    bank_transaction_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    apartment: Mapped["Apartment"] = relationship(back_populates="tenant_payments")
    receipts: Mapped[list["Receipt"]] = relationship(back_populates="tenant_payment")
    reserved_supply: Mapped["SharedSupply | None"] = relationship()
    bill_allocations: Mapped[list["PaymentBillAllocation"]] = relationship(
        back_populates="tenant_payment", cascade="all, delete-orphan"
    )



class Receipt(Base):
    __tablename__ = "receipts"
    __table_args__ = (
        UniqueConstraint("apartment_id", "billing_year", "billing_month", "issue_date", name="uq_receipts_period_issue"),
        Index("idx_receipts_apt_period", "apartment_id", "billing_year", "billing_month", "issue_date"),
        CheckConstraint("billing_month BETWEEN 1 AND 12", name="ck_receipts_month"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    apartment_id: Mapped[int] = mapped_column(ForeignKey("apartments.id", ondelete="RESTRICT"), nullable=False)
    tenant_payment_id: Mapped[int | None] = mapped_column(ForeignKey("tenant_payments.id", ondelete="SET NULL"), nullable=True)
    billing_year: Mapped[int] = mapped_column(Integer, nullable=False)
    billing_month: Mapped[int] = mapped_column(Integer, nullable=False)
    tenant_name: Mapped[str] = mapped_column(String(150), nullable=False)
    issue_date: Mapped[date] = mapped_column(Date, nullable=False)
    carryover_balance: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False, default=Decimal("0.00"))
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    apartment: Mapped["Apartment"] = relationship(back_populates="receipts")
    tenant_payment: Mapped["TenantPayment | None"] = relationship(back_populates="receipts")
    notice_reference_code: Mapped[str | None] = mapped_column(String(40), nullable=True)


class OilPurchaseAllocation(Base):
    __tablename__ = "oil_purchase_allocations"
    __table_args__ = (
        UniqueConstraint("oil_purchase_id", "apartment_id", name="uq_oil_alloc_purchase_apartment"),
        Index("idx_oil_alloc_purchase", "oil_purchase_id", "apartment_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    oil_purchase_id: Mapped[int] = mapped_column(ForeignKey("oil_purchases.id", ondelete="CASCADE"), nullable=False)
    apartment_id: Mapped[int] = mapped_column(ForeignKey("apartments.id", ondelete="RESTRICT"), nullable=False)
    tenant_or_owner_name: Mapped[str] = mapped_column(String(150), nullable=False)
    percentage: Mapped[Decimal] = mapped_column(MONEY_4, nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False)
    notes: Mapped[str | None] = mapped_column(String(255), nullable=True)

    oil_purchase: Mapped["OilPurchase"] = relationship(back_populates="allocations")
    apartment: Mapped["Apartment"] = relationship(back_populates="oil_allocations")


class OilPayment(Base):
    __tablename__ = "oil_payments"
    __table_args__ = (
        Index("idx_oil_payments_apt_purchase", "apartment_id", "oil_purchase_id"),
        CheckConstraint("payment_type IN ('Προκαταβολή', 'Πληρωμή')", name="ck_oil_payments_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    apartment_id: Mapped[int] = mapped_column(ForeignKey("apartments.id", ondelete="RESTRICT"), nullable=False)
    oil_purchase_id: Mapped[int | None] = mapped_column(ForeignKey("oil_purchases.id", ondelete="SET NULL"), nullable=True)
    payment_type: Mapped[str] = mapped_column(String(30), nullable=False)
    payment_date: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False)
    payer_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    apartment: Mapped["Apartment"] = relationship(back_populates="oil_payments")
    oil_purchase: Mapped["OilPurchase | None"] = relationship(back_populates="payments")


class OilTankBalance(Base):
    __tablename__ = "oil_tank_balances"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    oil_purchase_id: Mapped[int] = mapped_column(ForeignKey("oil_purchases.id", ondelete="RESTRICT"), nullable=False)
    measurement_date: Mapped[date] = mapped_column(Date, nullable=False)
    remaining_cm: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    remaining_liters: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False)
    remaining_value: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False)
    apartment_id: Mapped[int] = mapped_column(ForeignKey("apartments.id", ondelete="RESTRICT"), nullable=False)
    tenant_name: Mapped[str] = mapped_column(String(150), nullable=False)
    percentage: Mapped[Decimal] = mapped_column(MONEY_4, nullable=False)
    charge_amount: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False)
    paid_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    oil_purchase: Mapped["OilPurchase"] = relationship(back_populates="tank_balances")
    apartment: Mapped["Apartment"] = relationship(back_populates="oil_tank_balances")


class NaturalGasBill(Base):
    __tablename__ = "natural_gas_bills"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bill_type: Mapped[str] = mapped_column(String(30), nullable=False)
    bill_date: Mapped[date] = mapped_column(Date, nullable=False)
    period_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    meter_5th: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    meter_4th: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    issue_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    amount: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False, default=Decimal("0.00"))
    payment_date: Mapped[date | None] = mapped_column(Date, nullable=True)


class DocumentTemplate(Base):
    __tablename__ = "document_templates"
    __table_args__ = (UniqueConstraint("doc_type", "lang", name="uq_doc_templates_type_lang"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    doc_type: Mapped[str] = mapped_column(String(30), nullable=False)
    lang: Mapped[str] = mapped_column(String(15), nullable=False, default="el")
    title: Mapped[str] = mapped_column(String(100), nullable=False)
    template_body: Mapped[str] = mapped_column(Text, nullable=False)
    default_body: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=func.now(), onupdate=func.now())


class UtilitySupplyType(Base):
    __tablename__ = "utility_supply_types"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)

    supplies: Mapped[list["SharedSupply"]] = relationship(back_populates="supply_type")


class MeterType(Base):
    __tablename__ = "meter_types"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    unit_name: Mapped[str] = mapped_column(String(50), nullable=False)
    uses_readings: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    supplies: Mapped[list["SharedSupply"]] = relationship(back_populates="meter_type")


class AllocationProfile(Base):
    __tablename__ = "allocation_profiles"
    __table_args__ = (
        UniqueConstraint("building_id", "name", name="uq_allocation_profiles_building_name"),
        CheckConstraint(
            "allocation_mode IN ('fixed_pct', 'closed_30_70', 'meter_readings')",
            name="ck_allocation_profiles_mode",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    building_id: Mapped[int] = mapped_column(ForeignKey("buildings.id", ondelete="RESTRICT"), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    allocation_mode: Mapped[str] = mapped_column(
        String(30), nullable=False, default="fixed_pct", server_default="fixed_pct"
    )
    closed_owner_pct: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), nullable=False, default=Decimal("30.00"), server_default="30.00"
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    building: Mapped["Building"] = relationship(back_populates="allocation_profiles")
    members: Mapped[list["AllocationProfileApartment"]] = relationship(
        back_populates="profile", cascade="all, delete-orphan", order_by="AllocationProfileApartment.sort_order"
    )
    supplies: Mapped[list["SharedSupply"]] = relationship(back_populates="allocation_profile")


class AllocationProfileApartment(Base):
    __tablename__ = "allocation_profile_apartments"
    __table_args__ = (UniqueConstraint("profile_id", "apartment_id", name="uq_alloc_profile_apt"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("allocation_profiles.id", ondelete="CASCADE"), nullable=False)
    apartment_id: Mapped[int] = mapped_column(ForeignKey("apartments.id", ondelete="RESTRICT"), nullable=False)
    share_value: Mapped[Decimal] = mapped_column(MONEY_4, nullable=False, default=Decimal("0.0000"))
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    profile: Mapped["AllocationProfile"] = relationship(back_populates="members")
    apartment: Mapped["Apartment"] = relationship()


class SharedSupply(Base):
    __tablename__ = "shared_supplies"
    __table_args__ = (
        UniqueConstraint("building_id", "name", name="uq_shared_supplies_building_name"),
        CheckConstraint(
            "allocation_mode IN ('fixed_pct', 'closed_30_70', 'meter_readings')",
            name="ck_shared_supplies_mode",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    building_id: Mapped[int] = mapped_column(ForeignKey("buildings.id", ondelete="RESTRICT"), nullable=False)
    supply_type_id: Mapped[int | None] = mapped_column(
        ForeignKey("utility_supply_types.id", ondelete="RESTRICT"), nullable=True
    )
    meter_type_id: Mapped[int | None] = mapped_column(
        ForeignKey("meter_types.id", ondelete="RESTRICT"), nullable=True
    )
    allocation_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("allocation_profiles.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    allocation_mode: Mapped[str] = mapped_column(
        String(30), nullable=False, default="fixed_pct", server_default="fixed_pct"
    )
    include_in_monthly_sheet: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    is_oil: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    building: Mapped["Building"] = relationship()
    supply_type: Mapped["UtilitySupplyType | None"] = relationship(back_populates="supplies")
    meter_type: Mapped["MeterType | None"] = relationship(back_populates="supplies")
    allocation_profile: Mapped["AllocationProfile | None"] = relationship(back_populates="supplies")
    members: Mapped[list["SharedSupplyApartment"]] = relationship(
        back_populates="shared_supply", cascade="all, delete-orphan", order_by="SharedSupplyApartment.sort_order"
    )
    bills: Mapped[list["SharedSupplyBill"]] = relationship(back_populates="shared_supply")


class SharedSupplyApartment(Base):
    __tablename__ = "shared_supply_apartments"
    __table_args__ = (UniqueConstraint("shared_supply_id", "apartment_id", name="uq_shared_supply_apt"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shared_supply_id: Mapped[int] = mapped_column(ForeignKey("shared_supplies.id", ondelete="CASCADE"), nullable=False)
    apartment_id: Mapped[int] = mapped_column(ForeignKey("apartments.id", ondelete="RESTRICT"), nullable=False)
    fixed_percentage: Mapped[Decimal] = mapped_column(MONEY_4, nullable=False, default=Decimal("0.0000"))
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    shared_supply: Mapped["SharedSupply"] = relationship(back_populates="members")
    apartment: Mapped["Apartment"] = relationship()


class SharedSupplyBill(Base):
    __tablename__ = "shared_supply_bills"
    __table_args__ = (
        Index("idx_shared_supply_bills_building_period", "building_id", "billing_year", "billing_month"),
        Index("idx_shared_supply_bills_date", "shared_supply_id", "bill_date"),
        Index("idx_shared_supply_bills_period", "shared_supply_id", "billing_year", "billing_month"),
        Index("idx_shared_supply_bills_track", "building_id", "track_settlement"),
        CheckConstraint(
            "billing_month IS NULL OR (billing_month BETWEEN 1 AND 12)",
            name="ck_shared_supply_bills_month",
        ),
        CheckConstraint(
            "allocation_target IN ('profile', 'apartments', 'owner_only')",
            name="ck_shared_supply_bills_target",
        ),
        CheckConstraint(
            "apartment_split_mode IS NULL OR apartment_split_mode IN ('equal', 'general_shares', 'heating_shares', 'custom')",
            name="ck_shared_supply_bills_apt_split_mode",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    building_id: Mapped[int] = mapped_column(ForeignKey("buildings.id", ondelete="RESTRICT"), nullable=False)
    shared_supply_id: Mapped[int | None] = mapped_column(
        ForeignKey("shared_supplies.id", ondelete="SET NULL"), nullable=True
    )
    allocation_target: Mapped[str] = mapped_column(
        String(20), nullable=False, default="profile", server_default="profile"
    )
    allocation_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("allocation_profiles.id", ondelete="SET NULL"), nullable=True
    )
    apartment_split_mode: Mapped[str | None] = mapped_column(String(20), nullable=True)
    owner_apartment_id: Mapped[int | None] = mapped_column(
        ForeignKey("apartments.id", ondelete="SET NULL"), nullable=True
    )
    include_in_monthly_sheet: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1"
    )
    track_settlement: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    recurring_rule_id: Mapped[int | None] = mapped_column(
        ForeignKey("recurring_expense_rules.id", ondelete="SET NULL"), nullable=True
    )
    bill_type: Mapped[str] = mapped_column(String(30), nullable=False)
    bill_date: Mapped[date] = mapped_column(Date, nullable=False)
    billing_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    billing_month: Mapped[int | None] = mapped_column(Integer, nullable=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    period_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    issue_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    amount: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False, default=Decimal("0.00"))
    liters: Mapped[Decimal | None] = mapped_column(MONEY_2, nullable=True)
    level_before_cm: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    level_after_cm: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    price_per_liter: Mapped[Decimal | None] = mapped_column(Numeric(8, 4), nullable=True)
    payment_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    profile_id_snapshot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    legacy_source: Mapped[str | None] = mapped_column(String(40), nullable=True)
    legacy_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    building: Mapped["Building"] = relationship(back_populates="shared_supply_bills")
    shared_supply: Mapped["SharedSupply | None"] = relationship(back_populates="bills")
    allocation_profile: Mapped["AllocationProfile | None"] = relationship()
    owner_apartment: Mapped["Apartment | None"] = relationship(foreign_keys=[owner_apartment_id])
    recurring_rule: Mapped["RecurringExpenseRule | None"] = relationship(back_populates="bills")
    readings: Mapped[list["SharedSupplyReading"]] = relationship(
        back_populates="bill", cascade="all, delete-orphan"
    )
    allocations: Mapped[list["SharedSupplyBillAllocation"]] = relationship(
        back_populates="bill", cascade="all, delete-orphan"
    )
    payment_allocations: Mapped[list["PaymentBillAllocation"]] = relationship(
        back_populates="bill", cascade="all, delete-orphan"
    )


class SharedSupplyBillAllocation(Base):
    __tablename__ = "shared_supply_bill_allocations"
    __table_args__ = (
        UniqueConstraint("bill_id", "apartment_id", name="uq_ss_bill_alloc_bill_apt"),
        Index("idx_ss_bill_alloc_bill", "bill_id", "apartment_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bill_id: Mapped[int] = mapped_column(ForeignKey("shared_supply_bills.id", ondelete="CASCADE"), nullable=False)
    apartment_id: Mapped[int] = mapped_column(ForeignKey("apartments.id", ondelete="RESTRICT"), nullable=False)
    tenant_or_owner_name: Mapped[str] = mapped_column(String(150), nullable=False)
    percentage: Mapped[Decimal] = mapped_column(MONEY_4, nullable=False, default=Decimal("0.0000"))
    amount: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False, default=Decimal("0.00"))
    owner_amount: Mapped[Decimal] = mapped_column(
        MONEY_2, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    paid_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str | None] = mapped_column(String(255), nullable=True)

    bill: Mapped["SharedSupplyBill"] = relationship(back_populates="allocations")
    apartment: Mapped["Apartment"] = relationship()


class SharedSupplyReading(Base):
    __tablename__ = "shared_supply_readings"
    __table_args__ = (UniqueConstraint("bill_id", "apartment_id", name="uq_shared_supply_reading_bill_apt"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bill_id: Mapped[int] = mapped_column(ForeignKey("shared_supply_bills.id", ondelete="CASCADE"), nullable=False)
    apartment_id: Mapped[int] = mapped_column(ForeignKey("apartments.id", ondelete="RESTRICT"), nullable=False)
    meter_reading: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False, default=Decimal("0.00"))
    paid_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    bill: Mapped["SharedSupplyBill"] = relationship(back_populates="readings")
    apartment: Mapped["Apartment"] = relationship()


class SystemSetting(Base):
    __tablename__ = "system_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    value: Mapped[str] = mapped_column(String(255), nullable=False)


class BankConnection(Base):
    __tablename__ = "bank_connections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    account_uid: Mapped[str] = mapped_column(String(120), nullable=False)
    iban: Mapped[str | None] = mapped_column(String(50), nullable=True)
    aspsp_name: Mapped[str] = mapped_column(String(100), nullable=False)
    aspsp_country: Mapped[str] = mapped_column(String(5), default="GR", server_default="GR", nullable=False)
    consent_expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp(), nullable=False)


class BankTransaction(Base):
    __tablename__ = "bank_transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    connection_id: Mapped[int] = mapped_column(ForeignKey("bank_connections.id", ondelete="CASCADE"), nullable=False)
    transaction_id: Mapped[str] = mapped_column(String(150), unique=True, nullable=False)
    booking_date: Mapped[str] = mapped_column(String(20), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(10), default="EUR", server_default="EUR", nullable=False)
    remittance_info: Mapped[str | None] = mapped_column(Text, nullable=True)
    debtor_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
    matched_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    matched_apartment_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    matched_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    matched_month: Mapped[int | None] = mapped_column(Integer, nullable=True)
    confidence_score: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    status: Mapped[str] = mapped_column(String(25), default="pending_review", server_default="pending_review", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp(), nullable=False)


class PaymentBillAllocation(Base):
    __tablename__ = "payment_bill_allocations"
    __table_args__ = (
        Index("idx_pba_payment", "tenant_payment_id"),
        Index("idx_pba_bill", "bill_id"),
        CheckConstraint(
            "allocation_type IN ('pin', 'fifo', 'advance')",
            name="ck_pba_allocation_type",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_payment_id: Mapped[int] = mapped_column(
        ForeignKey("tenant_payments.id", ondelete="CASCADE"), nullable=False
    )
    bill_id: Mapped[int] = mapped_column(
        ForeignKey("shared_supply_bills.id", ondelete="CASCADE"), nullable=False
    )
    amount: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False, default=Decimal("0.00"))
    allocation_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="fifo", server_default="fifo"
    )
    is_locked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    notes: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=func.now(), server_default=func.current_timestamp()
    )

    tenant_payment: Mapped["TenantPayment"] = relationship(back_populates="bill_allocations")
    bill: Mapped["SharedSupplyBill"] = relationship(back_populates="payment_allocations")


class RecurringExpenseRule(Base):
    __tablename__ = "recurring_expense_rules"
    __table_args__ = (
        Index("idx_recurring_rules_building", "building_id", "is_active"),
        CheckConstraint(
            "schedule_type IN ('fixed_cycle', 'windowed')",
            name="ck_recurring_rules_schedule_type",
        ),
        CheckConstraint(
            "anchor_month IS NULL OR (anchor_month BETWEEN 1 AND 12)",
            name="ck_recurring_rules_anchor_month",
        ),
        CheckConstraint(
            "allocation_target IN ('profile', 'apartments', 'owner_only')",
            name="ck_recurring_rules_alloc_target",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    building_id: Mapped[int] = mapped_column(ForeignKey("buildings.id", ondelete="CASCADE"), nullable=False)
    shared_supply_id: Mapped[int | None] = mapped_column(
        ForeignKey("shared_supplies.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(150), nullable=False)
    schedule_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="windowed", server_default="windowed"
    )
    interval_months: Mapped[int | None] = mapped_column(Integer, nullable=True)
    anchor_month: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_amount: Mapped[Decimal | None] = mapped_column(MONEY_2, nullable=True)
    allocation_target: Mapped[str] = mapped_column(
        String(20), nullable=False, default="profile", server_default="profile"
    )
    allocation_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("allocation_profiles.id", ondelete="SET NULL"), nullable=True
    )
    track_settlement: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=func.now(), server_default=func.current_timestamp()
    )

    building: Mapped["Building"] = relationship(back_populates="recurring_expense_rules")
    shared_supply: Mapped["SharedSupply | None"] = relationship()
    allocation_profile: Mapped["AllocationProfile | None"] = relationship()
    windows: Mapped[list["RecurringExpenseWindow"]] = relationship(
        back_populates="rule", cascade="all, delete-orphan", order_by="RecurringExpenseWindow.sort_order"
    )
    occurrence_logs: Mapped[list["RecurringOccurrenceLog"]] = relationship(
        back_populates="rule", cascade="all, delete-orphan"
    )
    bills: Mapped[list["SharedSupplyBill"]] = relationship(back_populates="recurring_rule")


class RecurringExpenseWindow(Base):
    __tablename__ = "recurring_expense_windows"
    __table_args__ = (
        CheckConstraint("start_month BETWEEN 1 AND 12", name="ck_recurring_windows_start_month"),
        CheckConstraint("end_month BETWEEN 1 AND 12", name="ck_recurring_windows_end_month"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    rule_id: Mapped[int] = mapped_column(
        ForeignKey("recurring_expense_rules.id", ondelete="CASCADE"), nullable=False
    )
    label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    start_month: Mapped[int] = mapped_column(Integer, nullable=False)
    end_month: Mapped[int] = mapped_column(Integer, nullable=False)
    estimated_amount: Mapped[Decimal | None] = mapped_column(MONEY_2, nullable=True)
    is_prepaid_or_free: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")

    rule: Mapped["RecurringExpenseRule"] = relationship(back_populates="windows")
    occurrence_logs: Mapped[list["RecurringOccurrenceLog"]] = relationship(
        back_populates="window", cascade="all, delete-orphan"
    )


class RecurringOccurrenceLog(Base):
    __tablename__ = "recurring_occurrence_logs"
    __table_args__ = (
        Index("idx_recurring_occ_rule_year", "rule_id", "occurrence_year", "occurrence_month"),
        CheckConstraint(
            "occurrence_month IS NULL OR (occurrence_month BETWEEN 1 AND 12)",
            name="ck_recurring_occ_month",
        ),
        CheckConstraint("status IN ('completed', 'skipped')", name="ck_recurring_occ_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    rule_id: Mapped[int] = mapped_column(
        ForeignKey("recurring_expense_rules.id", ondelete="CASCADE"), nullable=False
    )
    window_id: Mapped[int | None] = mapped_column(
        ForeignKey("recurring_expense_windows.id", ondelete="SET NULL"), nullable=True
    )
    occurrence_year: Mapped[int] = mapped_column(Integer, nullable=False)
    occurrence_month: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    linked_bill_id: Mapped[int | None] = mapped_column(
        ForeignKey("shared_supply_bills.id", ondelete="SET NULL"), nullable=True
    )
    action_date: Mapped[date] = mapped_column(Date, nullable=False, default=date.today)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    rule: Mapped["RecurringExpenseRule"] = relationship(back_populates="occurrence_logs")
    window: Mapped["RecurringExpenseWindow | None"] = relationship(back_populates="occurrence_logs")
    linked_bill: Mapped["SharedSupplyBill | None"] = relationship()


class MaintenanceTask(Base):
    __tablename__ = "maintenance_tasks"
    __table_args__ = (
        Index("idx_maintenance_tasks_building_status", "building_id", "status"),
        CheckConstraint("priority IN ('low', 'normal', 'high')", name="ck_maintenance_tasks_priority"),
        CheckConstraint(
            "status IN ('pending', 'in_progress', 'completed', 'cancelled')",
            name="ck_maintenance_tasks_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    building_id: Mapped[int] = mapped_column(ForeignKey("buildings.id", ondelete="CASCADE"), nullable=False)
    apartment_id: Mapped[int | None] = mapped_column(
        ForeignKey("apartments.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    priority: Mapped[str] = mapped_column(
        String(20), nullable=False, default="normal", server_default="normal"
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    estimated_cost: Mapped[Decimal | None] = mapped_column(MONEY_2, nullable=True)
    linked_bill_id: Mapped[int | None] = mapped_column(
        ForeignKey("shared_supply_bills.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=func.now(), server_default=func.current_timestamp()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    building: Mapped["Building"] = relationship(back_populates="maintenance_tasks")
    apartment: Mapped["Apartment | None"] = relationship()
    linked_bill: Mapped["SharedSupplyBill | None"] = relationship()

