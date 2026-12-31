"""Immutable domain records for the rent ledger.

The records deliberately contain no ORM or web-framework types.  Dates are
plain calendar dates, timestamps are timezone-aware ``datetime`` values and
money remains ``Decimal`` until a currency-aware engine quantizes it.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4


_ZERO = Decimal("0")
_ONE_HUNDRED = Decimal("100")


def _new_uuid() -> str:
    return str(uuid4())


def _snapshot(value: dict[str, Any] | None) -> dict[str, Any]:
    return {} if value is None else dict(value)


def _require_non_negative(value: Decimal, field_name: str) -> None:
    if value < _ZERO:
        raise ValueError(f"{field_name} must be non-negative")


def _require_interval(start: date, end: date | None, field_name: str) -> None:
    if end is not None and end < start:
        raise ValueError(f"{field_name} must end on or after its start")


def _require_aware(timestamp: datetime | None, field_name: str) -> None:
    if timestamp is not None and timestamp.tzinfo is None:
        raise ValueError(f"{field_name} must be timezone-aware")


@dataclass(frozen=True, slots=True)
class LeaseRentTermRecord:
    """Versioned contractual rent term; never mutate an issued term."""

    organization_id: int
    lease_id: int
    monthly_amount: Decimal
    valid_from: date
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    valid_to: date | None = None
    coverage_from: date | None = None
    coverage_to: date | None = None
    currency: str = "EUR"
    billing_cycle: str = "monthly"
    due_day: int = 1
    proration_strategy: str = "actual_days"
    clause_code: str | None = None
    source: str = "manual"
    snapshot: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_non_negative(self.monthly_amount, "monthly_amount")
        _require_interval(self.valid_from, self.valid_to, "validity interval")
        if self.coverage_from is not None:
            _require_interval(self.coverage_from, self.coverage_to, "coverage interval")
        if not 1 <= self.due_day <= 31:
            raise ValueError("due_day must be between 1 and 31")
        _require_aware(self.created_at, "created_at")
        object.__setattr__(self, "snapshot", _snapshot(self.snapshot))


@dataclass(frozen=True, slots=True)
class RentChargeRecord:
    """An issued rent charge with its calculation snapshot."""

    organization_id: int
    lease_id: int
    period_start: date
    period_end: date
    contractual_amount: Decimal
    amount_due: Decimal
    currency: str = "EUR"
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    rent_term_id: int | None = None
    issued_at: datetime | None = None
    due_date: date | None = None
    source: str = "generated"
    calculation_snapshot: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None
    coverage_from: date | None = None
    coverage_to: date | None = None

    def __post_init__(self) -> None:
        _require_interval(self.period_start, self.period_end, "charge period")
        _require_non_negative(self.contractual_amount, "contractual_amount")
        _require_non_negative(self.amount_due, "amount_due")
        _require_aware(self.issued_at, "issued_at")
        _require_aware(self.created_at, "created_at")
        object.__setattr__(self, "calculation_snapshot", _snapshot(self.calculation_snapshot))


@dataclass(frozen=True, slots=True)
class RentChargePayerRecord:
    """Historical responsibility for a specific charge."""

    organization_id: int
    rent_charge_id: int
    payer_id: int
    amount_responsible: Decimal
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    allocation_type: str = "percentage"
    allocation_value: Decimal = _ONE_HUNDRED
    grace_days: int = 0
    valid_from: date | None = None
    valid_to: date | None = None
    allocation_snapshot: dict[str, Any] = field(default_factory=dict)
    due_date: date | None = None

    def __post_init__(self) -> None:
        _require_non_negative(self.amount_responsible, "amount_responsible")
        _require_non_negative(self.allocation_value, "allocation_value")
        if self.valid_from is not None:
            _require_interval(self.valid_from, self.valid_to, "payer validity interval")
        if self.grace_days < 0:
            raise ValueError("grace_days must be non-negative")
        object.__setattr__(self, "allocation_snapshot", _snapshot(self.allocation_snapshot))


@dataclass(frozen=True, slots=True)
class RentChargeBeneficiaryRecord:
    """Expected income share for a rent charge and ownership right."""

    organization_id: int
    rent_charge_id: int
    beneficiary_id: int
    amount_expected: Decimal
    ownership_right: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    share_percentage: Decimal = _ONE_HUNDRED
    beneficiary_snapshot: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require_non_negative(self.amount_expected, "amount_expected")
        if not _ZERO <= self.share_percentage <= _ONE_HUNDRED:
            raise ValueError("share_percentage must be between 0 and 100")
        object.__setattr__(self, "beneficiary_snapshot", _snapshot(self.beneficiary_snapshot))


@dataclass(frozen=True, slots=True)
class RentSettlementRecord:
    """Append-only settlement or correction against a payer charge."""

    organization_id: int
    rent_charge_payer_id: int
    amount: Decimal
    settlement_type: str
    reason: str
    effective_at: datetime
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    target_uuid: str | None = None
    actor_user_id: int | None = None
    source: str = "manual"
    snapshot: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.amount == _ZERO:
            raise ValueError("settlement amount must not be zero")
        _require_aware(self.effective_at, "effective_at")
        if self.settlement_type not in {"historical", "deposit_offset", "correction"}:
            raise ValueError("unsupported settlement_type")
        object.__setattr__(self, "snapshot", _snapshot(self.snapshot))


# Explicit alias makes the correction concept discoverable without creating a
# second persistence shape; corrections are append-only rent settlements.
RentCorrectionRecord = RentSettlementRecord


@dataclass(frozen=True, slots=True)
class DepositMovementRecord:
    """Confirmed deposit movement in the lease currency."""

    organization_id: int
    lease_id: int
    movement_type: str
    amount: Decimal
    currency: str
    reason: str
    effective_at: datetime
    actor_user_id: int
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    created_at: datetime | None = None
    rent_charge_id: int | None = None
    rent_charge_payer_id: int | None = None
    rent_settlement_id: int | None = None

    def __post_init__(self) -> None:
        if not self.amount.is_finite() or self.amount <= _ZERO:
            raise ValueError("Deposit movement amount must be finite and positive")
        if not self.reason.strip():
            raise ValueError("Deposit movement requires a reason")
        _require_aware(self.effective_at, "effective_at")
        _require_aware(self.created_at, "created_at")
        targets = (self.rent_charge_id, self.rent_charge_payer_id, self.rent_settlement_id)
        if self.movement_type == "deposit_offset":
            if None in targets:
                raise ValueError("Deposit offset requires a charge, charge payer and settlement")
        elif self.movement_type not in {"receipt", "interest", "deduction", "refund"}:
            raise ValueError("Unsupported deposit movement type")
        elif any(target is not None for target in targets):
            raise ValueError("Only a deposit offset can reference a rent target")

    @property
    def balance_change(self) -> Decimal:
        return self.amount if self.movement_type in {"receipt", "interest"} else -self.amount


BUILDING_PAYMENT_DOMAINS = ("common_charges", "oil", "reserve_fund", "private_bill")
OWNER_PAYMENT_DOMAINS = ("rent", "deposit", "private_bill")


@dataclass(frozen=True, slots=True)
class PaymentProfileRecord:
    """Approved payment method tied to a single destination's stored IBAN."""

    organization_id: int
    payment_domain: str
    beneficiary_name: str
    destination_hmac: str = field(repr=False)
    currency: str
    method: str
    approved_by_user_id: int
    approved_at: datetime
    building_id: int | None = None
    unit_owner_id: int | None = None
    static_qr_encrypted: str | None = field(default=None, repr=False)
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)

    def __post_init__(self) -> None:
        if (self.building_id is None) == (self.unit_owner_id is None):
            raise ValueError("Payment profile requires exactly one destination")
        domains = BUILDING_PAYMENT_DOMAINS if self.building_id is not None else OWNER_PAYMENT_DOMAINS
        if self.payment_domain not in domains:
            raise ValueError("Payment domain is outside the destination scope")
        if not self.beneficiary_name.strip() or len(self.destination_hmac) != 64:
            raise ValueError("Payment profile requires a beneficiary and destination fingerprint")
        if not (len(self.currency) == 3 and self.currency.isascii()
                and self.currency.isupper() and self.currency.isalpha()):
            raise ValueError("Payment profile requires an uppercase currency code")
        _require_aware(self.approved_at, "approved_at")
        if self.method == "iris_static":
            if self.currency != "EUR" or not (self.static_qr_encrypted or "").strip():
                raise ValueError("Static IRIS requires EUR and an encrypted QR")
        elif self.method != "bank_transfer" and (self.method != "epc_sct" or self.currency != "EUR"):
            raise ValueError("Unsupported payment method for this currency")
        elif self.static_qr_encrypted is not None:
            raise ValueError("Only static IRIS can store an encrypted QR")


