"""Pure bill ingestion security guards, deterministic validators, and application service.

Core guards/validators have zero framework or database dependencies.
``IngestionService`` is lazily exposed and uses hexagonal repository ports only.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.ingestion.file_guards import (
    ALLOWED_FILE_TYPES,
    MAX_INGESTION_FILE_BYTES,
    AllowedFileType,
    CorruptedFileError,
    EmptyFileError,
    FileGuardResult,
    IngestionGuardError,
    FileTooLargeGuardError,
    UnsupportedFileTypeError,
    compute_sha256,
    detect_file_type,
    inspect_and_guard_file,
)
from app.ingestion.validators import (
    BillValidationReport,
    RfValidationResult,
    ValidationWarning,
    ValidationWarning as IngestionValidationWarning,
    compute_rf_check_digits,
    normalize_rf_reference,
    validate_bill_dates,
    validate_extracted_bill,
    validate_positive_amount,
    validate_rf_reference,
)

if TYPE_CHECKING:
    from app.ingestion.service import (
        ConfirmBillLine,
        ConfirmIngestionResult,
        DiscardIngestionResult,
        IngestionConflictError,
        IngestionDuplicateError,
        IngestionNotFoundError,
        IngestionService,
        IngestionServiceError,
        IngestionUploadResult,
        IngestionValidationError,
        default_ingestion_data_dir,
    )

_LAZY_SERVICE_EXPORTS: frozenset[str] = frozenset(
    {
        "ConfirmBillLine",
        "ConfirmIngestionResult",
        "DiscardIngestionResult",
        "IngestionConflictError",
        "IngestionDuplicateError",
        "IngestionNotFoundError",
        "IngestionService",
        "IngestionServiceError",
        "IngestionUploadResult",
        "IngestionValidationError",
        "default_ingestion_data_dir",
    }
)


def __getattr__(name: str) -> Any:
    if name in _LAZY_SERVICE_EXPORTS:
        from app.ingestion import service as _service_mod

        return getattr(_service_mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ALLOWED_FILE_TYPES",
    "AllowedFileType",
    "BillValidationReport",
    "ConfirmBillLine",
    "ConfirmIngestionResult",
    "CorruptedFileError",
    "DiscardIngestionResult",
    "EmptyFileError",
    "FileGuardResult",
    "FileTooLargeGuardError",
    "IngestionConflictError",
    "IngestionDuplicateError",
    "IngestionGuardError",
    "IngestionNotFoundError",
    "IngestionService",
    "IngestionServiceError",
    "IngestionUploadResult",
    "IngestionValidationError",
    "IngestionValidationWarning",
    "MAX_INGESTION_FILE_BYTES",
    "RfValidationResult",
    "UnsupportedFileTypeError",
    "ValidationWarning",
    "compute_rf_check_digits",
    "compute_sha256",
    "default_ingestion_data_dir",
    "detect_file_type",
    "inspect_and_guard_file",
    "normalize_rf_reference",
    "validate_bill_dates",
    "validate_extracted_bill",
    "validate_positive_amount",
    "validate_rf_reference",
]
