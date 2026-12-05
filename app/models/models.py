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

    apartments: Mapped[list["Apartment"]] = relationship(back_populates="building", cascade="all, delete-orphan")
    utility_bills: Mapped[list["UtilityBill"]] = relationship(back_populates="building", cascade="all, delete-orphan")
    monthly_settings: Mapped[list["MonthlySetting"]] = relationship(back_populates="building", cascade="all, delete-orphan")
    oil_purchases: Mapped[list["OilPurchase"]] = relationship(back_populates="building", cascade="all, delete-orphan")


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
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    apartment_id: Mapped[int] = mapped_column(ForeignKey("apartments.id", ondelete="RESTRICT"), nullable=False)
    tenant_name: Mapped[str] = mapped_column(String(150), nullable=False)
    salutation_gender: Mapped[str | None] = mapped_column(String(20), nullable=True)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    monthly_rent: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False, default=Decimal("0.00"))
    is_owner_occupied: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    apartment: Mapped["Apartment"] = relationship(back_populates="leases")
    rent_reference_code: Mapped[str | None] = mapped_column(String(40), nullable=True)


class UtilityBill(Base):
    __tablename__ = "utility_bills"
    __table_args__ = (
        Index("idx_bills_building_period", "building_id", "billing_year", "billing_month"),
        CheckConstraint("billing_month BETWEEN 1 AND 12", name="ck_utility_bills_month"),
        CheckConstraint("bill_type IN ('Γενικό', 'Πετρελαίου')", name="ck_utility_bills_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    building_id: Mapped[int] = mapped_column(ForeignKey("buildings.id", ondelete="RESTRICT"), nullable=False)
    billing_year: Mapped[int] = mapped_column(Integer, nullable=False)
    billing_month: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str] = mapped_column(String(255), nullable=False)
    bill_type: Mapped[str] = mapped_column(String(30), nullable=False)
    bill_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    amount: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    building: Mapped["Building"] = relationship(back_populates="utility_bills")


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
    receipt_printed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    apartment: Mapped["Apartment"] = relationship(back_populates="tenant_payments")
    receipts: Mapped[list["Receipt"]] = relationship(back_populates="tenant_payment")

    source: Mapped[str] = mapped_column(String(20), default="manual", server_default="manual", nullable=False)

    bank_transaction_id: Mapped[int | None] = mapped_column(Integer, nullable=True)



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


class SharedSupply(Base):
    __tablename__ = "shared_supplies"
    __table_args__ = (UniqueConstraint("building_id", "name", name="uq_shared_supplies_building_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    building_id: Mapped[int] = mapped_column(ForeignKey("buildings.id", ondelete="RESTRICT"), nullable=False)
    supply_type_id: Mapped[int] = mapped_column(ForeignKey("utility_supply_types.id", ondelete="RESTRICT"), nullable=False)
    meter_type_id: Mapped[int] = mapped_column(ForeignKey("meter_types.id", ondelete="RESTRICT"), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    building: Mapped["Building"] = relationship()
    supply_type: Mapped["UtilitySupplyType"] = relationship(back_populates="supplies")
    meter_type: Mapped["MeterType"] = relationship(back_populates="supplies")
    members: Mapped[list["SharedSupplyApartment"]] = relationship(
        back_populates="shared_supply", cascade="all, delete-orphan", order_by="SharedSupplyApartment.sort_order"
    )
    bills: Mapped[list["SharedSupplyBill"]] = relationship(
        back_populates="shared_supply", cascade="all, delete-orphan"
    )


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
    __table_args__ = (Index("idx_shared_supply_bills_date", "shared_supply_id", "bill_date"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shared_supply_id: Mapped[int] = mapped_column(ForeignKey("shared_supplies.id", ondelete="CASCADE"), nullable=False)
    bill_type: Mapped[str] = mapped_column(String(30), nullable=False)
    bill_date: Mapped[date] = mapped_column(Date, nullable=False)
    period_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    issue_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    amount: Mapped[Decimal] = mapped_column(MONEY_2, nullable=False, default=Decimal("0.00"))
    payment_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    shared_supply: Mapped["SharedSupply"] = relationship(back_populates="bills")
    readings: Mapped[list["SharedSupplyReading"]] = relationship(
        back_populates="bill", cascade="all, delete-orphan"
    )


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

