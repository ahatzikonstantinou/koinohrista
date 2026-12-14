"""Pure bill ingestion validators: ISO 11649 Mod 97 RF, date coherence, and Decimal amounts.

Zero framework or database dependencies (no SQLAlchemy, no FastAPI, no app.db).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field as dc_field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from app.ingestion.file_guards import FileGuardResult

WarningSeverity = Literal["info", "warning", "error"]

_RF_ALNUM_RE = re.compile(r"^[A-Z0-9]+$")
_WHITESPACE_RE = re.compile(r"\s+")
_COUNTRY_CODE_RE = re.compile(r"^[A-Z]{2}$")

_COUNTRY_RF_RULES: dict[str, dict[str, Any]] = {
    "GR": {
        "required_length": 25,
        "numeric_body_expected": True,
    },
    "FI": {
        "required_length": None,
        "numeric_body_expected": False,
    },
}


@dataclass(frozen=True, slots=True)
class ValidationWarning:
    """Structured machine- and UI-friendly validation warning for bill ingestion jobs."""

    code: str
    message: str
    field: str | None = None
    severity: WarningSeverity = "warning"
    message_key: str | None = None
    details: Mapping[str, Any] = dc_field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize into a JSON-compatible dict for ``BillIngestionJob.validation_warnings_json``."""
        payload: dict[str, Any] = {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
        }
        if self.field is not None:
            payload["field"] = self.field
        if self.message_key is not None:
            payload["message_key"] = self.message_key
        if self.details:
            payload["details"] = dict(self.details)
        return payload


@dataclass(frozen=True, slots=True)
class RfValidationResult:
    """Result of ISO 11649 / Mod 97 RF creditor payment reference validation."""

    raw_value: str
    normalized_value: str
    country_code: str
    is_valid: bool
    is_country_standard: bool
    warnings: tuple[ValidationWarning, ...] = ()


@dataclass(frozen=True, slots=True)
class BillValidationReport:
    """Aggregated validation outcome for extracted or manually edited bill payloads."""

    normalized_amount: Decimal | None
    normalized_rf: str | None
    rf_is_valid: bool | None
    warnings: tuple[ValidationWarning, ...] = ()
    receipt_file_metadata_flag: str | None = None

    @property
    def has_errors(self) -> bool:
        """Whether any error-severity validation issue was detected."""
        return any(w.severity == "error" for w in self.warnings)

    @property
    def has_warnings(self) -> bool:
        """Whether any warning or error was raised."""
        return any(w.severity in ("warning", "error") for w in self.warnings)

    @property
    def is_clean(self) -> bool:
        """Whether validation completed with zero warnings or errors."""
        return not self.has_warnings

    def to_warning_dicts(self) -> list[dict[str, Any]]:
        """Serialize all warnings for storage in ``BillIngestionJobRecord.validation_warnings_json``."""
        return [w.to_dict() for w in self.warnings]


def normalize_rf_reference(raw_code: str) -> str:
    """Strip whitespace and normalize an RF creditor reference to uppercase."""
    if not isinstance(raw_code, str):
        raise TypeError("RF payment reference code must be a string.")
    return _WHITESPACE_RE.sub("", raw_code).upper()


def _rf_to_numeric_string(rearranged: str) -> str:
    """Convert ISO 11649 alphanumeric characters (A=10..Z=35) to an integer-ready digit string."""
    parts: list[str] = []
    for ch in rearranged:
        if "0" <= ch <= "9":
            parts.append(ch)
        elif "A" <= ch <= "Z":
            parts.append(str(ord(ch) - 55))
        else:
            raise ValueError(f"Invalid character in RF reference: {ch!r}")
    return "".join(parts)


