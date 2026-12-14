"""Pluggable OCR / bill extraction contracts, strict Pydantic v2 DTOs, and exceptions.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.ingestion.file_guards import FileGuardResult

ParserTier = Literal["deterministic", "ai_ocr"]
WarningSeverity = Literal["info", "warning", "error"]

DEFAULT_TIER1_SUFFICIENCY_CONFIDENCE: float = 0.70

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_WHITESPACE_RE = re.compile(r"\s+")


class OcrError(Exception):
    """Base exception for OCR extraction and provider failures."""


class OcrProviderUnavailableError(OcrError):
    """Raised when an OCR provider is disabled, misconfigured, or unreachable."""


class OcrQuotaExceededError(OcrError):
    """Raised when the monthly AI OCR quota for a scope has been exhausted."""


class OcrExtractionFailedError(OcrError):
    """Raised when input parsing or provider response validation fails."""


def _clean_optional_str(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return value


def _parse_strict_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Monetary amount must be numeric, not boolean.")
    if isinstance(value, str):
        raw = value.strip().replace(" ", "")
        if not raw:
            return None
        if "," in raw and "." in raw:
            if raw.rfind(",") > raw.rfind("."):
                raw = raw.replace(".", "").replace(",", ".")
            else:
                raw = raw.replace(",", "")
        elif "," in raw:
            raw = raw.replace(",", ".")
        try:
            dec = Decimal(raw)
        except InvalidOperation as exc:
            raise ValueError(f"Invalid decimal amount: {value!r}") from exc
    elif isinstance(value, Decimal):
        dec = value
    elif isinstance(value, (int, float)):
        try:
            dec = Decimal(str(value))
        except InvalidOperation as exc:
            raise ValueError(f"Invalid decimal amount: {value!r}") from exc
    else:
        raise ValueError(f"Unsupported amount type: {type(value).__name__}")

    if not dec.is_finite():
        raise ValueError("Monetary amount must be finite.")
    return dec


def _parse_strict_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Date value cannot be boolean.")
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return None
        return date.fromisoformat(cleaned)
    raise ValueError(f"Unsupported date type: {type(value).__name__}")


def _reject_bool_int(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Integer field cannot be boolean.")
    return value


class OcrValidationWarning(BaseModel):
    """Structured validation warning emitted during bill extraction or validation."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    code: str = Field(..., min_length=1, max_length=64)
    severity: WarningSeverity = "warning"
    message: str = Field(..., min_length=1, max_length=500)
    field: str | None = Field(default=None, max_length=64)
    message_key: str | None = Field(default=None, max_length=128)
    details: dict[str, Any] = Field(default_factory=dict)


