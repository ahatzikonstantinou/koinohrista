"""Offline FOSS Tier 2 fallback providers: LocalOcrProvider (Tesseract CLI) & DisabledOcrProvider.

Zero extra Python dependencies (uses stdlib ``shutil.which`` + safe ``subprocess.run``
with ``shell=False`` and stdin/stdout piping so zero temp files hit the RPi4 SD card).
Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import math
import re
import shutil
import subprocess

from app.ingestion.file_guards import (
    FileGuardResult,
    IngestionGuardError,
    inspect_and_guard_file,
)
from app.plugins.ocr._tier1_structured import build_validated_result
from app.plugins.ocr.interfaces import (
    ExtractedBillData,
    OcrExtractionFailedError,
    OcrExtractionResult,
    OcrProviderUnavailableError,
    OcrValidationWarning,
)
from app.plugins.ocr.tier1_deterministic import parse_bill_text

DEFAULT_TESSERACT_CMD: str = "tesseract"
DEFAULT_TESSERACT_LANGUAGES: str = "ell+eng"
DEFAULT_TESSERACT_TIMEOUT_SECONDS: float = 20.0

_LANG_RE = re.compile(r"^[A-Za-z0-9_+]{1,64}$")
_COUNTRY_CODE_RE = re.compile(r"^[A-Z]{2}$")
_RASTER_OCR_CONFIDENCE_FACTOR: float = 0.90
_RASTER_OCR_MAX_CONFIDENCE: float = 0.85


def _normalize_country_code(country_code: str) -> str:
    cleaned = country_code.strip().upper()
    if not _COUNTRY_CODE_RE.match(cleaned):
        raise ValueError(f"Invalid ISO country code: {country_code!r}")
    return cleaned


class DisabledOcrProvider:
    """Explicit no-op OCR provider for 100% offline/manual installations.

    ``ai_ocr_enabled`` is strictly ``False`` so Zero Dead UI hides AI quota badges
    and upload flows stay on Tier 1 + manual review without external calls.
    """

    @property
    def provider_name(self) -> str:
        return "disabled"

    @property
    def ai_ocr_enabled(self) -> bool:
        return False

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
        raise OcrProviderUnavailableError(
            "AI OCR provider is disabled; manual review is required."
        )


class LocalOcrProvider:
    """Offline FOSS local OCR provider using system ``tesseract`` CLI if installed.

    Gracefully falls back to an empty ``pending_review``-ready ``OcrExtractionResult``
    (``confidence=0.0``, ``needs_manual_review=True``, ``quota_consumed=False``) when
    Tesseract is absent, receives a PDF, times out, or fails to extract text.
    """

    def __init__(
        self,
        *,
        tesseract_cmd: str = DEFAULT_TESSERACT_CMD,
        languages: str = DEFAULT_TESSERACT_LANGUAGES,
        timeout_seconds: float = DEFAULT_TESSERACT_TIMEOUT_SECONDS,
    ) -> None:
        cleaned_cmd = tesseract_cmd.strip()
        if not cleaned_cmd:
            raise ValueError("tesseract_cmd must be a non-empty executable name or path.")
        cleaned_langs = languages.strip()
        if not _LANG_RE.match(cleaned_langs):
            raise ValueError(f"Invalid Tesseract language specification: {languages!r}")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(float(timeout_seconds))
            or float(timeout_seconds) <= 0
        ):
            raise ValueError("timeout_seconds must be a positive finite number.")

        self._tesseract_cmd: str = cleaned_cmd
        self._languages: str = cleaned_langs
        self._timeout_seconds: float = float(timeout_seconds)

    @property
    def provider_name(self) -> str:
        return "local"

    @property
    def ai_ocr_enabled(self) -> bool:
        return False

    @property
    def tesseract_available(self) -> bool:
        """Whether the configured ``tesseract`` executable is discoverable on ``PATH``."""
        return self._resolve_tesseract_path() is not None

    def _resolve_tesseract_path(self) -> str | None:
        return shutil.which(self._tesseract_cmd)

    def _run_tesseract(
        self,
        executable: str,
        image_bytes: bytes,
        *,
        languages: str,
    ) -> subprocess.CompletedProcess[bytes]:
        cmd = [
            executable,
            "stdin",
            "stdout",
            "-l",
            languages,
            "--oem",
            "1",
            "--psm",
            "6",
        ]
        return subprocess.run(
            cmd,
            input=image_bytes,
            capture_output=True,
            shell=False,
            check=False,
            timeout=self._timeout_seconds,
        )

    def _manual_fallback(
        self,
        *,
        guard: FileGuardResult,
        country_code: str,
        warning: OcrValidationWarning,
    ) -> OcrExtractionResult:
        return build_validated_result(
            extracted=ExtractedBillData(),
            confidence=0.0,
            source_format=guard.file_type,
            country_code=country_code,
            file_guard_result=guard,
            extra_warnings=(warning,),
            parser_tier="deterministic",
            provider_name=self.provider_name,
            quota_consumed=False,
            needs_manual_review=True,
        )

    def extract(
        self,
        file_bytes: bytes,
        *,
        file_type: str | None = None,
        country_code: str = "GR",
        filename: str | None = None,
        file_guard_result: FileGuardResult | None = None,
    ) -> OcrExtractionResult:
        _ = file_type, filename
        cc = _normalize_country_code(country_code)

        if file_guard_result is not None:
            guard = file_guard_result
        else:
            if not isinstance(file_bytes, (bytes, bytearray, memoryview)):
                raise TypeError("file_bytes must be a bytes-like object.")
            try:
                guard = inspect_and_guard_file(bytes(file_bytes))
            except IngestionGuardError as exc:
                raise OcrExtractionFailedError(str(exc)) from exc

        executable = self._resolve_tesseract_path()
        if executable is None:
            return self._manual_fallback(
                guard=guard,
                country_code=cc,
                warning=OcrValidationWarning(
                    code="local_ocr_tesseract_unavailable",
                    severity="info",
                    message_key="ingestion.warnings.local_ocr_tesseract_unavailable",
                    message=(
                        "Local Tesseract OCR binary is not installed; "
                        "manual bill review and entry is required."
                    ),
                ),
            )

        if guard.file_type == "pdf":
            return self._manual_fallback(
                guard=guard,
                country_code=cc,
                warning=OcrValidationWarning(
                    code="local_ocr_pdf_requires_manual_review",
                    severity="info",
                    message_key="ingestion.warnings.local_ocr_pdf_requires_manual_review",
                    message=(
                        "Local Tesseract OCR processes JPEG/PNG images only; "
                        "manual bill entry is required for scanned PDFs."
                    ),
                ),
            )

        try:
            proc = self._run_tesseract(
                executable,
                guard.sanitized_bytes,
                languages=self._languages,
            )
            if proc.returncode != 0 and self._languages != "eng":
                stderr_text = proc.stderr.decode("utf-8", errors="replace")
                if "Error opening data file" in stderr_text or "Failed loading language" in stderr_text:
                    proc = self._run_tesseract(
                        executable,
                        guard.sanitized_bytes,
                        languages="eng",
                    )
        except subprocess.TimeoutExpired:
            return self._manual_fallback(
                guard=guard,
                country_code=cc,
                warning=OcrValidationWarning(
                    code="local_ocr_timeout",
                    severity="warning",
                    message_key="ingestion.warnings.local_ocr_timeout",
                    message=(
                        f"Local Tesseract OCR timed out after {self._timeout_seconds:g}s; "
                        "manual bill entry is required."
                    ),
                ),
            )
        except OSError:
            return self._manual_fallback(
                guard=guard,
                country_code=cc,
                warning=OcrValidationWarning(
                    code="local_ocr_execution_failed",
                    severity="warning",
                    message_key="ingestion.warnings.local_ocr_execution_failed",
                    message=(
                        "Local Tesseract OCR could not be executed; "
                        "manual bill entry is required."
                    ),
                ),
            )

        if proc.returncode != 0:
            return self._manual_fallback(
                guard=guard,
                country_code=cc,
                warning=OcrValidationWarning(
                    code="local_ocr_execution_failed",
                    severity="warning",
                    message_key="ingestion.warnings.local_ocr_execution_failed",
                    message=(
                        f"Local Tesseract OCR exited with code {proc.returncode}; "
                        "manual bill entry is required."
                    ),
                    details={"returncode": proc.returncode},
                ),
            )

        ocr_text = proc.stdout.decode("utf-8", errors="replace").strip()
        if not ocr_text:
            return self._manual_fallback(
                guard=guard,
                country_code=cc,
                warning=OcrValidationWarning(
                    code="local_ocr_no_text_extracted",
                    severity="info",
                    message_key="ingestion.warnings.local_ocr_no_text_extracted",
                    message=(
                        "Local Tesseract OCR produced no readable text; "
                        "manual bill entry is required."
                    ),
                ),
            )

        extracted, raw_confidence, excerpt = parse_bill_text(ocr_text, country_code=cc)
        calibrated_confidence = round(
            min(raw_confidence * _RASTER_OCR_CONFIDENCE_FACTOR, _RASTER_OCR_MAX_CONFIDENCE),
            4,
        )
        return build_validated_result(
            extracted=extracted,
            confidence=calibrated_confidence,
            source_format=f"{guard.file_type}_tesseract",
            country_code=cc,
            file_guard_result=guard,
            raw_text_excerpt=excerpt,
            parser_tier="deterministic",
            provider_name=self.provider_name,
            quota_consumed=False,
            needs_manual_review=True,
        )
