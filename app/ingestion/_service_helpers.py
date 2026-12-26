"""Pure DTOs, exceptions, and validation/split helpers for ``IngestionService``.

Zero SQLAlchemy, FastAPI, Starlette, IAM, or repository imports.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.domain.building import COLLECTION_MODES
from app.domain.ingestion import (
    INGESTION_SCOPE_TYPES,
    INGESTION_SOURCE_TYPES,
    BillIngestionJobRecord,
    OcrQuotaStatus,
)
from app.domain.ledger import (
    BENEFICIARY_TYPES,
    EXPENSE_BILL_ORIGIN_TYPES,
    EXPENSE_BILL_SILOS,
    ExpenseBillRecord,
)
from app.engines import EngineValidationError, quantize_money, to_decimal, validate_expense_bill
from app.ingestion.file_guards import AllowedFileType
from app.ingestion.validators import normalize_rf_reference, validate_positive_amount
from app.plugins.ocr import OcrExtractionResult, OcrValidationWarning

_COUNTRY_CODE_RE = re.compile(r"^[A-Z]{2}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_ZERO = Decimal("0.00")


class IngestionServiceError(Exception):
    """Base application error for bill ingestion orchestration."""

    http_status: int = 400
    error_key: str = "errors.ingestion_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class IngestionValidationError(IngestionServiceError):
    """Raised when ingestion input parameters or split totals fail validation."""

    http_status: int = 422
    error_key: str = "errors.ingestion_validation_failed"


class IngestionNotFoundError(IngestionServiceError):
    """Raised when an ingestion job or target entity cannot be found in the Silo."""

    http_status: int = 404
    error_key: str = "errors.not_found"


class IngestionConflictError(IngestionServiceError):
    """Raised when an ingestion job state transition is invalid."""

    http_status: int = 409
    error_key: str = "errors.ingestion_conflict"


class IngestionDuplicateError(IngestionConflictError):
    """Raised when a file with the same SHA-256 already has an active job in this scope."""

    error_key: str = "errors.ingestion_duplicate_file"

    def __init__(
        self,
        message: str,
        *,
        existing_job: BillIngestionJobRecord,
    ) -> None:
        super().__init__(message)
        self.existing_job = existing_job


@dataclass(frozen=True, slots=True)
class IngestionUploadResult:
    """Outcome of staging upload, 2-tier extraction, and quota evaluation."""

    job: BillIngestionJobRecord
    extraction: OcrExtractionResult
    quota_status: OcrQuotaStatus
    cleaned_expired_count: int = 0


@dataclass(frozen=True, slots=True)
class ConfirmBillLine:
    """Single expense bill specification inside a 1-to-1 or 1-to-N Split confirmation."""

    title: str
    amount_base: Decimal | int | str | float
    billing_year: int
    billing_month: int
    payer_responsibility: str = "tenant"
    collection_mode: str | None = None
    silo: str | None = None
    origin_type: str = "manual"
    beneficiary_type: str = "building"
    beneficiary_unit_owner_id: int | None = None
    apartment_id: int | None = None
    allocation_profile_id: int | None = None
    bill_date: date | None = None
    due_date: date | None = None
    reminder_start_date: date | None = None
    provider_name: str | None = None
    provider_paid_date: date | None = None
    contract_number: str | None = None
    payment_reference_code: str | None = None
    currency_original: str | None = None
    amount_original: Decimal | int | str | float | None = None
    exchange_rate_to_base: Decimal | int | str | float = Decimal("1.0000")
    base_currency: str | None = None
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class PreparedConfirmLine:
    """Validated and normalized line ready for ``ExpenseBillRecord`` creation."""

    title: str
    amount_base: Decimal
    billing_year: int
    billing_month: int
    payer_responsibility: str
    collection_mode: str
    silo: str
    origin_type: str
    beneficiary_type: str
    beneficiary_unit_owner_id: int | None
    apartment_id: int | None
    allocation_profile_id: int | None
    bill_date: date | None
    due_date: date | None
    reminder_start_date: date | None
    provider_name: str | None
    provider_paid_date: date | None
    contract_number: str | None
    payment_reference_code: str | None
    currency_original: str
    amount_original: Decimal | None
    exchange_rate_to_base: Decimal
    base_currency: str
    notes: str | None


@dataclass(frozen=True, slots=True)
class ConfirmIngestionResult:
    """Outcome of confirming a ``pending_review`` job into 1 or N ``ExpenseBill`` records."""

    job: BillIngestionJobRecord
    created_bills: tuple[ExpenseBillRecord, ...]
    total_amount: Decimal
    is_split: bool
    receipt_document_path: str | None = None


@dataclass(frozen=True, slots=True)
class DiscardIngestionResult:
    """Outcome of discarding a ``pending_review`` job and purging its staging file."""

    job: BillIngestionJobRecord
    file_deleted: bool


def default_ingestion_data_dir() -> Path:
    """Resolve the persistent data directory (``KOINOHRISTA_DATA_DIR`` or project root)."""
    project_root = Path(__file__).resolve().parent.parent.parent
    raw = (os.getenv("KOINOHRISTA_DATA_DIR") or "").strip()
    return Path(raw) if raw else project_root


def utc_now() -> datetime:
    """Return current UTC timestamp."""
    return datetime.now(timezone.utc)


def normalize_country_code(country_code: str) -> str:
    """Validate and normalize a 2-letter ISO country code."""
    cleaned = country_code.strip().upper()
    if not _COUNTRY_CODE_RE.match(cleaned):
        raise IngestionValidationError(f"Invalid 2-letter ISO country code: {country_code!r}")
    return cleaned


def validate_scope_and_source(scope_type: str, scope_id: int, source_type: str) -> None:
    """Validate ingestion scope type, positive scope_id, and source type."""
    if scope_type not in INGESTION_SCOPE_TYPES:
        raise IngestionValidationError(
            f"Unsupported scope_type {scope_type!r}; expected one of {INGESTION_SCOPE_TYPES}."
        )
    if isinstance(scope_id, bool) or not isinstance(scope_id, int) or scope_id <= 0:
        raise IngestionValidationError("scope_id must be a positive integer.")
    if source_type not in INGESTION_SOURCE_TYPES:
        raise IngestionValidationError(
            f"Unsupported source_type {source_type!r}; expected one of {INGESTION_SOURCE_TYPES}."
        )


def resolve_under(base_dir: Path, relative_path: str) -> Path:
    """Resolve a relative POSIX path strictly inside ``base_dir`` (path-traversal guard)."""
    cleaned = relative_path.replace("\\", "/").lstrip("/")
    if not cleaned:
        raise IngestionServiceError("Storage path cannot be empty.")
    base_resolved = base_dir.resolve()
    candidate = (base_resolved / cleaned).resolve()
    if not candidate.is_relative_to(base_resolved) or candidate == base_resolved:
        raise IngestionServiceError("Storage path escapes the allowed directory.")
    return candidate


def append_warning(
    result: OcrExtractionResult,
    warning: OcrValidationWarning,
) -> OcrExtractionResult:
    """Append a warning to ``OcrExtractionResult`` if its code is not already present."""
    existing_codes = {w.code for w in result.validation_warnings}
    if warning.code in existing_codes:
        return result
    return result.model_copy(
        update={
            "validation_warnings": (*result.validation_warnings, warning),
            "needs_manual_review": True,
        }
    )


def _clean_optional_str(value: str | None, *, max_len: int, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise IngestionValidationError(f"{field_name} must be a string.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_len:
        raise IngestionValidationError(f"{field_name} cannot exceed {max_len} characters.")
    return cleaned


def _normalize_currency(value: str | None, *, default: str, field_name: str) -> str:
    if value is None or not str(value).strip():
        return default
    cleaned = str(value).strip().upper()
    if not _CURRENCY_RE.match(cleaned):
        raise IngestionValidationError(f"Invalid 3-letter ISO currency for {field_name}: {value!r}")
    return cleaned


def parse_strict_positive_money(
    value: Decimal | int | str | float,
    *,
    field_name: str,
) -> Decimal:
    """Parse a strictly positive monetary amount with at most 2 decimal places."""
    dec, warnings = validate_positive_amount(value, field_name=field_name)
    if dec is None or warnings:
        msg = warnings[0].message if warnings else f"Invalid positive decimal for {field_name}."
        raise IngestionValidationError(msg)
    quantized = quantize_money(dec, decimals=2)
    if quantized != dec:
        raise IngestionValidationError(
            f"{field_name} cannot have more than 2 decimal places (got {dec})."
        )
    return quantized


def _resolve_default_bill_date(
    *,
    explicit_bill_date: date | None,
    due_date: date | None,
    billing_year: int,
    billing_month: int,
    reference_date: date,
) -> date | None:
    if explicit_bill_date is not None:
        return explicit_bill_date
    if (billing_year, billing_month) > (reference_date.year, reference_date.month):
        return None
    candidate = (
        reference_date
        if (billing_year, billing_month) == (reference_date.year, reference_date.month)
        else date(billing_year, billing_month, 1)
    )
    if due_date is not None and candidate > due_date:
        return due_date
    return candidate


def _normalize_payment_reference(raw_code: str | None) -> str | None:
    cleaned = _clean_optional_str(raw_code, max_len=64, field_name="payment_reference_code")
    if cleaned is None:
        return None
    if cleaned[:2].upper() == "RF":
        return normalize_rf_reference(cleaned)
    return cleaned


def _extract_payload_amount(payload: Mapping[str, Any]) -> Decimal | None:
    raw = payload.get("amount")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    dec, warnings = validate_positive_amount(raw, field_name="extracted_amount")
    if dec is None or warnings:
        return None
    return quantize_money(dec, decimals=2)


def prepare_confirm_lines(
    *,
    job: BillIngestionJobRecord,
    building_id: int,
    default_base_currency: str,
    lines: Sequence[ConfirmBillLine],
    total_amount: Decimal | int | str | float | None,
    reference_date: date,
) -> tuple[Decimal, list[PreparedConfirmLine]]:
    """Validate 1-to-1 / 1-to-N Split lines, exact Decimal sum, Silo & billing rules."""
    if not lines:
        raise IngestionValidationError("At least one bill line is required to confirm ingestion.")

    prepared: list[PreparedConfirmLine] = []
    line_sum = _ZERO

    for idx, line in enumerate(lines):
        prefix = f"lines[{idx}]"
        title = _clean_optional_str(line.title, max_len=200, field_name=f"{prefix}.title")
        if title is None:
            raise IngestionValidationError(f"{prefix}.title must not be empty.")

        amount_base = parse_strict_positive_money(
            line.amount_base,
            field_name=f"{prefix}.amount_base",
        )

        if not isinstance(line.billing_year, int) or isinstance(line.billing_year, bool) or not (1900 <= line.billing_year <= 2200):
            raise IngestionValidationError(f"{prefix}.billing_year must be an integer between 1900 and 2200.")
        if not isinstance(line.billing_month, int) or isinstance(line.billing_month, bool) or not (1 <= line.billing_month <= 12):
            raise IngestionValidationError(f"{prefix}.billing_month must be an integer between 1 and 12.")

        default_mode = "standalone" if job.scope_type == "apartment" else "common_charges"
        resolved_mode = default_mode if line.collection_mode is None else line.collection_mode.strip().lower()
        if resolved_mode not in COLLECTION_MODES:
            raise IngestionValidationError(
                f"{prefix}.collection_mode must be one of {sorted(COLLECTION_MODES)}."
            )

        resolved_origin = (line.origin_type or "manual").strip().lower()
        if resolved_origin not in EXPENSE_BILL_ORIGIN_TYPES:
            raise IngestionValidationError(
                f"{prefix}.origin_type must be one of {sorted(EXPENSE_BILL_ORIGIN_TYPES)}."
            )

        resolved_beneficiary_type = (line.beneficiary_type or "building").strip().lower()
        if resolved_beneficiary_type not in BENEFICIARY_TYPES:
            raise IngestionValidationError(
                f"{prefix}.beneficiary_type must be one of {sorted(BENEFICIARY_TYPES)}."
            )

        default_silo = "ownership" if resolved_beneficiary_type == "unit_owner" else "building"
        resolved_silo = default_silo if line.silo is None else line.silo.strip().lower()
        if resolved_silo not in EXPENSE_BILL_SILOS:
            raise IngestionValidationError(
                f"{prefix}.silo must be one of {sorted(EXPENSE_BILL_SILOS)}."
            )

        resolved_beneficiary_owner_id = line.beneficiary_unit_owner_id
        if resolved_beneficiary_type == "unit_owner":
            if (
                resolved_beneficiary_owner_id is None
                or isinstance(resolved_beneficiary_owner_id, bool)
                or not isinstance(resolved_beneficiary_owner_id, int)
                or resolved_beneficiary_owner_id <= 0
            ):
                raise IngestionValidationError(
                    f"{prefix}: beneficiary_type='unit_owner' requires a positive beneficiary_unit_owner_id."
                )
            if resolved_silo != "ownership":
                raise IngestionValidationError(
                    f"{prefix}: unit_owner beneficiary requires silo='ownership'."
                )
        else:
            if resolved_beneficiary_owner_id is not None:
                raise IngestionValidationError(
                    f"{prefix}: beneficiary_unit_owner_id must be empty when beneficiary_type='building'."
                )
            if resolved_silo != "building":
                raise IngestionValidationError(
                    f"{prefix}: building beneficiary requires silo='building'."
                )

        if job.scope_type == "apartment":
            if resolved_mode == "common_charges":
                raise IngestionValidationError(
                    f"{prefix}: apartment-scoped ingestion jobs cannot add lines to the building monthly sheet."
                )
            if line.apartment_id is not None and line.apartment_id != job.scope_id:
                raise IngestionValidationError(
                    f"{prefix}: apartment-scoped job cannot assign lines to a different apartment."
                )
            resolved_apt_id: int | None = job.scope_id
        else:
            resolved_apt_id = line.apartment_id
            if resolved_apt_id is not None and (
                isinstance(resolved_apt_id, bool)
                or not isinstance(resolved_apt_id, int)
                or resolved_apt_id <= 0
            ):
                raise IngestionValidationError(f"{prefix}.apartment_id must be a positive integer.")

        if line.allocation_profile_id is not None and (
            isinstance(line.allocation_profile_id, bool)
            or not isinstance(line.allocation_profile_id, int)
            or line.allocation_profile_id <= 0
        ):
            raise IngestionValidationError(
                f"{prefix}.allocation_profile_id must be a positive integer."
            )

        if resolved_apt_id is not None and line.allocation_profile_id is not None:
            raise IngestionValidationError(
                f"{prefix}: apartment_id and allocation_profile_id are mutually exclusive."
            )
        if resolved_mode == "common_charges" and resolved_apt_id is not None:
            raise IngestionValidationError(
                f"{prefix}: common_charges lines cannot target a single apartment_id."
            )
        if resolved_mode == "standalone" and resolved_apt_id is None and line.allocation_profile_id is None:
            raise IngestionValidationError(
                f"{prefix}: standalone lines require an apartment_id or allocation_profile_id."
            )

        base_curr = _normalize_currency(
            line.base_currency,
            default=default_base_currency,
            field_name=f"{prefix}.base_currency",
        )
        orig_curr = _normalize_currency(
            line.currency_original,
            default=base_curr,
            field_name=f"{prefix}.currency_original",
        )
        try:
            fx_rate = to_decimal(
                line.exchange_rate_to_base,
                field_name=f"{prefix}.exchange_rate_to_base",
            )
        except EngineValidationError as exc:
            raise IngestionValidationError(str(exc)) from exc
        if fx_rate <= Decimal("0"):
            raise IngestionValidationError(f"{prefix}.exchange_rate_to_base must be positive.")

        orig_amount: Decimal | None = None
        if line.amount_original is not None:
            orig_amount = parse_strict_positive_money(
                line.amount_original,
                field_name=f"{prefix}.amount_original",
            )

        resolved_bill_date = _resolve_default_bill_date(
            explicit_bill_date=line.bill_date,
            due_date=line.due_date,
            billing_year=line.billing_year,
            billing_month=line.billing_month,
            reference_date=reference_date,
        )
        payment_ref = _normalize_payment_reference(line.payment_reference_code)
        contract_no = _clean_optional_str(
            line.contract_number,
            max_len=64,
            field_name=f"{prefix}.contract_number",
        )
        provider_name = _clean_optional_str(
            line.provider_name,
            max_len=200,
            field_name=f"{prefix}.provider_name",
        )
        notes = _clean_optional_str(line.notes, max_len=2000, field_name=f"{prefix}.notes")

        candidate_record = ExpenseBillRecord(
            organization_id=job.organization_id,
            building_id=building_id,
            apartment_id=resolved_apt_id,
            allocation_profile_id=line.allocation_profile_id,
            title=title,
            payer_responsibility=line.payer_responsibility,
            collection_mode=resolved_mode,
            status="draft",
            silo=resolved_silo,
            origin_type=resolved_origin,
            beneficiary_type=resolved_beneficiary_type,
            beneficiary_unit_owner_id=resolved_beneficiary_owner_id,
            billing_year=line.billing_year,
            billing_month=line.billing_month,
            bill_date=resolved_bill_date,
            due_date=line.due_date,
            reminder_start_date=line.reminder_start_date,
            provider_name=provider_name,
            provider_paid_date=line.provider_paid_date,
            currency_original=orig_curr,
            amount_original=orig_amount,
            exchange_rate_to_base=fx_rate,
            base_currency=base_curr,
            amount_base=amount_base,
            notes=notes,
            contract_number=contract_no,
            payment_reference_code=payment_ref,
            ingestion_source=job.source_type,
            verification_status="verified",
        )
        try:
            validate_expense_bill(candidate_record, reference_date=reference_date)
        except EngineValidationError as exc:
            raise IngestionValidationError(f"{prefix}: {exc}") from exc

        line_sum += amount_base
        prepared.append(
            PreparedConfirmLine(
                title=title,
                amount_base=amount_base,
                billing_year=line.billing_year,
                billing_month=line.billing_month,
                payer_responsibility=line.payer_responsibility,
                collection_mode=resolved_mode,
                silo=resolved_silo,
                origin_type=resolved_origin,
                beneficiary_type=resolved_beneficiary_type,
                beneficiary_unit_owner_id=resolved_beneficiary_owner_id,
                apartment_id=resolved_apt_id,
                allocation_profile_id=line.allocation_profile_id,
                bill_date=resolved_bill_date,
                due_date=line.due_date,
                reminder_start_date=line.reminder_start_date,
                provider_name=provider_name,
                provider_paid_date=line.provider_paid_date,
                contract_number=contract_no,
                payment_reference_code=payment_ref,
                currency_original=orig_curr,
                amount_original=orig_amount,
                exchange_rate_to_base=fx_rate,
                base_currency=base_curr,
                notes=notes,
            )
        )

    if total_amount is not None:
        expected_total = parse_strict_positive_money(total_amount, field_name="total_amount")
    elif len(prepared) == 1:
        expected_total = prepared[0].amount_base
    else:
        extracted_total = _extract_payload_amount(job.extracted_payload_json)
        if extracted_total is None:
            raise IngestionValidationError(
                "total_amount is required when splitting a bill into multiple lines without an extracted total."
            )
        expected_total = extracted_total

    if line_sum != expected_total:
        raise IngestionValidationError(
            f"Split lines sum ({line_sum:.2f}) does not equal invoice total ({expected_total:.2f})."
        )

    return expected_total, prepared


def build_expense_bill_record(
    *,
    job: BillIngestionJobRecord,
    building_id: int,
    line: PreparedConfirmLine,
    common_charge_statement_id: int | None,
    receipt_document_path: str | None,
) -> ExpenseBillRecord:
    """Build an immutable draft ``ExpenseBillRecord`` from a validated ``PreparedConfirmLine``."""
    return ExpenseBillRecord(
        organization_id=job.organization_id,
        building_id=building_id,
        apartment_id=line.apartment_id,
        common_charge_statement_id=common_charge_statement_id,
        allocation_profile_id=line.allocation_profile_id,
        title=line.title,
        payer_responsibility=line.payer_responsibility,
        collection_mode=line.collection_mode,
        status="draft",
        silo=line.silo,
        origin_type=line.origin_type,
        beneficiary_type=line.beneficiary_type,
        beneficiary_unit_owner_id=line.beneficiary_unit_owner_id,
        billing_year=line.billing_year,
        billing_month=line.billing_month,
        bill_date=line.bill_date,
        due_date=line.due_date,
        reminder_start_date=line.reminder_start_date,
        provider_name=line.provider_name,
        provider_paid_date=line.provider_paid_date,
        receipt_document_path=receipt_document_path,
        currency_original=line.currency_original,
        amount_original=line.amount_original,
        exchange_rate_to_base=line.exchange_rate_to_base,
        base_currency=line.base_currency,
        amount_base=line.amount_base,
        notes=line.notes,
        contract_number=line.contract_number,
        payment_reference_code=line.payment_reference_code,
        ingestion_source=job.source_type,
        verification_status="verified",
    )
