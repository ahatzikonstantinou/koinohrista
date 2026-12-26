"""Application service for Unified Bill Ingestion: TTL cleanup, 2-Tier OCR, review, 1-to-N Split & discard.

Depends strictly on hexagonal repository ports (``app.repositories.*_interfaces``),
pure domain dataclasses (``app.domain.*``), pure file guards/validators (``app.ingestion.*``),
and OCR plugin contracts (``app.plugins.ocr.*``). Zero SQLAlchemy, FastAPI, or Starlette imports.
"""

from __future__ import annotations

import shutil
import uuid
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from app.domain.iam import IamAuditLogRecord
from app.domain.ingestion import (
    INGESTION_SCOPE_TYPES,
    INGESTION_SOURCE_TYPES,
    STAGING_FILE_TTL_HOURS,
    BillIngestionJobRecord,
    OcrQuotaStatus,
)
from app.domain.ledger import ExpenseBillRecord
from app.ingestion._service_helpers import (
    ConfirmBillLine,
    ConfirmIngestionResult,
    DiscardIngestionResult,
    IngestionConflictError,
    IngestionDuplicateError,
    IngestionNotFoundError,
    IngestionServiceError,
    IngestionUploadResult,
    IngestionValidationError,
    append_warning,
    build_expense_bill_record,
    default_ingestion_data_dir,
    normalize_country_code,
    prepare_confirm_lines,
    resolve_under,
    utc_now,
    validate_scope_and_source,
)
from app.ingestion.file_guards import (
    AllowedFileType,
    FileGuardResult,
    inspect_and_guard_file,
)
from app.plugins.ocr import (
    BaseOcrProvider,
    ExtractedBillData,
    OcrExtractionFailedError,
    OcrExtractionResult,
    OcrProviderUnavailableError,
    OcrQuotaExceededError,
    OcrValidationWarning,
    Tier1DeterministicParser,
    create_ocr_provider,
)
from app.plugins.ocr._tier1_structured import build_validated_result
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.ingestion_interfaces import IngestionRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort

_EXT_BY_FILE_TYPE: dict[AllowedFileType, str] = {
    "pdf": ".pdf",
    "jpeg": ".jpg",
    "png": ".png",
}
_ALLOWED_RECEIPT_EXTS: frozenset[str] = frozenset({".pdf", ".jpg", ".jpeg", ".png"})
_STAGING_SUBDIR = Path("uploads") / "ingestion_staging"
_RECEIPTS_SUBDIR = Path("uploads") / "receipts"
_DEFAULT_CLEANUP_BATCH_LIMIT: int = 50


def _move_file(src: Path, dst: Path) -> None:
    try:
        src.replace(dst)
    except OSError:
        shutil.copy2(src, dst)
        src.unlink(missing_ok=True)