def compute_rf_check_digits(creditor_reference: str) -> str:
    """Compute the 2-digit ISO 11649 Mod 97-10 check digits for a creditor reference body."""
    body = normalize_rf_reference(creditor_reference)
    if not (1 <= len(body) <= 21) or not _RF_ALNUM_RE.match(body):
        raise ValueError(
            "Creditor reference body must be 1..21 ASCII alphanumeric characters."
        )
    numeric = _rf_to_numeric_string(f"{body}RF00")
    remainder = int(numeric) % 97
    check = 98 - remainder
    return f"{check:02d}"


def _normalize_country_code(country_code: str) -> str:
    cleaned = country_code.strip().upper()
    if not _COUNTRY_CODE_RE.match(cleaned):
        raise ValueError(f"Invalid ISO country code: {country_code!r}")
    return cleaned


def validate_rf_reference(
    raw_code: str,
    *,
    country_code: str = "GR",
    field_name: str = "payment_reference_code",
) -> RfValidationResult:
    """Validate an RF creditor payment reference using ISO 11649 / Mod 97-10.

    Country-aware rules (e.g. ``GR`` DIAS 25-char numeric RF format) emit an ``info``
    note when a mathematically valid ISO 11649 reference differs from the local
    25-character DIAS standard, while strictly invalid syntax or Mod 97 != 1
    produces a ``warning`` with ``is_valid=False``.
    """
    cc = _normalize_country_code(country_code)
    normalized = normalize_rf_reference(raw_code)

    if not normalized:
        warning = ValidationWarning(
            code="rf_empty",
            field=field_name,
            severity="warning",
            message_key="ingestion.warnings.rf_empty",
            message="Payment reference code is empty.",
        )
        return RfValidationResult(
            raw_value=raw_code,
            normalized_value=normalized,
            country_code=cc,
            is_valid=False,
            is_country_standard=False,
            warnings=(warning,),
        )

    if not normalized.startswith("RF") or len(normalized) < 5 or len(normalized) > 25:
        warning = ValidationWarning(
            code="rf_invalid_format",
            field=field_name,
            severity="warning",
            message_key="ingestion.warnings.rf_invalid_format",
            message="RF payment reference must start with 'RF' and be 5 to 25 characters long.",
            details={"length": len(normalized), "country_code": cc},
        )
        return RfValidationResult(
            raw_value=raw_code,
            normalized_value=normalized,
            country_code=cc,
            is_valid=False,
            is_country_standard=False,
            warnings=(warning,),
        )

    check_part = normalized[2:4]
    body_part = normalized[4:]
    if not check_part.isdigit() or not _RF_ALNUM_RE.match(body_part):
        warning = ValidationWarning(
            code="rf_invalid_characters",
            field=field_name,
            severity="warning",
            message_key="ingestion.warnings.rf_invalid_characters",
            message="RF payment reference contains invalid check digits or non-alphanumeric characters.",
            details={"country_code": cc},
        )
        return RfValidationResult(
            raw_value=raw_code,
            normalized_value=normalized,
            country_code=cc,
            is_valid=False,
            is_country_standard=False,
            warnings=(warning,),
        )

    numeric_str = _rf_to_numeric_string(f"{body_part}{normalized[:4]}")
    if int(numeric_str) % 97 != 1:
        warning = ValidationWarning(
            code="rf_invalid_checksum",
            field=field_name,
            severity="warning",
            message_key="ingestion.warnings.rf_invalid_checksum",
            message="RF payment reference failed ISO 11649 Mod 97 checksum verification.",
            details={"country_code": cc},
        )
        return RfValidationResult(
            raw_value=raw_code,
            normalized_value=normalized,
            country_code=cc,
            is_valid=False,
            is_country_standard=False,
            warnings=(warning,),
        )

    warnings: list[ValidationWarning] = []
    is_country_standard = True
    country_rule = _COUNTRY_RF_RULES.get(cc)
    if country_rule is not None:
        req_len = country_rule.get("required_length")
        numeric_expected = bool(country_rule.get("numeric_body_expected", False))
        if req_len is not None and len(normalized) != req_len:
            is_country_standard = False
            warnings.append(
                ValidationWarning(
                    code="rf_nonstandard_country_length",
                    field=field_name,
                    severity="info",
                    message_key="ingestion.warnings.rf_nonstandard_country_length",
                    message=(
                        f"RF reference passes ISO 11649 Mod 97 but has length {len(normalized)} "
                        f"instead of {cc} standard {req_len}."
                    ),
                    details={
                        "country_code": cc,
                        "expected_length": req_len,
                        "actual_length": len(normalized),
                    },
                )
            )
        elif numeric_expected and not body_part.isdigit():
            is_country_standard = False
            warnings.append(
                ValidationWarning(
                    code="rf_nonstandard_country_format",
                    field=field_name,
                    severity="info",
                    message_key="ingestion.warnings.rf_nonstandard_country_format",
                    message=f"RF reference passes ISO 11649 Mod 97 but {cc} DIAS expects numeric body.",
                    details={"country_code": cc},
                )
            )

    return RfValidationResult(
        raw_value=raw_code,
        normalized_value=normalized,
        country_code=cc,
        is_valid=True,
        is_country_standard=is_country_standard,
        warnings=tuple(warnings),
    )


