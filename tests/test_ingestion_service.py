"""Integration and unit tests for `app/ingestion/service.py` (Upload, TTL Cleanup, 2-Tier OCR, Confirm, 1-to-N Split & Discard)."""

from __future__ import annotations

import io
import struct
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy.orm import Session

from app.db.models import IamOrganization
from app.domain.building import AllocationProfileRecord, ApartmentRecord, BuildingRecord
from app.domain.ingestion import (
    BUILDING_OCR_MONTHLY_LIMIT,
    STAGING_FILE_TTL_HOURS,
    BillIngestionJobRecord,
)
from app.ingestion import (
    ConfirmBillLine,
    IngestionConflictError,
    IngestionDuplicateError,
    IngestionNotFoundError,
    IngestionService,
    IngestionValidationError,
    UnsupportedFileTypeError,
    compute_rf_check_digits,
)
from app.ingestion.file_guards import FileGuardResult
from app.plugins.ocr import (
    DisabledOcrProvider,
    ExtractedBillData,
    OcrExtractionFailedError,
    OcrExtractionResult,
    OcrProviderUnavailableError,
)
from app.repositories import (
    SQLAlchemyBuildingRepository,
    SQLAlchemyIAMRepository,
    SQLAlchemyIngestionRepository,
    SQLAlchemyLedgerRepository,
)


def _make_jpeg_segment(marker_low: int, payload: bytes) -> bytes:
    length = len(payload) + 2
    return bytes([0xFF, marker_low]) + struct.pack(">H", length) + payload


def _build_minimal_jpeg(*extra_segments: bytes) -> bytes:
    app0 = _make_jpeg_segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
    sof0 = _make_jpeg_segment(0xC0, b"\x08\x00\x01\x00\x01\x01\x01\x11\x00")
    sos = _make_jpeg_segment(0xDA, b"\x01\x01\x00\x00\x3f\x00")
    entropy = b"\x00\xff\x00\x12"
    return b"\xff\xd8" + app0 + b"".join(extra_segments) + sof0 + sos + entropy + b"\xff\xd9"


def _build_text_pdf(lines: list[str]) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=400, height=400)
    stream = DecodedStreamObject()
    ops = ["BT /F1 12 Tf 20 350 Td"]
    for idx, line in enumerate(lines):
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if idx > 0:
            ops.append("0 -16 Td")
        ops.append(f"({escaped}) Tj")
    ops.append("ET")
    stream.set_data("\n".join(ops).encode("latin-1", errors="replace"))
    font_dict = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font_dict)})}
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class _FakeAiOcrProvider:
    """Deterministic fake Tier 2 AI OCR provider for service unit/integration tests."""

    def __init__(
        self,
        *,
        result: OcrExtractionResult | None = None,
        error: Exception | None = None,
    ) -> None:
        self._result = result
        self._error = error
        self.calls: int = 0

    @property
    def provider_name(self) -> str:
        return "fake_gemini"

    @property
    def ai_ocr_enabled(self) -> bool:
        return True

    def extract(
        self,
        file_bytes: bytes,
        *,
        file_type: str | None = None,
        country_code: str = "GR",
        filename: str | None = None,
        file_guard_result: FileGuardResult | None = None,
    ) -> OcrExtractionResult:
        _ = file_bytes, file_type, country_code, filename, file_guard_result
        self.calls += 1
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


def _make_service(
    db_session: Session,
    tmp_path: Path,
    *,
    ocr_provider=None,
    now: datetime | None = None,
    with_building_repo: bool = False,
) -> tuple[
    IngestionService,
    SQLAlchemyIngestionRepository,
    SQLAlchemyIAMRepository,
    list[datetime],
]:
    clock = [now or datetime(2026, 12, 13, 14, 0, tzinfo=timezone.utc)]
    ingestion_repo = SQLAlchemyIngestionRepository(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)
    building_repo = SQLAlchemyBuildingRepository(db_session) if with_building_repo else None
    service = IngestionService(
        ingestion_repo=ingestion_repo,
        ledger_repo=ledger_repo,
        iam_repo=iam_repo,
        building_repo=building_repo,
        ocr_provider=ocr_provider,
        data_dir=tmp_path,
        now_fn=lambda: clock[0],
    )
    return service, ingestion_repo, iam_repo, clock


