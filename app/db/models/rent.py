"""Contractual rent, issued charges, settlements and rent reviews."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Date,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.db.models.building import Building, Lease, LeasePayer, UnitOwner, new_uuid, utcnow
from app.db.types import MoneyDecimal, UTCDateTime, UUIDString

if TYPE_CHECKING:
    from app.db.models.iam import IamUser

_HUNDRED = Decimal("100")

_LedgerId = Annotated[int, mapped_column(primary_key=True)]
_LedgerUuid = Annotated[
    str, mapped_column(UUIDString(), unique=True, index=True, default=new_uuid)
]
_OrganizationId = Annotated[
    int, mapped_column(ForeignKey("iam_organizations.id", ondelete="RESTRICT"), index=True)
]


class LeaseRentTerm(Base):
    """Versioned rent terms for a half-open validity interval."""

    __tablename__ = "lease_rent_terms"
    __table_args__ = (
        Index("ux_lease_rent_terms_scope", "id", "organization_id", "lease_id", unique=True),
        Index("ix_lease_rent_terms_org_lease_valid_from", "organization_id", "lease_id", "valid_from"),
        CheckConstraint("monthly_amount >= 0", name="non_negative_monthly_amount"),
        CheckConstraint("due_day BETWEEN 1 AND 31", name="valid_due_day"),
        CheckConstraint("valid_to IS NULL OR valid_from < valid_to", name="valid_interval"),
        CheckConstraint(
            "coverage_to IS NULL OR coverage_from IS NULL OR coverage_from < coverage_to",
            name="valid_coverage",
        ),
    )

    id: Mapped[_LedgerId]
    public_uuid: Mapped[_LedgerUuid]
    organization_id: Mapped[_OrganizationId]
    lease_id: Mapped[int] = mapped_column(ForeignKey("leases.id", ondelete="RESTRICT"), index=True)
    monthly_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4))
    valid_from: Mapped[date] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    coverage_from: Mapped[date | None] = mapped_column(Date)
    coverage_to: Mapped[date | None] = mapped_column(Date)
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    billing_cycle: Mapped[str] = mapped_column(String(32), default="monthly")
    due_day: Mapped[int] = mapped_column(Integer, default=1)
    proration_strategy: Mapped[str] = mapped_column(String(32), default="actual_days")
    clause_code: Mapped[str | None] = mapped_column(String(128))
    source: Mapped[str] = mapped_column(String(32), default="manual")
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    lease: Mapped[Lease] = relationship()


class RentCharge(Base):
    """Canonical billing cycle with the actual half-open coverage recorded separately."""

    __tablename__ = "rent_charges"
    __table_args__ = (
        Index("ux_rent_charges_offset", "id", "organization_id", "lease_id", "currency", unique=True),
        UniqueConstraint(
            "organization_id",
            "lease_id",
            "period_start",
            name="uq_rent_charges_org_lease_period_start",
        ),
        CheckConstraint("period_start < period_end", name="valid_period"),
        CheckConstraint(
            "period_start <= coverage_from AND coverage_from < coverage_to "
            "AND coverage_to <= period_end",
            name="coverage_within_period",
        ),
        CheckConstraint("contractual_amount >= 0", name="non_negative_contractual_amount"),
        CheckConstraint("amount_due >= 0", name="non_negative_amount_due"),
    )

    id: Mapped[_LedgerId]
    public_uuid: Mapped[_LedgerUuid]
    organization_id: Mapped[_OrganizationId]
    lease_id: Mapped[int] = mapped_column(ForeignKey("leases.id", ondelete="RESTRICT"), index=True)
    rent_term_id: Mapped[int | None] = mapped_column(
        ForeignKey("lease_rent_terms.id", ondelete="RESTRICT"), index=True
    )
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    coverage_from: Mapped[date] = mapped_column(Date)
    coverage_to: Mapped[date] = mapped_column(Date)
    issued_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    due_date: Mapped[date | None] = mapped_column(Date)
    contractual_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4))
    amount_due: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4))
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    source: Mapped[str] = mapped_column(String(32), default="generated")
    calculation_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    lease: Mapped[Lease] = relationship()
    rent_term: Mapped[LeaseRentTerm | None] = relationship()


class RentChargePayer(Base):
    """Historical responsibility and payment deadline for a charge payer."""

    __tablename__ = "rent_charge_payers"
    __table_args__ = (
        Index("ux_rent_charge_payers_offset", "id", "organization_id", "rent_charge_id", unique=True),
        CheckConstraint("amount_responsible >= 0", name="non_negative_amount_responsible"),
        CheckConstraint("allocation_value >= 0", name="non_negative_allocation_value"),
        CheckConstraint("grace_days >= 0", name="non_negative_grace_days"),
        CheckConstraint(
            "valid_to IS NULL OR valid_from IS NULL OR valid_from < valid_to",
            name="valid_interval",
        ),
    )

    id: Mapped[_LedgerId]
    public_uuid: Mapped[_LedgerUuid]
    organization_id: Mapped[_OrganizationId]
    rent_charge_id: Mapped[int] = mapped_column(
        ForeignKey("rent_charges.id", ondelete="RESTRICT"), index=True
    )
    payer_id: Mapped[int] = mapped_column(
        ForeignKey("lease_payers.id", ondelete="RESTRICT"), index=True
    )
    amount_responsible: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4))
    allocation_type: Mapped[str] = mapped_column(String(32), default="percentage")
    allocation_value: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), default=_HUNDRED)
    due_date: Mapped[date | None] = mapped_column(Date)
    grace_days: Mapped[int] = mapped_column(Integer, default=0)
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    allocation_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    rent_charge: Mapped[RentCharge] = relationship()
    payer: Mapped[LeasePayer] = relationship()


class RentChargeBeneficiary(Base):
    """Expected income for an ownership right at the time of the charge."""

    __tablename__ = "rent_charge_beneficiaries"
    __table_args__ = (
        CheckConstraint("amount_expected >= 0", name="non_negative_amount_expected"),
        CheckConstraint("share_percentage BETWEEN 0 AND 100", name="valid_share_percentage"),
    )

    id: Mapped[_LedgerId]
    public_uuid: Mapped[_LedgerUuid]
    organization_id: Mapped[_OrganizationId]
    rent_charge_id: Mapped[int] = mapped_column(
        ForeignKey("rent_charges.id", ondelete="RESTRICT"), index=True
    )
    beneficiary_id: Mapped[int] = mapped_column(
        ForeignKey("unit_owners.id", ondelete="RESTRICT"), index=True
    )
    amount_expected: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4))
    ownership_right: Mapped[str] = mapped_column(String(32))
    share_percentage: Mapped[Decimal] = mapped_column(MoneyDecimal(7, 4), default=_HUNDRED)
    beneficiary_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    rent_charge: Mapped[RentCharge] = relationship()
    beneficiary: Mapped[UnitOwner] = relationship()


class RentSettlement(Base):
    """Historical settlement, deposit offset or correction for a payer charge."""

    __tablename__ = "rent_settlements"
    __table_args__ = (
        Index(
            "ux_rent_settlements_offset", "id", "organization_id", "rent_charge_payer_id",
            "settlement_type", "amount", unique=True,
        ),
        CheckConstraint("amount <> 0", name="nonzero_amount"),
        CheckConstraint(
            "settlement_type IN ('historical', 'deposit_offset', 'correction')",
            name="valid_settlement_type",
        ),
    )

    id: Mapped[_LedgerId]
    public_uuid: Mapped[_LedgerUuid]
    organization_id: Mapped[_OrganizationId]
    rent_charge_payer_id: Mapped[int] = mapped_column(
        ForeignKey("rent_charge_payers.id", ondelete="RESTRICT"), index=True
    )
    amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4))
    settlement_type: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str] = mapped_column(Text)
    effective_at: Mapped[datetime] = mapped_column(UTCDateTime())
    target_uuid: Mapped[str | None] = mapped_column(UUIDString())
    actor_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="RESTRICT"), index=True
    )
    source: Mapped[str] = mapped_column(String(32), default="manual")
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    rent_charge_payer: Mapped[RentChargePayer] = relationship()
    actor_user: Mapped[IamUser | None] = relationship()


# Candidate keys for references to existing contracts and approved IBAN fingerprints.
Index("ux_leases_deposit", Lease.id, Lease.organization_id, Lease.currency, unique=True)
Index("ux_buildings_destination", Building.id, Building.organization_id, Building.iban_hmac, unique=True)
Index("ux_unit_owners_destination", UnitOwner.id, UnitOwner.organization_id, UnitOwner.payout_iban_hmac, unique=True)


class DepositMovement(Base):
    """Confirmed events only. Receipts and interest credit the deposit, all other events debit it."""

    __tablename__ = "deposit_movements"
    __table_args__ = (
        Index("ix_deposit_movements_history", "organization_id", "lease_id", "effective_at"),
        ForeignKeyConstraint(
            ["lease_id", "organization_id", "currency"],
            ["leases.id", "leases.organization_id", "leases.currency"], ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["rent_charge_id", "organization_id", "lease_id", "currency"],
            ["rent_charges.id", "rent_charges.organization_id", "rent_charges.lease_id", "rent_charges.currency"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["rent_charge_payer_id", "organization_id", "rent_charge_id"],
            ["rent_charge_payers.id", "rent_charge_payers.organization_id", "rent_charge_payers.rent_charge_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["rent_settlement_id", "organization_id", "rent_charge_payer_id", "movement_type", "amount"],
            ["rent_settlements.id", "rent_settlements.organization_id", "rent_settlements.rent_charge_payer_id",
             "rent_settlements.settlement_type", "rent_settlements.amount"], ondelete="RESTRICT",
        ),
        CheckConstraint("amount > 0", name="positive_amount"),
        CheckConstraint("length(trim(reason)) > 0", name="required_reason"),
        CheckConstraint(
            "(movement_type = 'deposit_offset' AND rent_settlement_id IS NOT NULL "
            "AND rent_charge_payer_id IS NOT NULL AND rent_charge_id IS NOT NULL) "
            "OR (movement_type IN ('receipt', 'interest', 'deduction', 'refund') AND rent_settlement_id IS NULL "
            "AND rent_charge_payer_id IS NULL AND rent_charge_id IS NULL)", name="offset_target",
        ),
    )

    id: Mapped[_LedgerId]
    public_uuid: Mapped[_LedgerUuid]
    organization_id: Mapped[_OrganizationId]
    lease_id: Mapped[int]
    movement_type: Mapped[str] = mapped_column(String(32))
    amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4))
    currency: Mapped[str] = mapped_column(String(3))
    reason: Mapped[str] = mapped_column(Text)
    effective_at: Mapped[datetime] = mapped_column(UTCDateTime())
    actor_user_id: Mapped[int] = mapped_column(ForeignKey("iam_users.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    rent_charge_id: Mapped[int | None]
    rent_charge_payer_id: Mapped[int | None] = mapped_column(unique=True)
    rent_settlement_id: Mapped[int | None] = mapped_column(unique=True)


class PaymentProfile(Base):
    """One approved method per account, domain and currency. The source retains the IBAN."""

    __tablename__ = "payment_profiles"
    __table_args__ = (
        ForeignKeyConstraint(
            ["building_id", "organization_id", "destination_hmac"],
            ["buildings.id", "buildings.organization_id", "buildings.iban_hmac"], ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["unit_owner_id", "organization_id", "destination_hmac"],
            ["unit_owners.id", "unit_owners.organization_id", "unit_owners.payout_iban_hmac"], ondelete="RESTRICT",
        ),
        UniqueConstraint("organization_id", "building_id", "payment_domain", "currency", "method",
                         name="uq_payment_profiles_building_method"),
        UniqueConstraint("organization_id", "unit_owner_id", "payment_domain", "currency", "method",
                         name="uq_payment_profiles_owner_method"),
        CheckConstraint(
            "(building_id IS NOT NULL AND unit_owner_id IS NULL "
            "AND payment_domain IN ('common_charges', 'oil', 'reserve_fund', 'private_bill')) "
            "OR (building_id IS NULL AND unit_owner_id IS NOT NULL "
            "AND payment_domain IN ('rent', 'deposit', 'private_bill'))", name="destination",
        ),
        CheckConstraint(
            "length(trim(beneficiary_name)) > 0 AND length(destination_hmac) = 64 "
            "AND length(trim(currency)) = 3 AND currency = upper(currency)", name="required_details",
        ),
        CheckConstraint(
            "(method = 'iris_static' AND currency = 'EUR' AND static_qr_encrypted IS NOT NULL "
            "AND length(trim(static_qr_encrypted)) > 0) OR (static_qr_encrypted IS NULL "
            "AND (method = 'bank_transfer' OR (method = 'epc_sct' AND currency = 'EUR')))", name="method",
        ),
    )

    id: Mapped[_LedgerId]
    public_uuid: Mapped[_LedgerUuid]
    organization_id: Mapped[_OrganizationId]
    building_id: Mapped[int | None]
    unit_owner_id: Mapped[int | None]
    payment_domain: Mapped[str] = mapped_column(String(32))
    beneficiary_name: Mapped[str] = mapped_column(String(200))
    destination_hmac: Mapped[str] = mapped_column(String(64))
    currency: Mapped[str] = mapped_column(String(3))
    method: Mapped[str] = mapped_column(String(32))
    static_qr_encrypted: Mapped[str | None] = mapped_column(Text)
    approved_by_user_id: Mapped[int] = mapped_column(ForeignKey("iam_users.id", ondelete="RESTRICT"))
    approved_at: Mapped[datetime] = mapped_column(UTCDateTime())


class IndicatorObservation(Base):
    """One public series value. A corrected document gets a new version."""

    __tablename__ = "indicator_observations"
    __table_args__ = (
        UniqueConstraint(
            "series_code", "reference_year", "reference_month", "version",
            name="uq_indicator_observations_version",
        ),
        UniqueConstraint(
            "series_code", "reference_year", "reference_month", "document_hash",
            name="uq_indicator_observations_document",
        ),
        CheckConstraint("version > 0", name="positive_version"),
        CheckConstraint(
            "reference_year BETWEEN 1 AND 9999 AND reference_month BETWEEN 1 AND 12 "
            "AND application_year BETWEEN 1 AND 9999 AND application_month BETWEEN 1 AND 12",
            name="valid_months",
        ),
        CheckConstraint(
            "length(trim(series_code)) > 0 AND length(trim(source_url)) > 0 "
            "AND length(trim(document_hash)) > 0 AND length(trim(parser_version)) > 0 "
            "AND length(trim(unit)) > 0",
            name="required_source",
        ),
    )

    id: Mapped[_LedgerId]
    public_uuid: Mapped[_LedgerUuid]
    series_code: Mapped[str] = mapped_column(String(128))
    reference_year: Mapped[int]
    reference_month: Mapped[int]
    version: Mapped[int]
    published_on: Mapped[date]
    application_year: Mapped[int]
    application_month: Mapped[int]
    source_url: Mapped[str] = mapped_column(Text)
    retrieved_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    document_hash: Mapped[str] = mapped_column(String(128))
    parser_version: Mapped[str] = mapped_column(String(64))
    value: Mapped[Decimal] = mapped_column(MoneyDecimal(18, 8))
    unit: Mapped[str] = mapped_column(String(32))
    validated_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class RentReviewProposal(Base):
    """Private review of a term, with a stable input version even for reminders."""

    __tablename__ = "rent_review_proposals"
    __table_args__ = (
        ForeignKeyConstraint(
            ["rent_term_id", "organization_id", "lease_id"],
            ["lease_rent_terms.id", "lease_rent_terms.organization_id", "lease_rent_terms.lease_id"],
            name="fk_rent_review_proposals_term_scope", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["new_term_id", "organization_id", "lease_id"],
            ["lease_rent_terms.id", "lease_rent_terms.organization_id", "lease_rent_terms.lease_id"],
            name="fk_rent_review_proposals_new_term_scope", ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "organization_id", "rent_term_id", "review_date", "data_version",
            name="uq_rent_review_proposals_event_version",
        ),
        Index("ix_rent_review_proposals_org_lease", "organization_id", "lease_id"),
        CheckConstraint(
            "length(trim(data_version)) > 0 AND length(trim(policy_version)) > 0",
            name="required_versions",
        ),
        CheckConstraint("proposed_amount >= 0", name="non_negative_amount"),
        CheckConstraint(
            "decision IN ('pending', 'deferred', 'rejected', 'approved', 'stale')",
            name="valid_decision",
        ),
        CheckConstraint(
            "(decision IN ('pending', 'stale') AND decided_at IS NULL AND decided_by_user_id IS NULL) "
            "OR (decision <> 'pending' AND decided_at IS NOT NULL AND decided_by_user_id IS NOT NULL)",
            name="decision_audit",
        ),
        CheckConstraint(
            "(decision = 'approved' AND new_term_id IS NOT NULL AND new_term_id <> rent_term_id "
            "AND effective_from IS NOT NULL AND proposed_amount IS NOT NULL) "
            "OR (decision <> 'approved' AND new_term_id IS NULL)",
            name="approved_term",
        ),
    )

    id: Mapped[_LedgerId]
    public_uuid: Mapped[_LedgerUuid]
    organization_id: Mapped[_OrganizationId]
    lease_id: Mapped[int]
    rent_term_id: Mapped[int] = mapped_column()
    review_date: Mapped[date]
    policy_version: Mapped[str] = mapped_column(String(128))
    data_version: Mapped[str] = mapped_column(String(128))
    observation_id: Mapped[int | None] = mapped_column(
        ForeignKey("indicator_observations.id", ondelete="RESTRICT"), index=True
    )
    calculation_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    proposed_amount: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4))
    effective_from: Mapped[date | None]
    decision: Mapped[str] = mapped_column(String(32), default="pending")
    decided_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="RESTRICT"), index=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    decision_reason: Mapped[str | None] = mapped_column(Text)
    new_term_id: Mapped[int | None] = mapped_column(unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    observation: Mapped[IndicatorObservation | None] = relationship()
    rent_term: Mapped[LeaseRentTerm] = relationship(foreign_keys=[rent_term_id])
    new_term: Mapped[LeaseRentTerm | None] = relationship(foreign_keys=[new_term_id])