class IngestionService:
    """Orchestrates staged bill uploads, lazy 24h TTL cleanup, 2-tier OCR, and review/confirm/discard."""

    def __init__(
        self,
        *,
        ingestion_repo: IngestionRepositoryPort,
        ledger_repo: LedgerRepositoryPort,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort | None = None,
        ocr_provider: BaseOcrProvider | None = None,
        tier1_parser: Tier1DeterministicParser | None = None,
        data_dir: Path | str | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._ingestion_repo = ingestion_repo
        self._ledger_repo = ledger_repo
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._ocr_provider: BaseOcrProvider = (
            ocr_provider if ocr_provider is not None else create_ocr_provider()
        )
        self._tier1_parser: Tier1DeterministicParser = (
            tier1_parser if tier1_parser is not None else Tier1DeterministicParser()
        )
        self._data_dir: Path = (
            Path(data_dir) if data_dir is not None else default_ingestion_data_dir()
        )
        self._staging_root: Path = self._data_dir / _STAGING_SUBDIR
        self._receipts_root: Path = self._data_dir / _RECEIPTS_SUBDIR
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else utc_now

    @property
    def data_dir(self) -> Path:
        """Root persistent data directory used for staging and receipt storage."""
        return self._data_dir

    @property
    def ocr_provider(self) -> BaseOcrProvider:
        """Configured Tier 2 OCR provider plugin."""
        return self._ocr_provider

    def _now(self) -> datetime:
        current = self._now_fn()
        if current.tzinfo is None:
            from datetime import timezone

            return current.replace(tzinfo=timezone.utc)
        from datetime import timezone

        return current.astimezone(timezone.utc)

    def _safe_delete_staging_file(self, relative_path: str | None) -> bool:
        """Delete a staged file safely if it resides under ``_staging_root``."""
        if not relative_path:
            return False
        try:
            target = resolve_under(self._data_dir, relative_path)
            staging_root_resolved = self._staging_root.resolve()
        except IngestionServiceError:
            return False
        if not target.is_relative_to(staging_root_resolved):
            return False
        try:
            existed = target.is_file()
            target.unlink(missing_ok=True)
            return existed
        except OSError:
            return False

    def _write_staging_file(
        self,
        *,
        organization_id: int,
        job_uuid: str,
        file_type: AllowedFileType,
        sanitized_bytes: bytes,
    ) -> str:
        """Persist sanitized bytes to the staging folder and return relative POSIX path."""
        ext = _EXT_BY_FILE_TYPE[file_type]
        rel_path = (_STAGING_SUBDIR / str(organization_id) / f"{job_uuid}{ext}").as_posix()
        target = resolve_under(self._data_dir, rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(sanitized_bytes)
        return rel_path

    def _move_staging_to_receipts(
        self,
        *,
        job: BillIngestionJobRecord,
        building_id: int,
    ) -> tuple[str | None, Callable[[], None]]:
        """Move staged file into permanent ``uploads/receipts/...`` storage with rollback callback."""
        if not job.staging_file_path:
            return None, lambda: None

        try:
            source = resolve_under(self._data_dir, job.staging_file_path)
            staging_root_resolved = self._staging_root.resolve()
        except IngestionServiceError:
            return None, lambda: None

        if not source.is_relative_to(staging_root_resolved) or not source.is_file():
            return None, lambda: None

        ext = source.suffix.lower()
        if ext not in _ALLOWED_RECEIPT_EXTS:
            raise IngestionServiceError(f"Unsupported staged file extension: {ext!r}")

        dest_rel = (
            _RECEIPTS_SUBDIR
            / str(job.organization_id)
            / str(building_id)
            / f"{job.public_uuid}{ext}"
        ).as_posix()
        dest = resolve_under(self._data_dir, dest_rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        _move_file(source, dest)

        def _undo_move() -> None:
            if dest.exists() and not source.exists():
                source.parent.mkdir(parents=True, exist_ok=True)
                _move_file(dest, source)

        return dest_rel, _undo_move

    def _cleanup_expired_staging(
        self,
        *,
        organization_id: int | None = None,
        limit: int = _DEFAULT_CLEANUP_BATCH_LIMIT,
    ) -> int:
        """Lazily unlink expired (>24h) staging files and clear ``staging_file_path``."""
        now = self._now()
        expired_jobs = self._ingestion_repo.list_expired_staging_jobs(
            as_of=now,
            organization_id=organization_id,
            only_with_staging_path=True,
            limit=limit,
        )
        cleaned = 0
        for job in expired_jobs:
            self._safe_delete_staging_file(job.staging_file_path)
            updated = self._ingestion_repo.update_ingestion_job(
                replace(job, staging_file_path=None),
                organization_id=job.organization_id,
            )
            if updated is not None:
                cleaned += 1
        return cleaned

    def _run_tier1(
        self,
        *,
        guard: FileGuardResult,
        country_code: str,
        filename: str | None,
    ) -> OcrExtractionResult:
        try:
            return self._tier1_parser.extract(
                guard.sanitized_bytes,
                file_type=guard.file_type,
                country_code=country_code,
                filename=filename,
                file_guard_result=guard,
            )
        except OcrExtractionFailedError as exc:
            return build_validated_result(
                extracted=ExtractedBillData(),
                confidence=0.0,
                source_format=guard.file_type,
                country_code=country_code,
                file_guard_result=guard,
                extra_warnings=(
                    OcrValidationWarning(
                        code="tier1_parse_failed",
                        severity="warning",
                        message_key="ingestion.warnings.tier1_parse_failed",
                        message=str(exc),
                    ),
                ),
            )

    def _run_tier2_with_grace_fallback(
        self,
        *,
        organization_id: int,
        scope_type: str,
        scope_id: int,
        now: datetime,
        guard: FileGuardResult,
        country_code: str,
        filename: str | None,
        tier1_result: OcrExtractionResult,
    ) -> tuple[OcrExtractionResult, OcrQuotaStatus]:
        quota_status = self._ingestion_repo.get_monthly_quota(
            organization_id,
            scope_type,
            scope_id,
            now.year,
            now.month,
        )

        if not self._ocr_provider.ai_ocr_enabled:
            try:
                local_res = self._ocr_provider.extract(
                    guard.sanitized_bytes,
                    file_type=guard.file_type,
                    country_code=country_code,
                    filename=filename,
                    file_guard_result=guard,
                )
            except OcrProviderUnavailableError:
                return (
                    append_warning(
                        tier1_result,
                        OcrValidationWarning(
                            code="ai_ocr_disabled_manual_review",
                            severity="info",
                            message_key="ingestion.warnings.ai_ocr_disabled_manual_review",
                            message="AI OCR is disabled; staged for manual review.",
                        ),
                    ),
                    quota_status,
                )
            except OcrExtractionFailedError as exc:
                return (
                    append_warning(
                        tier1_result,
                        OcrValidationWarning(
                            code="local_ocr_failed_manual_review",
                            severity="warning",
                            message_key="ingestion.warnings.local_ocr_failed_manual_review",
                            message=f"Local OCR failed ({exc}); staged for manual review.",
                        ),
                    ),
                    quota_status,
                )

            if (
                local_res.extracted.amount is not None
                or local_res.confidence > tier1_result.confidence
            ):
                return (
                    local_res.model_copy(
                        update={"quota_consumed": False, "needs_manual_review": True}
                    ),
                    quota_status,
                )
            merged_result = tier1_result
            for warn in local_res.validation_warnings:
                merged_result = append_warning(merged_result, warn)
            return merged_result, quota_status

        if quota_status.is_exhausted:
            return (
                append_warning(
                    tier1_result,
                    OcrValidationWarning(
                        code="ocr_quota_exhausted",
                        severity="warning",
                        message_key="ingestion.warnings.ocr_quota_exhausted",
                        message="Monthly AI OCR quota exhausted; staged for manual entry.",
                        details={
                            "used": quota_status.used_count,
                            "limit": quota_status.limit_count,
                        },
                    ),
                ),
                quota_status,
            )

        try:
            ai_res = self._ocr_provider.extract(
                guard.sanitized_bytes,
                file_type=guard.file_type,
                country_code=country_code,
                filename=filename,
                file_guard_result=guard,
            )
        except OcrQuotaExceededError:
            return (
                append_warning(
                    tier1_result,
                    OcrValidationWarning(
                        code="ocr_quota_exhausted",
                        severity="warning",
                        message_key="ingestion.warnings.ocr_quota_exhausted",
                        message="AI OCR provider quota reached; staged for manual entry.",
                    ),
                ),
                quota_status,
            )
        except OcrProviderUnavailableError as exc:
            return (
                append_warning(
                    tier1_result,
                    OcrValidationWarning(
                        code="ai_ocr_unavailable_manual_review",
                        severity="warning",
                        message_key="ingestion.warnings.ai_ocr_unavailable_manual_review",
                        message=f"AI OCR provider unavailable ({exc}); staged for manual entry.",
                    ),
                ),
                quota_status,
            )
        except OcrExtractionFailedError as exc:
            return (
                append_warning(
                    tier1_result,
                    OcrValidationWarning(
                        code="ai_ocr_failed_manual_review",
                        severity="warning",
                        message_key="ingestion.warnings.ai_ocr_failed_manual_review",
                        message=f"AI OCR extraction failed ({exc}); staged for manual entry.",
                    ),
                ),
                quota_status,
            )

        consumed = self._ingestion_repo.consume_monthly_quota(
            organization_id,
            scope_type,
            scope_id,
            now.year,
            now.month,
        )
        if consumed is None:
            exhausted_status = self._ingestion_repo.get_monthly_quota(
                organization_id,
                scope_type,
                scope_id,
                now.year,
                now.month,
            )
            return (
                append_warning(
                    tier1_result,
                    OcrValidationWarning(
                        code="ocr_quota_exhausted",
                        severity="warning",
                        message_key="ingestion.warnings.ocr_quota_exhausted",
                        message="Monthly AI OCR quota exhausted concurrently; staged for manual entry.",
                        details={
                            "used": exhausted_status.used_count,
                            "limit": exhausted_status.limit_count,
                        },
                    ),
                ),
                exhausted_status,
            )

        final_ai = ai_res.model_copy(
            update={
                "parser_tier": "ai_ocr",
                "quota_consumed": True,
                "needs_manual_review": True,
            }
        )
        return final_ai, consumed

    def _resolve_silo_building(
        self,
        *,
        organization_id: int,
        job: BillIngestionJobRecord,
    ) -> tuple[int, str]:
        """Resolve building_id and base currency strictly within the job's Silo."""
        fallback_currency = str(job.extracted_payload_json.get("currency") or "EUR").upper()
        if job.scope_type == "building":
            if self._building_repo is not None:
                building = self._building_repo.get_building_by_id(
                    job.scope_id,
                    organization_id=organization_id,
                )
                if building is None:
                    raise IngestionNotFoundError("Target building not found in organization.")
                return job.scope_id, building.base_currency
            return job.scope_id, fallback_currency

        if self._building_repo is None:
            raise IngestionValidationError(
                "BuildingRepositoryPort is required to confirm apartment-scoped ingestion jobs."
            )
        apt = self._building_repo.get_apartment_by_id(
            job.scope_id,
            organization_id=organization_id,
        )
        if apt is None:
            raise IngestionNotFoundError("Target apartment not found in organization.")
        building = self._building_repo.get_building_by_id(
            apt.building_id,
            organization_id=organization_id,
        )
        if building is None:
            raise IngestionNotFoundError("Target building not found in organization.")
        return apt.building_id, building.base_currency

    def _validate_line_entities_in_silo(
        self,
        *,
        organization_id: int,
        job: BillIngestionJobRecord,
        building_id: int,
        lines: Sequence[ConfirmBillLine],
    ) -> None:
        """Verify any referenced apartments or allocation profiles belong to the same Silo."""
        if self._building_repo is None:
            return

        valid_profile_ids: set[int] | None = None
        if any(line.allocation_profile_id is not None for line in lines):
            profiles = self._building_repo.list_allocation_profiles_for_building(
                building_id,
                organization_id=organization_id,
            )
            valid_profile_ids = {prof.id for prof in profiles if prof.id is not None}

        valid_owner_ids: set[int] | None = None
        if any(line.beneficiary_unit_owner_id is not None for line in lines):
            valid_owner_ids = set()
            for apt in self._building_repo.list_apartments_for_building(
                building_id,
                organization_id=organization_id,
                active_only=False,
            ):
                if apt.id is None:
                    continue
                for owner in self._building_repo.list_unit_owners_for_apartment(
                    apt.id,
                    organization_id=organization_id,
                    active_only=True,
                ):
                    if owner.id is not None:
                        valid_owner_ids.add(owner.id)

        checked_apartments: set[int] = set()
        for line in lines:
            if job.scope_type == "building" and line.apartment_id is not None:
                if line.apartment_id not in checked_apartments:
                    apt = self._building_repo.get_apartment_by_id(
                        line.apartment_id,
                        organization_id=organization_id,
                    )
                    if apt is None or apt.building_id != building_id:
                        raise IngestionNotFoundError(
                            "Target apartment does not belong to this building Silo."
                        )
                    checked_apartments.add(line.apartment_id)
            if (
                line.allocation_profile_id is not None
                and valid_profile_ids is not None
                and line.allocation_profile_id not in valid_profile_ids
            ):
                raise IngestionNotFoundError(
                    "Allocation profile does not belong to this building Silo."
                )
            if (
                line.beneficiary_unit_owner_id is not None
                and valid_owner_ids is not None
                and line.beneficiary_unit_owner_id not in valid_owner_ids
            ):
                raise IngestionNotFoundError(
                    "Beneficiary unit owner does not belong to this building Silo."
                )

    def upload_and_extract(
        self,
        *,
        organization_id: int,
        scope_type: str,
        scope_id: int,
        file_bytes: bytes,
        source_type: str = "camera_ocr",
        country_code: str = "GR",
        filename: str | None = None,
        declared_content_type: str | None = None,
        created_by_user_id: int | None = None,
        actor_magic_link_id: int | None = None,
        ip_address: str | None = None,
    ) -> IngestionUploadResult:
        """Validate, deduplicate, stage, and extract a bill into the ``pending_review`` queue."""
        validate_scope_and_source(scope_type, scope_id, source_type)
        cc = normalize_country_code(country_code)

        cleaned_count = self._cleanup_expired_staging(organization_id=organization_id)

        guard = inspect_and_guard_file(
            file_bytes,
            declared_content_type=declared_content_type,
            filename=filename,
        )

        existing = self._ingestion_repo.find_active_job_by_sha256(
            organization_id,
            scope_type,
            scope_id,
            guard.file_sha256,
        )
        if existing is not None:
            raise IngestionDuplicateError(
                "A bill with the same SHA-256 fingerprint is already pending or confirmed in this scope.",
                existing_job=existing,
            )

        now = self._now()
        tier1_result = self._run_tier1(guard=guard, country_code=cc, filename=filename)

        if tier1_result.is_sufficient:
            final_result = tier1_result.model_copy(
                update={
                    "parser_tier": "deterministic",
                    "quota_consumed": False,
                    "needs_manual_review": True,
                }
            )
            quota_status = self._ingestion_repo.get_monthly_quota(
                organization_id,
                scope_type,
                scope_id,
                now.year,
                now.month,
            )
        else:
            final_result, quota_status = self._run_tier2_with_grace_fallback(
                organization_id=organization_id,
                scope_type=scope_type,
                scope_id=scope_id,
                now=now,
                guard=guard,
                country_code=cc,
                filename=filename,
                tier1_result=tier1_result,
            )

        job_uuid = str(uuid.uuid4())
        staging_rel_path = self._write_staging_file(
            organization_id=organization_id,
            job_uuid=job_uuid,
            file_type=guard.file_type,
            sanitized_bytes=guard.sanitized_bytes,
        )

        try:
            job = self._ingestion_repo.create_ingestion_job(
                BillIngestionJobRecord(
                    organization_id=organization_id,
                    scope_type=scope_type,
                    scope_id=scope_id,
                    source_type=source_type,
                    file_sha256=guard.file_sha256,
                    public_uuid=job_uuid,
                    staging_file_path=staging_rel_path,
                    parser_tier=final_result.parser_tier,
                    extracted_payload_json=final_result.to_extracted_payload_json(),
                    validation_warnings_json=final_result.to_validation_warnings_json(),
                    status="pending_review",
                    created_by_user_id=created_by_user_id,
                    expires_at=now + timedelta(hours=STAGING_FILE_TTL_HOURS),
                )
            )
            self._iam_repo.append_audit_log(
                IamAuditLogRecord(
                    organization_id=organization_id,
                    actor_user_id=created_by_user_id,
                    actor_magic_link_id=actor_magic_link_id,
                    ip_address=ip_address,
                    action="bill_ingestion_uploaded",
                    entity_type="bill_ingestion_job",
                    entity_uuid=job.public_uuid,
                    new_value_json={
                        "scope_type": scope_type,
                        "scope_id": scope_id,
                        "source_type": source_type,
                        "parser_tier": final_result.parser_tier,
                        "quota_consumed": final_result.quota_consumed,
                        "file_sha256": guard.file_sha256,
                        "receipt_file_metadata_flag": guard.receipt_file_metadata_flag,
                    },
                )
            )
        except Exception:
            self._safe_delete_staging_file(staging_rel_path)
            raise

        return IngestionUploadResult(
            job=job,
            extraction=final_result,
            quota_status=quota_status,
            cleaned_expired_count=cleaned_count,
        )

    def list_pending_reviews(
        self,
        *,
        organization_id: int,
        scope_type: str | None = None,
        scope_id: int | None = None,
        source_type: str | None = None,
        limit: int = 100,
    ) -> list[BillIngestionJobRecord]:
        """List staged ``pending_review`` jobs scoped by organization and optional scope/source."""
        if scope_id is not None and scope_type is None:
            raise IngestionValidationError("scope_type is required when filtering by scope_id.")
        if scope_type is not None and scope_type not in INGESTION_SCOPE_TYPES:
            raise IngestionValidationError(
                f"Unsupported scope_type {scope_type!r}; expected one of {INGESTION_SCOPE_TYPES}."
            )
        if scope_id is not None and (
            isinstance(scope_id, bool) or not isinstance(scope_id, int) or scope_id <= 0
        ):
            raise IngestionValidationError("scope_id must be a positive integer.")
        if source_type is not None and source_type not in INGESTION_SOURCE_TYPES:
            raise IngestionValidationError(
                f"Unsupported source_type {source_type!r}; expected one of {INGESTION_SOURCE_TYPES}."
            )
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise IngestionValidationError("limit must be a non-negative integer.")

        return self._ingestion_repo.list_ingestion_jobs(
            organization_id,
            scope_type=scope_type,
            scope_id=scope_id,
            status="pending_review",
            source_type=source_type,
            limit=limit,
        )

    def confirm_job(
        self,
        *,
        organization_id: int,
        job_uuid: str,
        lines: Sequence[ConfirmBillLine],
        total_amount: Decimal | int | str | float | None = None,
        actor_user_id: int | None = None,
        actor_magic_link_id: int | None = None,
        ip_address: str | None = None,
    ) -> ConfirmIngestionResult:
        """Confirm a ``pending_review`` job into 1 or N ``ExpenseBill`` rows within the same Silo."""
        cleaned_uuid = job_uuid.strip() if isinstance(job_uuid, str) else ""
        if not cleaned_uuid:
            raise IngestionValidationError("job_uuid must not be empty.")

        job = self._ingestion_repo.get_ingestion_job_by_uuid(
            cleaned_uuid,
            organization_id=organization_id,
        )
        if job is None:
            raise IngestionNotFoundError(f"Ingestion job {cleaned_uuid!r} not found.")
        if job.status != "pending_review":
            raise IngestionConflictError(
                f"Ingestion job {job.public_uuid} is in status {job.status!r} and cannot be confirmed."
            )

        building_id, default_base_currency = self._resolve_silo_building(
            organization_id=organization_id,
            job=job,
        )
        self._validate_line_entities_in_silo(
            organization_id=organization_id,
            job=job,
            building_id=building_id,
            lines=lines,
        )

        ref_date = self._now().date()
        resolved_total, prepared_lines = prepare_confirm_lines(
            job=job,
            building_id=building_id,
            default_base_currency=default_base_currency,
            lines=lines,
            total_amount=total_amount,
            reference_date=ref_date,
        )

        receipt_rel_path, undo_move = self._move_staging_to_receipts(
            job=job,
            building_id=building_id,
        )

        try:
            created_bills: list[ExpenseBillRecord] = []

            for line in prepared_lines:
                bill_record = build_expense_bill_record(
                    job=job,
                    building_id=building_id,
                    line=line,
                    common_charge_statement_id=None,
                    receipt_document_path=receipt_rel_path,
                )
                created_bills.append(self._ledger_repo.create_expense_bill(bill_record))

            updated_job = self._ingestion_repo.update_ingestion_job(
                replace(
                    job,
                    status="confirmed",
                    staging_file_path=None,
                    linked_expense_bill_id=created_bills[0].id,
                ),
                organization_id=organization_id,
            )
            if updated_job is None:
                raise IngestionNotFoundError(f"Ingestion job {cleaned_uuid!r} not found.")

            is_split = len(created_bills) > 1
            audit_action = "bill_ingestion_split" if is_split else "bill_ingestion_confirmed"
            self._iam_repo.append_audit_log(
                IamAuditLogRecord(
                    organization_id=organization_id,
                    actor_user_id=actor_user_id,
                    actor_magic_link_id=actor_magic_link_id,
                    ip_address=ip_address,
                    action=audit_action,
                    entity_type="bill_ingestion_job",
                    entity_uuid=updated_job.public_uuid,
                    old_value_json={
                        "status": job.status,
                        "staging_file_path": job.staging_file_path,
                    },
                    new_value_json={
                        "status": updated_job.status,
                        "scope_type": updated_job.scope_type,
                        "scope_id": updated_job.scope_id,
                        "building_id": building_id,
                        "total_amount": f"{resolved_total:.2f}",
                        "bills_count": len(created_bills),
                        "expense_bill_ids": [bill.id for bill in created_bills],
                        "expense_bill_uuids": [bill.public_uuid for bill in created_bills],
                        "receipt_document_path": receipt_rel_path,
                        "lines": [
                            {
                                "expense_bill_uuid": bill.public_uuid,
                                "apartment_id": bill.apartment_id,
                                "allocation_profile_id": bill.allocation_profile_id,
                                "amount_base": f"{bill.amount_base:.2f}",
                                "collection_mode": bill.collection_mode,
                                "status": bill.status,
                                "silo": bill.silo,
                                "beneficiary_type": bill.beneficiary_type,
                                "beneficiary_unit_owner_id": bill.beneficiary_unit_owner_id,
                            }
                            for bill in created_bills
                        ],
                    },
                )
            )
        except Exception:
            undo_move()
            raise

        return ConfirmIngestionResult(
            job=updated_job,
            created_bills=tuple(created_bills),
            total_amount=resolved_total,
            is_split=is_split,
            receipt_document_path=receipt_rel_path,
        )

    def discard_job(
        self,
        *,
        organization_id: int,
        job_uuid: str,
        reason: str | None = None,
        actor_user_id: int | None = None,
        actor_magic_link_id: int | None = None,
        ip_address: str | None = None,
    ) -> DiscardIngestionResult:
        """Discard a ``pending_review`` job, purge any staged file, and append an audit log."""
        cleaned_uuid = job_uuid.strip() if isinstance(job_uuid, str) else ""
        if not cleaned_uuid:
            raise IngestionValidationError("job_uuid must not be empty.")

        cleaned_reason: str | None = None
        if reason is not None:
            if not isinstance(reason, str):
                raise IngestionValidationError("reason must be a string.")
            stripped = reason.strip()
            if len(stripped) > 500:
                raise IngestionValidationError("reason cannot exceed 500 characters.")
            cleaned_reason = stripped or None

        job = self._ingestion_repo.get_ingestion_job_by_uuid(
            cleaned_uuid,
            organization_id=organization_id,
        )
        if job is None:
            raise IngestionNotFoundError(f"Ingestion job {cleaned_uuid!r} not found.")
        if job.status != "pending_review":
            raise IngestionConflictError(
                f"Ingestion job {job.public_uuid} is in status {job.status!r} and cannot be discarded."
            )

        file_deleted = self._safe_delete_staging_file(job.staging_file_path)
        updated_job = self._ingestion_repo.update_ingestion_job(
            replace(job, status="discarded", staging_file_path=None),
            organization_id=organization_id,
        )
        if updated_job is None:
            raise IngestionNotFoundError(f"Ingestion job {cleaned_uuid!r} not found.")

        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=organization_id,
                actor_user_id=actor_user_id,
                actor_magic_link_id=actor_magic_link_id,
                ip_address=ip_address,
                action="bill_ingestion_discarded",
                entity_type="bill_ingestion_job",
                entity_uuid=updated_job.public_uuid,
                old_value_json={
                    "status": job.status,
                    "staging_file_path": job.staging_file_path,
                },
                new_value_json={
                    "status": updated_job.status,
                    "scope_type": updated_job.scope_type,
                    "scope_id": updated_job.scope_id,
                    "file_deleted": file_deleted,
                    "reason": cleaned_reason,
                },
            )
        )

        return DiscardIngestionResult(job=updated_job, file_deleted=file_deleted)


__all__ = [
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
]
