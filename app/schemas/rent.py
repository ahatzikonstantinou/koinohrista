"""Public contracts for rent history, issuance, backfill, and scheduled runs."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, StringConstraints, model_validator


class RentSchema(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)


class RentWindow(RentSchema):
    """Whole cycles intersecting the optional half-open coverage window."""

    window_start: date | None = None
    window_end: date | None = None

    @model_validator(mode="after")
    def check_window(self) -> RentWindow:
        if self.window_start is not None and self.window_end is not None and self.window_start >= self.window_end:
            raise ValueError("window_end must be after window_start")
        return self


class RentGenerateRequest(RentWindow):
    dry_run: StrictBool = False


class RentBackfillSelection(RentSchema):
    period_start: date
    payer_uuid: UUID


class RentBackfillPreviewRequest(RentWindow):
    window_end: date
    settled_through_period: date | None = None
    selected_payers: tuple[RentBackfillSelection, ...] = ()


class RentBackfillCommitRequest(RentBackfillPreviewRequest):
    preview_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$", strict=True)]


class RentBillingRunRequest(RentSchema):
    organization_uuid: UUID | None = None


class RentBillingStatusQuery(RentSchema):
    organization_uuid: UUID | None = None


class RentCycleOut(RentSchema):
    period_start: date
    period_end: date
    coverage_from: date
    coverage_to: date


class RentSkipOut(RentSchema):
    period_start: date
    reason: str


class RentDraftOut(RentCycleOut):
    issue_date: date
    due_date: date
    currency: str
    amount_due: Decimal


class RentGenerateOut(RentSchema):
    lease_uuid: UUID
    drafts: tuple[RentDraftOut, ...]
    created_charge_uuids: tuple[UUID, ...]
    skipped: tuple[RentSkipOut, ...]


class RentPaymentOut(RentSchema):
    payment_uuid: UUID
    allocation_uuid: UUID
    payment_date: date
    verification_status: Literal["verified", "pending_review", "rejected"]
    allocated_amount: Decimal


class RentSettlementOut(RentSchema):
    public_uuid: UUID
    settlement_type: Literal["historical", "deposit_offset", "correction"]
    amount: Decimal
    effective_at: datetime


class RentBackfillPayerOut(RentSchema):
    payer_uuid: UUID
    charge_payer_uuid: UUID | None
    amount_due: Decimal
    payments: tuple[RentPaymentOut, ...]
    settlements: tuple[RentSettlementOut, ...]
    verified_paid: Decimal
    pending_payment: Decimal
    existing_settled: Decimal
    proposed_settlement: Decimal
    balance_before: Decimal
    balance_after: Decimal


class RentBackfillIssueOut(RentSchema):
    code: str
    detail: str


class RentBackfillCycleOut(RentSchema):
    period: RentCycleOut
    currency: str | None
    amount_due: Decimal
    payers: tuple[RentBackfillPayerOut, ...]
    issued_charge_uuid: UUID | None
    issue: RentBackfillIssueOut | None


class RentTermOut(RentSchema):
    public_uuid: UUID
    valid_from: date
    valid_to: date | None
    coverage_from: date | None
    coverage_to: date | None
    monthly_amount: Decimal
    currency: str
    billing_cycle: str
    due_day: int
    proration_strategy: str
    clause_code: str | None


class RentBackfillTotalsOut(RentSchema):
    currency: str
    charges: Decimal
    verified_paid: Decimal
    pending_payment: Decimal
    existing_settled: Decimal
    proposed_settlement: Decimal
    outstanding: Decimal
    credit: Decimal
    unassigned: Decimal
    new_cash_received: Decimal


class RentBackfillPreviewOut(RentSchema):
    lease_uuid: UUID
    window_start: date
    window_end: date
    policy_versions: tuple[str, ...]
    terms: tuple[RentTermOut, ...]
    cycles: tuple[RentBackfillCycleOut, ...]
    totals: tuple[RentBackfillTotalsOut, ...]
    coverage_updates: tuple[RentTermOut, ...]
    fingerprint: str


class RentBackfillCommitOut(RentSchema):
    lease_uuid: UUID
    charge_uuids: tuple[UUID, ...]
    settlement_uuids: tuple[UUID, ...]
    replayed: bool


class RentBillingLeaseRunOut(RentSchema):
    lease_uuid: UUID
    created_periods: tuple[date, ...]
    skipped: tuple[RentSkipOut, ...]
    error: str | None


class RentBillingRunOut(RentSchema):
    organization_uuid: UUID
    leases: tuple[RentBillingLeaseRunOut, ...]
    scan_failed: bool


class RentBillingStatusOut(RentSchema):
    organization_uuid: UUID
    enabled: bool
    interval_seconds: float = Field(gt=0, allow_inf_nan=False)
    batch_size: int = Field(gt=0)
    last_run: RentBillingRunOut | None = None

    @model_validator(mode="after")
    def check_run_scope(self) -> RentBillingStatusOut:
        if self.last_run is not None and self.last_run.organization_uuid != self.organization_uuid:
            raise ValueError("last_run must belong to the requested organization")
        return self


class RentAmountsOut(RentSchema):
    amount_due: Decimal
    verified_paid: Decimal
    pending_payment: Decimal
    settled: Decimal
    outstanding: Decimal
    credit: Decimal
    overdue: Decimal


class RentPayerShareOut(RentAmountsOut):
    public_uuid: UUID
    payer_uuid: UUID
    payer_name: str
    due_date: date | None
    overdue_from: date | None
    payments: tuple[RentPaymentOut, ...]
    settlements: tuple[RentSettlementOut, ...]


class RentChargeOut(RentAmountsOut, RentCycleOut):
    public_uuid: UUID
    currency: str
    source: str
    issued_at: datetime | None
    payers: tuple[RentPayerShareOut, ...]


class RentPaymentTargetOut(RentSchema):
    target_uuid: UUID
    charge_payer_uuid: UUID
    payer_uuid: UUID
    period_start: date
    period_end: date
    outstanding: Decimal
    currency: str


class RentCurrencyTotalsOut(RentAmountsOut):
    currency: str
    earlier_outstanding: Decimal
    earlier_overdue: Decimal


class RentHistoryOut(RentSchema):
    lease_uuid: UUID
    as_of: date
    charges: tuple[RentChargeOut, ...]
    targets: tuple[RentPaymentTargetOut, ...]
    totals: tuple[RentCurrencyTotalsOut, ...]


ReviewDecision = Literal["deferred", "rejected", "approved"]
ReviewText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class RentReviewEvidenceIn(RentSchema):
    notified_on: date | None = None
    consent_on: date | None = None
    documents: dict[ReviewText, ReviewText] = Field(default_factory=dict, max_length=30)


class RentReviewDecisionRequest(RentSchema):
    decision: ReviewDecision
    effective_from: date | None = None
    confirmed_version: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")] | None = None
    evidence: RentReviewEvidenceIn | None = None
    reason: ReviewText | None = None

    @model_validator(mode="after")
    def check_confirmation(self) -> RentReviewDecisionRequest:
        approval_fields = (self.effective_from, self.confirmed_version, self.evidence)
        if self.decision == "approved" and (self.effective_from is None or self.confirmed_version is None):
            raise ValueError("Approval requires the effective date and calculation version")
        if self.decision != "approved" and any(value is not None for value in approval_fields):
            raise ValueError("Confirmation and evidence are only accepted for approval")
        return self


class IndicatorObservationOut(RentSchema):
    uuid: UUID = Field(validation_alias="public_uuid")
    series_code: str
    reference_year: int
    reference_month: int
    application_year: int
    application_month: int
    published_on: date
    source_url: str
    document_hash: str
    parser_version: str
    version: int
    value: Decimal
    unit: str
    retrieved_at: datetime | None
    validated_at: datetime | None


class RentReviewCalculationOut(BaseModel):
    base_amount: Decimal
    currency: str
    clause_code: str | None = None
    strategy: str | None = None
    reminder_reason: str | None = None
    raw_change: Decimal | None = None
    minimum_pct: Decimal | None = None
    maximum_pct: Decimal | None = None
    difference: Decimal | None = None
    observations: tuple[IndicatorObservationOut, ...] = ()


class RentReviewRequirementsOut(BaseModel):
    notice_days: int | None = None
    consent_required: bool = False
    required_documents: tuple[str, ...] = ()


class RentReviewCorrectionOut(RentSchema):
    charge_uuid: UUID
    charge_payer_uuid: UUID
    currency: str
    previous: Decimal
    proposed: Decimal


class RentReviewOut(RentSchema):
    uuid: UUID = Field(validation_alias="public_uuid")
    review_date: date
    effective_from: date | None
    policy_version: str
    data_version: str
    proposed_amount: Decimal | None
    decision: Literal["pending", "deferred", "rejected", "approved", "stale"]
    decided_at: datetime | None
    decision_reason: str | None
    allowed_decisions: tuple[ReviewDecision, ...]
    calculation: RentReviewCalculationOut | None = None
    requirements: RentReviewRequirementsOut
    corrections: tuple[RentReviewCorrectionOut, ...] = ()


class RentReviewsOut(RentSchema):
    lease_uuid: UUID
    reviews: tuple[RentReviewOut, ...]


class RentTabChargeOut(RentAmountsOut):
    public_uuid: UUID
    currency: str
    coverage_from: date
    coverage_to: date


class RentTabLeaseItemOut(RentSchema):
    lease_uuid: UUID
    apartment_uuid: UUID
    apartment_name: str
    tenant_name: str
    charges: tuple[RentTabChargeOut, ...]
    earlier_charges: tuple[RentTabChargeOut, ...]
    targets: tuple[RentPaymentTargetOut, ...]
    totals: tuple[RentCurrencyTotalsOut, ...]
    payable_currencies: tuple[str, ...]
    reviews: tuple[RentReviewOut, ...]


class RentTabProfileDestinationOut(RentSchema):
    owner_uuid: UUID
    owner_name: str
    apartment_uuid: UUID


class RentTabOverviewOut(RentSchema):
    as_of: date
    items: tuple[RentTabLeaseItemOut, ...]
    reviews_unavailable: bool = False
    profile_destinations: tuple[RentTabProfileDestinationOut, ...] = ()


def _first_day(value: date) -> date:
    if value.day != 1:
        raise ValueError("Use the first day of the month")
    return value


ReferenceMonth = Annotated[date, AfterValidator(_first_day)]
IndicatorCode = Annotated[str, StringConstraints(min_length=1, max_length=100)]
IndicatorSourceUrl = Annotated[str, StringConstraints(min_length=1, max_length=2048)]


class IndicatorProfileRequest(RentSchema):
    country_code: Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")]
    profile_code: IndicatorCode


class IndicatorRefreshRequest(IndicatorProfileRequest):
    reference_period: ReferenceMonth


class IndicatorManualRequest(IndicatorRefreshRequest):
    series_code: IndicatorCode
    published_on: date
    application_period: ReferenceMonth
    source_url: IndicatorSourceUrl
    value: Decimal = Field(max_digits=18, decimal_places=8, allow_inf_nan=False)


class IndicatorManualOut(RentSchema):
    candidate_uuid: UUID
    series_code: str
    reference_period: ReferenceMonth
    published_on: date
    application_period: ReferenceMonth
    source_url: str
    value: Decimal


class IndicatorPublicationOut(RentSchema):
    reference_period: ReferenceMonth
    status: Literal["cached", "available", "missing", "offline", "unavailable", "needs_review"]
    observations: tuple[IndicatorObservationOut, ...]
    missing_series: tuple[str, ...] = ()


class IndicatorProfileOut(IndicatorPublicationOut):
    country_code: str
    profile_code: str
    source_code: str
    official_url: str
    format: str
    enabled_series: tuple[str, ...]
    can_refresh: bool


class IndicatorStatusOut(RentSchema):
    offline: bool
    can_submit_value: bool
    can_publish: bool
    profiles: tuple[IndicatorProfileOut, ...]