@dataclass(frozen=True, slots=True)
class RentDifference:
    charge_uuid: str
    charge_payer_uuid: str
    currency: str
    previous: Decimal
    proposed: Decimal

    @property
    def amount(self) -> Decimal:
        return self.previous - self.proposed


@dataclass(frozen=True, slots=True)
class LeaseFilingPreview:
    intent: str
    before: dict[str, str | None]
    after: dict[str, str | None]
    action: str
    authority: str | None
    policy_version: str | None
    source: str | None


@dataclass(frozen=True, slots=True)
class LeaseChangePreview:
    lease_uuid: str
    action: str
    effective_from: date
    end_date: date | None
    charge_uuids: tuple[str, ...]
    monthly_amount: Decimal
    currency: str
    due_day: int
    proration_strategy: str
    clause_code: str | None
    corrections: tuple[RentDifference, ...]
    filing: LeaseFilingPreview | None = None


@dataclass(frozen=True, slots=True)
class IndicatorObservationRecord:
    """Public version of a value for one series and reference month."""

    series_code: str
    reference_year: int
    reference_month: int
    version: int
    published_on: date
    application_year: int
    application_month: int
    source_url: str
    document_hash: str
    parser_version: str
    value: Decimal
    unit: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    retrieved_at: datetime | None = None
    validated_at: datetime | None = None

    def __post_init__(self) -> None:
        date(self.reference_year, self.reference_month, 1)
        date(self.application_year, self.application_month, 1)
        if self.version < 1:
            raise ValueError("version must be positive")
        if not all(s.strip() for s in (
            self.series_code, self.source_url, self.document_hash, self.parser_version, self.unit,
        )):
            raise ValueError("Incomplete indicator source")
        if not self.value.is_finite():
            raise ValueError("value must be finite")
        _require_aware(self.retrieved_at, "retrieved_at")
        _require_aware(self.validated_at, "validated_at")