def test_upload_tier1_sufficient_pdf_skips_tier2_and_zero_quota(
    db_session: Session,
    default_org: IamOrganization,
    tmp_path: Path,
) -> None:
    dias_body = "900123456789012345678"
    valid_rf = f"RF{compute_rf_check_digits(dias_body)}{dias_body}"
    pdf_bytes = _build_text_pdf(
        [
            "DEI ELECTRICITY BILL",
            "CONTRACT NO: 123456789012",
            f"PAYMENT REFERENCE: {valid_rf}",
            "ISSUE DATE: 2026-12-01",
            "DUE DATE: 2026-12-20",
            "AMOUNT DUE: 89.40 EUR",
        ]
    )
    fake_ai = _FakeAiOcrProvider(
        result=OcrExtractionResult(
            extracted=ExtractedBillData(amount=Decimal("99.99")),
            parser_tier="ai_ocr",
            provider_name="fake_gemini",
            confidence=0.95,
            quota_consumed=True,
            needs_manual_review=True,
        )
    )
    service, ingestion_repo, iam_repo, clock = _make_service(
        db_session, tmp_path, ocr_provider=fake_ai
    )

    outcome = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=10,
        file_bytes=pdf_bytes,
        source_type="camera_ocr",
        country_code="GR",
        filename="dei_dec.pdf",
    )
    db_session.commit()

    assert fake_ai.calls == 0
    assert outcome.job.status == "pending_review"
    assert outcome.job.parser_tier == "deterministic"
    assert outcome.extraction.is_sufficient is True
    assert outcome.extraction.extracted.amount == Decimal("89.40")
    assert outcome.extraction.extracted.payment_reference_code == valid_rf
    assert outcome.quota_status.used_count == 0
    assert outcome.quota_status.remaining_count == BUILDING_OCR_MONTHLY_LIMIT
    assert outcome.job.expires_at == clock[0] + timedelta(hours=STAGING_FILE_TTL_HOURS)
    assert outcome.job.staging_file_path is not None

    staged_path = tmp_path / outcome.job.staging_file_path
    assert staged_path.is_file()
    assert staged_path.suffix == ".pdf"

    audits = iam_repo.list_audit_logs(default_org.id, entity_uuid=outcome.job.public_uuid)
    assert len(audits) == 1
    assert audits[0].action == "bill_ingestion_uploaded"
    assert audits[0].new_value_json is not None
    assert audits[0].new_value_json["quota_consumed"] is False
    assert ingestion_repo.get_monthly_quota(default_org.id, "building", 10, 2026, 12).used_count == 0


def test_upload_raster_triggers_tier2_consumes_quota_and_falls_back_on_exhausted_or_error(
    db_session: Session,
    default_org: IamOrganization,
    tmp_path: Path,
) -> None:
    jpeg_1 = _build_minimal_jpeg(_make_jpeg_segment(0xE1, b"Exif\x00\x00Canon Camera"))
    jpeg_2 = _build_minimal_jpeg(_make_jpeg_segment(0xFE, b"Second bill photo"))
    jpeg_3 = _build_minimal_jpeg(_make_jpeg_segment(0xFE, b"Third bill photo"))

    ai_ok = _FakeAiOcrProvider(
        result=OcrExtractionResult(
            extracted=ExtractedBillData(
                provider_name="ΕΥΔΑΠ",
                amount=Decimal("42.50"),
                issue_date=date(2026, 12, 2),
                due_date=date(2026, 12, 22),
            ),
            parser_tier="ai_ocr",
            provider_name="fake_gemini",
            confidence=0.91,
            quota_consumed=True,
            needs_manual_review=True,
        )
    )
    service, ingestion_repo, _, _ = _make_service(db_session, tmp_path, ocr_provider=ai_ok)
    ingestion_repo.set_monthly_quota_limit(default_org.id, "apartment", 7, 2026, 12, limit_count=1)
    db_session.commit()

    # 1st raster upload uses the single available quota unit
    res_1 = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="apartment",
        scope_id=7,
        file_bytes=jpeg_1,
        source_type="camera_ocr",
    )
    db_session.commit()

    assert ai_ok.calls == 1
    assert res_1.job.parser_tier == "ai_ocr"
    assert res_1.extraction.quota_consumed is True
    assert res_1.extraction.extracted.amount == Decimal("42.50")
    assert res_1.quota_status.used_count == 1
    assert res_1.quota_status.remaining_count == 0
    # EXIF metadata must be stripped before writing staging file
    staged_bytes = (tmp_path / res_1.job.staging_file_path).read_bytes()
    assert b"Canon Camera" not in staged_bytes

    # 2nd upload with exhausted quota must NOT call AI provider and falls back to pending_review
    res_2 = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="apartment",
        scope_id=7,
        file_bytes=jpeg_2,
        source_type="camera_ocr",
    )
    db_session.commit()

    assert ai_ok.calls == 1
    assert res_2.job.status == "pending_review"
    assert res_2.job.parser_tier == "deterministic"
    assert res_2.extraction.quota_consumed is False
    assert any(w.code == "ocr_quota_exhausted" for w in res_2.extraction.validation_warnings)

    # Failed AI provider call must NOT consume quota
    failing_ai = _FakeAiOcrProvider(error=OcrProviderUnavailableError("upstream timeout"))
    service_fail, _, _, _ = _make_service(db_session, tmp_path, ocr_provider=failing_ai)
    res_3 = service_fail.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=20,
        file_bytes=jpeg_3,
        source_type="camera_ocr",
    )
    db_session.commit()

    assert failing_ai.calls == 1
    assert res_3.job.status == "pending_review"
    assert res_3.job.parser_tier == "deterministic"
    assert res_3.quota_status.used_count == 0
    assert any(
        w.code == "ai_ocr_unavailable_manual_review" for w in res_3.extraction.validation_warnings
    )

    # DisabledOcrProvider falls back cleanly to pending_review with info warning
    service_disabled, _, _, _ = _make_service(
        db_session, tmp_path, ocr_provider=DisabledOcrProvider()
    )
    res_4 = service_disabled.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=21,
        file_bytes=jpeg_3,
        source_type="camera_ocr",
    )
    db_session.commit()
    assert res_4.job.status == "pending_review"
    assert res_4.quota_status.used_count == 0
    assert any(
        w.code == "ai_ocr_disabled_manual_review" for w in res_4.extraction.validation_warnings
    )