def _coerce_optional_date(value: date | datetime | str | None, *, field_name: str) -> tuple[date | None, ValidationWarning | None]:
    """Parse an optional date/datetime/ISO-string without raising on malformed OCR values."""
    if value is None:
        return None, None
    if isinstance(value, datetime):
        return value.date(), None
    if isinstance(value, date):
        return value, None
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return None, None
        try:
            return date.fromisoformat(cleaned), None
        except ValueError:
            return None, ValidationWarning(
                code="invalid_date_format",
                field=field_name,
                severity="warning",
                message_key="ingestion.warnings.invalid_date_format",
                message=f"Invalid ISO date for '{field_name}': {value!r}.",
                details={"raw_value": value},
            )
    return None, ValidationWarning(
        code="invalid_date_type",
        field=field_name,
        severity="warning",
        message_key="ingestion.warnings.invalid_date_type",
        message=f"Unsupported date type for '{field_name}'.",
    )


def validate_bill_dates(
    issue_date: date | datetime | str | None,
    due_date: date | datetime | str | None,
) -> list[ValidationWarning]:
    """Validate that ``due_date >= issue_date`` when both dates are present."""
    warnings: list[ValidationWarning] = []
    parsed_issue, issue_err = _coerce_optional_date(issue_date, field_name="issue_date")
    parsed_due, due_err = _coerce_optional_date(due_date, field_name="due_date")
    if issue_err is not None:
        warnings.append(issue_err)
    if due_err is not None:
        warnings.append(due_err)

    if parsed_issue is not None and parsed_due is not None and parsed_due < parsed_issue:
        warnings.append(
            ValidationWarning(
                code="due_date_before_issue_date",
                field="due_date",
                severity="warning",
                message_key="ingestion.warnings.due_date_before_issue_date",
                message=(
                    f"Due date ({parsed_due.isoformat()}) cannot precede issue date "
                    f"({parsed_issue.isoformat()})."
                ),
                details={
                    "issue_date": parsed_issue.isoformat(),
                    "due_date": parsed_due.isoformat(),
                },
            )
        )
    return warnings