@dataclass(frozen=True, slots=True)
class RentReviewProposalRecord:
    """Private calculation and decision for a versioned lease review."""

    organization_id: int
    lease_id: int
    rent_term_id: int
    review_date: date
    policy_version: str
    data_version: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    observation_id: int | None = None
    calculation_snapshot: dict[str, Any] = field(default_factory=dict)
    proposed_amount: Decimal | None = None
    effective_from: date | None = None
    decision: str = "pending"
    decided_by_user_id: int | None = None
    decided_at: datetime | None = None
    decision_reason: str | None = None
    new_term_id: int | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.policy_version.strip() or not self.data_version.strip():
            raise ValueError("Review versions are required")
        if self.proposed_amount is not None:
            _require_non_negative(self.proposed_amount, "proposed_amount")
        if self.decision not in {"pending", "deferred", "rejected", "approved", "stale"}:
            raise ValueError("Unsupported review decision")
        if (self.decided_at is None) != (self.decided_by_user_id is None):
            raise ValueError("Decision requires both actor and time")
        if self.decision == "pending" and self.decided_at is not None:
            raise ValueError("A pending review cannot have a decision")
        if self.decision in {"approved", "rejected", "deferred"} and self.decided_at is None:
            raise ValueError("Decision requires both actor and time")
        if self.decision == "approved":
            if (
                self.new_term_id in (None, self.rent_term_id)
                or self.effective_from is None
                or self.proposed_amount is None
            ):
                raise ValueError("Approval requires a replacement term, effective date and amount")
        elif self.new_term_id is not None:
            raise ValueError("Only approval can reference a replacement term")
        _require_aware(self.decided_at, "decided_at")
        _require_aware(self.created_at, "created_at")
        object.__setattr__(self, "calculation_snapshot", deepcopy(self.calculation_snapshot))


__all__ = [
    "DepositMovementRecord",
    "IndicatorObservationRecord",
    "LeaseChangePreview",
    "RentDifference",
    "LeaseRentTermRecord",
    "PaymentProfileRecord",
    "RentChargeRecord",
    "RentChargePayerRecord",
    "RentChargeBeneficiaryRecord",
    "RentSettlementRecord",
    "RentCorrectionRecord",
    "RentReviewProposalRecord",
]