class ExtractedBillData(BaseModel):
    """Strict, immutable structured fields extracted from a utility or common-charge bill."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    title: str | None = Field(default=None, max_length=200)
    provider_name: str | None = Field(default=None, max_length=200)
    provider_code: str | None = Field(default=None, max_length=64)
    supply_category: str | None = Field(default=None, max_length=40)
    contract_number: str | None = Field(default=None, max_length=64)
    meter_number: str | None = Field(default=None, max_length=64)
    payment_reference_code: str | None = Field(default=None, max_length=64)
    amount: Decimal | None = None
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    issue_date: date | None = None
    due_date: date | None = None
    billing_year: int | None = Field(default=None, ge=1900, le=2200)
    billing_month: int | None = Field(default=None, ge=1, le=12)
    external_bill_id: str | None = Field(default=None, max_length=120)
    raw_notes: str | None = Field(default=None, max_length=500)

    @field_validator(
        "title",
        "provider_name",
        "provider_code",
        "supply_category",
        "contract_number",
        "meter_number",
        "external_bill_id",
        "raw_notes",
        mode="before",
    )
    @classmethod
    def _empty_to_none(cls, value: Any) -> Any:
        return _clean_optional_str(value)

    @field_validator("payment_reference_code", mode="before")
    @classmethod
    def _normalize_rf(cls, value: Any) -> Any:
        cleaned = _clean_optional_str(value)
        if cleaned is None:
            return None
        if not isinstance(cleaned, str):
            raise ValueError("payment_reference_code must be a string.")
        return _WHITESPACE_RE.sub("", cleaned).upper()

    @field_validator("amount", mode="before")
    @classmethod
    def _validate_amount(cls, value: Any) -> Decimal | None:
        return _parse_strict_decimal(value)

    @field_validator("currency", mode="before")
    @classmethod
    def _validate_currency(cls, value: Any) -> str:
        if value is None:
            return "EUR"
        if not isinstance(value, str):
            raise ValueError("currency must be a 3-letter ISO code.")
        cleaned = value.strip().upper()
        if not cleaned:
            return "EUR"
        if not _CURRENCY_RE.match(cleaned):
            raise ValueError(f"Invalid 3-letter ISO currency code: {value!r}")
        return cleaned

    @field_validator("issue_date", "due_date", mode="before")
    @classmethod
    def _validate_dates(cls, value: Any) -> date | None:
        return _parse_strict_date(value)

    @field_validator("billing_year", "billing_month", mode="before")
    @classmethod
    def _validate_period_ints(cls, value: Any) -> Any:
        if value == "":
            return None
        return _reject_bool_int(value)


class OcrExtractionResult(BaseModel):
    """Standardized immutable output returned by deterministic and AI OCR providers."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    extracted: ExtractedBillData = Field(default_factory=ExtractedBillData)
    parser_tier: ParserTier
    provider_name: str = Field(..., min_length=1, max_length=64)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    quota_consumed: bool = False
    needs_manual_review: bool = True
    source_format: str | None = Field(default=None, max_length=32)
    rf_is_valid: bool | None = None
    receipt_file_metadata_flag: str | None = Field(default=None, max_length=64)
    validation_warnings: tuple[OcrValidationWarning, ...] = ()
    raw_text_excerpt: str | None = Field(default=None, max_length=2000)

    @field_validator("confidence", mode="before")
    @classmethod
    def _validate_confidence(cls, value: Any) -> float:
        if isinstance(value, bool):
            raise ValueError("confidence must be a float, not boolean.")
        num = float(value)
        if not math.isfinite(num):
            raise ValueError("confidence must be finite.")
        return num

    @field_validator("quota_consumed", "needs_manual_review", mode="before")
    @classmethod
    def _validate_strict_bool(cls, value: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError("Boolean field must be an explicit bool.")
        return value

    @field_validator("source_format", "receipt_file_metadata_flag", "raw_text_excerpt", mode="before")
    @classmethod
    def _clean_optional_fields(cls, value: Any) -> Any:
        return _clean_optional_str(value)

    @property
    def is_sufficient(self) -> bool:
        """Whether extraction retrieved a positive amount at high enough confidence to skip Tier 2."""
        return (
            self.extracted.amount is not None
            and self.extracted.amount > Decimal("0")
            and self.confidence >= DEFAULT_TIER1_SUFFICIENCY_CONFIDENCE
        )

    def to_extracted_payload_json(self) -> dict[str, Any]:
        """Serialize extracted fields to JSON-safe dict for ``BillIngestionJob``."""
        return self.extracted.model_dump(mode="json")

    def to_validation_warnings_json(self) -> list[dict[str, Any]]:
        """Serialize validation warnings for ``BillIngestionJob.validation_warnings_json``."""
        return [w.model_dump(mode="json", exclude_none=True) for w in self.validation_warnings]


@runtime_checkable
class BaseOcrProvider(Protocol):
    """Pluggable contract implemented by Tier 1 deterministic and Tier 2 OCR providers."""

    @property
    def provider_name(self) -> str: ...

    @property
    def ai_ocr_enabled(self) -> bool: ...

    def extract(
        self,
        file_bytes: bytes,
        *,
        file_type: str | None = None,
        country_code: str = "GR",
        filename: str | None = None,
        file_guard_result: FileGuardResult | None = None,
    ) -> OcrExtractionResult: ...