def test_upload_sha256_dedup_guard_and_retry_after_discard(
    db_session: Session,
    default_org: IamOrganization,
    tmp_path: Path,
) -> None:
    jpeg = _build_minimal_jpeg()
    service, ingestion_repo, _, _ = _make_service(
        db_session, tmp_path, ocr_provider=DisabledOcrProvider()
    )

    first = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=5,
        file_bytes=jpeg,
    )
    db_session.commit()

    with pytest.raises(IngestionDuplicateError) as exc_info:
        service.upload_and_extract(
            organization_id=default_org.id,
            scope_type="building",
            scope_id=5,
            file_bytes=jpeg,
        )
    assert exc_info.value.http_status == 409
    assert exc_info.value.existing_job.public_uuid == first.job.public_uuid

    # Different scope with same file is allowed
    other_scope = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=6,
        file_bytes=jpeg,
    )
    assert other_scope.job.public_uuid != first.job.public_uuid

    # Marking first job as discarded allows re-uploading to the same scope
    ingestion_repo.update_ingestion_job(
        replace(first.job, status="discarded"),
        organization_id=default_org.id,
    )
    db_session.commit()

    retried = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=5,
        file_bytes=jpeg,
    )
    assert retried.job.public_uuid != first.job.public_uuid


def test_lazy_cleanup_expired_staging_deletes_only_expired_files(
    db_session: Session,
    default_org: IamOrganization,
    tmp_path: Path,
) -> None:
    t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    service, ingestion_repo, _, clock = _make_service(
        db_session, tmp_path, ocr_provider=DisabledOcrProvider(), now=t0
    )

    old_upload = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=1,
        file_bytes=_build_minimal_jpeg(_make_jpeg_segment(0xFE, b"old")),
    )
    db_session.commit()
    old_file = tmp_path / old_upload.job.staging_file_path
    assert old_file.is_file()

    # Advance clock by 25 hours -> old_upload is now expired; new_upload is fresh
    clock[0] = t0 + timedelta(hours=25)
    new_upload = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=1,
        file_bytes=_build_minimal_jpeg(_make_jpeg_segment(0xFE, b"fresh")),
    )
    db_session.commit()

    assert new_upload.cleaned_expired_count == 1
    assert not old_file.exists()
    refreshed_old = ingestion_repo.get_ingestion_job_by_uuid(
        old_upload.job.public_uuid, organization_id=default_org.id
    )
    assert refreshed_old is not None
    assert refreshed_old.staging_file_path is None
    assert refreshed_old.status == "pending_review"

    fresh_file = tmp_path / new_upload.job.staging_file_path
    assert fresh_file.is_file()

    # Invalid file types and invalid scope inputs fail cleanly before creating files/jobs
    with pytest.raises(UnsupportedFileTypeError):
        service.upload_and_extract(
            organization_id=default_org.id,
            scope_type="building",
            scope_id=1,
            file_bytes=b"plain text disguised as pdf",
            filename="fake.pdf",
        )
    with pytest.raises(IngestionValidationError):
        service.upload_and_extract(
            organization_id=default_org.id,
            scope_type="lease",
            scope_id=1,
            file_bytes=_build_minimal_jpeg(),
        )

    # Direct OcrExtractionFailedError from Tier 2 also falls back cleanly
    broken_ai = _FakeAiOcrProvider(error=OcrExtractionFailedError("bad json"))
    service_broken, _, _, _ = _make_service(db_session, tmp_path, ocr_provider=broken_ai, now=clock[0])
    res_broken = service_broken.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=2,
        file_bytes=_build_minimal_jpeg(_make_jpeg_segment(0xFE, b"broken")),
    )
    assert any(w.code == "ai_ocr_failed_manual_review" for w in res_broken.extraction.validation_warnings)


