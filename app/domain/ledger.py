"""Pure immutable domain records for common-charge statements, expense bills, payments, and allocations.

Zero framework dependencies (no SQLAlchemy, no FastAPI, no Pydantic).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from app.domain.building import COLLECTION_MODES, _require_positive_int

_ZERO = Decimal("0.0000")
_ONE = Decimal("1.0000")
_HUNDRED = Decimal("100.0000")

FINANCIAL_SILOS: frozenset[str] = frozenset({"building", "ownership", "tenancy"})
EXPENSE_BILL_SILOS: frozenset[str] = frozenset({"building", "ownership"})
EXPENSE_BILL_STATUSES: frozenset[str] = frozenset({"draft", "issued", "void"})
EXPENSE_ENTRY_DIRECTIONS: frozenset[str] = frozenset({"charge", "refund"})
EXPENSE_BILL_ORIGIN_TYPES: frozenset[str] = frozenset(
    {
        "manual",
        "oil_purchase",
        "oil_move_in",
        "oil_move_out",
        "advance_settlement",
        "reserve_fund",
        "correction",
    }
)
PAYER_RESPONSIBILITIES: frozenset[str] = frozenset({"tenant", "owner"})
EXPENSE_PAYER_RESPONSIBILITIES: frozenset[str] = frozenset({"tenant", "owner", "shared"})
BENEFICIARY_TYPES: frozenset[str] = frozenset({"building", "unit_owner"})
ACTUAL_PAYER_KINDS: frozenset[str] = frozenset(
    {"obligor", "co_tenant", "co_owner", "third_party", "benefit_agency", "manager", "other"}
)
PROVIDER_FUNDING_SOURCES: frozenset[str] = frozenset(
    {"building_cash", "building_bank", "reserve_fund", "manager_personal", "third_party", "other"}
)
RECEIVABLE_TARGET_TYPES: frozenset[str] = frozenset(
    {"common_charge_assessment", "expense_allocation", "rent_charge_payer", "advance_request_payer"}
)
CREDIT_SOURCE_TYPES: frozenset[str] = frozenset(
    {
        "overpayment",
        "prepayment",
        "advance_settlement",
        "third_party_expense",
        "correction",
        "opening_balance",
    }
)
CREDIT_ENTRY_TYPES: frozenset[str] = frozenset({"application", "refund", "reversal"})
ADVANCE_REQUEST_STATUSES: frozenset[str] = frozenset({"draft", "issued", "settled", "cancelled"})
ADVANCE_PURPOSE_TYPES: frozenset[str] = frozenset({"oil_purchase", "repair", "equipment", "other"})
INTER_SILO_CASH_STATUSES: frozenset[str] = frozenset({"pending", "settled", "reversed"})
REVERSAL_ENTRY_TYPES: frozenset[str] = frozenset(
    {
        "provider_payment",
        "payment",
        "payment_allocation",
        "credit_source",
        "credit_entry",
        "advance_settlement",
        "inter_silo_settlement",
        "expense_bill",
    }
)


def _new_uuid() -> str:
    return str(uuid.uuid4())


def _require_iso_currency(currency: str) -> str:
    code = currency.strip().upper()
    if len(code) != 3 or not code.isalpha():
        raise ValueError("currency must be a 3-letter ISO 4217 code")
    return code


def _require_non_empty_str(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must be non-empty")
    return cleaned


def _require_positive_decimal(value: Decimal, field_name: str) -> None:
    if not isinstance(value, Decimal) or value <= _ZERO:
        raise ValueError(f"{field_name} must be a positive Decimal")


def _require_non_negative_decimal(value: Decimal, field_name: str) -> None:
    if not isinstance(value, Decimal) or value < _ZERO:
        raise ValueError(f"{field_name} must be a non-negative Decimal")


def _require_aware_datetime(value: datetime, field_name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")


@dataclass(frozen=True, slots=True)
class FinancialRelationshipKey:
    """Immutable, hashable identity key isolating a financial relationship across silos and payers."""

    organization_id: int
    building_id: int
    apartment_id: int
    payer_responsibility: str
    payer_role: str
    silo: str
    beneficiary_type: str
    beneficiary_id: int
    currency: str = "EUR"
    lease_id: int | None = None
    lease_payer_id: int | None = None
    unit_owner_id: int | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.organization_id, "organization_id")
        _require_positive_int(self.building_id, "building_id")
        _require_positive_int(self.apartment_id, "apartment_id")
        _require_positive_int(self.beneficiary_id, "beneficiary_id")
        if self.payer_responsibility not in PAYER_RESPONSIBILITIES:
            raise ValueError(
                f"unsupported payer_responsibility {self.payer_responsibility!r}; "
                f"expected one of {sorted(PAYER_RESPONSIBILITIES)}"
            )
        payer_role = self.payer_role.strip()
        if not payer_role:
            raise ValueError("payer_role must be non-empty")
        object.__setattr__(self, "payer_role", payer_role)
        if self.silo not in FINANCIAL_SILOS:
            raise ValueError(
                f"unsupported silo {self.silo!r}; expected one of {sorted(FINANCIAL_SILOS)}"
            )
        if self.beneficiary_type not in BENEFICIARY_TYPES:
            raise ValueError(
                f"unsupported beneficiary_type {self.beneficiary_type!r}; "
                f"expected one of {sorted(BENEFICIARY_TYPES)}"
            )
        if self.beneficiary_type == "building" and self.beneficiary_id != self.building_id:
            raise ValueError("building beneficiary_id must match building_id")
        currency = self.currency.strip().upper()
        if len(currency) != 3 or not currency.isalpha():
            raise ValueError("currency must be a 3-letter ISO 4217 code")
        object.__setattr__(self, "currency", currency)
        building_receivable = self.silo == "building" and self.beneficiary_type == "building"
        if self.payer_responsibility == "tenant":
            apartment_obligor = building_receivable and self.lease_id is None and self.lease_payer_id is None
            if not apartment_obligor:
                if self.lease_id is None or self.lease_payer_id is None:
                    raise ValueError("tenant relationship requires lease_id and lease_payer_id")
                _require_positive_int(self.lease_id, "lease_id")
                _require_positive_int(self.lease_payer_id, "lease_payer_id")
            if self.unit_owner_id is not None:
                raise ValueError("tenant relationship must not set unit_owner_id")
        else:
            if self.unit_owner_id is not None:
                _require_positive_int(self.unit_owner_id, "unit_owner_id")
            elif not building_receivable:
                raise ValueError("owner relationship requires unit_owner_id")
            if self.lease_id is not None or self.lease_payer_id is not None:
                raise ValueError("owner relationship must not set lease_id or lease_payer_id")


@dataclass(frozen=True, slots=True)
class ActualPayerRef:
    """Distinct party who actually made a payment (no IAM account required)."""

    display_name: str
    party_kind: str = "obligor"
    user_id: int | None = None
    lease_payer_id: int | None = None
    unit_owner_id: int | None = None
    reference: str | None = None

    def __post_init__(self) -> None:
        display_name = self.display_name.strip()
        if not display_name:
            raise ValueError("display_name must be non-empty")
        object.__setattr__(self, "display_name", display_name)
        if self.party_kind not in ACTUAL_PAYER_KINDS:
            raise ValueError(
                f"unsupported party_kind {self.party_kind!r}; "
                f"expected one of {sorted(ACTUAL_PAYER_KINDS)}"
            )
        if self.user_id is not None:
            _require_positive_int(self.user_id, "user_id")
        if self.lease_payer_id is not None:
            _require_positive_int(self.lease_payer_id, "lease_payer_id")
        if self.unit_owner_id is not None:
            _require_positive_int(self.unit_owner_id, "unit_owner_id")


@dataclass(frozen=True, slots=True)
class CommonChargeStatementRecord:
    """Single monthly common-charge statement instance per (building_id, year, month)."""

    organization_id: int
    building_id: int
    year: int
    month: int
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    status: str = "draft"
    total_amount: Decimal = _ZERO
    currency: str = "EUR"
    issued_at: datetime | None = None
    due_date: date | None = None
    notes: str | None = None
    revision_number: int = 1
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.revision_number, "revision_number")


@dataclass(frozen=True, slots=True)
class CommonChargeAssessmentRecord:
    """Single consolidated common-charge assessment for a period per payer (tenant split or unit owner)."""

    organization_id: int
    statement_id: int
    apartment_id: int
    amount_due: Decimal
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    lease_id: int | None = None
    lease_payer_id: int | None = None
    unit_owner_id: int | None = None
    payer_responsibility: str = "tenant"
    currency: str = "EUR"
    amount_paid: Decimal = _ZERO
    status: str = "unpaid"
    due_date: date | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @property
    def balance_due(self) -> Decimal:
        """Remaining unpaid balance for this assessment."""
        return self.amount_due - self.amount_paid


@dataclass(frozen=True, slots=True)
class ExpenseBillRecord:
    """Building or unit expense bill collected via monthly common charges or standalone receivables."""

    organization_id: int
    building_id: int
    title: str
    billing_year: int
    billing_month: int
    amount_base: Decimal
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    apartment_id: int | None = None
    common_charge_statement_id: int | None = None
    allocation_profile_id: int | None = None
    category: str = "general"
    payer_responsibility: str = "tenant"
    include_in_monthly_sheet: bool | None = None
    track_settlement: bool | None = None
    bill_date: date | None = None
    due_date: date | None = None
    reminder_start_date: date | None = None
    provider_name: str | None = None
    provider_paid_date: date | None = None
    receipt_document_path: str | None = None
    currency_original: str = "EUR"
    amount_original: Decimal | None = None
    exchange_rate_to_base: Decimal = _ONE
    base_currency: str = "EUR"
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    contract_number: str | None = None
    payment_reference_code: str | None = None
    ingestion_source: str = "manual"
    verification_status: str = "verified"
    lease_id: int | None = None
    entry_direction: str = "charge"
    origin_type: str = "manual"
    manual_override: bool = False
    manual_amounts: dict[str, str] | None = None
    collection_mode: str = "common_charges"
    status: str = "draft"
    issued_at: datetime | None = None
    silo: str = "building"
    beneficiary_type: str = "building"
    beneficiary_unit_owner_id: int | None = None

    def __post_init__(self) -> None:
        if self.collection_mode not in COLLECTION_MODES:
            raise ValueError(
                f"unsupported collection_mode {self.collection_mode!r}; "
                f"expected one of {sorted(COLLECTION_MODES)}"
            )
        if self.include_in_monthly_sheet is None and self.track_settlement is None:
            object.__setattr__(
                self, "include_in_monthly_sheet", self.collection_mode == "common_charges"
            )
            object.__setattr__(self, "track_settlement", self.collection_mode == "standalone")
        else:
            inc = self.include_in_monthly_sheet
            trk = self.track_settlement
            if inc is None:
                inc = not bool(trk) if trk else (self.collection_mode == "common_charges")
                object.__setattr__(self, "include_in_monthly_sheet", inc)
            if trk is None:
                trk = True if inc is False else (self.collection_mode == "standalone")
                object.__setattr__(self, "track_settlement", trk)
            if self.collection_mode == "common_charges" and inc is False and trk is True:
                object.__setattr__(self, "collection_mode", "standalone")

        if self.status not in EXPENSE_BILL_STATUSES:
            raise ValueError(
                f"unsupported status {self.status!r}; expected one of {sorted(EXPENSE_BILL_STATUSES)}"
            )
        if self.silo not in EXPENSE_BILL_SILOS:
            raise ValueError(
                f"unsupported silo {self.silo!r}; expected one of {sorted(EXPENSE_BILL_SILOS)}"
            )
        if self.beneficiary_type not in BENEFICIARY_TYPES:
            raise ValueError(
                f"unsupported beneficiary_type {self.beneficiary_type!r}; "
                f"expected one of {sorted(BENEFICIARY_TYPES)}"
            )
        if self.entry_direction not in EXPENSE_ENTRY_DIRECTIONS:
            raise ValueError(
                f"unsupported entry_direction {self.entry_direction!r}; "
                f"expected one of {sorted(EXPENSE_ENTRY_DIRECTIONS)}"
            )
        if self.origin_type not in EXPENSE_BILL_ORIGIN_TYPES:
            raise ValueError(
                f"unsupported origin_type {self.origin_type!r}; "
                f"expected one of {sorted(EXPENSE_BILL_ORIGIN_TYPES)}"
            )
        if self.issued_at is not None:
            _require_aware_datetime(self.issued_at, "issued_at")
        if self.beneficiary_type == "building":
            if self.beneficiary_unit_owner_id is not None or self.silo != "building":
                raise ValueError(
                    "building beneficiary requires silo='building' and beneficiary_unit_owner_id=None"
                )
        else:
            if self.beneficiary_unit_owner_id is None or self.silo != "ownership":
                raise ValueError(
                    "unit_owner beneficiary requires silo='ownership' and beneficiary_unit_owner_id"
                )
            _require_positive_int(self.beneficiary_unit_owner_id, "beneficiary_unit_owner_id")
        if self.silo == "ownership" and self.collection_mode != "standalone":
            raise ValueError("ownership silo expense bill requires collection_mode='standalone'")
        if self.collection_mode == "standalone" and self.common_charge_statement_id is not None:
            raise ValueError("standalone expense bill must not link common_charge_statement_id")


@dataclass(frozen=True, slots=True)
class ExpenseAllocationRecord:
    """Per-obligor split of an ExpenseBill (monthly cost-breakdown line or standalone receivable)."""

    organization_id: int
    expense_bill_id: int
    apartment_id: int
    amount_due: Decimal
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    building_id: int | None = None
    lease_id: int | None = None
    lease_payer_id: int | None = None
    unit_owner_id: int | None = None
    payer_responsibility: str = "tenant"
    payer_name: str = ""
    share_pct: Decimal = _HUNDRED
    currency: str = "EUR"
    amount_paid: Decimal = _ZERO
    status: str = "unpaid"
    due_date: date | None = None
    notes: str | None = None
    collection_mode: str = "standalone"
    beneficiary_type: str = "building"
    beneficiary_unit_owner_id: int | None = None
    common_charge_assessment_id: int | None = None
    category_key: str | None = None
    statement_revision: int | None = None
    meter_reading_snapshot_id: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.collection_mode not in COLLECTION_MODES:
            raise ValueError(
                f"unsupported collection_mode {self.collection_mode!r}; "
                f"expected one of {sorted(COLLECTION_MODES)}"
            )
        if self.payer_responsibility not in PAYER_RESPONSIBILITIES:
            raise ValueError(
                f"unsupported payer_responsibility {self.payer_responsibility!r}; "
                f"expected one of {sorted(PAYER_RESPONSIBILITIES)}"
            )
        if self.beneficiary_type not in BENEFICIARY_TYPES:
            raise ValueError(
                f"unsupported beneficiary_type {self.beneficiary_type!r}; "
                f"expected one of {sorted(BENEFICIARY_TYPES)}"
            )
        if self.beneficiary_type == "building" and self.beneficiary_unit_owner_id is not None:
            raise ValueError("building beneficiary must not set beneficiary_unit_owner_id")
        if self.beneficiary_type == "unit_owner":
            if self.beneficiary_unit_owner_id is None:
                raise ValueError("unit_owner beneficiary requires beneficiary_unit_owner_id")
            _require_positive_int(self.beneficiary_unit_owner_id, "beneficiary_unit_owner_id")
        if self.collection_mode == "standalone" and self.common_charge_assessment_id is not None:
            raise ValueError(
                "standalone expense allocation must not link common_charge_assessment_id"
            )
        if self.collection_mode == "common_charges" and (
            self.amount_paid != _ZERO or self.status != "unpaid"
        ):
            raise ValueError(
                "common_charges cost-breakdown allocation cannot carry direct payments"
            )
        if self.lease_payer_id is not None and self.unit_owner_id is not None:
            raise ValueError("expense allocation cannot set both lease_payer_id and unit_owner_id")
        if self.payer_responsibility == "tenant" and self.unit_owner_id is not None:
            raise ValueError("tenant expense allocation must not set unit_owner_id")
        if self.payer_responsibility == "owner" and self.lease_payer_id is not None:
            raise ValueError("owner expense allocation must not set lease_payer_id")
        for fname in (
            "building_id",
            "common_charge_assessment_id",
            "meter_reading_snapshot_id",
        ):
            val = getattr(self, fname)
            if val is not None:
                _require_positive_int(val, fname)

    @property
    def is_receivable(self) -> bool:
        """Whether this allocation is an independently collectible standalone receivable."""
        return self.collection_mode == "standalone"

    @property
    def balance_due(self) -> Decimal:
        """Remaining unpaid balance for this expense allocation."""
        return self.amount_due - self.amount_paid


@dataclass(frozen=True, slots=True)
class PaymentRecord:
    """Incoming payment from a tenant/co-tenant, third-party payer, or unit co-owner."""

    organization_id: int
    building_id: int
    apartment_id: int
    payment_date: date
    amount_base: Decimal
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    payment_domain: str = "common_charges"
    idempotency_operation: str = "create"
    idempotency_key: str | None = None
    lease_id: int | None = None
    lease_payer_id: int | None = None
    unit_owner_id: int | None = None
    payer_type: str = "tenant"
    payment_method: str = "bank_transfer"
    currency_original: str = "EUR"
    amount_original: Decimal | None = None
    exchange_rate_to_base: Decimal = _ONE
    base_currency: str = "EUR"
    withholding_tax_amount: Decimal = _ZERO
    verification_status: str = "verified"
    receipt_document_path: str | None = None
    receipt_file_metadata_flag: str | None = None
    reference_code: str | None = None
    actual_payer: ActualPayerRef | None = None
    recorded_by_user_id: int | None = None
    beneficiary_type: str = "building"
    beneficiary_unit_owner_id: int | None = None
    reverses_payment_id: int | None = None
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.beneficiary_type not in BENEFICIARY_TYPES:
            raise ValueError(
                f"unsupported beneficiary_type {self.beneficiary_type!r}; "
                f"expected one of {sorted(BENEFICIARY_TYPES)}"
            )
        if self.beneficiary_type == "building" and self.beneficiary_unit_owner_id is not None:
            raise ValueError("building beneficiary must not set beneficiary_unit_owner_id")
        if self.beneficiary_type == "unit_owner":
            if self.beneficiary_unit_owner_id is None:
                raise ValueError("unit_owner beneficiary requires beneficiary_unit_owner_id")
            _require_positive_int(self.beneficiary_unit_owner_id, "beneficiary_unit_owner_id")
        if self.reverses_payment_id is not None:
            _require_positive_int(self.reverses_payment_id, "reverses_payment_id")


@dataclass(frozen=True, slots=True)
class PaymentAllocationRecord:
    """Allocation of a payment toward a period common-charge assessment, specific_bill, rent, or advance."""

    organization_id: int
    payment_id: int
    allocated_amount: Decimal
    target_type: str = "common_charge_assessment"
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    payment_domain: str = "common_charges"
    common_charge_assessment_id: int | None = None
    expense_bill_id: int | None = None
    expense_allocation_id: int | None = None
    advance_commitment_id: int | None = None
    lease_payer_id: int | None = None
    rent_charge_payer_id: int | None = None
    unit_owner_id: int | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    notes: str | None = None
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ProviderPaymentRecord:
    """Actual payment made to a utility/service provider, separate from tenant collections."""

    organization_id: int
    building_id: int
    expense_bill_id: int
    payment_date: date
    amount: Decimal
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    currency: str = "EUR"
    funding_source: str = "building_bank"
    payment_method: str = "bank_transfer"
    payer_name: str | None = None
    paid_by_user_id: int | None = None
    recorded_by_user_id: int | None = None
    reference_code: str | None = None
    idempotency_key: str | None = None
    reverses_id: int | None = None
    receipt_document_path: str | None = None
    notes: str | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.organization_id, "organization_id")
        _require_positive_int(self.building_id, "building_id")
        _require_positive_int(self.expense_bill_id, "expense_bill_id")
        _require_positive_decimal(self.amount, "amount")
        object.__setattr__(self, "currency", _require_iso_currency(self.currency))
        object.__setattr__(
            self, "payment_method", _require_non_empty_str(self.payment_method, "payment_method")
        )
        if self.funding_source not in PROVIDER_FUNDING_SOURCES:
            raise ValueError(
                f"unsupported funding_source {self.funding_source!r}; "
                f"expected one of {sorted(PROVIDER_FUNDING_SOURCES)}"
            )
        if self.idempotency_key is not None:
            object.__setattr__(
                self,
                "idempotency_key",
                _require_non_empty_str(self.idempotency_key, "idempotency_key"),
            )
        if self.paid_by_user_id is not None:
            _require_positive_int(self.paid_by_user_id, "paid_by_user_id")
        if self.recorded_by_user_id is not None:
            _require_positive_int(self.recorded_by_user_id, "recorded_by_user_id")
        if self.reverses_id is not None:
            _require_positive_int(self.reverses_id, "reverses_id")


@dataclass(frozen=True, slots=True)
class ReceivableTargetRef:
    """Stable reference to an issued receivable target across payment/credit allocations."""

    target_type: str
    target_id: int
    target_uuid: str
    currency: str = "EUR"
    relationship: FinancialRelationshipKey | None = None
    due_date: date | None = None

    def __post_init__(self) -> None:
        if self.target_type not in RECEIVABLE_TARGET_TYPES:
            raise ValueError(
                f"unsupported target_type {self.target_type!r}; "
                f"expected one of {sorted(RECEIVABLE_TARGET_TYPES)}"
            )
        _require_positive_int(self.target_id, "target_id")
        object.__setattr__(self, "target_uuid", _require_non_empty_str(self.target_uuid, "target_uuid"))
        currency = _require_iso_currency(self.currency)
        object.__setattr__(self, "currency", currency)
        if self.relationship is not None and self.relationship.currency != currency:
            raise ValueError("currency must match relationship.currency")


@dataclass(frozen=True, slots=True)
class CreditSourceRecord:
    """Immutable credit source tied to one financial relationship and currency."""

    organization_id: int
    relationship: FinancialRelationshipKey
    source_type: str
    original_amount: Decimal
    effective_date: date
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    currency: str = "EUR"
    payment_id: int | None = None
    expense_bill_id: int | None = None
    advance_settlement_id: int | None = None
    reverses_source_id: int | None = None
    recorded_by_user_id: int | None = None
    is_restricted: bool = False
    idempotency_key: str | None = None
    notes: str | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.organization_id, "organization_id")
        if self.relationship.organization_id != self.organization_id:
            raise ValueError("relationship.organization_id must match organization_id")
        if self.source_type not in CREDIT_SOURCE_TYPES:
            raise ValueError(
                f"unsupported source_type {self.source_type!r}; "
                f"expected one of {sorted(CREDIT_SOURCE_TYPES)}"
            )
        if self.advance_settlement_id is not None and self.source_type != "advance_settlement":
            raise ValueError("advance_settlement_id requires source_type='advance_settlement'")
        _require_positive_decimal(self.original_amount, "original_amount")
        currency = _require_iso_currency(self.currency)
        object.__setattr__(self, "currency", currency)
        if self.relationship.currency != currency:
            raise ValueError("currency must match relationship.currency")
        for fname in (
            "payment_id",
            "expense_bill_id",
            "advance_settlement_id",
            "reverses_source_id",
            "recorded_by_user_id",
        ):
            val = getattr(self, fname)
            if val is not None:
                _require_positive_int(val, fname)


@dataclass(frozen=True, slots=True)
class CreditEntryRecord:
    """Immutable credit consumption, refund, or reversal against a CreditSourceRecord."""

    organization_id: int
    credit_source_id: int
    entry_type: str
    amount: Decimal
    effective_date: date
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    currency: str = "EUR"
    target: ReceivableTargetRef | None = None
    reverses_entry_id: int | None = None
    counterpart_ref: str | None = None
    recorded_by_user_id: int | None = None
    idempotency_key: str | None = None
    notes: str | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.organization_id, "organization_id")
        _require_positive_int(self.credit_source_id, "credit_source_id")
        if self.entry_type not in CREDIT_ENTRY_TYPES:
            raise ValueError(
                f"unsupported entry_type {self.entry_type!r}; "
                f"expected one of {sorted(CREDIT_ENTRY_TYPES)}"
            )
        _require_positive_decimal(self.amount, "amount")
        currency = _require_iso_currency(self.currency)
        object.__setattr__(self, "currency", currency)
        if self.entry_type == "application":
            if self.target is None:
                raise ValueError("application credit entry requires target")
            if self.target.currency != currency:
                raise ValueError("target.currency must match currency")
        if self.entry_type == "reversal" and self.reverses_entry_id is None:
            raise ValueError("reversal credit entry requires reverses_entry_id")
        if self.reverses_entry_id is not None:
            _require_positive_int(self.reverses_entry_id, "reverses_entry_id")
        if self.recorded_by_user_id is not None:
            _require_positive_int(self.recorded_by_user_id, "recorded_by_user_id")


@dataclass(frozen=True, slots=True)
class InterSiloSettlementRecord:
    """Paired compensating clearing record between BUILDING_SILO and OWNERSHIP_SILO."""

    organization_id: int
    building_id: int
    apartment_id: int
    payer_responsibility: str
    from_silo: str
    to_silo: str
    from_beneficiary_type: str
    to_beneficiary_type: str
    credit_entry_id: int
    amount: Decimal
    effective_date: date
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    counterpart_group_uuid: str = field(default_factory=_new_uuid)
    lease_id: int | None = None
    lease_payer_id: int | None = None
    unit_owner_id: int | None = None
    from_beneficiary_unit_owner_id: int | None = None
    to_beneficiary_unit_owner_id: int | None = None
    currency: str = "EUR"
    cash_status: str = "pending"
    cash_settled_at: datetime | None = None
    cash_settlement_reference: str | None = None
    cash_settled_by_user_id: int | None = None
    reverses_settlement_id: int | None = None
    recorded_by_user_id: int | None = None
    idempotency_key: str | None = None
    notes: str | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.organization_id, "organization_id")
        _require_positive_int(self.building_id, "building_id")
        _require_positive_int(self.apartment_id, "apartment_id")
        _require_positive_int(self.credit_entry_id, "credit_entry_id")
        _require_positive_decimal(self.amount, "amount")
        object.__setattr__(self, "currency", _require_iso_currency(self.currency))
        if self.from_silo not in EXPENSE_BILL_SILOS or self.to_silo not in EXPENSE_BILL_SILOS:
            raise ValueError("inter-silo settlement silos must be 'building' or 'ownership'")
        if self.from_silo == self.to_silo:
            raise ValueError("from_silo and to_silo must be distinct")
        if self.payer_responsibility not in PAYER_RESPONSIBILITIES:
            raise ValueError("payer_responsibility must be 'tenant' or 'owner'")
        if self.cash_status not in INTER_SILO_CASH_STATUSES:
            raise ValueError(
                f"unsupported cash_status {self.cash_status!r}; "
                f"expected one of {sorted(INTER_SILO_CASH_STATUSES)}"
            )
        if self.cash_status == "settled":
            if self.cash_settled_at is None:
                raise ValueError("settled inter-silo settlement requires cash_settled_at")
            _require_aware_datetime(self.cash_settled_at, "cash_settled_at")
        elif self.cash_settled_at is not None:
            raise ValueError("cash_settled_at is allowed only when cash_status='settled'")


@dataclass(frozen=True, slots=True)
class AdvanceRequestRecord:
    """Earmarked advance collection request for a specific purpose prior to actual purchase."""

    organization_id: int
    building_id: int
    title: str
    total_requested: Decimal
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    purpose_type: str = "oil_purchase"
    payer_responsibility: str = "tenant"
    currency: str = "EUR"
    status: str = "draft"
    allocation_profile_id: int | None = None
    issued_at: datetime | None = None
    due_date: date | None = None
    expense_bill_id: int | None = None
    oil_purchase_id: int | None = None
    settled_at: datetime | None = None
    cancelled_at: datetime | None = None
    created_by_user_id: int | None = None
    idempotency_key: str | None = None
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.organization_id, "organization_id")
        _require_positive_int(self.building_id, "building_id")
        object.__setattr__(self, "title", _require_non_empty_str(self.title, "title"))
        _require_positive_decimal(self.total_requested, "total_requested")
        object.__setattr__(self, "currency", _require_iso_currency(self.currency))
        if self.purpose_type not in ADVANCE_PURPOSE_TYPES:
            raise ValueError(
                f"unsupported purpose_type {self.purpose_type!r}; "
                f"expected one of {sorted(ADVANCE_PURPOSE_TYPES)}"
            )
        if self.payer_responsibility not in EXPENSE_PAYER_RESPONSIBILITIES:
            raise ValueError(
                f"unsupported payer_responsibility {self.payer_responsibility!r}; "
                f"expected one of {sorted(EXPENSE_PAYER_RESPONSIBILITIES)}"
            )
        if self.status not in ADVANCE_REQUEST_STATUSES:
            raise ValueError(
                f"unsupported status {self.status!r}; "
                f"expected one of {sorted(ADVANCE_REQUEST_STATUSES)}"
            )
        for dt_field in ("issued_at", "settled_at", "cancelled_at"):
            dt_val = getattr(self, dt_field)
            if dt_val is not None:
                _require_aware_datetime(dt_val, dt_field)
        for fname in (
            "allocation_profile_id",
            "expense_bill_id",
            "oil_purchase_id",
            "created_by_user_id",
        ):
            val = getattr(self, fname)
            if val is not None:
                _require_positive_int(val, fname)


@dataclass(frozen=True, slots=True)
class AdvanceSettlementRecord:
    """Single immutable settlement linking an AdvanceRequest to one actual purchase."""

    organization_id: int
    building_id: int
    advance_request_id: int
    actual_total_amount: Decimal
    settled_at: datetime
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    expense_bill_id: int | None = None
    oil_purchase_id: int | None = None
    collected_total_amount: Decimal = _ZERO
    currency: str = "EUR"
    recorded_by_user_id: int | None = None
    idempotency_key: str | None = None
    notes: str | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.organization_id, "organization_id")
        _require_positive_int(self.building_id, "building_id")
        _require_positive_int(self.advance_request_id, "advance_request_id")
        if self.expense_bill_id is None and self.oil_purchase_id is None:
            raise ValueError("advance settlement requires expense_bill_id or oil_purchase_id")
        _require_positive_decimal(self.actual_total_amount, "actual_total_amount")
        _require_non_negative_decimal(self.collected_total_amount, "collected_total_amount")
        object.__setattr__(self, "currency", _require_iso_currency(self.currency))
        _require_aware_datetime(self.settled_at, "settled_at")
        for fname in ("expense_bill_id", "oil_purchase_id", "recorded_by_user_id"):
            val = getattr(self, fname)
            if val is not None:
                _require_positive_int(val, fname)


@dataclass(frozen=True, slots=True)
class AdvanceCommitmentRecord:
    """Per-relationship earmarked advance commitment and settlement delta."""

    organization_id: int
    advance_request_id: int
    relationship: FinancialRelationshipKey
    requested_amount: Decimal
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    collected_amount: Decimal = _ZERO
    actual_share_amount: Decimal | None = None
    currency: str = "EUR"
    settled_credit_source_id: int | None = None
    settled_expense_allocation_id: int | None = None
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.organization_id, "organization_id")
        _require_positive_int(self.advance_request_id, "advance_request_id")
        if self.relationship.organization_id != self.organization_id:
            raise ValueError("relationship.organization_id must match organization_id")
        _require_non_negative_decimal(self.requested_amount, "requested_amount")
        _require_non_negative_decimal(self.collected_amount, "collected_amount")
        if self.actual_share_amount is not None:
            _require_non_negative_decimal(self.actual_share_amount, "actual_share_amount")
        currency = _require_iso_currency(self.currency)
        object.__setattr__(self, "currency", currency)
        if self.relationship.currency != currency:
            raise ValueError("currency must match relationship.currency")
        if (
            self.settled_credit_source_id is not None
            and self.settled_expense_allocation_id is not None
        ):
            raise ValueError(
                "advance commitment cannot set both settled_credit_source_id and settled_expense_allocation_id"
            )
        if (
            self.settled_credit_source_id is not None
            or self.settled_expense_allocation_id is not None
        ) and self.actual_share_amount is None:
            raise ValueError("settled advance commitment requires actual_share_amount")
        for fname in ("settled_credit_source_id", "settled_expense_allocation_id"):
            val = getattr(self, fname)
            if val is not None:
                _require_positive_int(val, fname)

    @property
    def settlement_delta(self) -> Decimal | None:
        """Actual share minus collected amount (positive = owed, negative = free credit)."""
        if self.actual_share_amount is None:
            return None
        return self.actual_share_amount - self.collected_amount


@dataclass(frozen=True, slots=True)
class ReversalEntryRecord:
    """Immutable reversal or paired compensating entry referencing an original financial record."""

    organization_id: int
    original_entity_type: str
    original_entity_id: int
    original_entity_uuid: str
    amount: Decimal
    reason: str
    effective_at: datetime
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    currency: str = "EUR"
    relationship: FinancialRelationshipKey | None = None
    counterpart_group_uuid: str | None = None
    recorded_by_user_id: int | None = None
    idempotency_key: str | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.organization_id, "organization_id")
        if self.original_entity_type not in REVERSAL_ENTRY_TYPES:
            raise ValueError(
                f"unsupported original_entity_type {self.original_entity_type!r}; "
                f"expected one of {sorted(REVERSAL_ENTRY_TYPES)}"
            )
        _require_positive_int(self.original_entity_id, "original_entity_id")
        object.__setattr__(
            self,
            "original_entity_uuid",
            _require_non_empty_str(self.original_entity_uuid, "original_entity_uuid"),
        )
        _require_positive_decimal(self.amount, "amount")
        object.__setattr__(self, "reason", _require_non_empty_str(self.reason, "reason"))
        _require_aware_datetime(self.effective_at, "effective_at")
        currency = _require_iso_currency(self.currency)
        object.__setattr__(self, "currency", currency)
        if self.relationship is not None and self.relationship.currency != currency:
            raise ValueError("currency must match relationship.currency")
        if self.recorded_by_user_id is not None:
            _require_positive_int(self.recorded_by_user_id, "recorded_by_user_id")