def validate_positive_amount(
    amount: Decimal | int | str | float | None,
    *,
    field_name: str = "amount",
) -> tuple[Decimal | None, list[ValidationWarning]]:
    """Validate that a bill amount is a finite, strictly positive ``Decimal`` (> 0)."""
    if amount is None:
        return None, [
            ValidationWarning(
                code="amount_missing",
                field=field_name,
                severity="warning",
                message_key="ingestion.warnings.amount_missing",
                message="Bill amount is missing.",
            )
        ]

    if isinstance(amount, bool):
        return None, [
            ValidationWarning(
                code="amount_invalid",
                field=field_name,
                severity="error",
                message_key="ingestion.warnings.amount_invalid",
                message="Bill amount must be numeric, not boolean.",
            )
        ]

    try:
        if isinstance(amount, Decimal):
            dec = amount
        elif isinstance(amount, (int, float)):
            dec = Decimal(str(amount))
        elif isinstance(amount, str):
            raw = amount.strip().replace(" ", "")
            if not raw:
                return None, [
                    ValidationWarning(
                        code="amount_missing",
                        field=field_name,
                        severity="warning",
                        message_key="ingestion.warnings.amount_missing",
                        message="Bill amount is empty.",
                    )
                ]
            # Support both comma decimal ("123,45") and EU grouping ("1.234,56") safely
            if "," in raw and "." in raw:
                if raw.rfind(",") > raw.rfind("."):
                    raw = raw.replace(".", "").replace(",", ".")
                else:
                    raw = raw.replace(",", "")
            elif "," in raw:
                raw = raw.replace(",", ".")
            dec = Decimal(raw)
        else:
            return None, [
                ValidationWarning(
                    code="amount_invalid",
                    field=field_name,
                    severity="error",
                    message_key="ingestion.warnings.amount_invalid",
                    message=f"Unsupported amount type: {type(amount).__name__}.",
                )
            ]
    except (InvalidOperation, ValueError):
        return None, [
            ValidationWarning(
                code="amount_invalid",
                field=field_name,
                severity="warning",
                message_key="ingestion.warnings.amount_invalid",
                message=f"Could not parse Decimal amount from {amount!r}.",
            )
        ]

    if not dec.is_finite():
        return None, [
            ValidationWarning(
                code="amount_invalid",
                field=field_name,
                severity="error",
                message_key="ingestion.warnings.amount_invalid",
                message="Bill amount must be finite.",
            )
        ]

    if dec <= Decimal("0"):
        return dec, [
            ValidationWarning(
                code="amount_non_positive",
                field=field_name,
                severity="warning",
                message_key="ingestion.warnings.amount_non_positive",
                message=f"Bill amount ({dec}) must be strictly greater than zero.",
                details={"amount": str(dec)},
            )
        ]

    return dec, []


def validate_extracted_bill(
    *,
    amount: Decimal | int | str | float | None,
    issue_date: date | datetime | str | None = None,
    due_date: date | datetime | str | None = None,
    payment_reference_code: str | None = None,
    country_code: str = "GR",
    file_guard_result: FileGuardResult | None = None,
) -> BillValidationReport:
    """Run all deterministic bill validation checks and return a structured report."""
    warnings: list[ValidationWarning] = []

    normalized_amount, amount_warnings = validate_positive_amount(amount)
    warnings.extend(amount_warnings)

    warnings.extend(validate_bill_dates(issue_date, due_date))

    normalized_rf: str | None = None
    rf_is_valid: bool | None = None
    if payment_reference_code is not None and payment_reference_code.strip():
        rf_result = validate_rf_reference(payment_reference_code, country_code=country_code)
        normalized_rf = rf_result.normalized_value
        rf_is_valid = rf_result.is_valid
        warnings.extend(rf_result.warnings)

    metadata_flag: str | None = None
    if file_guard_result is not None and file_guard_result.receipt_file_metadata_flag:
        metadata_flag = file_guard_result.receipt_file_metadata_flag
        warnings.append(
            ValidationWarning(
                code="suspicious_file_metadata",
                field="file_metadata",
                severity="warning",
                message_key="ingestion.warnings.suspicious_file_metadata",
                message=(
                    f"Uploaded file metadata triggered security flag "
                    f"'{metadata_flag}'."
                ),
                details={
                    "flag": metadata_flag,
                    "findings": list(file_guard_result.findings),
                },
            )
        )

    return BillValidationReport(
        normalized_amount=normalized_amount,
        normalized_rf=normalized_rf,
        rf_is_valid=rf_is_valid,
        warnings=tuple(warnings),
        receipt_file_metadata_flag=metadata_flag,
    )