def _seed_building_with_apartments(
    db_session: Session,
    org_id: int,
    *,
    name: str = "Ευδόξου 26",
) -> tuple[BuildingRecord, ApartmentRecord, ApartmentRecord, AllocationProfileRecord]:
    building_repo = SQLAlchemyBuildingRepository(db_session)
    building = building_repo.create_building(
        BuildingRecord(
            organization_id=org_id,
            name=name,
            address="Ευδόξου 26, Αθήνα",
            country_code="GR",
            base_currency="EUR",
        )
    )
    assert building.id is not None
    apt_a1 = building_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=building.id,
            name="Α1",
            floor="1",
            sqm=Decimal("65.00"),
        )
    )
    apt_b2 = building_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=building.id,
            name="Β2",
            floor="2",
            sqm=Decimal("70.00"),
        )
    )
    profile = building_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org_id,
            building_id=building.id,
            name="Γενικά Κοινόχρηστα",
            code="general",
            allocation_method="per_mill",
            is_default=True,
        )
    )
    db_session.flush()
    return building, apt_a1, apt_b2, profile


def test_list_pending_reviews_filters_and_validation(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
    tmp_path: Path,
) -> None:
    service, _, _, _ = _make_service(db_session, tmp_path, ocr_provider=DisabledOcrProvider())
    b1, apt_a1, _, _ = _seed_building_with_apartments(db_session, default_org.id)
    assert b1.id is not None and apt_a1.id is not None

    job_cam = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=b1.id,
        source_type="camera_ocr",
        file_bytes=_build_minimal_jpeg(_make_jpeg_segment(0xFE, b"cam")),
    ).job
    job_email = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="apartment",
        scope_id=apt_a1.id,
        source_type="email_inbox",
        file_bytes=_build_minimal_jpeg(_make_jpeg_segment(0xFE, b"email")),
    ).job
    service.upload_and_extract(
        organization_id=second_org.id,
        scope_type="building",
        scope_id=999,
        source_type="camera_ocr",
        file_bytes=_build_minimal_jpeg(_make_jpeg_segment(0xFE, b"other-org")),
    )
    db_session.commit()

    all_default = service.list_pending_reviews(organization_id=default_org.id)
    assert {j.public_uuid for j in all_default} == {job_cam.public_uuid, job_email.public_uuid}

    only_building = service.list_pending_reviews(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=b1.id,
    )
    assert [j.public_uuid for j in only_building] == [job_cam.public_uuid]

    only_email = service.list_pending_reviews(
        organization_id=default_org.id,
        source_type="email_inbox",
    )
    assert [j.public_uuid for j in only_email] == [job_email.public_uuid]

    with pytest.raises(IngestionValidationError):
        service.list_pending_reviews(organization_id=default_org.id, scope_id=1)
    with pytest.raises(IngestionValidationError):
        service.list_pending_reviews(organization_id=default_org.id, scope_type="lease")
    with pytest.raises(IngestionValidationError):
        service.list_pending_reviews(organization_id=default_org.id, source_type="manual")
    with pytest.raises(IngestionValidationError):
        service.list_pending_reviews(organization_id=default_org.id, limit=-1)


def test_confirm_job_single_monthly_sheet_moves_file_links_statement_and_audits(
    db_session: Session,
    default_org: IamOrganization,
    tmp_path: Path,
) -> None:
    service, ingestion_repo, iam_repo, _ = _make_service(
        db_session, tmp_path, ocr_provider=DisabledOcrProvider(), with_building_repo=True
    )
    building, _, _, profile = _seed_building_with_apartments(db_session, default_org.id)
    assert building.id is not None and profile.id is not None

    dias_body = "900123456789012345678"
    valid_rf = f"RF{compute_rf_check_digits(dias_body)}{dias_body}"
    pdf_bytes = _build_text_pdf(
        [
            "DEI ELECTRICITY BILL",
            "CONTRACT NO: 123456789012",
            f"PAYMENT REFERENCE: {valid_rf}",
            "ISSUE DATE: 2026-12-01",
            "DUE DATE: 2026-12-20",
            "AMOUNT DUE: 89.40 EUR",
        ]
    )

    upload_res = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=building.id,
        file_bytes=pdf_bytes,
        source_type="camera_ocr",
        filename="dei_dec.pdf",
    )
    db_session.commit()
    assert upload_res.job.staging_file_path is not None
    staging_abs = tmp_path / upload_res.job.staging_file_path
    assert staging_abs.is_file()

    confirm_res = service.confirm_job(
        organization_id=default_org.id,
        job_uuid=upload_res.job.public_uuid,
        lines=[
            ConfirmBillLine(
                title="ΔΕΗ Κοινοχρήστων Δεκέμβριος",
                amount_base="89,40",
                billing_year=2026,
                billing_month=12,
                payer_responsibility="tenant",
                collection_mode="common_charges",
                silo="building",
                beneficiary_type="building",
                allocation_profile_id=profile.id,
                bill_date=date(2026, 12, 1),
                due_date=date(2026, 12, 20),
                provider_name="ΔΕΗ",
                contract_number="123456789012",
                payment_reference_code=valid_rf,
            )
        ],
        actor_user_id=None,
        ip_address="192.168.1.50",
    )
    db_session.commit()

    assert confirm_res.is_split is False
    assert confirm_res.total_amount == Decimal("89.40")
    assert len(confirm_res.created_bills) == 1
    bill = confirm_res.created_bills[0]

    assert confirm_res.job.status == "confirmed"
    assert confirm_res.job.staging_file_path is None
    assert confirm_res.job.linked_expense_bill_id == bill.id
    assert not staging_abs.exists()

    assert confirm_res.receipt_document_path is not None
    assert bill.receipt_document_path == confirm_res.receipt_document_path
    receipt_abs = tmp_path / confirm_res.receipt_document_path
    assert receipt_abs.is_file()
    assert receipt_abs.suffix == ".pdf"

    assert bill.common_charge_statement_id is None
    assert bill.collection_mode == "common_charges"
    assert bill.status == "draft"
    assert bill.silo == "building"
    assert bill.beneficiary_type == "building"
    assert bill.ingestion_source == "camera_ocr"
    assert bill.verification_status == "verified"
    assert bill.payment_reference_code == valid_rf

    audits = iam_repo.list_audit_logs(default_org.id, entity_uuid=confirm_res.job.public_uuid)
    assert [a.action for a in audits] == ["bill_ingestion_confirmed", "bill_ingestion_uploaded"]
    assert audits[0].new_value_json is not None
    assert audits[0].new_value_json["bills_count"] == 1
    assert audits[0].new_value_json["expense_bill_uuids"] == [bill.public_uuid]

    # Re-confirming or discarding an already confirmed job must raise 409 Conflict
    with pytest.raises(IngestionConflictError):
        service.confirm_job(
            organization_id=default_org.id,
            job_uuid=confirm_res.job.public_uuid,
            lines=[
                ConfirmBillLine(
                    title="Duplicate",
                    amount_base="89.40",
                    billing_year=2026,
                    billing_month=12,
                )
            ],
        )
    with pytest.raises(IngestionConflictError):
        service.discard_job(organization_id=default_org.id, job_uuid=confirm_res.job.public_uuid)
    assert service.list_pending_reviews(organization_id=default_org.id) == []
    assert ingestion_repo.get_ingestion_job_by_uuid(confirm_res.job.public_uuid, organization_id=default_org.id) is not None


def test_confirm_job_1_to_n_split_within_building_silo_shares_receipt_and_audits(
    db_session: Session,
    default_org: IamOrganization,
    tmp_path: Path,
) -> None:
    service, _, iam_repo, _ = _make_service(
        db_session, tmp_path, ocr_provider=DisabledOcrProvider(), with_building_repo=True
    )
    building, apt_a1, apt_b2, _ = _seed_building_with_apartments(db_session, default_org.id)
    assert building.id is not None and apt_a1.id is not None and apt_b2.id is not None

    upload_res = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=building.id,
        file_bytes=_build_minimal_jpeg(_make_jpeg_segment(0xFE, b"disinfection-120")),
        source_type="camera_ocr",
    )
    db_session.commit()

    split_res = service.confirm_job(
        organization_id=default_org.id,
        job_uuid=upload_res.job.public_uuid,
        total_amount="120,00",
        lines=[
            ConfirmBillLine(
                title="Απολύμανση Κοινόχρηστων Χώρων",
                amount_base="80,00",
                billing_year=2026,
                billing_month=12,
                payer_responsibility="tenant",
                collection_mode="common_charges",
                silo="building",
                provider_name="CleanPro",
            ),
            ConfirmBillLine(
                title="Απολύμανση Διαμ. Α1",
                amount_base="20.00",
                billing_year=2026,
                billing_month=12,
                payer_responsibility="tenant",
                collection_mode="standalone",
                silo="building",
                apartment_id=apt_a1.id,
                provider_name="CleanPro",
            ),
            ConfirmBillLine(
                title="Απολύμανση Διαμ. Β2",
                amount_base=Decimal("20.00"),
                billing_year=2026,
                billing_month=12,
                payer_responsibility="owner",
                collection_mode="standalone",
                silo="building",
                apartment_id=apt_b2.id,
                provider_name="CleanPro",
            ),
        ],
    )
    db_session.commit()

    assert split_res.is_split is True
    assert split_res.total_amount == Decimal("120.00")
    assert len(split_res.created_bills) == 3
    assert split_res.receipt_document_path is not None
    assert (tmp_path / split_res.receipt_document_path).is_file()

    common_bill, bill_a1, bill_b2 = split_res.created_bills
    assert common_bill.apartment_id is None
    assert common_bill.collection_mode == "common_charges"
    assert common_bill.status == "draft"
    assert common_bill.common_charge_statement_id is None

    assert bill_a1.apartment_id == apt_a1.id
    assert bill_a1.collection_mode == "standalone"
    assert bill_a1.status == "draft"
    assert bill_a1.common_charge_statement_id is None

    assert bill_b2.apartment_id == apt_b2.id
    assert bill_b2.collection_mode == "standalone"
    assert bill_b2.status == "draft"
    assert bill_b2.common_charge_statement_id is None

    # All 3 bills point to the exact same moved receipt file
    assert {b.receipt_document_path for b in split_res.created_bills} == {split_res.receipt_document_path}

    audits = iam_repo.list_audit_logs(default_org.id, entity_uuid=split_res.job.public_uuid)
    assert audits[0].action == "bill_ingestion_split"
    assert audits[0].new_value_json is not None
    assert audits[0].new_value_json["bills_count"] == 3
    assert audits[0].new_value_json["total_amount"] == "120.00"


def test_confirm_job_decimal_mismatch_and_silo_isolation_guards(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
    tmp_path: Path,
) -> None:
    service, ingestion_repo, _, _ = _make_service(
        db_session, tmp_path, ocr_provider=DisabledOcrProvider(), with_building_repo=True
    )
    b1, apt_a1, _, b1_profile = _seed_building_with_apartments(db_session, default_org.id, name="Κτήριο 1")
    b2, apt_other_bld, _, other_profile = _seed_building_with_apartments(
        db_session, default_org.id, name="Κτήριο 2"
    )
    _, apt_other_org, _, _ = _seed_building_with_apartments(
        db_session, second_org.id, name="Other Org Building"
    )
    assert b1.id is not None and b2.id is not None
    assert apt_a1.id is not None and apt_other_bld.id is not None and apt_other_org.id is not None
    assert other_profile.id is not None

    upload_res = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=b1.id,
        file_bytes=_build_minimal_jpeg(_make_jpeg_segment(0xFE, b"guard-check")),
    )
    db_session.commit()
    assert upload_res.job.staging_file_path is not None
    staging_abs = tmp_path / upload_res.job.staging_file_path

    # 1. Exact Decimal mismatch (119.99 != 120.00)
    with pytest.raises(IngestionValidationError, match="does not equal invoice total"):
        service.confirm_job(
            organization_id=default_org.id,
            job_uuid=upload_res.job.public_uuid,
            total_amount="120.00",
            lines=[
                ConfirmBillLine(title="Part 1", amount_base="80.00", billing_year=2026, billing_month=12),
                ConfirmBillLine(title="Part 2", amount_base="39.99", billing_year=2026, billing_month=12),
            ],
        )

    # 2. >2 decimal places rejected
    with pytest.raises(IngestionValidationError, match="more than 2 decimal places"):
        service.confirm_job(
            organization_id=default_org.id,
            job_uuid=upload_res.job.public_uuid,
            total_amount="100.00",
            lines=[
                ConfirmBillLine(title="Part 1", amount_base="50.004", billing_year=2026, billing_month=12),
                ConfirmBillLine(title="Part 2", amount_base="49.996", billing_year=2026, billing_month=12),
            ],
        )

    # 3. Missing total_amount for multi-line split without extracted amount
    with pytest.raises(IngestionValidationError, match="total_amount is required"):
        service.confirm_job(
            organization_id=default_org.id,
            job_uuid=upload_res.job.public_uuid,
            lines=[
                ConfirmBillLine(title="Part 1", amount_base="50.00", billing_year=2026, billing_month=12),
                ConfirmBillLine(title="Part 2", amount_base="50.00", billing_year=2026, billing_month=12),
            ],
        )

    # 4. Tracked specific_bill without apartment_id rejected
    with pytest.raises(IngestionValidationError, match="standalone lines require"):
        service.confirm_job(
            organization_id=default_org.id,
            job_uuid=upload_res.job.public_uuid,
            lines=[
                ConfirmBillLine(
                    title="Standalone without target",
                    amount_base="50.00",
                    billing_year=2026,
                    billing_month=12,
                    collection_mode="standalone",
                ),
            ],
        )

    # 5. Mutual exclusion: apartment_id + allocation_profile_id rejected
    with pytest.raises(IngestionValidationError, match="mutually exclusive"):
        service.confirm_job(
            organization_id=default_org.id,
            job_uuid=upload_res.job.public_uuid,
            lines=[
                ConfirmBillLine(
                    title="Invalid combo",
                    amount_base="50.00",
                    billing_year=2026,
                    billing_month=12,
                    collection_mode="standalone",
                    apartment_id=apt_a1.id,
                    allocation_profile_id=b1_profile.id,
                ),
            ],
        )

    # 6. Cross-building apartment / profile / cross-org Zero Enumeration (404)
    with pytest.raises(IngestionNotFoundError):
        service.confirm_job(
            organization_id=default_org.id,
            job_uuid=upload_res.job.public_uuid,
            lines=[
                ConfirmBillLine(
                    title="Wrong building apt",
                    amount_base="50.00",
                    billing_year=2026,
                    billing_month=12,
                    collection_mode="standalone",
                    apartment_id=apt_other_bld.id,
                ),
            ],
        )
    with pytest.raises(IngestionNotFoundError):
        service.confirm_job(
            organization_id=default_org.id,
            job_uuid=upload_res.job.public_uuid,
            lines=[
                ConfirmBillLine(
                    title="Wrong building profile",
                    amount_base="50.00",
                    billing_year=2026,
                    billing_month=12,
                    allocation_profile_id=other_profile.id,
                ),
            ],
        )
    with pytest.raises(IngestionNotFoundError):
        service.confirm_job(
            organization_id=second_org.id,
            job_uuid=upload_res.job.public_uuid,
            lines=[
                ConfirmBillLine(title="Cross org", amount_base="50.00", billing_year=2026, billing_month=12)
            ],
        )

    # Staging file and pending_review status must remain untouched after failed validations
    assert staging_abs.is_file()
    still_pending = ingestion_repo.get_ingestion_job_by_uuid(
        upload_res.job.public_uuid, organization_id=default_org.id
    )
    assert still_pending is not None and still_pending.status == "pending_review"

    # 7. Apartment-scoped job rules (OWNERSHIP_SILO isolation)
    apt_job = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="apartment",
        scope_id=apt_a1.id,
        file_bytes=_build_minimal_jpeg(_make_jpeg_segment(0xFE, b"apt-only")),
    ).job
    db_session.commit()

    with pytest.raises(IngestionValidationError, match="monthly sheet"):
        service.confirm_job(
            organization_id=default_org.id,
            job_uuid=apt_job.public_uuid,
            lines=[
                ConfirmBillLine(
                    title="Cannot touch building sheet",
                    amount_base="30.00",
                    billing_year=2026,
                    billing_month=12,
                    collection_mode="common_charges",
                )
            ],
        )
    with pytest.raises(IngestionValidationError, match="different apartment"):
        service.confirm_job(
            organization_id=default_org.id,
            job_uuid=apt_job.public_uuid,
            lines=[
                ConfirmBillLine(
                    title="Cannot target other apt",
                    amount_base="30.00",
                    billing_year=2026,
                    billing_month=12,
                    collection_mode="standalone",
                    apartment_id=apt_other_bld.id,
                )
            ],
        )

    apt_confirm = service.confirm_job(
        organization_id=default_org.id,
        job_uuid=apt_job.public_uuid,
        lines=[
            ConfirmBillLine(
                title="Νερό Διαμ. Α1",
                amount_base="30.00",
                billing_year=2026,
                billing_month=12,
                collection_mode="standalone",
            )
        ],
    )
    assert apt_confirm.created_bills[0].building_id == b1.id
    assert apt_confirm.created_bills[0].apartment_id == apt_a1.id
    assert apt_confirm.created_bills[0].collection_mode == "standalone"
    assert apt_confirm.created_bills[0].status == "draft"
    assert apt_confirm.created_bills[0].silo == "building"
    assert apt_confirm.created_bills[0].beneficiary_type == "building"


def test_confirm_job_after_ttl_prune_and_rollback_on_db_error(
    db_session: Session,
    default_org: IamOrganization,
    tmp_path: Path,
) -> None:
    t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    service, _, _, clock = _make_service(
        db_session, tmp_path, ocr_provider=DisabledOcrProvider(), now=t0, with_building_repo=True
    )
    building, _, _, _ = _seed_building_with_apartments(db_session, default_org.id)
    assert building.id is not None

    old_job = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=building.id,
        file_bytes=_build_minimal_jpeg(_make_jpeg_segment(0xFE, b"ttl-old")),
    ).job
    db_session.commit()

    # Trigger lazy TTL cleanup (>24h)
    clock[0] = t0 + timedelta(hours=25)
    fresh_job = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=building.id,
        file_bytes=_build_minimal_jpeg(_make_jpeg_segment(0xFE, b"ttl-fresh")),
    ).job
    db_session.commit()

    # Confirming expired job whose staging file was deleted must still succeed with receipt_document_path=None
    confirmed_old = service.confirm_job(
        organization_id=default_org.id,
        job_uuid=old_job.public_uuid,
        lines=[
            ConfirmBillLine(
                title="Καθαριότητα (μετά TTL)",
                amount_base="45.00",
                billing_year=2026,
                billing_month=12,
            )
        ],
    )
    assert confirmed_old.receipt_document_path is None
    assert confirmed_old.created_bills[0].receipt_document_path is None

    # If DB persistence fails mid-confirm, the moved file must roll back to staging
    fresh_staging = tmp_path / fresh_job.staging_file_path
    assert fresh_staging.is_file()
    with patch.object(
        service._ledger_repo,
        "create_expense_bill",
        side_effect=RuntimeError("simulated db failure"),
    ):
        with pytest.raises(RuntimeError, match="simulated db failure"):
            service.confirm_job(
                organization_id=default_org.id,
                job_uuid=fresh_job.public_uuid,
                lines=[
                    ConfirmBillLine(
                        title="Rollback test",
                        amount_base="50.00",
                        billing_year=2026,
                        billing_month=12,
                    )
                ],
            )
    assert fresh_staging.is_file()
    receipts_dir = tmp_path / "uploads" / "receipts"
    assert not any(p.is_file() for p in receipts_dir.rglob("*")) if receipts_dir.exists() else True


def test_discard_job_purges_staging_audits_and_allows_reupload(
    db_session: Session,
    default_org: IamOrganization,
    tmp_path: Path,
) -> None:
    service, _, iam_repo, _ = _make_service(
        db_session, tmp_path, ocr_provider=DisabledOcrProvider(), with_building_repo=True
    )
    building, _, _, _ = _seed_building_with_apartments(db_session, default_org.id)
    assert building.id is not None

    raw_jpeg = _build_minimal_jpeg(_make_jpeg_segment(0xFE, b"discardable"))
    upload_res = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=building.id,
        file_bytes=raw_jpeg,
    )
    db_session.commit()
    staging_abs = tmp_path / upload_res.job.staging_file_path
    assert staging_abs.is_file()

    discard_res = service.discard_job(
        organization_id=default_org.id,
        job_uuid=upload_res.job.public_uuid,
        reason="Θολή φωτογραφία",
        ip_address="10.0.0.5",
    )
    db_session.commit()

    assert discard_res.file_deleted is True
    assert discard_res.job.status == "discarded"
    assert discard_res.job.staging_file_path is None
    assert not staging_abs.exists()

    audits = iam_repo.list_audit_logs(default_org.id, entity_uuid=discard_res.job.public_uuid)
    assert audits[0].action == "bill_ingestion_discarded"
    assert audits[0].new_value_json is not None
    assert audits[0].new_value_json["reason"] == "Θολή φωτογραφία"
    assert audits[0].new_value_json["file_deleted"] is True

    # Discarding again raises 409; unknown UUID raises 404
    with pytest.raises(IngestionConflictError):
        service.discard_job(organization_id=default_org.id, job_uuid=discard_res.job.public_uuid)
    with pytest.raises(IngestionNotFoundError):
        service.discard_job(organization_id=default_org.id, job_uuid="00000000-0000-4000-8000-000000000000")

    # Re-uploading the exact same file after discard succeeds
    retried = service.upload_and_extract(
        organization_id=default_org.id,
        scope_type="building",
        scope_id=building.id,
        file_bytes=raw_jpeg,
    )
    assert retried.job.public_uuid != discard_res.job.public_uuid

